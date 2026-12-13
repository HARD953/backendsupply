"""
Créances et rapprochement des paiements, calculés en base (le dashboard ne charge plus toutes les commandes).

Pour chaque commande : total, encaissé (paiements réussis), en attente, reste dû, statut de rapprochement,
échéance (date de commande + délai de paiement) et jours de retard. Les mêmes règles qu'avant, côté serveur :

    annulée + encaissé > 0  → a_rembourser      annulée          → annule
    encaissé > total        → trop_percu        encaissé = total → solde
    encaissé > 0            → partiel           en attente > 0   → en_cours
    au moins un échec       → echec             sinon            → impaye

Le point de vente « payeur » est la boutique acheteuse si elle est connue, sinon le point de vente de la commande.
"""
from datetime import timedelta
from decimal import Decimal

from django.db.models import (Case, CharField, Count, DecimalField, Exists, F, IntegerField, Max, Min, OuterRef, Q,
                              Subquery, Sum, Value, When)
from django.db.models.functions import Coalesce, Greatest, Least, TruncMonth
from django.utils import timezone

from ..models import Payment

MONEY = DecimalField(max_digits=15, decimal_places=2)
ZERO = Value(Decimal('0'), output_field=MONEY)
TOLERANCE = Decimal('0.5')
RECO_KEYS = ['solde', 'partiel', 'en_cours', 'impaye', 'echec', 'trop_percu', 'a_rembourser', 'annule']


def _sum_payments(status):
    rows = (Payment.objects.filter(order=OuterRef('pk'), status=status).order_by().values('order')
            .annotate(s=Sum('amount')).values('s'))
    return Coalesce(Subquery(rows, output_field=MONEY), ZERO)


def annotate_orders(orders, term_days):
    """Ajoute paid, pending, due, reco, payer_id, overdue (bool) et last_paid_at à chaque commande."""
    today = timezone.localdate()
    cutoff = today - timedelta(days=term_days)
    cancelled = Q(status='cancelled')
    qs = orders.annotate(
        paid=_sum_payments('success'),
        pending_amount=_sum_payments('pending'),
        has_failed=Exists(Payment.objects.filter(order=OuterRef('pk'), status='failed')),
        last_paid_at=Subquery(Payment.objects.filter(order=OuterRef('pk'), status='success')
                              .order_by('-paid_at').values('paid_at')[:1]),
        payer_id=Coalesce('buyer_pos_id', 'point_of_sale_id'),
    ).annotate(
        due=Case(When(cancelled, then=ZERO), default=Greatest(F('total') - F('paid'), ZERO), output_field=MONEY),
        reco=Case(
            When(cancelled & Q(paid__gt=0), then=Value('a_rembourser')),
            When(cancelled, then=Value('annule')),
            When(paid__gt=F('total') + TOLERANCE, then=Value('trop_percu')),
            When(Q(total__gt=0) & Q(paid__gte=F('total') - TOLERANCE), then=Value('solde')),
            When(paid__gt=0, then=Value('partiel')),
            When(pending_amount__gt=0, then=Value('en_cours')),
            When(has_failed=True, then=Value('echec')),
            default=Value('impaye'), output_field=CharField()),
    ).annotate(
        overdue=Case(When(Q(due__gt=0) & Q(date__lt=cutoff), then=Value(1)), default=Value(0),
                     output_field=IntegerField()),
    )
    return qs


def in_period(orders, period_days):
    if period_days:
        return orders.filter(date__gte=timezone.localdate() - timedelta(days=period_days))
    return orders


def overdue_days(order_date, term_days, due):
    if due <= 0:
        return 0
    late = (timezone.localdate() - order_date).days - term_days
    return max(late, 0)


def order_row(o, term_days):
    payer = o.buyer_pos or o.point_of_sale
    return {
        'order_id': o.id, 'date': o.date, 'status': o.status, 'pos_id': payer.id if payer else None,
        'pos_name': payer.name if payer else '—', 'total': o.total, 'paid': o.paid, 'pending': o.pending_amount,
        'due': o.due, 'reco': o.reco, 'due_date': o.date + timedelta(days=term_days),
        'overdue_days': overdue_days(o.date, term_days, o.due),
    }


def filter_orders(qs, params):
    search = (params.get('search') or '').strip()
    if search:
        digits = search.lower().replace('cmd-', '').strip()
        q = Q(buyer_pos__name__icontains=search) | Q(point_of_sale__name__icontains=search)
        if digits.isdigit():
            q |= Q(pk=int(digits))
        qs = qs.filter(q)
    if params.get('reco') in RECO_KEYS:
        qs = qs.filter(reco=params['reco'])
    if params.get('overdue_only') in ('1', 'true'):
        qs = qs.filter(overdue=1)
    if str(params.get('pos', '')).isdigit():
        qs = qs.filter(payer_id=int(params['pos']))
    if params.get('open') in ('1', 'true'):  # commandes encore à encaisser (choix dans « Enregistrer un paiement »)
        qs = qs.exclude(status='cancelled').filter(due__gt=0)
    return qs


def overview(orders, term_days, period_days):
    """Indicateurs, répartition par statut, ancienneté des créances et 6 derniers mois."""
    today = timezone.localdate()
    period = annotate_orders(in_period(orders, period_days), term_days)
    billable = period.exclude(status='cancelled')
    totals = billable.aggregate(
        billed=Coalesce(Sum('total'), ZERO), collected=Coalesce(Sum(Least('paid', 'total')), ZERO),
        outstanding=Coalesce(Sum('due'), ZERO), overdue_amount=Coalesce(Sum('due', filter=Q(overdue=1)), ZERO),
        count=Count('id'), settled=Count('id', filter=Q(reco__in=['solde', 'trop_percu'])),
    )
    attempts = Payment.objects.filter(order__in=period.values('pk'), status__in=['success', 'failed'])
    attempt_counts = attempts.aggregate(n=Count('id'), failed=Count('id', filter=Q(status='failed')))
    delays = [(o.last_paid_at.date() - o.date).days for o in billable.filter(reco='solde', last_paid_at__isnull=False)
              .only('date')[:5000]]
    counts = dict.fromkeys(RECO_KEYS, 0)
    counts.update({row['reco']: row['n'] for row in period.order_by().values('reco').annotate(n=Count('id'))})

    cutoff = today - timedelta(days=term_days)
    buckets = [('Non échu', Q(date__gte=cutoff)),
               ('1-30 j', Q(date__lt=cutoff, date__gte=cutoff - timedelta(days=30))),
               ('31-60 j', Q(date__lt=cutoff - timedelta(days=30), date__gte=cutoff - timedelta(days=60))),
               ('61-90 j', Q(date__lt=cutoff - timedelta(days=60), date__gte=cutoff - timedelta(days=90))),
               ('> 90 j', Q(date__lt=cutoff - timedelta(days=90)))]
    ageing = billable.filter(due__gt=0).aggregate(**{f'b{i}': Coalesce(Sum('due', filter=q), ZERO)
                                                     for i, (_, q) in enumerate(buckets)})

    start = (today.replace(day=1) - timedelta(days=5 * 31)).replace(day=1)
    billed_by_month = {row['m'].strftime('%Y-%m'): row['v'] for row in
                       orders.exclude(status='cancelled').filter(date__gte=start).annotate(m=TruncMonth('date'))
                       .order_by().values('m').annotate(v=Sum('total'))}
    paid_by_month = {row['m'].strftime('%Y-%m'): row['v'] for row in
                     Payment.objects.filter(order__in=orders.values('pk'), status='success', paid_at__date__gte=start)
                     .annotate(m=TruncMonth('paid_at')).order_by().values('m').annotate(v=Sum('amount'))}
    months, cursor = [], start
    while cursor <= today:
        key = cursor.strftime('%Y-%m')
        months.append({'key': key, 'billed': billed_by_month.get(key, 0), 'collected': paid_by_month.get(key, 0)})
        cursor = (cursor.replace(day=28) + timedelta(days=4)).replace(day=1)

    payers = (orders.annotate(payer_id=Coalesce('buyer_pos_id', 'point_of_sale_id'),
                              payer_name=Coalesce('buyer_pos__name', 'point_of_sale__name'))
              .order_by().values('payer_id', 'payer_name').distinct())
    return {
        'kpi': {
            **{k: totals[k] for k in ('billed', 'collected', 'outstanding')},
            'overdue': totals['overdue_amount'],  # alias distinct de l'annotation « overdue »
            'orders': totals['count'],
            'rate': round(100 * totals['settled'] / totals['count'], 1) if totals['count'] else 0,
            'avg_delay': round(sum(delays) / len(delays), 1) if delays else None,
            'fail_rate': round(100 * attempt_counts['failed'] / attempt_counts['n'], 1) if attempt_counts['n'] else 0,
            'attempts': attempt_counts['n'],
        },
        'reco_counts': counts,
        'ageing': [{'name': name, 'value': ageing[f'b{i}']} for i, (name, _) in enumerate(buckets)],
        'monthly': months[-6:],
        'points_of_sale': sorted(({'id': p['payer_id'], 'name': p['payer_name']} for p in payers if p['payer_id']),
                                 key=lambda p: p['name'] or ''),
    }


def by_point_of_sale(orders, term_days, period_days, search=''):
    """Règlement par point de vente payeur, trié par impayés échus puis reste dû (requête agrégée)."""
    qs = annotate_orders(in_period(orders, period_days), term_days).exclude(status='cancelled')
    if search:
        qs = qs.filter(Q(buyer_pos__name__icontains=search) | Q(buyer_pos__isnull=True, point_of_sale__name__icontains=search))
    rows = (qs.order_by().values('payer_id')
            .annotate(name=Max(Coalesce('buyer_pos__name', 'point_of_sale__name')), orders=Count('id'),
                      billed=Sum('total'), collected=Sum(Least('paid', 'total')), outstanding=Sum('due'),
                      overdue_amount=Coalesce(Sum('due', filter=Q(overdue=1)), ZERO),
                      oldest_overdue=Min('date', filter=Q(overdue=1)),
                      unpaid=Count('id', filter=Q(due__gt=0)))
            .order_by('-overdue_amount', '-outstanding'))
    return rows


def enrich_pos_rows(rows, orders, term_days, period_days):
    """Complète une page de lignes « par point de vente » : retard max, délai moyen, taux d'échec, risque."""
    today = timezone.localdate()
    ids = [r['payer_id'] for r in rows]
    period = annotate_orders(in_period(orders, period_days), term_days).exclude(status='cancelled')
    delays = {}
    for o in period.filter(payer_id__in=ids, reco='solde', last_paid_at__isnull=False).only('date'):
        delays.setdefault(o.payer_id, []).append((o.last_paid_at.date() - o.date).days)
    attempts = {}
    for p in Payment.objects.filter(order__in=period.filter(payer_id__in=ids).values('pk'),
                                    status__in=['success', 'failed']).values('point_of_sale_id', 'status'):
        n, failed = attempts.get(p['point_of_sale_id'], (0, 0))
        attempts[p['point_of_sale_id']] = (n + 1, failed + (p['status'] == 'failed'))
    out = []
    for r in rows:
        max_days = (today - r['oldest_overdue']).days - term_days if r['oldest_overdue'] else 0
        n, failed = attempts.get(r['payer_id'], (0, 0))
        d = delays.get(r['payer_id'])
        out.append({
            'pos_id': r['payer_id'], 'name': r['name'], 'orders': r['orders'], 'billed': r['billed'],
            'collected': r['collected'], 'outstanding': r['outstanding'], 'overdue_amount': r['overdue_amount'],
            'max_overdue_days': max(max_days, 0), 'avg_delay': round(sum(d) / len(d), 1) if d else None,
            'fail_rate': round(100 * failed / n) if n else 0, 'unpaid': r['unpaid'],
            'risk': risk_of(r, max(max_days, 0)),
        })
    return out


def risk_of(row, max_overdue_days):
    if not row['overdue_amount']:
        return 'sain'
    if max_overdue_days > 60 or (row['billed'] and row['overdue_amount'] / row['billed'] > Decimal('0.3')):
        return 'critique'
    return 'relancer'
