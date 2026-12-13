"""
Audit & Visibilité Terrain Continue :
  - contrôle qualité des visites (anti-fraude), calculé à la réception par le serveur ;
  - indicateurs du dossier : Disponibilité Numérique (DN), taux de rupture (OOS), indice de dérive tarifaire ;
  - avancement mensuel d'un plan d'audit, génération des tournées, rapport de restitution.
"""
from collections import Counter, defaultdict
from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from api.models import haversine_m
from api.product_images import make_thumbnail, url_for
from configuration.services import setting

from ..models import AvailabilityCheck, EquipmentCheck, Route, RouteStop, Visit
from .availability import latest_checks
from .targeting import optimize_order

FLAG_LABELS = {
    'hors_perimetre': "Hors du périmètre GPS de la boutique",
    'sans_gps': "Visite sans position GPS",
    'deplacement_incoherent': "Déplacement impossible depuis la visite précédente",
    'horodatage_futur': "Heure du téléphone en avance sur le serveur",
    'photo_facade_manquante': "Photo de façade manquante",
    'synchro_tardive': "Envoyée plus de 48 h après la visite (hors ligne)",
}
# Drapeaux qui imposent une vérification humaine avant de compter la visite dans les indicateurs
BLOCKING = {'hors_perimetre', 'sans_gps', 'deplacement_incoherent', 'horodatage_futur'}


def quality_flags(visit, now=None):
    """Liste des anomalies d'une visite (calculée à la réception, avec l'heure du serveur)."""
    now = now or timezone.now()
    flags = []
    if visit.latitude is None or visit.longitude is None:
        flags.append('sans_gps')
    elif visit.distance_m is not None and not visit.within_geofence:
        flags.append('hors_perimetre')
    if visit.visited_at > now + timedelta(minutes=5):
        flags.append('horodatage_futur')
    elif now - visit.visited_at > timedelta(hours=48):
        flags.append('synchro_tardive')
    if visit.outlet_status == 'ouvert' and not visit.photo:
        flags.append('photo_facade_manquante')

    previous = (Visit.objects.filter(agent=visit.agent_id, visited_at__lt=visit.visited_at,
                                     visited_at__gte=visit.visited_at - timedelta(hours=12),
                                     latitude__isnull=False).exclude(pk=visit.pk).order_by('-visited_at').first()
                if visit.agent_id and visit.latitude is not None else None)
    if previous:
        meters = haversine_m(previous.latitude, previous.longitude, visit.latitude, visit.longitude)
        hours = max((visit.visited_at - previous.visited_at).total_seconds() / 3600, 1 / 3600)
        if meters > 300 and meters / 1000 / hours > setting('max_travel_speed_kmh'):
            flags.append('deplacement_incoherent')
    return flags


def apply_quality(visit):
    flags = quality_flags(visit)
    status = 'a_verifier' if set(flags) & BLOCKING else 'valide'
    Visit.objects.filter(pk=visit.pk).update(flags=flags, review_status=status)
    visit.flags, visit.review_status = flags, status
    return visit


def reviewed_checks(checks):
    """Exclut les constats rattachés à une visite rejetée par le contrôle qualité."""
    return checks.exclude(visit__review_status='rejete')


def rate(part, total):
    return round(100 * part / total, 1) if total else None


def kpis(latest):
    """
    DN  = PDV avec stock / PDV audités × 100
    OOS = PDV en rupture / PDV habituellement distributeurs (disponible + rupture) × 100
    Dérive tarifaire = écart moyen (%) entre prix constaté et prix conseillé (PVC)
    """
    audited = {c.point_of_sale_id for c in latest}
    with_stock = {c.point_of_sale_id for c in latest if c.status == 'disponible'}
    distributors = {c.point_of_sale_id for c in latest if c.status in ('disponible', 'rupture')}
    oos = {c.point_of_sale_id for c in latest if c.status == 'rupture'} - with_stock
    drifts = [float((c.price_observed - c.product.reference_price) / c.product.reference_price * 100)
              for c in latest if c.status == 'disponible' and c.price_observed and c.product.reference_price]
    shares = [c.shelf_share for c in latest if c.shelf_share is not None]
    return {
        'audited': len(audited),
        'numeric_distribution': rate(len(with_stock), len(audited)),
        'oos_rate': rate(len(oos), len(distributors)),
        'price_drift': round(sum(drifts) / len(drifts), 1) if drifts else None,
        'price_observations': len(drifts),
        'shelf_share': round(sum(shares) / len(shares)) if shares else None,
    }


def price_alerts(latest, threshold_pct):
    rows = []
    for c in latest:
        if c.status != 'disponible' or not c.price_observed or not c.product.reference_price:
            continue
        drift = float((c.price_observed - c.product.reference_price) / c.product.reference_price * 100)
        if abs(drift) >= threshold_pct:
            pos = c.point_of_sale
            rows.append({'merchant_id': pos.merchant_id, 'name': pos.name, 'commune': pos.commune, 'quartier': pos.quartier,
                         'product': str(c.product), 'price': c.price_observed, 'reference_price': c.product.reference_price,
                         'drift': round(drift, 1), 'latitude': pos.latitude, 'longitude': pos.longitude})
    return sorted(rows, key=lambda r: -abs(r['drift']))


def month_bounds(day=None):
    day = day or timezone.localdate()
    start = day.replace(day=1)
    end = (start + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    return start, end


def plan_progress(plan, day=None):
    """Avancement du mois : visites prouvées attendues vs réalisées, par auditeur."""
    start, end = month_bounds(day)
    panel = plan.panel.all()
    expected = panel.count() * plan.visits_per_month
    visits = Visit.objects.filter(point_of_sale__in=panel, visited_at__date__range=[start, end]).exclude(review_status='rejete')
    done = visits.filter(Q(audit_plan=plan) | Q(audit_plan__isnull=True))
    per_pos = Counter(done.values_list('point_of_sale_id', flat=True))
    completed = sum(min(n, plan.visits_per_month) for n in per_pos.values())
    to_review = done.filter(review_status='a_verifier').count()
    by_auditor = Counter(done.values_list('agent__username', flat=True))
    return {
        'month': start.strftime('%Y-%m'), 'panel': panel.count(), 'expected_visits': expected,
        'completed_visits': completed, 'completion_rate': rate(completed, expected),
        'outlets_visited': len(per_pos), 'to_review': to_review,
        'by_auditor': [{'auditor': a or '—', 'visits': n} for a, n in by_auditor.most_common()],
        'monthly_budget': plan.monthly_budget,
        'remaining': [pid for pid in panel.values_list('id', flat=True) if per_pos.get(pid, 0) < plan.visits_per_month],
    }


def generate_routes(plan, date, user, max_stops=25):
    """Répartit les boutiques du panel restant à visiter ce mois entre les auditeurs (tournées optimisées)."""
    progress = plan_progress(plan, date)
    remaining = list(plan.panel.filter(id__in=progress['remaining']).only('id', 'latitude', 'longitude', 'name'))
    auditors = list(plan.auditors.all()) or [None]
    # Découpage géographique simple : tri par latitude puis longitude, blocs contigus par auditeur
    remaining.sort(key=lambda p: ((p.latitude or 0), (p.longitude or 0)))
    created = []
    chunk = max(1, min(max_stops, -(-len(remaining) // len(auditors))))
    for i, auditor in enumerate(auditors):
        block = remaining[i * chunk:(i + 1) * chunk]
        if not block:
            continue
        order, legs, total = optimize_order([(p.id, p.latitude, p.longitude) for p in block])
        route = Route.objects.create(name=f"{plan.name} — {date:%d/%m}" + (f" — {auditor.username}" if auditor else ''),
                                     agent=auditor, date=date, purpose='disponibilite', distance_km=total, created_by=user)
        RouteStop.objects.bulk_create([RouteStop(route=route, point_of_sale_id=pid, order=n + 1, leg_km=legs[n])
                                       for n, pid in enumerate(order)])
        created.append(route)
    return created


def executive_report(plan, start=None, end=None):
    """Restitution en comité de direction : DN, ruptures, dérive de prix, boutiques à approvisionner, équipements."""
    panel = plan.panel.all()
    products = plan.products.select_related('brand')
    own = [p for p in products if not p.brand.is_competitor]
    checks = reviewed_checks(AvailabilityCheck.objects.filter(point_of_sale__in=panel, product__in=products))
    if start:
        checks = checks.filter(checked_at__date__gte=start)
    if end:
        checks = checks.filter(checked_at__date__lte=end)
    latest = latest_checks(checks.select_related('point_of_sale', 'product__brand'))
    own_latest = [c for c in latest if c.product in own]

    per_product = []
    for product in products:
        rows = [c for c in latest if c.product_id == product.id]
        per_product.append({'product': str(product), 'brand': product.brand.name, 'competitor': product.brand.is_competitor,
                            'thumbnail': url_for(make_thumbnail(product.image)),
                            **kpis(rows)})

    per_commune = []
    by_commune = defaultdict(list)
    for c in own_latest:
        by_commune[c.point_of_sale.commune or '—'].append(c)
    for commune, rows in sorted(by_commune.items()):
        per_commune.append({'commune': commune, **kpis(rows)})

    # Boutiques non approvisionnées (rupture) et opportunités (jamais référencé), géolocalisées
    statuses = defaultdict(set)
    for c in own_latest:
        statuses[c.point_of_sale_id].add(c.status)
    pos_by_id = {c.point_of_sale_id: c.point_of_sale for c in own_latest}

    def listing(kind):
        return [{'merchant_id': p.merchant_id, 'name': p.name, 'commune': p.commune, 'quartier': p.quartier,
                 'latitude': p.latitude, 'longitude': p.longitude, 'phone': p.phone}
                for pid, p in pos_by_id.items() if kind in statuses[pid] and 'disponible' not in statuses[pid]]

    visits = Visit.objects.filter(point_of_sale__in=panel)
    if start:
        visits = visits.filter(visited_at__date__gte=start)
    if end:
        visits = visits.filter(visited_at__date__lte=end)
    equipment = EquipmentCheck.objects.filter(visit__in=visits.exclude(review_status='rejete'))
    frigos = [e for e in equipment if e.kind == 'frigo']
    return {
        'plan': {'id': plan.id, 'name': plan.name, 'client': plan.client.name, 'formula': plan.get_formula_display(),
                 'panel': panel.count(), 'period': [start, end]},
        'kpis': kpis(own_latest),
        'quality': {'visits': visits.count(), 'validated': visits.filter(review_status='valide').count(),
                    'rejected': visits.filter(review_status='rejete').count(),
                    'to_review': visits.filter(review_status='a_verifier').count(),
                    'with_facade_photo': visits.exclude(photo='').exclude(photo__isnull=True).count()},
        'per_product': per_product,
        'per_commune': per_commune,
        'out_of_stock_outlets': listing('rupture'),
        'never_listed_outlets': listing('non_reference'),
        'price_alerts': price_alerts(own_latest, plan.price_alert_pct)[:100],
        'equipment': {'fridges': len(frigos),
                      'fridges_compliant': sum(1 for e in frigos if e.compliant),
                      'fridges_off': sum(1 for e in frigos if e.state in ('eteint', 'en_panne')),
                      'fridges_diverted': sum(1 for e in frigos if e.foreign_products),
                      'compliance_rate': rate(sum(1 for e in frigos if e.compliant), len(frigos))},
        'photos': [{'merchant_id': v.point_of_sale.merchant_id, 'name': v.point_of_sale.name, 'url': v.photo.url,
                    'at': v.visited_at} for v in visits.exclude(photo='').exclude(photo__isnull=True)
                   .select_related('point_of_sale').order_by('-visited_at')[:12]],
        'generated_at': timezone.now(),
    }


FORMULA_PRESETS = [
    {'formula': 'barometre', 'label': 'Baromètre mensuel', 'panel': 500, 'visits_per_month': 1,
     'cost_per_visit': [1500, 2500], 'budget': [750000, 1250000], 'use': 'Suivi macro de part de marché'},
    {'formula': 'suivi_rapproche', 'label': 'Suivi rapproché', 'panel': 300, 'visits_per_month': 2,
     'cost_per_visit': [1200, 1800], 'budget': [720000, 1080000], 'use': 'Prévention des ruptures hebdomadaires'},
    {'formula': 'commando', 'label': 'Mission commando', 'panel': 1000, 'visits_per_month': 1,
     'flat_fee': [2500000, 3500000], 'use': 'Lancement de produit ou crise de distribution (10 jours ouvrés)'},
    {'formula': 'pilote', 'label': 'Pilote 3 semaines', 'panel': 150, 'visits_per_month': 1,
     'flat_fee': [0, 0], 'use': "Proof of Concept : 3 SKU phares + 2 concurrents, 3 auditeurs, restitution en comité"},
]
