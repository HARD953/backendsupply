"""Paiements orchestrés, rapprochement, financement de stock et conformité branding."""
import logging
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.db.models import Case, Count, DateField, F, Q, Sum, When
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from api.models import Order

from ..services.flows import orders_of_many

from ..models import (ComplianceDossier, CreditLine, CreditRepayment, FinancingDossier, FinancingPartner, LanfiaScore,
                      Payment)
from ..serializers import (ComplianceDossierSerializer, FinancingDossierSerializer, FinancingPartnerSerializer,
                           PaymentSerializer)
from configuration.services import setting

from ..services import credit
from ..services import receivables
from ..services import financing
from ..services import payments as pay
from ..services.events import log_event
from .common import CanManageCredit, ReadAllWriteSuperUser, ensure_outlet_in_scope, outlets_for

logger = logging.getLogger(__name__)


def scoped_orders(request):
    return orders_of_many(outlets_for(request))


def plain_orders(request):
    """Commandes du périmètre, sans DISTINCT (pour les agrégations)."""
    return Order.objects.filter(pk__in=scoped_orders(request).values('pk'))


def int_param(request, name, default, low=0, high=3650):
    try:
        return max(low, min(high, int(request.query_params.get(name, default))))
    except (TypeError, ValueError):
        return default


def paginate(request, items, serialize=lambda x: x):
    """Pagination simple ?page=&page_size= (50 par défaut, 200 au plus) : {count, page, page_size, results}."""
    size = int_param(request, 'page_size', 50, 1, 200)
    page = int_param(request, 'page', 1, 1, 100000)
    count = items.count() if hasattr(items, 'count') and not isinstance(items, list) else len(items)
    rows = items[(page - 1) * size: page * size]
    return {'count': count, 'page': page, 'page_size': size, 'results': [serialize(r) for r in rows]}


class PaymentViewSet(viewsets.ModelViewSet):
    """
    POST /payments/ {order, amount, method, note} : crée la demande de paiement auprès du partenaire.
    Espèces / virement : enregistré directement comme encaissé.
    """
    serializer_class = PaymentSerializer
    http_method_names = ['get', 'post']

    def get_queryset(self):
        # Paiements de ses boutiques, et paiements reçus sur les commandes qu'on a vendues (distributeur).
        qs = Payment.objects.filter(Q(point_of_sale__in=outlets_for(self.request)) |
                                    Q(order__in=plain_orders(self.request))).select_related('point_of_sale')
        params = self.request.query_params
        for key in ('order', 'status', 'method'):
            if params.get(key):
                qs = qs.filter(**{key: params[key]})
        if str(params.get('pos', '')).isdigit():
            qs = qs.filter(point_of_sale_id=int(params['pos']))
        search = (params.get('search') or '').strip()
        if search:
            q = Q(reference__icontains=search) | Q(point_of_sale__name__icontains=search)
            digits = search.lower().replace('cmd-', '').strip()
            if digits.isdigit():
                q |= Q(order_id=int(digits))
            qs = qs.filter(q)
        return qs.order_by('-created_at')

    def list(self, request, *args, **kwargs):
        if 'page' not in request.query_params:  # compatibilité : liste complète (applis, anciens écrans)
            return super().list(request, *args, **kwargs)
        return Response(paginate(request, self.get_queryset(), lambda p: PaymentSerializer(p).data))

    @action(detail=False, methods=['get'])
    def overview(self, request):
        """Indicateurs du module Paiements, calculés en base : ?period_days=90&term_days=30."""
        term, period = int_param(request, 'term_days', 30, 0, 365), int_param(request, 'period_days', 0)
        return Response(receivables.overview(plain_orders(request), term, period))

    @action(detail=False, methods=['get'])
    def receivables(self, request):
        """Rapprochement commande par commande, filtré et paginé : ?search=&reco=&overdue_only=1&pos=&page=."""
        term, period = int_param(request, 'term_days', 30, 0, 365), int_param(request, 'period_days', 0)
        qs = receivables.annotate_orders(receivables.in_period(plain_orders(request), period), term)
        qs = receivables.filter_orders(qs, request.query_params).select_related('point_of_sale', 'buyer_pos')
        # Les plus en retard d'abord (date la plus ancienne), puis les plus récentes.
        qs = qs.annotate(late_since=Case(When(overdue=1, then=F('date')), output_field=DateField())).order_by(
            '-overdue', F('late_since').asc(nulls_last=True), '-date', '-id')
        return Response(paginate(request, qs, lambda o: receivables.order_row(o, term)))

    @action(detail=False, methods=['get'], url_path='by-pos')
    def by_pos(self, request):
        """Règlement par point de vente payeur (impayés échus, délai moyen, taux d'échec, risque), paginé."""
        term, period = int_param(request, 'term_days', 30, 0, 365), int_param(request, 'period_days', 0)
        orders = plain_orders(request)
        rows = receivables.by_point_of_sale(orders, term, period, (request.query_params.get('search') or '').strip())
        page = paginate(request, rows)
        page['results'] = receivables.enrich_pos_rows(page['results'], orders, term, period)
        return Response(page)

    def create(self, request, *args, **kwargs):
        order = get_object_or_404(scoped_orders(request), pk=request.data.get('order'))
        try:
            amount = Decimal(str(request.data.get('amount')))
        except (InvalidOperation, TypeError):
            return Response({'error': 'Montant invalide'}, status=status.HTTP_400_BAD_REQUEST)
        method = request.data.get('method')
        if amount <= 0 or method not in dict(Payment.METHODS) or method == 'credit':
            return Response({'error': 'Montant ou moyen de paiement invalide'}, status=status.HTTP_400_BAD_REQUEST)
        payment = pay.create_payment(order, amount, method, request.user, note=request.data.get('note', ''))
        return Response(PaymentSerializer(payment).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'])
    def confirm(self, request, pk=None):
        """Confirmation manuelle (encaissement constaté) ou simulation du retour PSP en sandbox."""
        payment = self.get_object()
        if payment.status != 'pending':
            return Response({'error': 'Seul un paiement en attente peut être confirmé'}, status=status.HTTP_400_BAD_REQUEST)
        return Response(PaymentSerializer(pay.confirm(payment, user=request.user)).data)

    @action(detail=True, methods=['post'])
    def fail(self, request, pk=None):
        payment = self.get_object()
        return Response(PaymentSerializer(pay.fail(payment, request.user, request.data.get('reason', ''))).data)

    @action(detail=True, methods=['post'])
    def refund(self, request, pk=None):
        payment = self.get_object()
        if payment.status != 'success':
            return Response({'error': 'Seul un paiement réussi peut être remboursé'}, status=status.HTTP_400_BAD_REQUEST)
        return Response(PaymentSerializer(pay.refund(payment, request.user)).data)

    @action(detail=True, methods=['post'])
    def sync(self, request, pk=None):
        """Redemande le statut au partenaire (si la notification n'est jamais arrivée)."""
        payment = self.get_object()
        try:
            pay.sync_status(payment, user=request.user)
        except pay.ProviderError as e:
            return Response({'error': str(e)}, status=status.HTTP_502_BAD_GATEWAY)
        payment.refresh_from_db()
        return Response(PaymentSerializer(payment).data)

    @action(detail=False, methods=['get'])
    def reconciliation(self, request):
        """Rapprochement commande par commande (dû / encaissé / statut)."""
        orders = scoped_orders(request).select_related('point_of_sale').prefetch_related('payments').order_by('-date')[:500]
        rows = []
        for order in orders:
            reco = pay.reconciliation(order)
            reco.update({'point_of_sale': order.point_of_sale.name, 'merchant_id': order.point_of_sale.merchant_id,
                         'date': order.date, 'order_status': order.status})
            rows.append(reco)
        totals = {'due': sum(r['total'] for r in rows if r['order_status'] != 'cancelled'),
                  'paid': sum(r['paid'] for r in rows), 'pending': sum(r['pending'] for r in rows)}
        return Response({'totals': totals, 'orders': rows})


class PaymentWebhookView(APIView):
    """
    Notification asynchrone d'un partenaire de paiement : /api/payments/webhook/<wave|orange_money|mtn_momo|sandbox>/.
    Chaque partenaire vérifie l'authenticité à sa façon (voir services/payment_providers.py) ;
    une notification non authentique est rejetée (403) sans rien modifier.
    """
    authentication_classes = []
    permission_classes = [permissions.AllowAny]

    def post(self, request, provider):
        handler = pay.PROVIDERS.get(provider)
        if handler is None or not handler.configured():
            return Response({'error': 'Partenaire inconnu'}, status=status.HTTP_404_NOT_FOUND)
        try:
            event = handler.parse_webhook(request)
        except (pay.InvalidWebhook, ValueError) as e:
            logger.warning('Notification de paiement rejetée (%s) : %s', provider, e)
            return Response({'error': 'Signature invalide'}, status=status.HTTP_403_FORBIDDEN)
        filters = {'reference': event.reference} if event.reference else event.lookup
        if not filters:
            return Response({'error': 'Paiement introuvable'}, status=status.HTTP_404_NOT_FOUND)
        obj = (CreditRepayment.objects.filter(provider=provider, **filters).first()
               or Payment.objects.filter(provider=provider, **filters).first())
        if obj is None:
            return Response({'error': 'Paiement introuvable'}, status=status.HTTP_404_NOT_FOUND)
        if event.amount and int(float(event.amount)) != int(obj.amount):
            logger.error('Montant notifié (%s) différent du montant attendu (%s) pour %s', event.amount, obj.amount,
                         obj.reference)
            return Response({'error': 'Montant incohérent'}, status=status.HTTP_400_BAD_REQUEST)
        if event.reason == 'verify':  # rappel non signé (MTN) : statut relu auprès du partenaire
            try:
                pay.sync_status(obj)
            except pay.ProviderError as e:
                return Response({'error': str(e)}, status=status.HTTP_502_BAD_GATEWAY)
            return Response({'ok': True})
        pay.apply_status(obj, event.status, provider_reference=event.provider_reference, payload=event.payload,
                         reason=event.reason)
        return Response({'ok': True})


class FinancingPartnerViewSet(viewsets.ModelViewSet):
    serializer_class = FinancingPartnerSerializer
    permission_classes = [ReadAllWriteSuperUser]
    queryset = FinancingPartner.objects.all()


class FinancingDossierViewSet(viewsets.ModelViewSet):
    """Dossiers de financement de stock. Le statut change via /transition/ pour garder l'historique."""
    serializer_class = FinancingDossierSerializer
    http_method_names = ['get', 'post', 'patch']

    def get_queryset(self):
        qs = FinancingDossier.objects.filter(point_of_sale__in=outlets_for(self.request)).select_related(
            'point_of_sale', 'partner').prefetch_related('events__created_by')
        if self.request.query_params.get('status'):
            qs = qs.filter(status=self.request.query_params['status'])
        return qs

    def perform_create(self, serializer):
        pos = serializer.validated_data['point_of_sale']
        ensure_outlet_in_scope(self.request, pos)
        score = LanfiaScore.objects.filter(point_of_sale=pos).values_list('score', flat=True).first()
        dossier = serializer.save(created_by=self.request.user, score_at_request=score,
                                  history=[{'status': 'preparation', 'at': timezone.now().isoformat(),
                                            'by': self.request.user.username}])
        log_event(pos, 'financement', f"Dossier de financement ouvert : {dossier.requested_amount} FCFA",
                  {'dossier_id': dossier.id}, actor=self.request.user)

    # ── Étapes du parcours (services/financing.py) : l'ordre est contrôlé, chaque étape est historisée ──
    def step(self, request, fn):
        dossier = self.get_object()
        fn(dossier, request.data, request.user)
        dossier.refresh_from_db()
        return Response(FinancingDossierSerializer(dossier).data)

    @action(detail=True, methods=['post'])
    def transmit(self, request, pk=None):
        """{partner, requested_amount?, comment?} : transmettre le dossier au partenaire."""
        def run(d, data, user):
            partner = FinancingPartner.objects.filter(pk=data.get('partner') or d.partner_id).first()
            financing.transmit(d, partner=partner, requested_amount=data.get('requested_amount'),
                               comment=data.get('comment', ''), by=user)
        return self.step(request, run)

    @action(detail=True, methods=['post'])
    def decision(self, request, pk=None):
        """Retour du partenaire saisi par l'équipe : {decision: approve|refuse, approved_amount, reason, partner_reference}."""
        return self.step(request, lambda d, data, user: financing.decide(
            d, approve=data.get('decision') == 'approve', amount=data.get('approved_amount'),
            reason=data.get('reason', ''), partner_reference=data.get('partner_reference', ''),
            due_date=data.get('due_date'), by=user, source='lanfialink'))

    @action(detail=True, methods=['post'])
    def disbursement(self, request, pk=None):
        """{amount?, date?, reference?, due_date?} : fonds versés par le partenaire."""
        return self.step(request, lambda d, data, user: financing.disburse(
            d, amount=data.get('amount'), on=data.get('date'), reference=data.get('reference', ''),
            due_date=data.get('due_date'), by=user, source='lanfialink'))

    @action(detail=True, methods=['post'])
    def repayment(self, request, pk=None):
        """{amount, date?, reference?} : remboursement constaté."""
        return self.step(request, lambda d, data, user: financing.repay(
            d, amount=data.get('amount'), on=data.get('date'), reference=data.get('reference', ''),
            comment=data.get('comment', ''), by=user, source='lanfialink'))

    @action(detail=True, methods=['post'])
    def incident(self, request, pk=None):
        return self.step(request, lambda d, data, user: financing.suspend(
            d, reason=data.get('reason', ''), by=user, source='lanfialink'))

    @action(detail=True, methods=['post'])
    def resume(self, request, pk=None):
        return self.step(request, lambda d, data, user: financing.resume(
            d, comment=data.get('comment', ''), by=user, source='lanfialink'))

    @action(detail=True, methods=['post'])
    def reject(self, request, pk=None):
        return self.step(request, lambda d, data, user: financing.reject(d, reason=data.get('reason', ''), by=user))

    @action(detail=True, methods=['post'])
    def note(self, request, pk=None):
        return self.step(request, lambda d, data, user: financing.add_note(d, comment=data.get('comment', ''), by=user))

    @action(detail=True, methods=['post'])
    def transition(self, request, pk=None):
        """Ancienne route (choix direct du statut) : redirigée vers l'étape correspondante, dans l'ordre."""
        status_ = request.data.get('status')
        data = request.data
        steps = {
            'transmis': lambda d, u: financing.transmit(
                d, partner=FinancingPartner.objects.filter(pk=data.get('partner') or d.partner_id).first(), by=u),
            'approuve': lambda d, u: financing.decide(d, approve=True, amount=data.get('approved_amount'), by=u,
                                                      source='lanfialink'),
            'refuse': lambda d, u: financing.reject(d, reason=data.get('note') or 'Refusé', by=u),
            'decaisse': lambda d, u: (financing.resume(d, by=u, source='lanfialink') if d.status == 'suspendu' else
                                      financing.disburse(d, by=u, source='lanfialink')),
            'rembourse': lambda d, u: financing.repay(d, amount=d.amount_due, by=u, source='lanfialink'),
            'suspendu': lambda d, u: financing.suspend(d, reason=data.get('note') or 'Incident', by=u,
                                                       source='lanfialink'),
        }
        if status_ not in steps:
            return Response({'error': 'Statut inconnu ou non modifiable directement'}, status=status.HTTP_400_BAD_REQUEST)
        return self.step(request, lambda d, _data, user: steps[status_](d, user))

    @action(detail=False, methods=['get'])
    def summary(self, request):
        qs = self.get_queryset()
        by_status = dict(qs.values_list('status').annotate(n=Count('id')))
        disbursed = qs.filter(status__in=['decaisse', 'suspendu', 'rembourse'])
        return Response({
            'by_status': by_status,
            'approved_total': disbursed.aggregate(v=Sum('approved_amount'))['v'] or 0,
            'repaid_total': disbursed.aggregate(v=Sum('repaid_amount'))['v'] or 0,
            'disbursed_total': disbursed.aggregate(v=Sum('disbursed_amount'))['v'] or 0,
            'outstanding': sum(d.amount_due for d in qs.filter(status__in=['decaisse', 'suspendu'])),
            'late': sum(1 for d in qs.filter(status__in=['decaisse', 'suspendu']) if d.is_late),
        })


class ComplianceDossierViewSet(viewsets.ModelViewSet):
    serializer_class = ComplianceDossierSerializer

    def get_queryset(self):
        qs = ComplianceDossier.objects.filter(point_of_sale__in=outlets_for(self.request)).select_related(
            'point_of_sale', 'campaign', 'client')
        for key in ('status', 'type', 'point_of_sale', 'campaign'):
            if self.request.query_params.get(key):
                qs = qs.filter(**{key: self.request.query_params[key]})
        return qs

    def perform_create(self, serializer):
        ensure_outlet_in_scope(self.request, serializer.validated_data['point_of_sale'])
        dossier = serializer.save()
        log_event(dossier.point_of_sale, 'conformite', f"Dossier ouvert : {dossier.get_type_display()}",
                  {'dossier_id': dossier.id}, actor=self.request.user)

    def perform_update(self, serializer):
        previous = serializer.instance.status
        dossier = serializer.save()
        if previous != dossier.status:
            log_event(dossier.point_of_sale, 'conformite',
                      f"{dossier.get_type_display()} : {dossier.get_status_display()}",
                      {'dossier_id': dossier.id, 'status': dossier.status}, actor=self.request.user)

    @action(detail=False, methods=['get'])
    def summary(self, request):
        qs = self.get_queryset()
        today = timezone.localdate()
        branded = outlets_for(request).filter(brander=True)
        covered = qs.filter(status__in=['accorde', 'paye']).values('point_of_sale')
        return Response({
            'by_status': dict(qs.values_list('status').annotate(n=Count('id'))),
            'amount_due': qs.aggregate(v=Sum('amount_due'))['v'] or 0,
            'amount_paid': qs.aggregate(v=Sum('amount_paid'))['v'] or 0,
            'expiring_30d': qs.filter(expires_at__range=[today, today + timedelta(days=30)]).count(),
            'expired': qs.filter(expires_at__lt=today).exclude(status='expire').count(),
            'branded_outlets': branded.count(),
            'branded_without_authorization': branded.exclude(id__in=covered).count(),
        })


def credit_line_payload(line):
    pos = line.point_of_sale
    data = credit.summary(line)
    data.update({'point_of_sale': {'id': pos.id, 'name': pos.name, 'merchant_id': pos.merchant_id,
                                   'commune': pos.commune, 'phone': pos.phone},
                 'score_at_review': line.score_at_review, 'note': line.note, 'history': line.history,
                 'updated_at': line.updated_at, 'created_at': line.created_at})
    return data


class CreditLineViewSet(viewsets.ViewSet):
    """
    Crédit boutique (dashboard, droit « Financement ») : plafonds, encours, retards.
    GET /credit/lines/?status=&late=1 · POST {point_of_sale, limit?, term_days?, status?, note?}
    PATCH /credit/lines/<id>/ {limit, term_days, status, note} · GET /credit/lines/summary/
    GET /credit/lines/suggestion/?point_of_sale=<id> · GET /credit/lines/candidates/
    """
    permission_classes = [CanManageCredit]

    def lines(self):
        return CreditLine.objects.filter(point_of_sale__in=outlets_for(self.request)).select_related(
            'point_of_sale', 'point_of_sale__lanfia_score')

    def list(self, request):
        qs = self.lines()
        if request.query_params.get('status'):
            qs = qs.filter(status=request.query_params['status'])
        rows = [credit_line_payload(line) for line in qs]
        if request.query_params.get('late'):
            rows = [r for r in rows if r['overdue_count']]
        rows.sort(key=lambda r: (-r['max_days_late'], -r['outstanding']))
        return Response(rows)

    def retrieve(self, request, pk=None):
        line = get_object_or_404(self.lines(), pk=pk)
        data = credit_line_payload(line)
        data['repayments'] = [{'id': r.id, 'reference': r.reference, 'amount': r.amount, 'method_label': r.get_method_display(),
                               'status': r.status, 'status_label': r.get_status_display(),
                               'created_at': r.created_at, 'paid_at': r.paid_at} for r in line.repayments.all()[:50]]
        return Response(data)

    def changes(self, data):
        out = {}
        if 'limit' in data:
            try:
                out['limit'] = Decimal(str(data['limit']))
            except (InvalidOperation, TypeError):
                raise ValidationError({'limit': 'Plafond invalide.'})
            if out['limit'] < 0:
                raise ValidationError({'limit': 'Plafond invalide.'})
        if 'term_days' in data:
            try:
                out['term_days'] = int(data['term_days'])
            except (TypeError, ValueError):
                raise ValidationError({'term_days': 'Délai invalide.'})
            if not 1 <= out['term_days'] <= 180:
                raise ValidationError({'term_days': 'Le délai doit être compris entre 1 et 180 jours.'})
        if 'status' in data:
            if data['status'] not in dict(CreditLine.STATUSES):
                raise ValidationError({'status': 'Statut inconnu.'})
            out['status'] = data['status']
        if 'note' in data:
            out['note'] = (data['note'] or '')[:255]
        return out

    def create(self, request):
        pos = get_object_or_404(outlets_for(request), pk=request.data.get('point_of_sale'))
        if CreditLine.objects.filter(point_of_sale=pos).exists():
            raise ValidationError({'point_of_sale': 'Cette boutique a déjà une ligne de crédit.'})
        changes = {'status': 'active', 'term_days': setting('credit_term_days'), **self.changes(request.data)}
        changes.setdefault('limit', credit.suggested_limit(pos)['limit'])
        line = credit.update_line(CreditLine(point_of_sale=pos), request.user, **changes)
        return Response(credit_line_payload(line), status=status.HTTP_201_CREATED)

    def partial_update(self, request, pk=None):
        line = get_object_or_404(self.lines(), pk=pk)
        line = credit.update_line(line, request.user, **self.changes(request.data))
        return Response(credit_line_payload(line))

    @action(detail=False, methods=['get'])
    def summary(self, request):
        rows = [credit.summary(line) for line in self.lines()]
        active = [r for r in rows if r['status'] == 'active']
        return Response({
            'lines': len(rows), 'active': len(active),
            'requests': sum(1 for r in rows if r['status'] == 'demande'),
            'total_limit': sum((r['limit'] for r in active), Decimal('0')),
            'outstanding': sum((r['outstanding'] for r in rows), Decimal('0')),
            'available': sum((r['available'] for r in active), Decimal('0')),
            'overdue_amount': sum((r['overdue_amount'] for r in rows), Decimal('0')),
            'late_lines': sum(1 for r in rows if r['overdue_count']),
            'pending_repayments': CreditRepayment.objects.filter(
                credit_line__in=self.lines(), status='pending').count(),
        })

    @action(detail=False, methods=['get'])
    def suggestion(self, request):
        pos = get_object_or_404(outlets_for(request), pk=request.query_params.get('point_of_sale'))
        return Response(credit.suggested_limit(pos))

    @action(detail=False, methods=['get'])
    def candidates(self, request):
        """Boutiques sans ligne de crédit, les mieux notées d'abord (pour en ouvrir une)."""
        shops = (outlets_for(request).filter(nature='pdv', merged_into__isnull=True, credit_line__isnull=True,
                                             lanfia_score__isnull=False)
                 .select_related('lanfia_score').order_by('-lanfia_score__score')[:30])
        return Response([{'id': p.id, 'name': p.name, 'merchant_id': p.merchant_id, 'commune': p.commune,
                          **{k: v for k, v in credit.suggested_limit(p).items() if k != 'factor'}} for p in shops])


class CreditRepaymentViewSet(viewsets.ViewSet):
    """Remboursements du crédit boutique. confirm / fail : saisie manuelle ou simulation du retour PSP (sandbox)."""
    permission_classes = [CanManageCredit]

    def repayments(self):
        return CreditRepayment.objects.filter(point_of_sale__in=outlets_for(self.request)).select_related('point_of_sale')

    def list(self, request):
        qs = self.repayments()
        if request.query_params.get('status'):
            qs = qs.filter(status=request.query_params['status'])
        return Response([{'id': r.id, 'reference': r.reference, 'point_of_sale': r.point_of_sale.name,
                          'credit_line': r.credit_line_id, 'amount': r.amount, 'method_label': r.get_method_display(),
                          'status': r.status, 'status_label': r.get_status_display(), 'created_at': r.created_at,
                          'paid_at': r.paid_at} for r in qs[:200]])

    @action(detail=True, methods=['post'])
    def confirm(self, request, pk=None):
        repayment = get_object_or_404(self.repayments(), pk=pk)
        if repayment.status != 'pending':
            raise ValidationError('Seul un remboursement en attente peut être confirmé.')
        credit.confirm_repayment(repayment, user=request.user)
        return Response({'id': repayment.id, 'status': repayment.status})

    @action(detail=True, methods=['post'])
    def fail(self, request, pk=None):
        repayment = get_object_or_404(self.repayments(), pk=pk)
        if repayment.status != 'pending':
            raise ValidationError('Seul un remboursement en attente peut être refusé.')
        credit.fail_repayment(repayment, request.user, request.data.get('reason', ''))
        return Response({'id': repayment.id, 'status': repayment.status})
