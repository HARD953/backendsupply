"""
Prix d'une commande : tarif selon la catégorie du client, puis promotions du distributeur.

  1. Prix de base : tarif de la catégorie du client (grossiste, demi-grossiste, détaillant), sinon prix du produit.
  2. Remise : la meilleure des promotions « remise » et « palier » (palier : dès N unités du produit). Pas de cumul.
  3. Gratuité : pour N unités achetées, M offertes (en plus, dans la limite du stock) — cumulable avec la remise.
"""
from decimal import ROUND_HALF_UP, Decimal

from django.db.models import Q
from django.utils import timezone

from ..models import PriceTier, Promotion, customer_category


def base_price(variant, buyer):
    tier = PriceTier.objects.filter(variant=variant, category=customer_category(buyer)).first() if buyer else None
    return tier.price if tier else variant.price


def active_promotions(supplier, buyer=None, day=None):
    day = day or timezone.localdate()
    promos = (Promotion.objects.filter(distributor=supplier, active=True, start_date__lte=day, end_date__gte=day)
              .prefetch_related('products'))
    category = customer_category(buyer) if buyer else None
    promos = [p for p in promos if not p.categories or category is None or category in p.categories]
    if buyer is not None and any(p.loyalty_level for p in promos):
        from .loyalty import qualifies
        promos = [p for p in promos if not p.loyalty_level or qualifies(buyer, p.loyalty_level)]
    return promos


def applies(promo, variant):
    ids = [p.id for p in promo.products.all()]
    return not ids or variant.product_id in ids


def describe(promo):
    suffix = {'argent': ' · clients Argent et Or', 'or': ' · clients Or'}.get(promo.loyalty_level, '')
    return _describe(promo) + suffix


def _describe(promo):
    if promo.kind == 'remise':
        return f"-{promo.percent:g} %"
    if promo.kind == 'palier':
        return f"-{promo.percent:g} % dès {promo.min_quantity}"
    return f"{promo.free_quantity} offert(s) pour {promo.min_quantity}"


def quote_line(variant, buyer, quantity, promos):
    """Prix unitaire, remise, unités offertes et total pour une ligne."""
    unit = Decimal(base_price(variant, buyer))
    percent, applied = Decimal('0'), []
    best = None
    for p in promos:
        if not applies(p, variant):
            continue
        if p.kind == 'remise' or (p.kind == 'palier' and quantity >= p.min_quantity):
            if p.percent > percent:
                percent, best = p.percent, p
    if best:
        applied.append(best)
    free = 0
    for p in promos:
        if p.kind == 'gratuite' and applies(p, variant) and p.min_quantity and quantity >= p.min_quantity:
            gift = (quantity // p.min_quantity) * p.free_quantity
            if gift > free:
                free, gift_promo = gift, p
    if free:
        applied.append(gift_promo)
    net = (unit * (100 - percent) / 100).quantize(Decimal('1'), rounding=ROUND_HALF_UP) if percent else unit
    return {'base_price': unit, 'unit_price': net, 'discount_percent': percent, 'free_quantity': free,
            'total': net * quantity, 'promotions': [{'id': p.id, 'name': p.name, 'label': describe(p)} for p in applied]}


def catalog_extras(variant, buyer, promos):
    """Pour un catalogue : prix du client et promotions disponibles sur ce produit."""
    unit = Decimal(base_price(variant, buyer))
    offers = [{'id': p.id, 'name': p.name, 'kind': p.kind, 'label': describe(p)} for p in promos if applies(p, variant)]
    now = quote_line(variant, buyer, 1, promos)
    return {'price': now['unit_price'], 'base_price': unit, 'promotions': offers}


def visible_promotions(user):
    from api.scoping import is_super_user, points_of_sale_for
    qs = Promotion.objects.select_related('distributor').prefetch_related('products')
    if is_super_user(user):
        return qs
    return qs.filter(Q(distributor__in=points_of_sale_for(user)))
