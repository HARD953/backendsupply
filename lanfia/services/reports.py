"""
Rapports de performance (dashboard › Pilotage › Rapports de performance).

Mêmes définitions que les indicateurs (services.performance) : ventes aux points de vente = commandes des PDV et
pushcarts (hors annulées) + ventes directes des commerciaux, sans recompter les livraisons de commandes. Chaque
vente devient une ligne (jour, client, distributeur, commercial, produit, canal, quantité, montant, transaction),
puis on la ventile par période et par axe d'analyse, avec la période précédente de même durée pour comparer.
"""
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from django.db.models import Sum

from api.models import MobileVendor, PointOfSale

from .performance import pct, with_trend

DIMENSIONS = {
    'produit': 'Produit', 'commune': 'Commune', 'quartier': 'Quartier', 'type': 'Type de point de vente',
    'distributeur': 'Distributeur', 'commercial': 'Commercial', 'client': 'Client', 'canal': 'Canal',
}
CHANNELS = {'commande': 'Commande', 'vente_pdv': 'Vente directe en boutique', 'vente_pushcart': 'Vente pushcart'}
GRAINS = ('jour', 'semaine', 'mois')
BARE = 'Commandes sans détail produit'


def lines(scope, start, end):
    """Ventes de la période, une ligne par produit vendu."""
    out = []
    orders = scope.orders(start, end)
    vendor_of_user = dict(MobileVendor.objects.filter(user__isnull=False).values_list('user_id', 'id'))
    items = scope.order_lines(orders).values_list(
        'order__date', 'order__buyer_pos_id', 'order__point_of_sale_id', 'order__customer__user_id',
        'product_variant__product__name', 'name', 'quantity', 'total', 'order_id')
    for day, pos, dist, placer, product, name, qty, total, order_id in items:
        out.append({'day': day, 'client': pos, 'distributeur': dist, 'commercial': vendor_of_user.get(placer),
                    'produit': product or name, 'canal': 'commande', 'qty': qty or 0, 'amount': total or Decimal('0'),
                    'tx': ('o', order_id)})
    for day, pos, dist, placer, total, order_id in scope.bare_orders(orders).values_list(
            'date', 'buyer_pos_id', 'point_of_sale_id', 'customer__user_id', 'total', 'id'):
        out.append({'day': day, 'client': pos, 'distributeur': dist, 'commercial': vendor_of_user.get(placer),
                    'produit': BARE, 'canal': 'commande', 'qty': 0, 'amount': total or Decimal('0'), 'tx': ('o', order_id)})
    free_shop = scope.shop_sales(start, end).filter(vendor_activity__related_order__isnull=True)
    for day, pos, dist, vendor, product, qty, total in free_shop.values_list(
            'created_at__date', 'customer_id', 'vendor__point_of_sale_id', 'vendor_id', 'product_variant__product__name',
            'quantity', 'total_amount'):
        out.append({'day': day, 'client': pos, 'distributeur': dist, 'commercial': vendor, 'produit': product,
                    'canal': 'vente_pdv', 'qty': qty or 0, 'amount': total or Decimal('0'), 'tx': ('p', vendor, pos, day)})
    for day, pos, dist, vendor, product, qty, total, cart in scope.cart_sales(start, end).values_list(
            'created_at__date', 'customer__merchant_id', 'vendor__point_of_sale_id', 'vendor_id',
            'product_variant__product__name', 'quantity', 'total_amount', 'customer_id'):
        out.append({'day': day, 'client': pos, 'distributeur': dist, 'commercial': vendor, 'produit': product,
                    'canal': 'vente_pushcart', 'qty': qty or 0, 'amount': total or Decimal('0'),
                    'tx': ('c', vendor, cart, day)})
    return out


def bucket(day, grain):
    if grain == 'mois':
        return day.replace(day=1)
    if grain == 'semaine':
        return day - timedelta(days=day.weekday())
    return day


def grain_for(start, end, grain=None):
    if grain in GRAINS:
        return grain
    days = (end - start).days + 1
    return 'jour' if days <= 45 else 'semaine' if days <= 200 else 'mois'


def _labels(rows):
    """Noms lisibles des points de vente, distributeurs et commerciaux présents dans les lignes."""
    pos_ids = {r['client'] for r in rows} | {r['distributeur'] for r in rows}
    pos_ids.discard(None)
    points = {p['id']: p for p in PointOfSale.objects.filter(id__in=pos_ids).values(
        'id', 'name', 'commune', 'quartier', 'type', 'merchant_id')}
    vendor_ids = {r['commercial'] for r in rows if r['commercial']}
    vendors = {v['id']: f"{v['first_name']} {v['last_name']}".strip() for v in
               MobileVendor.objects.filter(id__in=vendor_ids).values('id', 'first_name', 'last_name')}
    return points, vendors


def _key(row, dim, points, vendors):
    """(clé, libellé, détail) de la ligne pour l'axe `dim`."""
    p = points.get(row['client']) or {}
    if dim == 'produit':
        return row['produit'] or '—', row['produit'] or 'Produit supprimé', ''
    if dim == 'commune':
        return p.get('commune') or '—', p.get('commune') or 'Commune non renseignée', ''
    if dim == 'quartier':
        q = p.get('quartier') or ''
        return f"{p.get('commune')}|{q}", q or 'Quartier non renseigné', p.get('commune') or ''
    if dim == 'type':
        return p.get('type') or '—', (p.get('type') or 'Non renseigné').replace('_', ' ').capitalize(), ''
    if dim == 'distributeur':
        d = points.get(row['distributeur']) or {}
        return row['distributeur'], d.get('name') or '—', d.get('commune') or ''
    if dim == 'commercial':
        v = row['commercial']
        return v, vendors.get(v, 'Commande sans commercial') if v else 'Commande sans commercial', ''
    if dim == 'client':
        return row['client'], p.get('name') or 'Client pushcart', ' · '.join(
            x for x in (p.get('merchant_id'), p.get('quartier'), p.get('commune')) if x)
    return row['canal'], CHANNELS.get(row['canal'], row['canal']), ''


def breakdown(rows, previous, dim, points, vendors):
    groups = {}
    for r in rows:
        key, label, detail = _key(r, dim, points, vendors)
        g = groups.setdefault(key, {'key': key, 'label': label, 'detail': detail, 'ca': Decimal('0'), 'volume': 0,
                                    'tx': set(), 'clients': set(), 'prev_ca': Decimal('0')})
        g['ca'] += r['amount']
        g['volume'] += r['qty']
        g['tx'].add(r['tx'])
        if r['client']:
            g['clients'].add(r['client'])
    for r in previous:
        key, label, detail = _key(r, dim, points, vendors)
        g = groups.setdefault(key, {'key': key, 'label': label, 'detail': detail, 'ca': Decimal('0'), 'volume': 0,
                                    'tx': set(), 'clients': set(), 'prev_ca': Decimal('0')})
        g['prev_ca'] += r['amount']
    total = sum((g['ca'] for g in groups.values()), Decimal('0'))
    out = []
    for g in groups.values():
        tx = len(g['tx'])
        out.append({
            'key': str(g['key']), 'label': g['label'], 'detail': g['detail'],
            'ca': float(g['ca']), 'volume': g['volume'], 'transactions': tx, 'clients': len(g['clients']),
            'panier_moyen': round(float(g['ca']) / tx) if tx else None,
            'part': pct(g['ca'], total), 'ca_precedent': float(g['prev_ca']),
            'evolution': round(float(g['ca'] - g['prev_ca']) * 100 / float(g['prev_ca']), 1) if g['prev_ca'] else None,
            # Pour ouvrir la fiche ou filtrer le rapport depuis la ligne
            'merchant_id': (points.get(g['key']) or {}).get('merchant_id') if dim == 'client' else None,
        })
    out.sort(key=lambda x: (-x['ca'], x['label']))
    return out


def money_flows(scope, start, end):
    """Encaissé sur la période (paiements réussis des commandes du périmètre), avoirs accordés, commandes annulées."""
    from api.models import Order
    from ..models import Payment, ReturnRequest
    perimeter = Order.objects.filter(buyer_pos__nature='pdv')
    if scope.placer_user_ids is not None:
        perimeter = perimeter.filter(customer__user_id__in=scope.placer_user_ids)
    elif scope.distributor_ids is not None:
        perimeter = perimeter.filter(point_of_sale_id__in=scope.distributor_ids)
    paid = Payment.objects.filter(order__in=perimeter, status='success', paid_at__date__gte=start,
                                  paid_at__date__lte=end).aggregate(v=Sum('amount'))['v'] or Decimal('0')
    credits = ReturnRequest.objects.filter(order__in=perimeter, status='accepte', decided_at__date__gte=start,
                                           decided_at__date__lte=end).aggregate(v=Sum('credit_amount'))['v'] or Decimal('0')
    in_period = perimeter.filter(date__gte=start, date__lte=end)
    return {
        'encaisse': float(paid), 'avoirs': float(credits),
        'commandes': in_period.exclude(status='cancelled').count(),
        'commandes_annulees': in_period.filter(status='cancelled').count(),
        'commandes_livrees': in_period.filter(status='delivered').count(),
    }


def build(scope, start, end, grain=None, filters=None):
    """Rapport complet : indicateurs avec évolution, courbe, ventilations par axe."""
    filters = filters or {}
    days = (end - start).days + 1
    prev_start, prev_end = start - timedelta(days=days), start - timedelta(days=1)
    rows, previous = lines(scope, start, end), lines(scope, prev_start, prev_end)
    points, vendors = _labels(rows + previous)

    def keep(r):
        p = points.get(r['client']) or {}
        if filters.get('communes') and p.get('commune') not in filters['communes']:
            return False
        if filters.get('types') and p.get('type') not in filters['types']:
            return False
        if filters.get('canal') and r['canal'] != filters['canal']:
            return False
        return True

    filtered = bool(filters.get('communes') or filters.get('types') or filters.get('canal'))
    rows = [r for r in rows if keep(r)]
    previous = [r for r in previous if keep(r)]

    grain = grain_for(start, end, grain)
    series = defaultdict(lambda: {'ca': Decimal('0'), 'volume': 0, 'tx': set()})
    for r in rows:
        s = series[bucket(r['day'], grain)]
        s['ca'] += r['amount']
        s['volume'] += r['qty']
        s['tx'].add(r['tx'])
    # Périodes sans vente : affichées à zéro pour une courbe honnête
    cursor, buckets = bucket(start, grain), []
    while cursor <= end:
        buckets.append(cursor)
        cursor = (cursor + timedelta(days=32)).replace(day=1) if grain == 'mois' else cursor + timedelta(
            days=7 if grain == 'semaine' else 1)
    prev_series = defaultdict(Decimal)
    for r in previous:
        prev_series[(r['day'] - prev_start).days] += r['amount']
    curve = []
    for b in buckets:
        s = series.get(b, {'ca': Decimal('0'), 'volume': 0, 'tx': set()})
        offset = (b - bucket(start, grain)).days
        width = 1 if grain == 'jour' else 7 if grain == 'semaine' else 31
        prev = sum((v for o, v in prev_series.items() if offset <= o < offset + width), Decimal('0'))
        curve.append({'periode': b, 'ca': float(s['ca']), 'volume': s['volume'], 'transactions': len(s['tx']),
                      'ca_precedent': float(prev)})

    kpis = with_trend(scope, start, end)
    total_ca = sum((r['amount'] for r in rows), Decimal('0'))
    prev_ca = sum((r['amount'] for r in previous), Decimal('0'))
    tx = {r['tx'] for r in rows}
    summary = {
        'ca': float(total_ca), 'ca_precedent': float(prev_ca),
        'evolution_ca': round(float(total_ca - prev_ca) * 100 / float(prev_ca), 1) if prev_ca else None,
        'volume': sum(r['qty'] for r in rows), 'transactions': len(tx),
        'panier_moyen': round(float(total_ca) / len(tx)) if tx else None,
        'clients': len({r['client'] for r in rows if r['client']}),
        'clients_precedent': len({r['client'] for r in previous if r['client']}),
        'produits': len({r['produit'] for r in rows}),
    }
    return {
        'start': start, 'end': end, 'previous_start': prev_start, 'previous_end': prev_end, 'grain': grain,
        'filtered': filtered, 'summary': summary,
        'indicators': None if filtered else {k: (float(v) if isinstance(v, Decimal) else v)
                                             for k, v in kpis['current'].items()},
        'trend': None if filtered else kpis['trend'],
        'money': money_flows(scope, start, end),
        'series': curve,
        'breakdowns': {dim: breakdown(rows, previous, dim, points, vendors) for dim in DIMENSIONS},
        'dimensions': DIMENSIONS,
    }
