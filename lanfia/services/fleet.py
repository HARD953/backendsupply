"""
Véhicules et chargement : ce qu'un véhicule peut porter, ce qu'il porte, et le contrôle avant chaque chargement.

Un chargement se mesure en poids (kg), en volume (litres) et en unités, à partir de l'encombrement unitaire des
produits (ProductVariant.unit_weight_kg / unit_volume_l, repris de la variante d'origine pour un secondaire). Il est
comparé à chaque capacité renseignée du véhicule ; la plus remplie fixe le taux de remplissage. Au-delà de 100 %, le
chargement est refusé ; les produits sans encombrement sont signalés (ils ne comptent qu'en unités).

Ce qui est à bord :
  - commercial : son camion chargé (dotation) et les commandes qui lui sont confiées, ce qui n'est pas encore vendu ;
  - tournée : les arrêts encore à livrer (commandes et transferts).
"""
from collections import defaultdict
from decimal import Decimal

from rest_framework.exceptions import ValidationError

from api.models import Order, ProductVariant, VendorActivity

# Capacités proposées à la création d'un véhicule (modifiables)
DEFAULTS = {
    'velo': {'max_weight_kg': 40, 'max_volume_l': 80},
    'moto': {'max_weight_kg': 100, 'max_volume_l': 200},
    'tricycle': {'max_weight_kg': 500, 'max_volume_l': 1500},
    'camionnette': {'max_weight_kg': 1200, 'max_volume_l': 6000},
    'camion': {'max_weight_kg': 3500, 'max_volume_l': 15000},
    'autre': {},
}


def size_of(variant):
    """(kg, litres) d'une unité ; une variante copiée chez un secondaire reprend l'encombrement de l'originale."""
    weight, volume = variant.unit_weight_kg, variant.unit_volume_l
    source = variant.source_variant if (weight is None or volume is None) and variant.source_variant_id else None
    if source is not None:
        weight = weight if weight is not None else source.unit_weight_kg
        volume = volume if volume is not None else source.unit_volume_l
    return weight, volume


def measure(lines):
    """lines : {variante_id: quantité}. Poids, volume, unités, et les produits dont l'encombrement manque."""
    lines = {int(k): int(q or 0) for k, q in lines.items() if q}
    weight = volume = Decimal('0')
    unknown = []
    for v in ProductVariant.objects.filter(pk__in=lines).select_related('product', 'source_variant'):
        qty = lines[v.pk]
        w, vol = size_of(v)
        weight += (w or 0) * qty
        volume += (vol or 0) * qty
        if w is None and vol is None:
            unknown.append(v.product.name)
    return {'units': sum(lines.values()), 'weight_kg': float(weight), 'volume_l': float(volume), 'unknown': sorted(set(unknown))}


def add(*parts):
    total = defaultdict(int)
    for part in parts:
        for vid, qty in part.items():
            total[int(vid)] += int(qty or 0)
    return dict(total)


def fill(vehicle, load):
    """Taux de remplissage du véhicule pour ce chargement, mesure par mesure."""
    rates = {}
    for key, cap in (('weight_kg', vehicle.max_weight_kg), ('volume_l', vehicle.max_volume_l), ('units', vehicle.max_units)):
        if cap:
            rates[key] = round(load[key] / float(cap) * 100, 1)
    pct = max(rates.values()) if rates else None
    return {'rates': rates, 'pct': pct, 'over': pct is not None and pct > 100,
            'limit': max(rates, key=rates.get) if rates else None}


LABELS = {'weight_kg': ('poids', 'kg'), 'volume_l': ('volume', 'L'), 'units': ('unités', '')}


def vehicle_data(v, load=None):
    data = {'id': v.id, 'name': v.name, 'plate': v.plate, 'kind': v.kind, 'kind_label': v.get_kind_display(),
            'depot': v.depot_id, 'depot_name': v.depot.name,
            'max_weight_kg': float(v.max_weight_kg) if v.max_weight_kg is not None else None,
            'max_volume_l': float(v.max_volume_l) if v.max_volume_l is not None else None,
            'max_units': v.max_units, 'status': v.status, 'note': v.note,
            'vendor': {'id': v.vendor_id, 'name': f"{v.vendor.first_name} {v.vendor.last_name}".strip()} if v.vendor_id else None}
    if load is not None:
        data['load'] = load
        data['fill'] = fill(v, load)
    return data


# ─── Ce qui est à bord ──────────────────────────────────────────────────────

def vendor_lines(vendor):
    """Ce que le commercial transporte : camion chargé et commandes confiées, moins ce qui est déjà vendu."""
    from .vans import order_lines
    total = defaultdict(int)
    activities = (VendorActivity.objects.filter(vendor=vendor, related_order__isnull=False)
                  .exclude(related_order__status__in=('delivered', 'cancelled')).select_related('related_order'))
    seen = set()
    for a in activities:
        order = a.related_order
        if order.pk in seen or (order.kind == 'dotation' and order.status != 'shipped'):
            continue
        seen.add(order.pk)
        for line in order_lines(a):
            total[line['variant']] += line['remaining']
    return dict(total)


def order_lines_of(orders):
    total = defaultdict(int)
    for o in orders:
        for vid, qty in o.items.filter(product_variant__isnull=False).values_list('product_variant_id', 'quantity'):
            total[vid] += qty
    return dict(total)


def transfer_lines_of(transfers):
    total = defaultdict(int)
    for t in transfers:
        for vid, qty in t.items.values_list('variant_id', 'quantity_sent'):
            total[vid] += qty
    return dict(total)


def purchase_lines_of(purchases):
    """Ce qui reste à enlever chez le fabricant."""
    total = defaultdict(int)
    for po in purchases:
        for vid, qty, done in po.lines.values_list('variant_id', 'quantity', 'received'):
            total[vid] += max(qty - done, 0)
    return dict(total)


def run_lines(run):
    stops = run.stops.filter(status='a_livrer').select_related('order', 'transfer', 'purchase')
    return add(order_lines_of([s.order for s in stops if s.order_id]), transfer_lines_of([s.transfer for s in stops if s.transfer_id]),
               purchase_lines_of([s.purchase for s in stops if s.purchase_id]))


def current_lines(vehicle):
    """À bord maintenant : chez le commercial qui l'a, sinon dans ses tournées planifiées ou en cours."""
    if vehicle.vendor_id:
        return vendor_lines(vehicle.vendor)
    return add(*[run_lines(r) for r in vehicle.runs.filter(status__in=('planifiee', 'en_cours'))])


# ─── Contrôle ───────────────────────────────────────────────────────────────

def report(vehicle, lines):
    load = measure(lines)
    return vehicle_data(vehicle, load)


def check(vehicle, lines, who=''):
    """Refuse un chargement qui dépasse une capacité du véhicule ; renvoie le rapport sinon."""
    if vehicle is None:
        return None
    data = report(vehicle, lines)
    f = data['fill']
    if f['over']:
        load, limit = data['load'], f['limit']
        label, unit = LABELS[limit]
        cap = {'weight_kg': vehicle.max_weight_kg, 'volume_l': vehicle.max_volume_l, 'units': vehicle.max_units}[limit]
        thousands = lambda x: f"{float(x):,.0f}".replace(',', ' ')
        raise ValidationError({'detail': (
            f"« {vehicle.name} »{f' ({who})' if who else ''} ne peut pas tout porter : {label} {thousands(load[limit])}{unit and ' ' + unit} "
            f"pour {thousands(cap)}{unit and ' ' + unit} ({f['pct']:.0f} %). Retirez des produits, faites deux voyages "
            f"ou prenez un véhicule plus grand.")})
    return data


def check_vendor(vendor, added, user=None):
    """Avant de charger le camion d'un commercial ou de lui confier une commande."""
    vehicle = getattr(vendor, 'fleet_vehicle', None)
    if vehicle is None or vehicle.status != 'actif':
        return None
    return check(vehicle, add(vendor_lines(vendor), added), f"{vendor.first_name} {vendor.last_name}".strip())


def orders_lines(order_ids):
    return order_lines_of(Order.objects.filter(pk__in=order_ids))
