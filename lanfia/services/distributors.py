"""
Distributeurs d'un établissement : fiche complète et classement des secondaires par distributeur principal.

Mêmes définitions que les indicateurs et les rapports (services.performance, services.reports) : les ventes d'un
distributeur sont ses ventes aux points de vente (commandes des PDV qu'il livre, ventes directes de ses commerciaux,
sans recompter les livraisons de commandes).
"""
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from django.db.models import Count, Q, Sum

from api.models import MobileVendor, Order, PointOfSale, ProductVariant, SalePOS, StockTransfer, StockTransferItem
from api.product_images import variant_thumb

from .network import PRINCIPAL, SECONDARY
from .performance import Scope, pct
from .reports import lines


def previous_period(start, end):
    days = (end - start).days + 1
    return start - timedelta(days=days), start - timedelta(days=1)


def growth(now, before):
    return round(float(now - before) * 100 / float(before), 1) if before else None


def sales_by_distributor(dist_ids, start, end, variant_ids=None):
    """{distributeur: {ca, volume, clients, transactions}} sur la période (ventes aux points de vente)."""
    scope = Scope(distributor_ids=dist_ids)
    if variant_ids is not None:
        scope.variant_ids = variant_ids
    out = defaultdict(lambda: {'ca': Decimal('0'), 'volume': 0, 'clients': set(), 'tx': set()})
    for row in lines(scope, start, end):
        d = out[row['distributeur']]
        d['ca'] += row['amount']
        d['volume'] += row['qty']
        if row['client']:
            d['clients'].add(row['client'])
        d['tx'].add(row['tx'])
    return out


def clients_served_before(dist_ids, start):
    """{distributeur: points de vente servis avant `start`} (pour compter les nouveaux points)."""
    before = defaultdict(set)
    for dist, buyer in Order.objects.filter(~Q(status='cancelled'), point_of_sale_id__in=dist_ids, date__lt=start,
                                            buyer_pos__nature='pdv').values_list('point_of_sale_id', 'buyer_pos_id'):
        before[dist].add(buyer)
    for dist, customer in SalePOS.objects.filter(vendor__point_of_sale_id__in=dist_ids, created_at__date__lt=start) \
            .values_list('vendor__point_of_sale_id', 'customer_id'):
        before[dist].add(customer)
    return before


def ranking(distributors, start, end):
    """
    Secondaires classés au sein de leur principal (par ventes aux points de vente de la période), comme le
    classement des commerciaux. Une ligne par secondaire ; les principaux portent le total de leur réseau.
    """
    distributors = list(distributors)
    secondaries = [d for d in distributors if d.nature == SECONDARY]
    principals = {d.id: d for d in distributors if d.nature == PRINCIPAL}
    ids = [d.id for d in secondaries]
    now = sales_by_distributor(ids, start, end)
    prev = sales_by_distributor(ids, *previous_period(start, end))
    before = clients_served_before(ids, start)
    supplied = dict(StockTransferItem.objects.filter(
        transfer__destination_id__in=ids, transfer__received_at__date__gte=start, transfer__received_at__date__lte=end)
        .values('transfer__destination_id').annotate(n=Sum('quantity_received'))
        .values_list('transfer__destination_id', 'n'))
    commercials = dict(MobileVendor.objects.filter(point_of_sale_id__in=ids, status='actif')
                       .values('point_of_sale_id').annotate(n=Count('id')).values_list('point_of_sale_id', 'n'))
    stock = defaultdict(lambda: [0, 0])
    for pos_id, current, minimum in ProductVariant.objects.filter(product__point_of_sale_id__in=ids).values_list(
            'product__point_of_sale_id', 'current_stock', 'min_stock'):
        stock[pos_id][0] += 1
        stock[pos_id][1] += current <= 0
    campaigns = campaign_results(ids)

    groups = defaultdict(list)
    for s in secondaries:
        cur, old = now[s.id], prev[s.id]
        tx = len(cur['tx'])
        refs, ruptures = stock[s.id]
        groups[s.parent_id if s.parent_id in principals else None].append({
            'id': s.id, 'name': s.name, 'commune': s.commune, 'status': s.status,
            'ca': float(cur['ca']), 'ca_previous': float(old['ca']), 'growth': growth(cur['ca'], old['ca']),
            'volume': cur['volume'], 'points_servis': len(cur['clients']),
            'nouveaux_pdv': len(cur['clients'] - before[s.id]), 'transactions': tx,
            'panier_moyen': float((cur['ca'] / tx).quantize(Decimal('1'))) if tx else None,
            'approvisionnement': supplied.get(s.id) or 0, 'commerciaux': commercials.get(s.id, 0),
            'references': refs, 'ruptures': ruptures, 'taux_rupture': pct(ruptures, refs),
            'campagnes': campaigns.get(s.id, {'total': 0, 'reussies': 0}),
        })
    out = []
    for pid, rows in groups.items():
        rows.sort(key=lambda r: (-r['ca'], -r['points_servis'], r['name']))
        total = sum(r['ca'] for r in rows)
        for i, r in enumerate(rows, 1):
            r['rank'] = i
            r['share'] = pct(r['ca'], total)
        p = principals.get(pid)
        out.append({'principal': {'id': p.id, 'name': p.name, 'commune': p.commune} if p else None,
                    'ca': total, 'ca_previous': sum(r['ca_previous'] for r in rows),
                    'growth': growth(Decimal(str(total)), Decimal(str(sum(r['ca_previous'] for r in rows)))),
                    'points_servis': sum(r['points_servis'] for r in rows), 'secondaries': rows})
    # Principaux sans secondaire : affichés pour qu'on voie qu'il faut en rattacher
    for pid, p in principals.items():
        if pid not in groups:
            out.append({'principal': {'id': p.id, 'name': p.name, 'commune': p.commune}, 'ca': 0, 'ca_previous': 0,
                        'growth': None, 'points_servis': 0, 'secondaries': []})
    out.sort(key=lambda g: (g['principal'] is None, -g['ca'], g['principal']['name'] if g['principal'] else ''))
    return out


def campaign_results(dist_ids):
    """{distributeur: {total, reussies}} : campagnes terminées ou en cours où il est engagé, et celles réussies."""
    from api.models import Campaign
    from .campaigns import tracking
    out = defaultdict(lambda: {'total': 0, 'reussies': 0})
    campaigns = Campaign.objects.filter(distributors__in=dist_ids, status__in=['en_cours', 'terminee']).distinct()
    for c in campaigns:
        for row in tracking(c)['distributors']:
            if row['id'] in dist_ids:
                out[row['id']]['total'] += 1
                out[row['id']]['reussies'] += bool(row['success'])
    return dict(out)


def detail(pos, start, end, request=None):
    """Fiche d'un distributeur : identité, chiffres de la période, produits du réseau, points servis, équipe."""
    principal = pos.parent if pos.nature == SECONDARY else None
    cur = sales_by_distributor([pos.id], start, end)[pos.id]
    old = sales_by_distributor([pos.id], *previous_period(start, end))[pos.id]
    rows = lines(Scope(distributor_ids=[pos.id]), start, end)

    # Produits : le stock du distributeur ; pour un secondaire, aussi ce que son principal peut lui envoyer
    own = list(ProductVariant.objects.filter(product__point_of_sale=pos)
               .select_related('product', 'format', 'source_variant'))
    sold = sold_by_variant(pos, start, end)
    upstream = {}
    if principal is not None:
        upstream = {v.id: v for v in ProductVariant.objects.filter(product__point_of_sale=principal)
                    .select_related('product', 'format')}
    products, linked = [], set()
    for v in own:
        src = upstream.get(v.source_variant_id)
        if src:
            linked.add(src.id)
        products.append(product_row(v, src, sold, request))
    for v in upstream.values():
        if v.id not in linked:
            products.append(product_row(None, v, sold, request))
    products.sort(key=lambda p: (p['state'] != 'rupture', p['product'].lower()))

    clients = defaultdict(lambda: {'ca': Decimal('0'), 'volume': 0, 'last': None})
    for r in rows:
        if r['client']:
            c = clients[r['client']]
            c['ca'] += r['amount']
            c['volume'] += r['qty']
            c['last'] = max(c['last'] or r['day'], r['day'])
    names = {p['id']: p for p in PointOfSale.objects.filter(id__in=clients).values(
        'id', 'name', 'commune', 'quartier', 'type', 'merchant_id')}
    points = sorted(({**names.get(pid, {'id': pid, 'name': '—'}), 'ca': float(c['ca']), 'volume': c['volume'],
                      'last': c['last']} for pid, c in clients.items()), key=lambda p: -p['ca'])

    vendors = MobileVendor.objects.filter(point_of_sale=pos).order_by('first_name')
    by_vendor = defaultdict(Decimal)
    for r in rows:
        if r['commercial']:
            by_vendor[r['commercial']] += r['amount']
    team = [{'id': v.id, 'name': f"{v.first_name} {v.last_name}".strip(), 'phone': v.phone, 'status': v.status,
             'ca': float(by_vendor.get(v.id, 0))} for v in vendors]

    transfers = (StockTransfer.objects.filter(Q(source=pos) | Q(destination=pos)).select_related('source', 'destination')
                 .annotate(units=Sum('items__quantity_sent'))[:10])
    secondaries = list(pos.secondaries.filter(merged_into__isnull=True).order_by('name')) if pos.nature == PRINCIPAL else []
    tx = len(cur['tx'])
    return {
        'id': pos.id, 'name': pos.name, 'nature': pos.nature,
        'nature_label': 'Distributeur principal' if pos.nature == PRINCIPAL else 'Distributeur secondaire',
        'merchant_id': pos.merchant_id, 'status': pos.status, 'status_label': pos.get_status_display(),
        'owner': pos.owner, 'phone': pos.phone, 'email': pos.email, 'address': pos.address,
        'commune': pos.commune, 'quartier': pos.quartier, 'district': pos.district,
        'latitude': pos.latitude, 'longitude': pos.longitude,
        'establishment': pos.establishment.name if pos.establishment_id else None,
        'principal': {'id': principal.id, 'name': principal.name} if principal else None,
        'secondaries': [{'id': s.id, 'name': s.name, 'commune': s.commune} for s in secondaries],
        'period': {'start': start, 'end': end},
        'kpis': {
            'ca': float(cur['ca']), 'ca_previous': float(old['ca']), 'growth': growth(cur['ca'], old['ca']),
            'volume': cur['volume'], 'points_servis': len(cur['clients']), 'transactions': tx,
            'panier_moyen': float((cur['ca'] / tx).quantize(Decimal('1'))) if tx else None,
            'stock_units': sum(v.current_stock for v in own),
            'stock_value': float(sum((v.price or 0) * v.current_stock for v in own)),
            'ruptures': sum(1 for v in own if v.current_stock <= 0), 'references': len(own),
            'pending_transfers': StockTransfer.objects.filter(destination=pos, status='envoye').count(),
        },
        'products': products, 'points': points, 'team': team,
        'transfers': [{'id': t.id, 'status': t.status, 'status_label': t.get_status_display(),
                       'direction': 'sortant' if t.source_id == pos.id else 'entrant',
                       'other': t.destination.name if t.source_id == pos.id else t.source.name,
                       'units': t.units or 0, 'sent_at': t.sent_at, 'received_at': t.received_at} for t in transfers],
        'campaigns': [{'id': c['id'], 'name': c['name'], 'status': c['status'], 'percent': c['percent'],
                       'success': c['success']} for c in campaigns_of(pos)],
    }


def product_row(variant, upstream, sold, request):
    """Une ligne produit : stock ici et, pour un secondaire, chez son principal."""
    ref = variant or upstream
    name = ref.product.name
    stock = variant.current_stock if variant else None
    minimum = variant.min_stock if variant else 0
    state = ('absent' if variant is None else 'rupture' if stock <= 0
             else 'bas' if stock <= minimum else 'ok')
    qty, amount = sold.get(variant.id, (0, Decimal('0'))) if variant else (0, Decimal('0'))
    return {'id': ref.id, 'product': name, 'format': getattr(ref.format, 'name', '') or '',
            'thumbnail': variant_thumb(ref, request), 'price': float(ref.price or 0),
            'stock': stock, 'min_stock': minimum, 'state': state,
            'upstream_stock': upstream.current_stock if upstream else None,
            'sold_qty': qty, 'sold_amount': float(amount)}


def sold_by_variant(pos, start, end):
    """{variante: [unités, montant]} vendues aux points de vente sur la période (mêmes règles que les indicateurs)."""
    from api.models import OrderItem, Sale
    sold = defaultdict(lambda: [0, Decimal('0')])
    items = OrderItem.objects.filter(~Q(order__status='cancelled'), order__point_of_sale=pos,
                                     order__buyer_pos__nature='pdv', order__date__gte=start, order__date__lte=end)
    direct = [SalePOS.objects.filter(vendor_activity__related_order__isnull=True),
              Sale.objects.all()]
    for vid, qty, total in items.values_list('product_variant_id', 'quantity', 'total'):
        sold[vid][0] += qty or 0
        sold[vid][1] += total or 0
    for qs in direct:
        for vid, qty, total in qs.filter(vendor__point_of_sale=pos, created_at__date__gte=start,
                                         created_at__date__lte=end).values_list('product_variant_id', 'quantity',
                                                                                'total_amount'):
            sold[vid][0] += qty or 0
            sold[vid][1] += total or 0
    return sold


def campaigns_of(pos):
    from api.models import Campaign
    from .campaigns import tracking
    out = []
    for c in Campaign.objects.filter(distributors=pos).exclude(status='annulee').order_by('-start_date')[:10]:
        row = next((r for r in tracking(c)['distributors'] if r['id'] == pos.id), None)
        if row:
            out.append({'id': c.id, 'name': c.name, 'status': c.get_status_display(), 'percent': row['percent'],
                        'success': row['success']})
    return out
