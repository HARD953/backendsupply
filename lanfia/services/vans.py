"""
Stock camion des commerciaux (vente en van) et livraison des commandes par les commerciaux.

Chargement : une « dotation » (commande de type dotation, sans client) sort le stock du dépôt et le confie au
commercial (VendorActivity, que l'app Commerce utilise pour vendre). Dans la journée, ses ventes le font baisser.
Clôture : il rend ce qui reste ; le retour rentre au dépôt, l'écart (manquant) est tracé.

Une commande d'un point de vente peut être livrée de deux façons, jamais les deux à la fois :
  - en tournée (Livraisons), arrêt prouvé par le livreur ou le commercial ;
  - confiée à un commercial (« Affecter ») qui la vend au client : elle passe « expédiée » à la première vente et
    « livrée » quand tout est vendu.
"""
from collections import defaultdict
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from api.models import MobileVendor, Order, OrderItem, ProductVariant, Sale, SalePOS, StockMovement, VendorActivity

from .events import log_event


def fix_counter(activity):
    """
    À la création, VendorActivity.save() range dans quantity_restante ce qui n'a pas pu être affecté (0 en général) :
    le reste à vendre est assigné − vendu (les compteurs « confiés / vendus / restants » de l'app en dépendent).
    """
    from django.db.models import F
    VendorActivity.objects.filter(pk=activity.pk).update(quantity_restante=F('quantity_assignes') - F('quantity_sales'))


def sold_by_variant(order):
    """{variante: unités vendues} à partir du stock d'une commande confiée (ventes boutiques et pushcarts)."""
    sold = defaultdict(int)
    for model in (SalePOS, Sale):
        for vid, qty in (model.objects.filter(vendor_activity__related_order=order)
                         .values('product_variant_id').annotate(n=Sum('quantity')).values_list('product_variant_id', 'n')):
            sold[vid] += qty or 0
    return sold


def loaded_by_variant(order):
    loaded = defaultdict(int)
    for vid, qty in order.items.filter(product_variant__isnull=False).values_list('product_variant_id', 'quantity'):
        loaded[vid] += qty or 0
    return loaded


# ─── Stock camion ───────────────────────────────────────────────────────────

@transaction.atomic
def load_van(vendor, lines, user, note='', distributor=None):
    """
    Charge le camion du vendeur-livreur depuis un de ses distributeurs (son dépôt principal par défaut) : le stock
    quitte ce dépôt et lui est confié.
    """
    from .orders import place_order, set_status
    if vendor.status != 'actif':
        raise ValidationError({'vendor': "Ce commercial est désactivé."})
    if not vendor.point_of_sale_id:
        raise ValidationError({'vendor': "Ce commercial n'est rattaché à aucun dépôt."})
    depot = distributor or vendor.point_of_sale
    if depot.pk not in vendor.distributor_ids():
        raise ValidationError({'distributor': "Ce vendeur-livreur ne travaille pas pour ce distributeur."})
    if Order.objects.filter(kind='dotation', status='shipped', vendor_activities__vendor=vendor).exists():
        raise ValidationError({'vendor': "Ce commercial a déjà un camion chargé : clôturez sa journée avant de recharger."})
    from . import fleet
    fleet.check_vendor(vendor, fleet.add({l['variant']: l.get('quantity') for l in lines if l.get('variant')}))
    order = place_order(None, depot, lines, user, kind='dotation', unit_prices={},
                        notes=f"Chargement camion {vendor.first_name} {vendor.last_name}".strip() + (f" — {note}" if note else ''))
    set_status(order, 'shipped', user)
    fix_counter(VendorActivity.objects.create(vendor=vendor, activity_type='stock_replenishment', related_order=order,
                                              quantity_assignes=sum(i.quantity for i in order.items.all()),
                                              notes=note[:500] or None))
    log_event(depot, 'commande', f"Camion de {vendor.first_name} chargé (commande #{order.pk})",
              {'order_id': order.pk, 'vendor_id': vendor.pk})
    return order


def van_lines(order):
    loaded, sold = loaded_by_variant(order), sold_by_variant(order)
    names = {i.product_variant_id: i.name for i in order.items.all() if i.product_variant_id}
    prices = {i.product_variant_id: i.price for i in order.items.all() if i.product_variant_id}
    return [{'variant': vid, 'product': names.get(vid, ''), 'loaded': qty, 'sold': min(sold.get(vid, 0), qty),
             'remaining': max(qty - sold.get(vid, 0), 0), 'price': float(prices.get(vid) or 0)}
            for vid, qty in loaded.items()]


def van_data(order):
    activity = order.vendor_activities.select_related('vendor').first()
    vendor = activity.vendor if activity else None
    lines = van_lines(order)
    return {'order': order.id, 'status': order.status, 'loaded_at': order.created_at,
            'closed_at': order.stock_in_at, 'notes': order.notes,
            'vendor': {'id': vendor.id, 'name': f"{vendor.first_name} {vendor.last_name}".strip()} if vendor else None,
            'distributor': {'id': order.point_of_sale_id, 'name': order.point_of_sale.name},
            'lines': lines, 'loaded': sum(l['loaded'] for l in lines), 'sold': sum(l['sold'] for l in lines),
            'remaining': sum(l['remaining'] for l in lines),
            'sold_value': sum(l['sold'] * l['price'] for l in lines)}


@transaction.atomic
def close_van(order, returned, user, note=''):
    """
    Clôture de la journée : le commercial rend ce qui reste. returned : {variante: quantité rendue}. Le retour rentre
    au dépôt ; le manquant (restant − rendu) est un écart tracé, à justifier.
    """
    from .orders import set_status
    order = Order.objects.select_for_update().get(pk=order.pk)
    if order.kind != 'dotation' or order.status != 'shipped':
        raise ValidationError({'order': "Ce camion n'est pas en cours."})
    gaps, value = [], Decimal('0')
    for line in van_lines(order):
        back = int(returned.get(str(line['variant']), returned.get(line['variant'], line['remaining'])) or 0)
        if back < 0 or back > line['remaining']:
            raise ValidationError({'returned': f"{line['product']} : {line['remaining']} au plus peuvent être rendus."})
        if back:
            from api.models import ProductVariant
            StockMovement.objects.create(product_variant=ProductVariant.objects.get(pk=line['variant']), type='entree',
                                         quantity=back, user=user, order=order, reason=f"Retour camion (commande #{order.pk})")
        missing = line['remaining'] - back
        if missing:
            gaps.append(f"{missing} × {line['product']}")
            value += Decimal(str(line['price'])) * missing
    received = {str(i.pk): i.quantity for i in order.items.all()}
    set_status(order, 'delivered', user, received=received, backorder=False)
    VendorActivity.objects.filter(related_order=order).update(status='comptabilise', quantity_restante=0)
    summary = f"Camion clôturé (commande #{order.pk})" + (f" — écart : {', '.join(gaps)} ({value:,.0f} FCFA)".replace(',', ' ')
                                                            if gaps else " — sans écart")
    if note:
        summary += f" — {note}"
    log_event(order.point_of_sale, 'commande', summary[:255], {'order_id': order.pk, 'gap_value': float(value)})
    Order.objects.filter(pk=order.pk).update(notes=(order.notes + f"\n{summary}").strip())
    return Order.objects.get(pk=order.pk), gaps, value


# ─── Commandes de points de vente livrées par un commercial ───────────────

def deliver_by_sales(sale):
    """
    Une vente faite avec le stock d'une commande confiée, au client de cette commande, avance la commande :
    « expédiée » à la première vente, « livrée » quand tout ce qui était commandé est vendu au client.
    """
    from .orders import set_status
    activity = sale.vendor_activity
    order = getattr(activity, 'related_order', None) if activity else None
    if order is None or order.kind != 'commande' or order.buyer_pos_id is None or order.status in ('delivered', 'cancelled'):
        return
    user = activity.vendor.user
    if order.status in ('pending', 'confirmed') and order.approval_status != 'a_valider':
        order = set_status(order, 'shipped', user)
    stock_buyer_with_sales(order, user, activity.vendor)
    sold = sold_by_variant(order)
    owed = defaultdict(int)
    for item in order.items.filter(product_variant__isnull=False):
        owed[item.product_variant_id] += item.quantity
    if owed and all(sold.get(v, 0) >= q for v, q in owed.items()):
        set_status(order, 'delivered', user)
        log_event(order.point_of_sale, 'commande', f"Commande #{order.pk} livrée par {activity.vendor.first_name} (vente au client)",
                  {'order_id': order.pk, 'vendor_id': activity.vendor_id})


@transaction.atomic
def assign_order(order, vendor, user, note=''):
    """
    Confie toute la commande d'un point de vente à un commercial : il la livre en la vendant au client. Un seul commercial
    par commande ; chaque produit garde sa propre quantité (voir order_lines).
    """
    order = Order.objects.select_for_update().get(pk=order.pk)
    if order.kind != 'commande':
        raise ValidationError({'order': "Seule une commande de client se confie à un commercial."})
    if order.approval_status == 'a_valider':
        raise ValidationError({'order': "Validez d'abord cette commande."})
    check_assignment(order)
    if vendor.status != 'actif':
        raise ValidationError({'vendor': "Ce commercial est désactivé."})
    current = order.vendor_activities.select_related('vendor').first()
    if current is not None:
        raise ValidationError({'order': f"Cette commande est déjà confiée à {current.vendor.first_name} {current.vendor.last_name}".strip() + "."})
    quantity = sum(i.quantity for i in order.items.filter(product_variant__isnull=False))
    if not quantity:
        raise ValidationError({'order': "Cette commande n'a aucun produit à livrer."})
    from . import fleet
    fleet.check_vendor(vendor, fleet.order_lines_of([order]))  # tient-elle encore dans son véhicule ?
    activity = VendorActivity.objects.create(vendor=vendor, activity_type='stock_replenishment', related_order=order,
                                             quantity_assignes=quantity, notes=note[:500] or None)
    fix_counter(activity)
    log_event(order.point_of_sale, 'commande',
              f"Commande #{order.pk} confiée à {vendor.first_name} {vendor.last_name}".strip(),
              {'order_id': order.pk, 'vendor_id': vendor.pk}, actor=user)
    return activity


def order_lines(activity):
    """Stock d'une commande confiée, produit par produit : commandé, vendu (toutes ventes de la commande), reste."""
    order = activity.related_order
    if order is None:
        return []
    loaded, sold = loaded_by_variant(order), sold_by_variant(order)
    return [{'variant': vid, 'assigned': qty, 'sold': min(sold.get(vid, 0), qty), 'remaining': max(qty - sold.get(vid, 0), 0)}
            for vid, qty in loaded.items()]


def check_line_stock(activity, variant, quantity):
    """Une vente sur le stock d'une commande ne dépasse jamais ce qui reste de CE produit dans la commande."""
    order = getattr(activity, 'related_order', None)
    if order is None or variant is None or not quantity:
        return
    loaded = loaded_by_variant(order)
    if variant.pk not in loaded:
        raise ValidationError({'product_variant': f"Ce produit ne fait pas partie de la commande #{order.pk}."})
    left = max(loaded[variant.pk] - sold_by_variant(order).get(variant.pk, 0), 0)
    if quantity > left:
        raise ValidationError({'quantity': f"Il ne reste que {left} unité(s) de ce produit dans la commande #{order.pk}."})


def record_sale(model, validated_data):
    """
    Enregistre une vente faite sur un stock confié (boutique : SalePOS, pushcart : Sale).

    Le stock se contrôle par produit sur la commande (check_line_stock). Les commandes confiées avant le 1er novembre
    l'étaient ligne par ligne : plusieurs activités pour le même commercial et la même commande, chacune avec son
    compteur. L'app vend sur l'une d'elles ; si son compteur ne suffit pas, les unités libres des activités sœurs y sont
    reportées (le total confié ne change pas). Un refus du modèle devient un 400 lisible, jamais un 500.
    """
    from django.core.exceptions import ValidationError as ModelValidationError
    with transaction.atomic():
        activity = validated_data.get('vendor_activity')
        if activity is not None and activity.related_order_id:
            make_room(activity, int(validated_data.get('quantity') or 0))
        try:
            return model.objects.create(**validated_data)
        except ModelValidationError as e:
            raise ValidationError({'detail': ' '.join(e.messages)})


def make_room(activity, quantity):
    """Reporte sur cette activité les unités libres de ses activités sœurs (même commercial, même commande)."""
    rows = list(VendorActivity.objects.select_for_update()
                .filter(vendor_id=activity.vendor_id, related_order_id=activity.related_order_id).order_by('id'))
    current = next((a for a in rows if a.pk == activity.pk), None)
    if current is None:
        return
    missing = quantity - (current.quantity_assignes - current.quantity_sales)
    for sibling in rows:
        if missing <= 0:
            break
        if sibling.pk == current.pk:
            continue
        take = min(max(sibling.quantity_assignes - sibling.quantity_sales, 0), missing)
        if take <= 0:
            continue
        sibling.quantity_assignes -= take
        current.quantity_assignes += take
        missing -= take
        for a in (sibling, current):
            VendorActivity.objects.filter(pk=a.pk).update(quantity_assignes=a.quantity_assignes,
                                                          quantity_restante=max(a.quantity_assignes - a.quantity_sales, 0))


def stock_buyer_with_sales(order, user, vendor=None):
    """
    Ce que le commercial remet au client entre dans le stock du client à chaque vente, sans attendre que toute la
    commande soit vendue. Rattrape aussi les ventes pas encore entrées (idempotent) ; la livraison finale n'ajoute
    que le reste (orders._stock_in_buyer).
    """
    from .network import destination_variant
    from .orders import buyer_credited
    buyer = order.buyer_pos
    if buyer is None or order.kind != 'commande' or order.status not in ('shipped', 'delivered'):
        return
    sold = sold_by_variant(order)
    credited = buyer_credited(order)
    who = f" par {vendor.first_name}" if vendor else ''
    for variant in ProductVariant.objects.filter(pk__in=sold).select_related('product'):
        target = destination_variant(variant, buyer)
        owed = min(sold[variant.pk], loaded_by_variant(order).get(variant.pk, 0)) - credited.get(target.pk, 0)
        if owed > 0:
            StockMovement.objects.create(product_variant=target, type='entree', quantity=owed, user=user, order=order,
                                         reason=f"Livré{who} (commande #{order.pk}, {order.point_of_sale.name})")


def sync_entrusted_orders(user=None):
    """Rattrapage : commandes confiées en cours dont des ventes ne sont pas encore dans le stock du client."""
    from django.db.models import F
    # Compteurs restés faux sur les activités créées avant le correctif
    (VendorActivity.objects.filter(quantity_sales__lte=F('quantity_assignes'))
     .exclude(quantity_restante=F('quantity_assignes') - F('quantity_sales'))
     .update(quantity_restante=F('quantity_assignes') - F('quantity_sales')))
    orders = Order.objects.filter(kind='commande', status='shipped', buyer_pos__isnull=False,
                                  vendor_activities__isnull=False).distinct()
    for order in orders:
        with transaction.atomic():
            stock_buyer_with_sales(order, user)
    return orders.count()


def check_assignment(order):
    """Une commande en tournée ne se confie pas à un commercial (et inversement : voir deliverable_orders)."""
    from ..models import DeliveryStop
    if order is None:
        return
    if order.status in ('delivered', 'cancelled'):
        raise ValidationError({'related_order': "Cette commande est close."})
    if DeliveryStop.objects.filter(order=order, status='a_livrer', run__status__in=('planifiee', 'en_cours')).exists():
        raise ValidationError({'related_order': "Cette commande est déjà dans une tournée de livraison : elle sera livrée par la tournée."})
