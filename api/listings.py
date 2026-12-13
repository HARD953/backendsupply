"""
Listes paginées et indicateurs calculés en base pour le dashboard (le navigateur ne charge plus tout).

    commandes          GET /orders/?page=&page_size=&search=&status=&period=today|week|month&ordering=-date
                       GET /orders/overview/
    points de vente    GET /points-of-vente/?page=&…filtres…&sort=recent|name|score|digital|registration
                       GET /points-of-vente/overview/?district=      GET /points-of-vente/map/?…filtres…
    mouvements         GET /stock-movements/?page=&page_size=
    commerciaux        GET /mobile-vendors/sales-overview/?point_of_sale=

Sans `page`, chaque liste garde son ancien format (tableau complet) pour les applications et les autres écrans.
Le périmètre reste celui des vues (api.scoping.points_of_sale_for) : ce module ne fait que filtrer et compter.
"""
from datetime import timedelta

from django.db.models import Case, CharField, Count, DecimalField, F, IntegerField, Q, Sum, Value, When
from django.db.models.functions import Cast, Coalesce
from django.utils import timezone
from django.utils.dateparse import parse_date

MONEY = DecimalField(max_digits=15, decimal_places=2)


def int_param(params, name, default, low, high):
    try:
        return max(low, min(high, int(params.get(name, default))))
    except (TypeError, ValueError):
        return default


def paginate(params, items, serialize):
    """?page=&page_size= (20 par défaut, 200 au plus) : {count, page, page_size, results}."""
    size = int_param(params, 'page_size', 20, 1, 200)
    page = int_param(params, 'page', 1, 1, 100000)
    count = items.count()
    rows = list(items[(page - 1) * size: page * size])
    return {'count': count, 'page': page, 'page_size': size, 'results': serialize(rows)}


def wants_page(params):
    return 'page' in params


# ─── Commandes ─────────────────────────────────────────────────────────────────

ORDER_STATUSES = ('pending', 'confirmed', 'shipped', 'delivered', 'cancelled')
ORDER_ORDERINGS = {'date': ('date', 'id'), '-date': ('-date', '-id'), 'total': ('total', 'id'), '-total': ('-total', '-id')}


def filter_orders(qs, params, today=None):
    """Recherche (n° de commande ou point de vente), statut, période de la date de commande."""
    today = today or timezone.localdate()
    search = (params.get('search') or '').strip()
    if search:
        # Point de vente de la commande, ou de l'un de ses articles (les articles peuvent venir d'un autre dépôt).
        q = (Q(point_of_sale__name__icontains=search)
             | Q(items__product_variant__product__point_of_sale__name__icontains=search))
        digits = search.lower().removeprefix('cmd-').strip()
        if digits.isdigit():
            q |= Q(id_text__contains=digits)
        matching = qs.annotate(id_text=Cast('id', CharField())).filter(q).values('pk')
        qs = qs.filter(pk__in=matching)
    if params.get('status') in ORDER_STATUSES:
        qs = qs.filter(status=params['status'])
    period = params.get('period')
    if period == 'today':
        qs = qs.filter(date=today)
    elif period == 'week':
        qs = qs.filter(date__gte=today - timedelta(days=7))
    elif period == 'month':
        qs = qs.filter(date__year=today.year, date__month=today.month)
    return qs.order_by(*ORDER_ORDERINGS.get(params.get('ordering'), ORDER_ORDERINGS['-date']))


def orders_overview(qs, today=None):
    """Indicateurs du module Commandes sur toutes les commandes du périmètre."""
    today = today or timezone.localdate()
    stats = qs.order_by().aggregate(
        orders=Count('id'),
        month=Count('id', filter=Q(date__year=today.year, date__month=today.month)),
        pending=Count('id', filter=Q(status='pending')),
        stale_pending=Count('id', filter=Q(status='pending', date__lt=today - timedelta(days=7))),
        delivered=Count('id', filter=Q(status='delivered')),
        revenue=Coalesce(Sum('total', filter=~Q(status='cancelled')), Value(0, output_field=MONEY)),
    )
    stats['total'] = stats.pop('orders')  # « total » est aussi le nom du champ montant : alias distinct en base
    return stats


# ─── Points de vente ───────────────────────────────────────────────────────────

OPERATORS = ('orange', 'mtn', 'moov', 'wave')
NATURES = ('distributeur_principal', 'distributeur_secondaire', 'pdv')
MIN_PHOTOS = 4


def with_digitalisation(qs):
    """digit = 25 points par opérateur de paiement mobile présent (même règle que le formulaire)."""
    if 'digit' in qs.query.annotations:
        return qs
    parts = [Case(When(**{op: True}, then=Value(25)), default=Value(0), output_field=IntegerField()) for op in OPERATORS]
    return qs.annotate(digit=parts[0] + parts[1] + parts[2] + parts[3])


def _date_range(qs, field, start, end):
    start, end = parse_date(start or '') if start else None, parse_date(end or '') if end else None
    if field == 'created_at':
        if start:
            qs = qs.filter(created_at__date__gte=start)
        if end:
            qs = qs.filter(created_at__date__lte=end)
        return qs
    if start:
        qs = qs.filter(**{f'{field}__gte': start})
    if end:
        qs = qs.filter(**{f'{field}__lte': end})
    return qs


def filter_kind(qs, kind):
    """Vues séparées du dashboard : réseau (distributeurs), boutiques, pushcarts."""
    if kind == 'distributeurs':
        return qs.exclude(nature='pdv')
    if kind == 'boutiques':
        return qs.filter(nature='pdv').exclude(type='pushcart')
    if kind == 'pushcarts':
        return qs.filter(type='pushcart')
    return qs


def filter_points(qs, params):
    """
    Filtres de l'écran Distributeurs qui s'ajoutent à ceux de la vue (commune, district, type, statut, search…) :
    nature, opérateur actif, digitalisation minimale, qualité de fiche, marque exacte, dates d'inscription et de création.
    `qs` doit déjà porter photos_count_annotated.
    """
    if params.get('nature') in NATURES:
        qs = qs.filter(nature=params['nature'])
    qs = filter_kind(qs, params.get('kind'))
    if params.get('establishment'):
        qs = qs.filter(establishment_id=params['establishment'])
    if params.get('parent'):
        qs = qs.filter(parent_id=params['parent'])
    if params.get('operator') in OPERATORS:
        qs = qs.filter(**{params['operator']: True})
    if params.get('marque'):
        qs = qs.filter(marque_brander=params['marque'])
    digit_min = int_param(params, 'digit_min', 0, 0, 100)
    if digit_min:
        qs = with_digitalisation(qs).filter(digit__gte=digit_min)
    quality = params.get('quality')
    if quality == 'gps':
        qs = qs.filter(gps_valid=False)
    elif quality == 'fiche':
        qs = qs.filter(fiche_complete=False)
    elif quality == 'photos':
        qs = qs.filter(photos_count_annotated__lt=MIN_PHOTOS)
    qs = _date_range(qs, 'registration_date', params.get('reg_from'), params.get('reg_to'))
    qs = _date_range(qs, 'created_at', params.get('cre_from'), params.get('cre_to'))
    return qs


POINT_SORTS = {
    'recent': (F('created_at').desc(nulls_last=True), '-id'),
    'name': ('name', 'id'),
    'score': ('-score_global', '-id'),
    'digital': ('-digit', '-id'),
    'registration': (F('registration_date').desc(nulls_last=True), '-id'),
}


def order_points(qs, sort):
    sort = sort if sort in POINT_SORTS else 'recent'
    if sort == 'digital':
        qs = with_digitalisation(qs)
    return qs.order_by(*POINT_SORTS[sort])


def points_overview(qs, district=''):
    """Indicateurs du réseau, compteurs par nature et par opérateur, valeurs des listes de filtres."""
    qs = qs.order_by()
    stats = qs.aggregate(
        total=Count('id'), actifs=Count('id', filter=Q(status='actif')), gps=Count('id', filter=Q(gps_valid=True)),
        elig=Count('id', filter=Q(eligibilite_branding=True)), brandes=Count('id', filter=Q(brander=True)),
        score_sum=Coalesce(Sum('score_global'), 0), premium=Count('id', filter=Q(score_global__gte=80)),
        **{f'op_{op}': Count('id', filter=Q(**{op: True})) for op in OPERATORS},
        **{f'nature_{n}': Count('id', filter=Q(nature=n)) for n in NATURES},
    )
    total = stats['total']
    communes = qs.filter(district=district) if district else qs
    return {
        'total': total, 'actifs': stats['actifs'], 'gps': stats['gps'], 'elig': stats['elig'],
        'brandes': stats['brandes'], 'premium': stats['premium'],
        'score': round(stats['score_sum'] / total) if total else 0,
        'operators': {op: stats[f'op_{op}'] for op in OPERATORS},
        'natures': {'all': total, **{n: stats[f'nature_{n}'] for n in NATURES}},
        'districts': sorted(set(qs.exclude(district='').exclude(district__isnull=True)
                                .values_list('district', flat=True))),
        'communes': sorted(set(communes.exclude(commune='').exclude(commune__isnull=True)
                               .values_list('commune', flat=True))),
        'marques': sorted(set(qs.filter(brander=True).exclude(marque_brander='').exclude(marque_brander__isnull=True)
                              .values_list('marque_brander', flat=True))),
    }


def geolocated(qs):
    return qs.exclude(latitude__isnull=True).exclude(longitude__isnull=True).exclude(latitude=0).exclude(longitude=0)


# ─── Commerciaux : ventes POS et achats Pushcart ───────────────────────────────

def vendors_sales_overview(vendors):
    """Totaux des ventes POS et des achats Pushcart des commerciaux donnés (une requête par canal)."""
    from .models import Purchase, SalePOS
    sales = SalePOS.objects.filter(vendor__in=vendors).aggregate(
        count=Count('id'), quantity=Coalesce(Sum('quantity'), 0),
        amount=Coalesce(Sum('total_amount'), Value(0, output_field=MONEY)))
    purchases = Purchase.objects.filter(vendor__in=vendors).aggregate(
        count=Count('id'), amount=Coalesce(Sum('amount'), Value(0, output_field=MONEY)))
    return {'pos': sales, 'pushcart': purchases}
