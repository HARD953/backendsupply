"""
Campagnes menées par des distributeurs secondaires (Campagnes trade marketing › campagne « distributeurs »).

Chaque distributeur engagé a le même objectif sur la période de la campagne (ventes, points servis, unités ou
nouveaux points), mesuré sur les produits poussés (tous si aucun) avec les définitions des indicateurs. On lit :
  - par distributeur : réalisé, % de l'objectif, projection à la fin, réussite, missions faites chez ses points ;
  - par point de vente d'un distributeur : ventes de la campagne, avant la campagne, mission et agent.
"""
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from django.utils import timezone

from api.models import Mission, PointOfSale

from .distributors import clients_served_before, growth, previous_period, sales_by_distributor
from .performance import Scope, pct, product_variant_ids
from .reports import lines


def variant_ids_of(campaign):
    ids = set()
    for product in campaign.products.all():
        ids |= product_variant_ids(product)
    return ids or None


def window(campaign):
    """Période mesurée : du début de la campagne à aujourd'hui (au plus tard la fin)."""
    today = timezone.localdate()
    return campaign.start_date, min(campaign.end_date, today), today >= campaign.start_date


def achieved(kind, row):
    return {'ca': row['ca'], 'pdv': row['points_servis'], 'volume': row['volume'],
            'nouveaux_pdv': row['nouveaux_pdv']}.get(kind, row['ca'])


def tracking(campaign):
    start, end, started = window(campaign)
    dists = list(campaign.distributors.select_related('parent').order_by('name'))
    ids = [d.id for d in dists]
    variants = variant_ids_of(campaign)
    now = sales_by_distributor(ids, start, end, variants) if started else {}
    prev = sales_by_distributor(ids, *previous_period(start, end), variants) if started else {}
    before = clients_served_before(ids, start) if started else {}
    missions = defaultdict(lambda: {'total': 0, 'validees': 0, 'soumises': 0})
    for dist, status in Mission.objects.filter(campaign=campaign, distributor_id__in=ids).values_list('distributor_id', 'status'):
        missions[dist]['total'] += 1
        missions[dist]['validees'] += status == 'validee'
        missions[dist]['soumises'] += status == 'soumise'

    total_days = (campaign.end_date - campaign.start_date).days + 1
    elapsed = max(0, min(total_days, (end - start).days + 1)) if started else 0
    goal = float(campaign.goal_value or 0)
    finished = timezone.localdate() > campaign.end_date or campaign.status == 'terminee'
    rows = []
    for d in dists:
        cur = now[d.id] if started else None
        old = prev.get(d.id) if started else None
        row = {
            'id': d.id, 'name': d.name, 'commune': d.commune,
            'principal': d.parent.name if d.parent_id else None, 'principal_id': d.parent_id,
            'ca': float(cur['ca']) if cur else 0.0, 'volume': cur['volume'] if cur else 0,
            'points_servis': len(cur['clients']) if cur else 0,
            'nouveaux_pdv': len(cur['clients'] - before.get(d.id, set())) if cur else 0,
            'transactions': len(cur['tx']) if cur else 0,
            'ca_previous': float(old['ca']) if old else 0.0,
            'missions': missions[d.id],
        }
        row['growth'] = growth(Decimal(str(row['ca'])), Decimal(str(row['ca_previous'])))
        value = float(achieved(campaign.goal_kind, row))
        row['achieved'] = value
        row['percent'] = round(value * 100 / goal, 1) if goal else None
        row['projection'] = (round(value * total_days / elapsed * 100 / goal, 1) if goal and elapsed else None)
        row['success'] = (row['percent'] is not None and row['percent'] >= 100) if goal else None
        if not started:
            row['state'] = 'a_venir'
        elif row['success']:
            row['state'] = 'reussi'
        elif goal:
            row['state'] = 'echoue' if finished else 'en_avance' if (row['projection'] or 0) >= 100 else 'en_retard'
        else:
            row['state'] = 'en_cours'
        rows.append(row)
    rows.sort(key=lambda r: (-(r['percent'] or 0), -r['ca'], r['name']))
    for i, r in enumerate(rows, 1):
        r['rank'] = i
    return {
        'id': campaign.id, 'name': campaign.name, 'status': campaign.status, 'started': started,
        'period': {'start': start, 'end': end, 'days': total_days, 'elapsed': elapsed},
        'goal_kind': campaign.goal_kind, 'goal_label': dict(campaign.GOALS).get(campaign.goal_kind, ''),
        'goal_value': goal,
        'products': [{'id': p.id, 'name': p.name} for p in campaign.products.all()],
        'distributors': rows,
        'totals': {
            'distributors': len(rows), 'reussis': sum(1 for r in rows if r['success']),
            'ca': sum(r['ca'] for r in rows), 'points_servis': sum(r['points_servis'] for r in rows),
            'missions': sum(r['missions']['total'] for r in rows),
            'missions_validees': sum(r['missions']['validees'] for r in rows),
        },
    }


def points_tracking(campaign, distributor):
    """Points de vente d'un distributeur pendant la campagne : ventes, comparaison avant, mission."""
    start, end, started = window(campaign)
    scope = Scope(distributor_ids=[distributor.id])
    scope.variant_ids = variant_ids_of(campaign)
    now, before = defaultdict(lambda: [Decimal('0'), 0, set()]), defaultdict(Decimal)
    if started:
        for r in lines(scope, start, end):
            if r['client']:
                now[r['client']][0] += r['amount']
                now[r['client']][1] += r['qty']
                now[r['client']][2].add(r['tx'])
        for r in lines(scope, *previous_period(start, end)):
            if r['client']:
                before[r['client']] += r['amount']
    earlier = clients_served_before([distributor.id], start).get(distributor.id, set())
    missions = {m.point_of_sale_id: m for m in Mission.objects.filter(campaign=campaign, distributor=distributor)
                .select_related('agent')}
    ids = set(now) | set(missions)
    points = {p.id: p for p in PointOfSale.objects.filter(id__in=ids)}
    rows = []
    for pid in ids:
        p = points.get(pid)
        if p is None:
            continue
        ca, qty, tx = now[pid] if pid in now else (Decimal('0'), 0, set())
        m = missions.get(pid)
        rows.append({
            'id': p.id, 'name': p.name, 'commune': p.commune, 'quartier': p.quartier, 'merchant_id': p.merchant_id,
            'ca': float(ca), 'volume': qty, 'transactions': len(tx), 'ca_previous': float(before.get(pid, 0)),
            'growth': growth(ca, before.get(pid, Decimal('0'))),
            'nouveau': pid in now and pid not in earlier,
            'mission': {'id': m.id, 'status': m.status, 'status_label': m.get_status_display(),
                        'agent': (m.agent.get_full_name() or m.agent.username) if m.agent_id else None} if m else None,
        })
    rows.sort(key=lambda r: (-r['ca'], r['name']))
    served = sum(1 for r in rows if r['ca'] > 0)
    return {'distributor': {'id': distributor.id, 'name': distributor.name}, 'rows': rows,
            'summary': {'points': len(rows), 'servis': served, 'nouveaux': sum(1 for r in rows if r['nouveau']),
                        'avec_mission': len(missions), 'missions_validees': sum(m.status == 'validee' for m in missions.values()),
                        'taux_service': pct(served, len(rows))}}


def served_points(dist_ids, days=90):
    """
    Points de vente servis par ces distributeurs sur les `days` derniers jours, chacun rattaché au distributeur qui
    lui a le plus vendu : base des missions d'une campagne de distributeurs.
    """
    end = timezone.localdate()
    start = end - timedelta(days=days)
    amounts = defaultdict(lambda: defaultdict(Decimal))
    for r in lines(Scope(distributor_ids=dist_ids), start, end):
        if r['client']:
            amounts[r['client']][r['distributeur']] += r['amount']
    owner = {pid: max(by.items(), key=lambda kv: kv[1])[0] for pid, by in amounts.items()}
    names = dict(PointOfSale.objects.filter(id__in=dist_ids).values_list('id', 'name'))
    rows = []
    for p in PointOfSale.objects.filter(id__in=owner, merged_into__isnull=True).order_by('name'):
        d = owner[p.id]
        rows.append({'id': p.id, 'name': p.name, 'commune': p.commune, 'quartier': p.quartier, 'score': p.score_global,
                     'distributor_id': d, 'distributor': names.get(d, ''), 'amount': float(amounts[p.id][d]),
                     'gps': bool(p.gps_valid)})
    rows.sort(key=lambda r: (r['distributor'], -r['amount']))
    return rows
