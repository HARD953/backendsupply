"""
Indicateurs de distribution réelle pour un fabricant (document « Information » §3) :
taux de présence, ruptures, absences, couverture par commune, concurrence, tendance,
et liste priorisée des boutiques où agir.

Règle de lecture : les taux sont calculés sur les PDV effectivement contrôlés,
pas sur l'ensemble du marché. La couverture du marché se lit à part (PDV recensés vs contrôlés).
"""
from collections import Counter, defaultdict

from django.db.models import Avg

from api.product_images import make_thumbnail, url_for

from ..models import AvailabilityCheck, TrackedProduct


def audit_kpis(rows):
    from .audit import kpis
    return kpis(rows)

ACTION_BY_STATUS = {
    'rupture': ('reapprovisionner', 'Réapprovisionner', 'Produit habituellement vendu mais absent ce jour'),
    'non_reference': ('prospecter', 'Prospecter / référencer', 'Le produit n\'a jamais été distribué ici'),
}


def latest_checks(checks):
    """Garde le constat le plus récent par couple (PDV, produit)."""
    latest = {}
    for check in checks.order_by('checked_at'):
        latest[(check.point_of_sale_id, check.product_id)] = check
    return list(latest.values())


def rate(part, total):
    return round(100 * part / total, 1) if total else 0.0


def summary(products, outlets, start=None, end=None):
    """
    products : queryset de TrackedProduct suivis ; outlets : PDV du périmètre (déjà filtrés par droits / communes).
    """
    checks = AvailabilityCheck.objects.filter(product__in=products, point_of_sale__in=outlets).exclude(
        visit__review_status='rejete').select_related('point_of_sale', 'product', 'product__brand')
    if start:
        checks = checks.filter(checked_at__date__gte=start)
    if end:
        checks = checks.filter(checked_at__date__lte=end)
    latest = latest_checks(checks)

    recensed = outlets.count()
    controlled_ids = {c.point_of_sale_id for c in latest}
    by_status = Counter(c.status for c in latest)
    outlets_with_product = {c.point_of_sale_id for c in latest if c.status == 'disponible'}
    outlets_rupture = {c.point_of_sale_id for c in latest if c.status == 'rupture'}

    # Par produit
    per_product = []
    for product in products:
        rows = [c for c in latest if c.product_id == product.id]
        prices = [float(c.price_observed) for c in rows if c.price_observed is not None]
        n = len(rows)
        counts = Counter(c.status for c in rows)
        per_product.append({
            'product_id': product.id, 'product': str(product), 'brand': product.brand.name,
            'thumbnail': url_for(make_thumbnail(product.image)),
            'controlled': n,
            'present': counts['disponible'], 'presence_rate': rate(counts['disponible'], n),
            'rupture': counts['rupture'], 'rupture_rate': rate(counts['rupture'], n),
            'never': counts['non_reference'], 'never_rate': rate(counts['non_reference'], n),
            'avg_price': round(sum(prices) / len(prices)) if prices else None,
            'price_drift': audit_kpis(rows)['price_drift'],
            'oos_rate': audit_kpis(rows)['oos_rate'],
            'reference_price': float(product.reference_price) if product.reference_price else None,
        })

    # Par commune
    communes = defaultdict(lambda: {'controlled': set(), 'present': set(), 'rupture': set(), 'never': set()})
    for c in latest:
        bucket = communes[c.point_of_sale.commune or '—']
        bucket['controlled'].add(c.point_of_sale_id)
        key = {'disponible': 'present', 'rupture': 'rupture', 'non_reference': 'never'}[c.status]
        bucket[key].add(c.point_of_sale_id)
    recensed_by_commune = Counter(outlets.values_list('commune', flat=True))
    per_commune = sorted([
        {'commune': name, 'recensed': recensed_by_commune.get(name, 0), 'controlled': len(b['controlled']),
         'presence_rate': rate(len(b['present']), len(b['controlled'])),
         'rupture_rate': rate(len(b['rupture']), len(b['controlled'])),
         'never': len(b['never'])}
        for name, b in communes.items()
    ], key=lambda r: r['presence_rate'])

    # Visibilité des produits présents
    visibility = Counter(c.get_visibility_display() for c in latest if c.status == 'disponible' and c.visibility)

    # Tendance mensuelle (taux de présence parmi les constats du mois)
    monthly = defaultdict(lambda: Counter())
    for c in checks:
        monthly[c.checked_at.strftime('%Y-%m')][c.status] += 1
    trend = [{'month': m, 'presence_rate': rate(cnt['disponible'], sum(cnt.values())),
              'rupture_rate': rate(cnt['rupture'], sum(cnt.values())), 'checks': sum(cnt.values())}
             for m, cnt in sorted(monthly.items())]

    return {
        'scope': {'recensed': recensed, 'controlled': len(controlled_ids),
                  'coverage_rate': rate(len(controlled_ids), recensed), 'checks': len(latest)},
        'kpis': {'outlets_with_product': len(outlets_with_product),
                 'presence_rate': rate(len(outlets_with_product), len(controlled_ids)),
                 'outlets_rupture': len(outlets_rupture),
                 'rupture_rate': rate(len(outlets_rupture), len(controlled_ids)),
                 'statuses': dict(by_status),
                 # Indicateurs du dossier d'audit : DN, OOS (parmi les distributeurs habituels), dérive vs PVC
                 **{k: v for k, v in audit_kpis(latest).items() if k != 'audited'}},
        'per_product': per_product,
        'per_commune': per_commune,
        'visibility': dict(visibility),
        'trend': trend,
        'reading_note': "Taux calculés sur les PDV effectivement contrôlés, pas sur tout le marché.",
    }


def competition(category, outlets, start=None, brands=None):
    """Taux de présence de chaque marque d'une catégorie parmi les PDV contrôlés (brands : marques visibles, None = toutes)."""
    products = TrackedProduct.objects.filter(brand__category__iexact=category, active=True)
    if brands is not None:
        products = products.filter(brand__in=brands)
    checks = AvailabilityCheck.objects.filter(product__in=products, point_of_sale__in=outlets)
    if start:
        checks = checks.filter(checked_at__date__gte=start)
    latest = latest_checks(checks.select_related('product__brand'))
    controlled = {c.point_of_sale_id for c in latest}
    present = defaultdict(set)
    for c in latest:
        if c.status == 'disponible':
            present[c.product.brand].add(c.point_of_sale_id)
    brands = {p.brand for p in products.select_related('brand')}
    return sorted([
        {'brand': b.name, 'is_competitor': b.is_competitor, 'present': len(present[b]),
         'presence_rate': rate(len(present[b]), len(controlled))}
        for b in brands
    ], key=lambda r: -r['presence_rate'])


def action_list(products, outlets, limit=200):
    """Boutiques où agir, par ordre de priorité (LanfiaScore puis potentiel)."""
    latest = latest_checks(AvailabilityCheck.objects.filter(product__in=products, point_of_sale__in=outlets)
                           .select_related('point_of_sale', 'product', 'point_of_sale__lanfia_score'))
    actions = []
    for c in latest:
        pos = c.point_of_sale
        score = getattr(getattr(pos, 'lanfia_score', None), 'score', pos.score_global)
        if c.status in ACTION_BY_STATUS:
            code, label, why = ACTION_BY_STATUS[c.status]
        elif c.visibility in ('reserve', 'aucune'):
            code, label, why = 'visibilite', 'Améliorer la visibilité', 'Présent mais pas visible en rayon'
        else:
            continue
        actions.append({'action': code, 'action_label': label, 'reason': why, 'product': str(c.product),
                        'point_of_sale_id': pos.id, 'merchant_id': pos.merchant_id, 'name': pos.name,
                        'commune': pos.commune, 'quartier': pos.quartier, 'score': score,
                        'checked_at': c.checked_at, 'latitude': pos.latitude, 'longitude': pos.longitude})

    controlled = {c.point_of_sale_id for c in latest}
    for pos in outlets.exclude(id__in=controlled).filter(nature='pdv').order_by('-score_global')[:50]:
        actions.append({'action': 'verifier', 'action_label': 'Vérifier la distribution',
                        'reason': 'PDV recensé jamais contrôlé', 'product': '—', 'point_of_sale_id': pos.id,
                        'merchant_id': pos.merchant_id, 'name': pos.name, 'commune': pos.commune,
                        'quartier': pos.quartier, 'score': pos.score_global, 'checked_at': None,
                        'latitude': pos.latitude, 'longitude': pos.longitude})
    priority = {'reapprovisionner': 0, 'visibilite': 1, 'prospecter': 2, 'verifier': 3}
    actions.sort(key=lambda a: (priority[a['action']], -(a['score'] or 0)))
    return actions[:limit]


def average_price(product, outlets):
    return AvailabilityCheck.objects.filter(product=product, point_of_sale__in=outlets,
                                            price_observed__isnull=False).aggregate(v=Avg('price_observed'))['v']

