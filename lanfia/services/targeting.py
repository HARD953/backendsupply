"""
Lanfia Target / White Space / Route :
sélection de PDV par critères, zones à potentiel non couvertes, et ordre de visite optimisé.
"""
from collections import Counter, defaultdict
from datetime import timedelta

from django.utils import timezone

from api.models import Quartier, haversine_m

from ..models import AvailabilityCheck
from .availability import latest_checks

OPERATORS = ('moov', 'orange', 'mtn', 'wave')


def apply_criteria(queryset, criteria):
    """
    Critères acceptés (tous optionnels) :
      communes[], quartiers[], types[], natures[], potentiels[], statuses[], min_score, min_lanfia_score,
      eligibilite (branding|activation|exclusivite), brander (true/false), operators[],
      min_digitalisation, verified_within_days, consent_only, product_id + availability
      (disponible|rupture|non_reference|jamais_controle).
    """
    c = criteria or {}
    qs = queryset.filter(merged_into__isnull=True)
    if not c.get('statuses'):
        qs = qs.exclude(status='suspendu')

    for key, field in (('communes', 'commune__in'), ('quartiers', 'quartier__in'), ('types', 'type__in'),
                       ('natures', 'nature__in'), ('potentiels', 'potentiel__in'), ('statuses', 'status__in')):
        if c.get(key):
            qs = qs.filter(**{field: c[key]})
    if c.get('min_score') not in (None, ''):
        qs = qs.filter(score_global__gte=int(c['min_score']))
    if c.get('min_lanfia_score') not in (None, ''):
        qs = qs.filter(lanfia_score__score__gte=int(c['min_lanfia_score']))
    if c.get('eligibilite') in ('branding', 'activation', 'exclusivite'):
        qs = qs.filter(**{f"eligibilite_{c['eligibilite']}": True})
    if c.get('brander') in (True, False, 'true', 'false'):
        qs = qs.filter(brander=c['brander'] in (True, 'true'))
    for op in c.get('operators') or []:
        if op in OPERATORS:
            qs = qs.filter(**{op: True})
    if c.get('min_digitalisation') not in (None, ''):
        qs = qs.filter(digitalisation__gte=int(c['min_digitalisation']))
    if c.get('verified_within_days') not in (None, ''):
        qs = qs.filter(last_verified_at__gte=timezone.now() - timedelta(days=int(c['verified_within_days'])))
    if c.get('consent_only'):
        qs = qs.filter(consent_data_sharing=True)

    if c.get('product_id') and c.get('availability'):
        checks = latest_checks(AvailabilityCheck.objects.filter(product_id=c['product_id'], point_of_sale__in=qs))
        if c['availability'] == 'jamais_controle':
            qs = qs.exclude(id__in={ch.point_of_sale_id for ch in checks})
        else:
            qs = qs.filter(id__in={ch.point_of_sale_id for ch in checks if ch.status == c['availability']})
    return qs.distinct()


def white_space(outlets, products=None):
    """
    Par commune et quartier : PDV recensés, potentiel, présence de la marque (si produits fournis).
    Une zone est « blanche » quand elle a du potentiel recensé mais peu ou pas de présence.
    Les quartiers du référentiel sans aucun PDV recensé sont signalés comme zones à recenser.
    """
    zones = defaultdict(lambda: {'recensed': 0, 'high_potential': 0, 'score_sum': 0, 'controlled': set(), 'present': set()})
    for pos in outlets.only('id', 'commune', 'quartier', 'score_global', 'potentiel'):
        z = zones[(pos.commune or '—', pos.quartier or '—')]
        z['recensed'] += 1
        z['score_sum'] += pos.score_global
        z['high_potential'] += pos.potentiel in ('fort_potentiel', 'premium')

    if products is not None:
        for c in latest_checks(AvailabilityCheck.objects.filter(product__in=products, point_of_sale__in=outlets)
                               .select_related('point_of_sale')):
            z = zones[(c.point_of_sale.commune or '—', c.point_of_sale.quartier or '—')]
            z['controlled'].add(c.point_of_sale_id)
            if c.status == 'disponible':
                z['present'].add(c.point_of_sale_id)

    rows = []
    for (commune, quartier), z in zones.items():
        avg = round(z['score_sum'] / z['recensed']) if z['recensed'] else 0
        presence = round(100 * len(z['present']) / len(z['controlled']), 1) if z['controlled'] else None
        # Potentiel élevé + faible présence => priorité forte
        gap = (100 - presence) if presence is not None else 70
        priority = round(avg * 0.5 + min(z['high_potential'] * 5, 25) + gap * 0.25)
        rows.append({'commune': commune, 'quartier': quartier, 'recensed': z['recensed'],
                     'high_potential': z['high_potential'], 'avg_score': avg, 'controlled': len(z['controlled']),
                     'present': len(z['present']), 'presence_rate': presence, 'priority': priority})
    rows.sort(key=lambda r: -r['priority'])

    covered = Counter((r['commune'].upper(), r['quartier'].upper()) for r in rows)
    communes = {r['commune'].upper() for r in rows}
    to_census = [
        {'commune': q.ville.nom, 'quartier': q.nom}
        for q in Quartier.objects.select_related('ville').filter(ville__nom__in=communes)
        if (q.ville.nom.upper(), q.nom.upper()) not in covered
    ]
    return {'zones': rows, 'zones_to_census': to_census[:200]}


def optimize_order(points, start=None):
    """
    Ordre de visite court : plus proche voisin puis amélioration 2-opt.
    points : liste de (id, lat, lng). Retourne (ids ordonnés, distances de chaque étape en km, total km).
    """
    pts = [p for p in points if p[1] is not None and p[2] is not None]
    missing = [p[0] for p in points if p[1] is None or p[2] is None]
    if not pts:
        return missing, [0.0] * len(missing), 0.0

    def dist(a, b):
        return haversine_m(a[1], a[2], b[1], b[2]) / 1000

    remaining = pts[:]
    current = start if start else remaining[0]
    if not start:
        remaining.pop(0)
    path = [] if start else [current]
    while remaining:
        nxt = min(remaining, key=lambda p: dist(current, p))
        remaining.remove(nxt)
        path.append(nxt)
        current = nxt

    origin = [start] if start else []

    def total(seq):
        full = origin + seq
        return sum(dist(full[i], full[i + 1]) for i in range(len(full) - 1))

    improved = True
    while improved and len(path) > 3:
        improved = False
        for i in range(0, len(path) - 2):
            for j in range(i + 2, len(path)):
                candidate = path[:i + 1] + path[i + 1:j + 1][::-1] + path[j + 1:]
                if total(candidate) + 1e-9 < total(path):
                    path, improved = candidate, True

    legs, prev = [], start
    for p in path:
        legs.append(round(dist(prev, p), 2) if prev else 0.0)
        prev = p
    return [p[0] for p in path] + missing, legs + [0.0] * len(missing), round(sum(legs), 2)

