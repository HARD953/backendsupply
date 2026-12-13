"""
API partenaires (LanfiaLink API) : gestion des clés par l'équipe LanfiaLink, et API en lecture
pour les systèmes autorisés. Seuls les marchands ayant consenti au partage sont exposés.
"""
from datetime import timedelta

from django.contrib.auth.models import AnonymousUser
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import authentication, exceptions, permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView

from api.models import PointOfSale

from ..models import ApiClient, ApiUsage, AvailabilityCheck, FinancingDossier
from ..serializers import ApiClientSerializer, MerchantEventSerializer
from configuration.services import setting

from ..services import financing
from ..services.availability import latest_checks
from .common import IsSuperUser


class ApiClientViewSet(viewsets.ModelViewSet):
    """Clés d'accès partenaires. La clé en clair n'est renvoyée qu'une fois, à la création."""
    serializer_class = ApiClientSerializer
    permission_classes = [IsSuperUser]
    http_method_names = ['get', 'post', 'patch', 'delete']

    def get_queryset(self):
        since = timezone.now() - timedelta(days=30)
        return ApiClient.objects.select_related('client').annotate(
            calls_30d=Count('usage', filter=Q(usage__at__gte=since)))

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        api_client, raw_key = ApiClient.issue(created_by=request.user, **serializer.validated_data)
        data = ApiClientSerializer(api_client).data
        data['api_key'] = raw_key
        return Response(data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['get'])
    def usage(self, request, pk=None):
        rows = ApiUsage.objects.filter(api_client_id=pk)[:200]
        return Response([{'endpoint': r.endpoint, 'status': r.status_code, 'at': r.at} for r in rows])


# ── Accès partenaire ────────────────────────────────────────────────────────

class ApiKeyAuthentication(authentication.BaseAuthentication):
    """En-tête : Authorization: ApiKey lfk_xxxx_..."""

    def authenticate(self, request):
        header = request.headers.get('Authorization', '')
        if not header.startswith('ApiKey '):
            return None
        raw = header[len('ApiKey '):].strip()
        parts = raw.split('_')
        if len(parts) < 3:
            raise exceptions.AuthenticationFailed('Clé API invalide')
        api_client = ApiClient.objects.filter(key_prefix=parts[1], active=True).first()
        if not api_client or api_client.key_hash != ApiClient.hash_key(raw):
            raise exceptions.AuthenticationFailed('Clé API invalide ou révoquée')
        ApiClient.objects.filter(pk=api_client.pk).update(last_used_at=timezone.now())
        request.api_client = api_client
        return (AnonymousUser(), api_client)

    def authenticate_header(self, request):
        return 'ApiKey'


class HasScope(permissions.BasePermission):
    def has_permission(self, request, view):
        api_client = getattr(request, 'api_client', None)
        return bool(api_client) and view.required_scope in api_client.scopes


class PartnerView(APIView):
    authentication_classes = [ApiKeyAuthentication]
    permission_classes = [HasScope]
    required_scope = 'merchants:read'

    def outlets(self, request):
        qs = PointOfSale.objects.filter(merged_into__isnull=True).exclude(status='suspendu')
        if setting('require_consent_for_sharing'):
            qs = qs.filter(consent_data_sharing=True)
        if request.api_client.communes:
            qs = qs.filter(commune__in=request.api_client.communes)
        return qs

    def finalize_response(self, request, response, *args, **kwargs):
        api_client = getattr(request, 'api_client', None)
        if api_client:
            ApiUsage.objects.create(api_client=api_client, endpoint=request.path[:200], status_code=response.status_code)
        return super().finalize_response(request, response, *args, **kwargs)


def public_merchant(pos):
    score = getattr(pos, 'lanfia_score', None)
    return {
        'merchant_id': pos.merchant_id, 'name': pos.name, 'type': pos.type, 'commune': pos.commune,
        'quartier': pos.quartier, 'latitude': pos.latitude, 'longitude': pos.longitude,
        'potentiel': pos.potentiel, 'digital_payments': {'orange': pos.orange, 'mtn': pos.mtn, 'moov': pos.moov,
                                                         'wave': pos.wave},
        'last_verified_at': pos.last_verified_at, 'confidence': pos.confidence,
        'lanfia_score': score.score if score else None, 'lanfia_grade': score.grade if score else None,
    }


class PartnerMerchantsView(PartnerView):
    def get(self, request):
        qs = self.outlets(request).select_related('lanfia_score').order_by('merchant_id')
        if request.query_params.get('commune'):
            qs = qs.filter(commune__iexact=request.query_params['commune'])
        page = max(int(request.query_params.get('page', 1) or 1), 1)
        size = 100
        total = qs.count()
        return Response({'count': total, 'page': page, 'page_size': size,
                         'results': [public_merchant(p) for p in qs[(page - 1) * size: page * size]]})


class PartnerMerchantDetailView(PartnerView):
    def get(self, request, merchant_id):
        pos = get_object_or_404(self.outlets(request).select_related('lanfia_score'), merchant_id=merchant_id)
        data = public_merchant(pos)
        if 'events:read' in request.api_client.scopes:
            data['events'] = MerchantEventSerializer(pos.events.exclude(type='litige')[:100], many=True).data
        if 'availability:read' in request.api_client.scopes:
            data['availability'] = [{'product': str(c.product), 'status': c.status, 'checked_at': c.checked_at}
                                    for c in latest_checks(AvailabilityCheck.objects.filter(point_of_sale=pos))]
        return Response(data)


# ── Financement : retours du partenaire financier ───────────────────────────
#
# Une clé reliée à un FinancingPartner (scope financing:write) voit les dossiers qui lui ont été transmis
# et renvoie ses décisions, décaissements et remboursements. Un même retour envoyé deux fois
# (même référence, ou décision déjà enregistrée) n'est pas compté deux fois.

def partner_dossier(d):
    pos = d.point_of_sale
    score = getattr(pos, 'lanfia_score', None)
    return {
        'id': d.id, 'status': d.status, 'status_label': d.get_status_display(),
        'merchant': {'merchant_id': pos.merchant_id, 'name': pos.name, 'owner': pos.owner, 'phone': pos.phone,
                     'commune': pos.commune, 'quartier': pos.quartier,
                     'lanfia_score': score.score if score else d.score_at_request,
                     'lanfia_grade': score.grade if score else None},
        'requested_amount': d.requested_amount, 'approved_amount': d.approved_amount,
        'disbursed_amount': d.disbursed_amount, 'disbursed_at': d.disbursed_at, 'repaid_amount': d.repaid_amount,
        'amount_due': d.amount_due, 'due_date': d.due_date, 'is_late': d.is_late, 'days_late': d.days_late,
        'partner_reference': d.partner_reference, 'transmitted_at': next(
            (e.created_at for e in d.events.all() if e.kind == 'transmission'), None),
        'events': [{'kind': e.kind, 'label': e.get_kind_display(), 'source': e.source, 'amount': e.amount,
                    'reference': e.reference, 'date': e.occurred_on, 'comment': e.comment} for e in d.events.all()],
    }


class PartnerFinancingView(PartnerView):
    required_scope = 'financing:write'

    def dossiers(self, request):
        partner = request.api_client.financing_partner
        if partner is None:
            raise exceptions.PermissionDenied("Cette clé n'est reliée à aucun partenaire financier.")
        return (FinancingDossier.objects.filter(partner=partner).exclude(status='preparation')
                .select_related('point_of_sale__lanfia_score').prefetch_related('events'))

    def dossier(self, request, pk):
        return get_object_or_404(self.dossiers(request), pk=pk)

    def done(self, dossier, replay=False):
        dossier.refresh_from_db()
        data = partner_dossier(dossier)
        if replay:
            data['already_recorded'] = True
        return Response(data)


class PartnerFinancingListView(PartnerFinancingView):
    """GET : dossiers transmis à ce partenaire (?status=transmis pour les demandes à étudier)."""

    def get(self, request):
        qs = self.dossiers(request)
        if request.query_params.get('status'):
            qs = qs.filter(status=request.query_params['status'])
        return Response([partner_dossier(d) for d in qs])


class PartnerFinancingDetailView(PartnerFinancingView):
    def get(self, request, pk):
        return Response(partner_dossier(self.dossier(request, pk)))


class PartnerFinancingDecisionView(PartnerFinancingView):
    """POST {decision: approve|refuse, approved_amount?, reason?, partner_reference?, due_date?}"""

    def post(self, request, pk):
        d = self.dossier(request, pk)
        approve = request.data.get('decision') == 'approve'
        if request.data.get('decision') not in ('approve', 'refuse'):
            raise exceptions.ValidationError({'decision': "Valeurs possibles : approve, refuse."})
        if d.status != 'transmis' and d.status == ('approuve' if approve else 'refuse'):
            return self.done(d, replay=True)
        financing.decide(d, approve=approve, amount=request.data.get('approved_amount'),
                         reason=request.data.get('reason', ''), partner_reference=request.data.get('partner_reference', ''),
                         due_date=request.data.get('due_date'), by=None, source='partenaire')
        return self.done(d)


class PartnerFinancingDisbursementView(PartnerFinancingView):
    """POST {amount?, date?, reference?, due_date?}"""

    def post(self, request, pk):
        d = self.dossier(request, pk)
        reference = request.data.get('reference', '')
        if d.status != 'approuve' and d.events.filter(kind='decaissement').exists() and (
                not reference or d.events.filter(kind='decaissement', reference=reference).exists()):
            return self.done(d, replay=True)
        financing.disburse(d, amount=request.data.get('amount'), on=request.data.get('date'), reference=reference,
                           due_date=request.data.get('due_date'), by=None, source='partenaire')
        return self.done(d)


class PartnerFinancingRepaymentView(PartnerFinancingView):
    """POST {amount, date?, reference} : remboursement reçu. La référence évite de compter deux fois le même."""

    def post(self, request, pk):
        d = self.dossier(request, pk)
        event = financing.repay(d, amount=request.data.get('amount'), on=request.data.get('date'),
                                reference=request.data.get('reference', ''), comment=request.data.get('comment', ''),
                                by=None, source='partenaire')
        return self.done(d, replay=event is None)


class PartnerFinancingIncidentView(PartnerFinancingView):
    """POST {reason} : incident de remboursement signalé par le partenaire."""

    def post(self, request, pk):
        d = self.dossier(request, pk)
        financing.suspend(d, reason=request.data.get('reason', ''), by=None, source='partenaire')
        return self.done(d)
