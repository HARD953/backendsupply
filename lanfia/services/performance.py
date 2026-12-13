"""
Indicateurs commerciaux (vente aux points de vente) et suivi des objectifs.

Vente aux points de vente (« sell-in détail ») sur une période :
  - commandes des PDV/pushcarts à un distributeur du périmètre (hors annulées) ;
  - ventes directes des commerciaux du périmètre (aux boutiques et aux clients pushcart), SAUF celles qui livrent
    une commande déjà comptée (dotation liée à une commande) : pas de double compte.

Indicateurs :
  ca, volume                 chiffre d'affaires et unités vendues aux points de vente
  points_actifs              points de vente servis sur la période (commande ou vente, livraison comprise)
  couverture                 points_actifs / univers (points de vente actifs du périmètre) × 100
  nouveaux_pdv               points servis sur la période et jamais servis avant
  transactions               commandes + tickets de vente (commercial × client × jour)
  panier_moyen               ca / transactions
  references_par_commande    nombre moyen de produits différents par transaction
  visites, frequence_visite  visites terrain ; visites par point visité
  transformation             % des visites suivies d'une commande ou d'une vente le jour même au même point
  distribution_numerique     % des points contrôlés où au moins un produit suivi est en rayon
  distribution_ponderee      même chose, pondérée par le poids commercial des points (CA des 90 derniers jours)
"""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Q, Sum

from api.models import MobileVendor, Order, OrderItem, PointOfSale, ProductVariant, Sale, SalePOS

ACTIVE_ORDER = ~Q(status='cancelled')


def month_bounds(month):
    start = month.replace(day=1)
    end = (start + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    return start, end


def pct(part, whole):
    return round(float(part) * 100 / float(whole), 1) if whole else None


def product_variant_ids(product):
    """Variantes d'un produit, y compris ses déclinaisons chez les distributeurs et boutiques (transferts, achats)."""
    ids = set(ProductVariant.objects.filter(product=product).values_list('id', flat=True))
    frontier = set(ids)
    for _ in range(4):
        frontier = set(ProductVariant.objects.filter(source_variant_id__in=frontier).values_list('id', flat=True)) - ids
        if not frontier:
            break
        ids |= frontier
    return ids


class Scope:
    """
    Périmètre d'un calcul : distributeurs vendeurs (None = tous), commerciaux (None = tous), univers de points de
    vente, comptes dont les commandes passées comptent (commandes saisies par un commercial pour une boutique).
    """

    def __init__(self, distributor_ids=None, vendor_ids=None, universe=None, placer_user_ids=None, product=None):
        self.distributor_ids = None if distributor_ids is None else list(distributor_ids)
        self.vendor_ids = None if vendor_ids is None else list(vendor_ids)
        self.universe = universe if universe is not None else PointOfSale.objects.filter(nature='pdv')
        self.placer_user_ids = placer_user_ids
        self.variant_ids = product_variant_ids(product) if product is not None else None

    # ── Ensembles de base ──────────────────────────────────────────────
    def orders(self, start, end):
        qs = Order.objects.filter(ACTIVE_ORDER, buyer_pos__nature='pdv', date__gte=start, date__lte=end)
        if self.placer_user_ids is not None:
            qs = qs.filter(customer__user_id__in=self.placer_user_ids)
        elif self.distributor_ids is not None:
            qs = qs.filter(point_of_sale_id__in=self.distributor_ids)
        if self.variant_ids is not None:
            qs = qs.filter(items__product_variant_id__in=self.variant_ids).distinct()
        return qs

    def _sales(self, model, start, end):
        qs = model.objects.filter(created_at__date__gte=start, created_at__date__lte=end)
        if self.vendor_ids is not None:
            qs = qs.filter(vendor_id__in=self.vendor_ids)
        elif self.distributor_ids is not None:
            qs = qs.filter(vendor__point_of_sale_id__in=self.distributor_ids)
        if self.variant_ids is not None:
            qs = qs.filter(product_variant_id__in=self.variant_ids)
        return qs

    def shop_sales(self, start, end):
        return self._sales(SalePOS, start, end)

    def cart_sales(self, start, end):
        return self._sales(Sale, start, end)

    def visits(self, start, end):
        from ..models import Visit
        qs = Visit.objects.filter(visited_at__date__gte=start, visited_at__date__lte=end)
        if self.vendor_ids is not None:
            users = MobileVendor.objects.filter(id__in=self.vendor_ids, user__isnull=False).values('user_id')
            return qs.filter(agent_id__in=users)
        return qs.filter(point_of_sale__in=self.universe)

    # ── Montants et volumes ────────────────────────────────────────────
    def bare_orders(self, orders):
        """Commandes enregistrées sans détail de produits (anciennes saisies, imports) : comptées pour leur total."""
        if self.variant_ids is not None:
            return orders.none()
        return orders.filter(items__isnull=True)

    def order_lines(self, orders):
        items = OrderItem.objects.filter(order__in=orders)
        if self.variant_ids is not None:
            items = items.filter(product_variant_id__in=self.variant_ids)
        return items

    def served_points(self, start, end):
        """Points de vente servis : acheteurs des commandes, clients des ventes directes (livraisons comprises)."""
        ids = set(self.orders(start, end).values_list('buyer_pos_id', flat=True))
        ids |= set(self.shop_sales(start, end).values_list('customer_id', flat=True))
        ids |= set(self.cart_sales(start, end).exclude(customer__merchant__isnull=True)
                   .values_list('customer__merchant_id', flat=True))
        ids.discard(None)
        return ids


def compute(scope, start, end):
    orders = scope.orders(start, end)
    lines = scope.order_lines(orders)
    shop = scope.shop_sales(start, end)
    free_shop = shop.filter(vendor_activity__related_order__isnull=True)  # hors livraisons de commandes déjà comptées
    cart = scope.cart_sales(start, end)

    bare = scope.bare_orders(orders)
    ca = (lines.aggregate(v=Sum('total'))['v'] or Decimal('0')) + \
         (bare.aggregate(v=Sum('total'))['v'] or Decimal('0')) + \
         (free_shop.aggregate(v=Sum('total_amount'))['v'] or Decimal('0')) + \
         (cart.aggregate(v=Sum('total_amount'))['v'] or Decimal('0'))
    volume = (lines.aggregate(v=Sum('quantity'))['v'] or 0) + (free_shop.aggregate(v=Sum('quantity'))['v'] or 0) + \
             (cart.aggregate(v=Sum('quantity'))['v'] or 0)

    # Transactions : chaque commande, et chaque ticket (commercial × client × jour) de vente directe
    tickets = defaultdict(set)
    for vendor, customer, day, variant in free_shop.values_list('vendor_id', 'customer_id', 'created_at__date', 'product_variant_id'):
        tickets[('pdv', vendor, customer, day)].add(variant)
    for vendor, customer, day, variant in cart.values_list('vendor_id', 'customer_id', 'created_at__date', 'product_variant_id'):
        tickets[('cart', vendor, customer, day)].add(variant)
    refs = [len(v) for v in tickets.values()]
    per_order = defaultdict(set)
    for order_id, variant in lines.values_list('order_id', 'product_variant_id'):
        per_order[order_id].add(variant)
    refs += [len(v) for v in per_order.values()]
    transactions = len(per_order) + len(tickets) + bare.count()

    served = scope.served_points(start, end)
    before = Scope.served_points(scope, date(2000, 1, 1), start - timedelta(days=1)) if served else set()
    universe_ids = set(scope.universe.filter(merged_into__isnull=True).exclude(status='suspendu').values_list('id', flat=True))
    active_in_universe = served & universe_ids if universe_ids else served

    # Visites et transformation (commande ou vente le jour même au même point)
    visits = list(scope.visits(start, end).values_list('point_of_sale_id', 'visited_at__date'))
    converted_days = set(orders.values_list('buyer_pos_id', 'date'))
    converted_days |= set(shop.values_list('customer_id', 'created_at__date'))
    converted = sum(1 for v in visits if v in converted_days)
    visited_points = {p for p, _ in visits}

    return {
        'ca': ca, 'volume': volume,
        'points_actifs': len(served), 'univers': len(universe_ids),
        'couverture': pct(len(active_in_universe), len(universe_ids)),
        'nouveaux_pdv': len(served - before),
        'transactions': transactions,
        'panier_moyen': (ca / transactions).quantize(Decimal('1')) if transactions else None,
        'references_par_commande': round(sum(refs) / len(refs), 1) if refs else None,
        'visites': len(visits),
        'frequence_visite': round(len(visits) / len(visited_points), 1) if visited_points else None,
        'transformation': pct(converted, len(visits)),
        **distribution(scope, start, end),
    }


def distribution(scope, start, end):
    """Distribution numérique et pondérée à partir des derniers contrôles de présence en rayon de la période."""
    from ..models import AvailabilityCheck
    checks = AvailabilityCheck.objects.filter(point_of_sale__in=scope.universe, checked_at__date__gte=start,
                                              checked_at__date__lte=end).order_by('point_of_sale_id', 'product_id', '-checked_at')
    latest = {}
    for c in checks.values('point_of_sale_id', 'product_id', 'status'):
        latest.setdefault((c['point_of_sale_id'], c['product_id']), c['status'])
    audited = {p for p, _ in latest}
    with_stock = {p for (p, _), s in latest.items() if s == 'disponible'}
    if not audited:
        return {'distribution_numerique': None, 'distribution_ponderee': None, 'points_controles': 0}
    # Poids commercial : CA des 90 derniers jours chez nous, à défaut le CA mensuel déclaré, à défaut 1
    since = end - timedelta(days=90)
    weights = defaultdict(Decimal)
    for pos_id, total in Order.objects.filter(ACTIVE_ORDER, buyer_pos_id__in=audited, date__gte=since, date__lte=end) \
            .values_list('buyer_pos_id', 'total'):
        weights[pos_id] += total or 0
    for pos_id, total in SalePOS.objects.filter(customer_id__in=audited, created_at__date__gte=since,
                                                created_at__date__lte=end).values_list('customer_id', 'total_amount'):
        weights[pos_id] += total or 0
    declared = dict(PointOfSale.objects.filter(id__in=audited).values_list('id', 'monthly_turnover'))
    weight = {p: (weights[p] or Decimal(declared.get(p) or 0) or Decimal('1')) for p in audited}
    total_w = sum(weight.values())
    return {
        'distribution_numerique': pct(len(with_stock), len(audited)),
        'distribution_ponderee': pct(sum(weight[p] for p in with_stock), total_w),
        'points_controles': len(audited),
    }


def with_trend(scope, start, end):
    """Indicateurs de la période et évolution (%) par rapport à la période précédente de même durée."""
    current = compute(scope, start, end)
    days = (end - start).days + 1
    previous = compute(scope, start - timedelta(days=days), start - timedelta(days=1))
    trend = {}
    for key, value in current.items():
        old = previous.get(key)
        if isinstance(value, (int, float, Decimal)) and isinstance(old, (int, float, Decimal)) and old:
            trend[key] = round(float(value - old) * 100 / float(old), 1)
    return {'current': current, 'previous': previous, 'trend': trend}


# ── Objectifs ──────────────────────────────────────────────────────────────

def scope_of_target(target):
    """Périmètre de calcul d'un objectif (commercial, distributeur ou établissement)."""
    from api.models import PointOfSale as POS
    if target.vendor_id:
        # Commercial : ses ventes directes + les commandes qu'il a saisies pour ses boutiques
        vendor = target.vendor
        universe = POS.objects.filter(nature='pdv', commune__in=vendor.zones or [])
        return Scope(vendor_ids=[vendor.id], placer_user_ids=[vendor.user_id] if vendor.user_id else [],
                     universe=universe, product=target.product)
    if target.distributor_id:
        dists = [target.distributor_id]
    else:
        dists = list(POS.objects.filter(establishment=target.establishment,
                                        nature__in=('distributeur_principal', 'distributeur_secondaire'))
                     .values_list('id', flat=True))
    team = list(MobileVendor.objects.filter(point_of_sale_id__in=dists).values_list('id', flat=True))
    communes = set(POS.objects.filter(id__in=dists).values_list('commune', flat=True))
    for zones in MobileVendor.objects.filter(id__in=team).values_list('zones', flat=True):
        communes |= set(zones or [])
    universe = POS.objects.filter(nature='pdv', commune__in=communes)
    return Scope(distributor_ids=dists, vendor_ids=None, universe=universe, product=target.product)


def target_progress(target, today=None):
    """Réalisé, % atteint et projection fin de mois au rythme actuel."""
    today = today or date.today()
    start, end = month_bounds(target.month)
    values = compute(scope_of_target(target), start, end)
    done = values.get(target.metric) or 0
    goal = target.value or 0
    elapsed = max(1, min((today - start).days + 1, (end - start).days + 1)) if today >= start else 0
    total_days = (end - start).days + 1
    projection = None
    if target.metric not in ('couverture',) and elapsed and today <= end:
        projection = round(float(done) * total_days / elapsed, 1)
    elif today > end:
        projection = float(done)
    return {
        'done': float(done), 'goal': float(goal), 'percent': pct(done, goal),
        'projection': projection, 'projection_percent': pct(projection, goal) if projection is not None else None,
        'month_progress': pct(elapsed, total_days),
    }
