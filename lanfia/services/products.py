"""
Performance des produits (chef de produit) : ventes, présence en rayon, prix, jours de stock, lancement, promotions, lots.

Un produit est suivi à partir de sa fiche chez le distributeur principal ; ses déclinaisons chez les secondaires et
les boutiques (transferts, achats) sont comptées avec lui. La présence en rayon vient des produits suivis
(« Présence en rayon ») reliés à ce produit.
"""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Q, Sum
from django.utils import timezone

from api.models import Order, OrderItem, PointOfSale, Product, ProductVariant, Sale, SalePOS

from .performance import ACTIVE_ORDER, pct, product_variant_ids

DISTRIBUTORS = ('distributeur_principal', 'distributeur_secondaire')
COVER_DAYS = 30  # rythme de vente : moyenne des 30 derniers jours


def week_start(d):
    return d - timedelta(days=d.weekday())


# ── Ventes d'un produit aux points de vente ─────────────────────────────────

def sales_rows(variant_ids, start, end, distributor_ids=None):
    """
    Ventes aux points de vente (commandes + ventes directes hors livraison de commande) :
    [(jour, point_id, distributeur_id, quantité, montant)].
    """
    rows = []
    items = OrderItem.objects.filter(product_variant_id__in=variant_ids, order__buyer_pos__nature='pdv',
                                     order__date__gte=start, order__date__lte=end).exclude(order__status='cancelled')
    if distributor_ids is not None:
        items = items.filter(order__point_of_sale_id__in=distributor_ids)
    for d, pos, dist, qty, total in items.values_list('order__date', 'order__buyer_pos_id', 'order__point_of_sale_id',
                                                       'quantity', 'total'):
        rows.append((d, pos, dist, qty or 0, total or Decimal('0')))
    shop = SalePOS.objects.filter(product_variant_id__in=variant_ids, created_at__date__gte=start, created_at__date__lte=end,
                                  vendor_activity__related_order__isnull=True)
    cart = Sale.objects.filter(product_variant_id__in=variant_ids, created_at__date__gte=start, created_at__date__lte=end)
    if distributor_ids is not None:
        shop = shop.filter(vendor__point_of_sale_id__in=distributor_ids)
        cart = cart.filter(vendor__point_of_sale_id__in=distributor_ids)
    for d, pos, dist, qty, total in shop.values_list('created_at__date', 'customer_id', 'vendor__point_of_sale_id',
                                                      'quantity', 'total_amount'):
        rows.append((d, pos, dist, qty or 0, total or Decimal('0')))
    for d, pos, dist, qty, total in cart.values_list('created_at__date', 'customer__merchant_id', 'vendor__point_of_sale_id',
                                                      'quantity', 'total_amount'):
        rows.append((d, pos, dist, qty or 0, total or Decimal('0')))
    return rows


# ── Présence en rayon ──────────────────────────────────────────────────────

def shelf(product, universe_ids, start, end):
    """Distribution numérique et pondérée, rupture, prix constaté vs prix conseillé, sur les derniers contrôles."""
    from ..models import AvailabilityCheck
    tracked = list(product.tracked.all())
    if not tracked:
        return {'linked': False}
    checks = (AvailabilityCheck.objects.filter(product__in=tracked, checked_at__date__gte=start, checked_at__date__lte=end)
              .order_by('point_of_sale_id', '-checked_at'))
    if universe_ids is not None:
        checks = checks.filter(point_of_sale_id__in=universe_ids)
    latest = {}
    for c in checks.values('point_of_sale_id', 'status', 'price_observed', 'competitors_present'):
        latest.setdefault(c['point_of_sale_id'], c)
    audited = set(latest)
    present = {p for p, c in latest.items() if c['status'] == 'disponible'}
    oos = {p for p, c in latest.items() if c['status'] == 'rupture'}
    weights = point_weights(audited, end)
    total_w = sum(weights.values())
    prices = [c['price_observed'] for c in latest.values() if c['status'] == 'disponible' and c['price_observed']]
    reference = next((t.reference_price for t in tracked if t.reference_price), None)
    avg_price = (sum(prices) / len(prices)) if prices else None
    return {
        'linked': True, 'tracked': [str(t) for t in tracked], 'points_controles': len(audited),
        'distribution_numerique': pct(len(present), len(audited)),
        'distribution_ponderee': pct(sum(weights[p] for p in present), total_w) if total_w else None,
        'rupture': pct(len(oos), len(present | oos)),
        'prix_constate': float(round(avg_price)) if avg_price else None,
        'prix_conseille': float(reference) if reference else None,
        'ecart_prix': round(float((avg_price - reference) / reference * 100), 1) if avg_price and reference else None,
        'concurrents_presents': pct(sum(1 for c in latest.values() if c['competitors_present']), len(audited)),
    }


def point_weights(point_ids, end):
    since = end - timedelta(days=90)
    w = defaultdict(Decimal)
    for pid, total in Order.objects.filter(ACTIVE_ORDER, buyer_pos_id__in=point_ids, date__gte=since, date__lte=end) \
            .values_list('buyer_pos_id', 'total'):
        w[pid] += total or 0
    for pid, total in SalePOS.objects.filter(customer_id__in=point_ids, created_at__date__gte=since,
                                             created_at__date__lte=end).values_list('customer_id', 'total_amount'):
        w[pid] += total or 0
    declared = dict(PointOfSale.objects.filter(id__in=point_ids).values_list('id', 'monthly_turnover'))
    return {p: (w[p] or Decimal(declared.get(p) or 0) or Decimal('1')) for p in point_ids}


# ── Jours de stock ─────────────────────────────────────────────────────────

def daily_outflow(variant_ids, days=COVER_DAYS, today=None):
    """Sorties moyennes par jour sur la période, par variante (commandes servies + ventes directes)."""
    today = today or timezone.localdate()
    since = today - timedelta(days=days)
    out = defaultdict(int)
    for vid, qty in OrderItem.objects.filter(product_variant_id__in=variant_ids, order__date__gt=since) \
            .exclude(order__status='cancelled').values_list('product_variant_id', 'quantity'):
        out[vid] += qty or 0
    for model in (SalePOS, Sale):
        for vid, qty in model.objects.filter(product_variant_id__in=variant_ids, created_at__date__gt=since) \
                .values_list('product_variant_id', 'quantity'):
            out[vid] += qty or 0
    return {vid: out[vid] / days for vid in variant_ids}


def stock_cover(distributor_ids, product=None, today=None):
    """Par dépôt et produit : stock, sorties moyennes par jour, jours de stock, date de rupture prévue."""
    today = today or timezone.localdate()
    variants = (ProductVariant.objects.filter(product__point_of_sale_id__in=distributor_ids,
                                              product__point_of_sale__nature__in=DISTRIBUTORS)
                .select_related('product', 'product__point_of_sale', 'format'))
    if product is not None:
        variants = variants.filter(id__in=product_variant_ids(product))
    variants = list(variants)
    rate = daily_outflow([v.id for v in variants], today=today)
    rows = []
    for v in variants:
        per_day = rate.get(v.id, 0)
        days = round(v.current_stock / per_day, 1) if per_day else None
        rows.append({
            'variant': v.id, 'product': v.product.name, 'format': getattr(v.format, 'name', ''),
            'distributor': {'id': v.product.point_of_sale_id, 'name': v.product.point_of_sale.name},
            'stock': v.current_stock, 'per_day': round(per_day, 2), 'days': days,
            'stockout_date': (today + timedelta(days=int(days))) if days is not None else None,
            'status': ('rupture' if v.current_stock == 0 else 'critique' if days is not None and days < 7
                       else 'attention' if days is not None and days < 14 else 'sans_vente' if days is None else 'ok'),
        })
    order = {'rupture': 0, 'critique': 1, 'attention': 2, 'ok': 3, 'sans_vente': 4}
    return sorted(rows, key=lambda r: (order[r['status']], r['days'] if r['days'] is not None else 1e9))


# ── Fiche produit ──────────────────────────────────────────────────────────

def summary(product, start, end, distributor_ids=None, universe_ids=None):
    ids = product_variant_ids(product)
    rows = sales_rows(ids, start, end, distributor_ids)
    days = (end - start).days + 1
    prev = sales_rows(ids, start - timedelta(days=days), start - timedelta(days=1), distributor_ids)
    ca, volume = sum(r[4] for r in rows), sum(r[3] for r in rows)
    ca_prev = sum(r[4] for r in prev)
    points = {r[1] for r in rows if r[1]}
    principal_variant = ProductVariant.objects.filter(product=product).first()
    return {
        'id': product.id, 'name': product.name, 'distributor': product.point_of_sale.name,
        'price': float(principal_variant.price) if principal_variant else None,
        'ca': float(ca), 'volume': volume, 'evolution': round(float((ca - ca_prev) / ca_prev * 100), 1) if ca_prev else None,
        'points': len(points),
        'stock_reseau': sum(v.current_stock for v in ProductVariant.objects.filter(
            id__in=ids, product__point_of_sale__nature__in=DISTRIBUTORS)),
        **{f'shelf_{k}': v for k, v in shelf(product, universe_ids, start, end).items()},
    }


def detail(product, start, end, distributor_ids=None, universe_ids=None, weeks=12):
    ids = product_variant_ids(product)
    rows = sales_rows(ids, start, end, distributor_ids)
    communes = dict(PointOfSale.objects.filter(id__in={r[1] for r in rows if r[1]}).values_list('id', 'commune'))
    dist_names = dict(PointOfSale.objects.filter(id__in={r[2] for r in rows if r[2]}).values_list('id', 'name'))
    by_commune, by_dist = defaultdict(lambda: [0, Decimal('0'), set()]), defaultdict(lambda: [0, Decimal('0'), set()])
    for d, pos, dist, qty, total in rows:
        for bucket, key in ((by_commune, communes.get(pos) or '—'), (by_dist, dist_names.get(dist) or '—')):
            bucket[key][0] += qty
            bucket[key][1] += total
            bucket[key][2].add(pos)
    trend_start = week_start(end) - timedelta(weeks=weeks - 1)
    trend_rows = sales_rows(ids, trend_start, end, distributor_ids)
    weekly = defaultdict(lambda: [0, Decimal('0')])
    for d, pos, dist, qty, total in trend_rows:
        weekly[week_start(d)][0] += qty
        weekly[week_start(d)][1] += total
    trend = []
    for i in range(weeks):
        w = trend_start + timedelta(weeks=i)
        sh = shelf(product, universe_ids, w, w + timedelta(days=6))
        trend.append({'week': w, 'volume': weekly[w][0], 'ca': float(weekly[w][1]),
                      'distribution_numerique': sh.get('distribution_numerique')})
    fmt = lambda b: sorted(({'name': k, 'volume': v[0], 'ca': float(v[1]), 'points': len(v[2] - {None})} for k, v in b.items()),
                           key=lambda r: -r['ca'])
    return {
        **summary(product, start, end, distributor_ids, universe_ids),
        'by_commune': fmt(by_commune), 'by_distributor': fmt(by_dist), 'trend': trend,
        'stock_cover': stock_cover(distributor_ids if distributor_ids is not None else
                                   list(PointOfSale.objects.filter(nature__in=DISTRIBUTORS).values_list('id', flat=True)),
                                   product),
        'launch': launch(product, distributor_ids=distributor_ids),
    }


# ── Lancement ──────────────────────────────────────────────────────────────

def launch(product, since=None, weeks=12, distributor_ids=None, today=None):
    """
    Adoption semaine par semaine depuis le lancement (première vente, ou `since`) : points de vente qui ont acheté
    au moins une fois (cumul) et qui ont RE-commandé (achat à deux dates différentes au moins) — le vrai signal.
    """
    today = today or timezone.localdate()
    ids = product_variant_ids(product)
    rows = sales_rows(ids, date(2000, 1, 1), today, distributor_ids)
    if not rows:
        return {'started': None, 'weeks': []}
    first = since or min(r[0] for r in rows)
    start = week_start(first)
    dates = defaultdict(set)              # point → dates d'achat (depuis le lancement)
    volume = defaultdict(int)             # semaine → unités
    for d, pos, _, qty, _ in rows:
        if d < start:
            continue
        volume[week_start(d)] += qty
        if pos:
            dates[pos].add(d)
    weekly = []
    for n in range(weeks):
        w = start + timedelta(weeks=n)
        if w > today:
            break
        w_end = w + timedelta(days=6)
        seen = [sorted(x for x in ds if x <= w_end) for ds in dates.values()]
        weekly.append({'week': w, 'volume': volume[w], 'buyers': sum(1 for x in seen if x),
                       'repeat_buyers': sum(1 for x in seen if len(x) >= 2)})
    last = weekly[-1] if weekly else {'buyers': 0, 'repeat_buyers': 0}
    return {'started': first, 'weeks': weekly, 'buyers': last['buyers'], 'repeat_buyers': last['repeat_buyers'],
            'repeat_rate': pct(last['repeat_buyers'], last['buyers'])}


# ── Effet d'une promotion ──────────────────────────────────────────────────

def promotion_effect(promo, today=None):
    """
    Pendant la promotion vs la période précédente de même durée, sur les produits visés chez ce distributeur :
    volumes, chiffre d'affaires, acheteurs, et ce que la promotion a coûté (remises consenties + produits offerts).
    """
    today = today or timezone.localdate()
    end = min(promo.end_date, today)
    if end < promo.start_date:
        return {'ready': False, 'reason': "La promotion n'a pas encore commencé."}
    days = (end - promo.start_date).days + 1
    before = (promo.start_date - timedelta(days=days), promo.start_date - timedelta(days=1))
    products = list(promo.products.all()) or list(Product.objects.filter(point_of_sale=promo.distributor))
    variant_ids = set(ProductVariant.objects.filter(product__in=products).values_list('id', flat=True))

    def measure(start, stop):
        items = OrderItem.objects.filter(product_variant_id__in=variant_ids, order__point_of_sale=promo.distributor,
                                         order__date__gte=start, order__date__lte=stop).exclude(order__status='cancelled')
        paid = items.exclude(price=0)
        free = items.filter(price=0)
        volume = paid.aggregate(n=Sum('quantity'))['n'] or 0
        ca = paid.aggregate(v=Sum('total'))['v'] or Decimal('0')
        buyers = paid.values('order__buyer_pos_id').distinct().count()
        base = {v.id: v.price for v in ProductVariant.objects.filter(id__in=variant_ids)}
        discount = sum(max(Decimal('0'), base.get(vid, price) - price) * qty
                       for vid, price, qty in paid.values_list('product_variant_id', 'price', 'quantity'))
        gifts = sum(base.get(vid, Decimal('0')) * qty for vid, qty in free.values_list('product_variant_id', 'quantity'))
        return {'volume': volume, 'ca': float(ca), 'buyers': buyers, 'cost': float(discount + gifts)}

    during, prior = measure(promo.start_date, end), measure(*before)
    growth = lambda a, b: round((a - b) * 100 / b, 1) if b else None
    extra_ca = during['ca'] - prior['ca']
    return {
        'ready': True, 'days': days, 'period': {'start': promo.start_date, 'end': end},
        'before_period': {'start': before[0], 'end': before[1]}, 'during': during, 'before': prior,
        'volume_growth': growth(during['volume'], prior['volume']), 'ca_growth': growth(during['ca'], prior['ca']),
        'buyers_growth': growth(during['buyers'], prior['buyers']),
        'extra_ca': round(extra_ca), 'cost': during['cost'],
        'return_per_franc': round(extra_ca / during['cost'], 2) if during['cost'] else None,
        'verdict': ('rentable' if during['cost'] and extra_ca > during['cost'] else
                    'a_perte' if during['cost'] and extra_ca < 0 else 'neutre' if during['cost'] else 'sans_cout'),
    }


# ── Lots et dates limites ──────────────────────────────────────────────────

def lot_remaining(variant):
    """
    [(lot, quantité restante)] du lot qui expire le plus tôt au plus tard : le stock au dépôt (disponible + réservé)
    est réparti sur les lots les plus récents, les plus anciens étant réputés sortis en premier.
    """
    from ..models import StockLot
    remaining = variant.current_stock + variant.reserved_stock
    allocated = []
    for lot in StockLot.objects.filter(variant=variant).order_by('-expiry_date', '-received_at'):
        qty = min(lot.quantity, max(0, remaining))
        remaining -= qty
        allocated.append((lot, qty))
    return sorted(allocated, key=lambda x: x[0].expiry_date)


def ship_lots(item):
    """Lots d'où part une ligne de commande (premier périmé, premier sorti), enregistrés pour la traçabilité."""
    from api.models import ProductVariant
    from ..models import OrderItemLot
    variant = ProductVariant.objects.get(pk=item.product_variant_id)
    left = item.quantity
    for lot, qty in lot_remaining(variant):
        if left <= 0:
            break
        take = min(qty, left)
        if take:
            OrderItemLot.objects.create(order_item=item, lot=lot, quantity=take)
            left -= take


def lot_trace(lot):
    """Où est parti un lot : commandes, clients et quantités (pour un rappel de produits)."""
    rows = []
    for s in lot.shipments.select_related('order_item__order__buyer_pos').order_by('-order_item__order__date'):
        order = s.order_item.order
        buyer = order.buyer_pos
        rows.append({'order': order.id, 'date': order.date, 'status': order.status, 'status_label': order.get_status_display(),
                     'kind': order.kind, 'quantity': s.quantity,
                     'buyer': {'id': buyer.id, 'name': buyer.name, 'commune': buyer.commune, 'phone': buyer.phone,
                               'merchant_id': buyer.merchant_id} if buyer else None})
    return {'lot': {'id': lot.id, 'lot_number': lot.lot_number, 'expiry_date': lot.expiry_date, 'received': lot.quantity,
                    'product': lot.variant.product.name},
            'shipped': sum(r['quantity'] for r in rows), 'clients': len({r['buyer']['id'] for r in rows if r['buyer']}),
            'rows': rows}

def lots_status(variants, today=None, warn_days=45, critical_days=15):
    """
    Répartit le stock actuel de chaque produit sur ses lots (les plus récents d'abord : les lots qui expirent le plus
    tôt sont réputés vendus en premier) et classe chaque lot : périmé, critique (≤ 15 j), à surveiller (≤ 45 j), ok.
    """
    from ..models import StockLot
    today = today or timezone.localdate()
    out = []
    for v in variants:
        for lot, qty in lot_remaining(v):
            left = (lot.expiry_date - today).days
            status = ('perime' if left < 0 else 'critique' if left <= critical_days else
                      'attention' if left <= warn_days else 'ok') if qty else 'ecoule'
            out.append({
                'id': lot.id, 'variant': v.id, 'product': v.product.name, 'format': getattr(v.format, 'name', ''),
                'distributor': {'id': v.product.point_of_sale_id, 'name': v.product.point_of_sale.name},
                'lot_number': lot.lot_number, 'expiry_date': lot.expiry_date, 'days_left': left,
                'received': lot.quantity, 'remaining': qty, 'status': status, 'received_at': lot.received_at,
                'value_at_risk': float(qty * v.price) if status in ('perime', 'critique') else 0.0, 'note': lot.note,
            })
        # Lot le plus proche de sa date encore en stock : celui à sortir en premier
        first = next((r for r in out if r['variant'] == v.id and r['remaining'] and r['status'] != 'perime'), None)
        if first:
            first['sell_first'] = True
    order = {'perime': 0, 'critique': 1, 'attention': 2, 'ok': 3, 'ecoule': 4}
    return sorted(out, key=lambda r: (order[r['status']], r['expiry_date']))
