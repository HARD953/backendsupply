"""Merchant Graph : passeport marchand, journal, visites terrain, doublons, audit."""
from datetime import timedelta
from decimal import Decimal

from django.db.models import Count, Q, Sum
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response

from ..services.flows import orders_of

from ..models import AuditLog, AvailabilityCheck, ComplianceDossier, DuplicateCandidate, FinancingDossier, Visit
from ..serializers import (AuditLogSerializer, DuplicateSerializer, LanfiaScoreSerializer, MerchantEventSerializer,
                           PosMiniSerializer, VisitSerializer)
from ..services import dedup
from ..services.availability import latest_checks
from .common import IsSuperUser, ensure_outlet_in_scope, outlets_for

from configuration.services import freshness_days



def freshness_label(pos, now):
    if not pos.last_verified_at:
        return 'jamais vérifiée'
    days = (now - pos.last_verified_at).days
    return f"vérifiée il y a {days} j" if days else "vérifiée aujourd'hui"


class MerchantViewSet(viewsets.ReadOnlyModelViewSet):
    """
    /merchants/ : fiches marchands du périmètre, recherchables par Merchant ID.
    /merchants/<merchant_id>/ : passeport complet (identité, capacité, flux, score, qualité, consentement).
    """
    serializer_class = PosMiniSerializer
    lookup_field = 'merchant_id'
    lookup_value_regex = '[^/]+'

    def get_queryset(self):
        qs = outlets_for(self.request).filter(merged_into__isnull=True).select_related('lanfia_score')
        params = self.request.query_params
        if params.get('search'):
            term = params['search']
            qs = qs.filter(Q(name__icontains=term) | Q(merchant_id__icontains=term) | Q(owner__icontains=term)
                           | Q(phone__icontains=term))
        if params.get('commune'):
            qs = qs.filter(commune__iexact=params['commune'])
        if params.get('stale') == 'true':
            qs = qs.filter(Q(last_verified_at__isnull=True) |
                           Q(last_verified_at__lt=timezone.now() - timedelta(days=freshness_days())))
        return qs.order_by('name')

    def retrieve(self, request, *args, **kwargs):
        pos = self.get_object()
        now = timezone.now()
        orders = orders_of(pos).exclude(status='cancelled')
        score = getattr(pos, 'lanfia_score', None)
        availability = [
            {'product': str(c.product), 'status': c.status, 'status_label': c.get_status_display(),
             'price': c.price_observed, 'checked_at': c.checked_at}
            for c in latest_checks(AvailabilityCheck.objects.filter(point_of_sale=pos).select_related('product__brand'))
        ]
        return Response({
            'merchant_id': pos.merchant_id,
            'identity': {'id': pos.id, 'name': pos.name, 'owner': pos.owner, 'phone': pos.phone, 'email': pos.email,
                         'type': pos.get_type_display(), 'nature': pos.nature, 'status': pos.get_status_display(),
                         'anciennete_annees': pos.anciennete_annees, 'registration_date': pos.registration_date},
            'geography': {'commune': pos.commune, 'quartier': pos.quartier, 'district': pos.district,
                          'address': pos.address, 'latitude': pos.latitude, 'longitude': pos.longitude,
                          'gps_valid': pos.gps_valid, 'grande_voie': pos.grande_voie,
                          'classe_quartier': pos.get_classe_quartier_display()},
            'capacity': {'facade_metres': pos.facade_metres, 'visibilite': pos.visibilite,
                         'accessibilite': pos.accessibilite, 'affluence': pos.affluence,
                         'score_terrain': pos.score_global, 'potentiel': pos.get_potentiel_display(),
                         'eligibilites': {'branding': pos.eligibilite_branding, 'activation': pos.eligibilite_activation,
                                          'exclusivite': pos.eligibilite_exclusivite}},
            'payments_observed': {'orange': pos.orange, 'mtn': pos.mtn, 'moov': pos.moov, 'wave': pos.wave,
                                  'digitalisation': pos.digitalisation},
            'branding': {'brander': pos.brander, 'marque': pos.marque_brander},
            'pushcart': {
                'type': pos.get_pushcart_type_display(), 'base': pos.pushcart_base,
                'etat_branding': pos.get_etat_branding_display(),
                'purchases': pos.pushcart_purchases.count(),
                'purchases_amount': pos.pushcart_purchases.aggregate(v=Sum('amount'))['v'] or Decimal('0'),
            } if pos.type == 'pushcart' else None,
            'availability': availability,
            'flows': {
                'orders': orders.count(),
                'gmv': orders.aggregate(v=Sum('total'))['v'] or Decimal('0'),
                'gmv_90d': orders.filter(date__gte=now.date() - timedelta(days=90)).aggregate(v=Sum('total'))['v'] or Decimal('0'),
                'last_order': orders.order_by('-date').values_list('date', flat=True).first(),
                'payments_success': pos.payments.filter(status='success').count(),
                'visits_90d': Visit.objects.filter(point_of_sale=pos, visited_at__gte=now - timedelta(days=90)).count(),
                'missions': pos.missions.count(),
                'financing': FinancingDossier.objects.filter(point_of_sale=pos).values('status').annotate(n=Count('id')),
                'compliance': ComplianceDossier.objects.filter(point_of_sale=pos).values('status').annotate(n=Count('id')),
            },
            'score': LanfiaScoreSerializer(score).data if score else None,
            'quality': {'last_verified_at': pos.last_verified_at, 'freshness': freshness_label(pos, now),
                        'is_fresh': bool(pos.last_verified_at and pos.last_verified_at >= now - timedelta(days=freshness_days())),
                        'source': pos.get_verification_source_display() if pos.verification_source else None,
                        'confidence': pos.confidence, 'fiche_complete': pos.fiche_complete,
                        'collected_by': pos.agent_name, 'date_collecte': pos.date_collecte},
            'consent': {'data_sharing': pos.consent_data_sharing, 'date': pos.consent_date},
            'events_count': pos.events.count(),
        })

    @action(detail=True, methods=['get'])
    def events(self, request, merchant_id=None):
        pos = self.get_object()
        qs = pos.events.select_related('actor')
        if request.query_params.get('type'):
            qs = qs.filter(type=request.query_params['type'])
        if 'page' not in request.query_params:  # apps mobiles : la liste récente, comme avant
            return Response(MerchantEventSerializer(qs[:500], many=True).data)
        # Dashboard : journal paginé, avec le nombre d'événements par type pour filtrer
        try:
            size = min(max(int(request.query_params.get('page_size') or 20), 5), 100)
            page = max(int(request.query_params.get('page') or 1), 1)
        except ValueError:
            size, page = 20, 1
        count = qs.count()
        from django.db.models import Count
        types = dict(pos.events.values('type').annotate(n=Count('id')).values_list('type', 'n'))
        labels = dict(pos.events.model.TYPES)
        return Response({'count': count, 'page': page, 'page_size': size, 'pages': max(1, -(-count // size)),
                         'types': [{'value': t, 'label': labels.get(t, t), 'count': n} for t, n in sorted(types.items())],
                         'results': MerchantEventSerializer(qs[(page - 1) * size:page * size], many=True).data})

    @action(detail=True, methods=['post'])
    def consent(self, request, merchant_id=None):
        """Enregistre l'accord (ou le retrait) du commerçant pour le partage avec les partenaires."""
        pos = self.get_object()
        granted = bool(request.data.get('granted'))
        pos.consent_data_sharing = granted
        pos.consent_date = timezone.now() if granted else None
        pos.save()
        return Response({'data_sharing': pos.consent_data_sharing, 'date': pos.consent_date})


class VisitViewSet(mixins.CreateModelMixin, mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """Visites terrain. L'agent est l'utilisateur connecté ; la preuve GPS est calculée côté serveur."""
    serializer_class = VisitSerializer

    def get_queryset(self):
        qs = Visit.objects.filter(point_of_sale__in=outlets_for(self.request)).select_related('point_of_sale', 'agent')
        params = self.request.query_params
        if params.get('point_of_sale'):
            qs = qs.filter(point_of_sale_id=params['point_of_sale'])
        if params.get('mine') == 'true':
            qs = qs.filter(agent=self.request.user)
        if params.get('date'):
            qs = qs.filter(visited_at__date=params['date'])
        return qs[:500] if self.action == 'list' else qs

    def perform_create(self, serializer):
        ensure_outlet_in_scope(self.request, serializer.validated_data['point_of_sale'])
        serializer.save(agent=self.request.user)

    @action(detail=True, methods=['post'])
    def closing(self, request, pk=None):
        """Clôture d'audit (étape 5) : photo de clôture du rayon et part de linéaire, par l'auteur de la visite."""
        visit = self.get_object()
        if visit.agent_id != request.user.id:
            raise PermissionDenied("Seul l'auteur de la visite peut la clôturer.")
        if 'closing_photo' in request.FILES:
            visit.closing_photo = request.FILES['closing_photo']
        share = request.data.get('shelf_share')
        if share not in (None, ''):
            visit.shelf_share = max(0, min(100, int(share)))
        visit.save(update_fields=['closing_photo', 'shelf_share'])
        return Response(VisitSerializer(visit, context={'request': request}).data)


class DuplicateViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    serializer_class = DuplicateSerializer

    def get_queryset(self):
        scope = outlets_for(self.request)
        qs = DuplicateCandidate.objects.filter(pos_a__in=scope, pos_b__in=scope).select_related('pos_a', 'pos_b')
        status_ = self.request.query_params.get('status', 'a_verifier')
        return qs.filter(status=status_) if status_ != 'all' else qs

    @action(detail=False, methods=['post'])
    def detect(self, request):
        created = dedup.detect_duplicates(outlets_for(request))
        return Response({'created': created, 'pending': self.get_queryset().count()})

    @action(detail=True, methods=['post'])
    def resolve(self, request, pk=None):
        scope = outlets_for(request)
        candidate = get_object_or_404(DuplicateCandidate.objects.filter(pos_a__in=scope, pos_b__in=scope), pk=pk)
        decision = request.data.get('decision')
        if decision not in ('doublon', 'distinct'):
            return Response({'error': "decision doit valoir 'doublon' ou 'distinct'"}, status=status.HTTP_400_BAD_REQUEST)
        keep_id = request.data.get('keep_id')
        dedup.resolve(candidate, decision, request.user, int(keep_id) if keep_id else None)
        return Response(DuplicateSerializer(candidate).data)


class AuditLogViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = AuditLogSerializer
    permission_classes = [IsSuperUser]

    def get_queryset(self):
        qs = AuditLog.objects.select_related('user')
        if self.request.query_params.get('object_id'):
            qs = qs.filter(object_id=self.request.query_params['object_id'])
        return qs[:500]

