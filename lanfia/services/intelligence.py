"""
Intelligence : santé du Merchant Graph, agents de recommandation et tableau de pilotage.
Les « agents » sont des moteurs de règles explicables sur les données réelles (pas de boîte noire) :
chacun produit une métrique et une liste d'actions concrètes.
"""
from datetime import timedelta
from decimal import Decimal
from statistics import median

from django.db.models import Q, Sum
from django.utils import timezone

from api.models import Mission, Order

from ..models import (AvailabilityCheck, ComplianceDossier, DuplicateCandidate, FinancingDossier, LanfiaScore,
                      Mandate, MerchantEvent, Payment, Visit)
from .availability import latest_checks
from .flows import orders_of, orders_of_many

from configuration.services import freshness_days

VERIFIABLE_EVENTS = ('commande', 'paiement', 'activation', 'visite', 'disponibilite', 'mise_a_jour')


def _status(value, good, watch, higher_is_better=True):
    if value is None:
        return 'watch'
    if higher_is_better:
        return 'good' if value >= good else 'watch' if value >= watch else 'critical'
    return 'good' if value <= good else 'watch' if value <= watch else 'critical'


def _pct(part, total):
    return round(100 * part / total, 1) if total else None


def active_outlets(outlets):
    return outlets.filter(merged_into__isnull=True).exclude(status='suspendu')


def graph_health(outlets):
    now = timezone.now()
    active = active_outlets(outlets)
    total = active.count()

    fresh = _pct(active.filter(last_verified_at__gte=now - timedelta(days=freshness_days())).count(), total)

    distances = list(Visit.objects.filter(point_of_sale__in=active, distance_m__isnull=False,
                                          visited_at__gte=now - timedelta(days=90)).values_list('distance_m', flat=True))
    if distances:
        geo_value, geo = f"{round(median(distances))} m (médiane des visites)", _status(median(distances), 20, 50, False)
    else:
        gps_ok = _pct(active.filter(gps_valid=True).count(), total)
        geo_value, geo = (f"{gps_ok} % de GPS valides" if gps_ok is not None else "—"), _status(gps_ok, 95, 80)

    pending = DuplicateCandidate.objects.filter(status='a_verifier', pos_a__in=active).count()
    per_thousand = round(1000 * pending / total, 1) if total else None

    missions = Mission.objects.filter(point_of_sale__in=active, status__in=['soumise', 'validee'])
    proved = missions.filter(proofs__within_geofence=True).distinct().count()
    proof = _pct(proved, missions.count())

    return {
        'freshness': {'label': 'Fraîcheur des fiches', 'value': f"{fresh} %" if fresh is not None else "—",
                      'target': 'Cible : > 80 % vérifiées < 90 j', 'status': _status(fresh, 80, 50)},
        'geo_accuracy': {'label': 'Géoprécision', 'value': geo_value, 'target': 'Cible : < 20 m en zone urbaine',
                         'status': geo},
        'duplicates': {'label': 'Déduplication',
                       'value': f"{per_thousand} / 1000 fiches" if per_thousand is not None else "—",
                       'target': 'Cible : < 5 doublons / 1000 fiches', 'status': _status(per_thousand, 5, 15, False)},
        'proof_rate': {'label': "Preuve d'exécution", 'value': f"{proof} %" if proof is not None else "Aucune mission",
                       'target': 'Cible : > 95 % des missions', 'status': _status(proof, 95, 80)},
    }


# ── Agents ──────────────────────────────────────────────────────────────────

def scout(outlets):
    now = timezone.now()
    active = active_outlets(outlets)
    items = []
    for pos in active.filter(Q(gps_valid=False) | Q(fiche_complete=False) |
                             Q(last_verified_at__lt=now - timedelta(days=freshness_days())) |
                             Q(last_verified_at__isnull=True))[:200]:
        issues = []
        if not pos.gps_valid:
            issues.append('GPS invalide')
        if not pos.fiche_complete:
            issues.append('fiche incomplète')
        if not pos.last_verified_at or pos.last_verified_at < now - timedelta(days=freshness_days()):
            issues.append(f'non vérifiée depuis plus de {freshness_days()} j')
        items.append({'point_of_sale_id': pos.id, 'merchant_id': pos.merchant_id, 'name': pos.name,
                      'commune': pos.commune, 'action': 'Vérifier sur le terrain', 'detail': ', '.join(issues)})
    dups = DuplicateCandidate.objects.filter(status='a_verifier', pos_a__in=active).count()
    if dups:
        items.insert(0, {'point_of_sale_id': None, 'merchant_id': None, 'name': f"{dups} doublon(s) suspecté(s)",
                         'commune': '', 'action': 'Arbitrer dans Fiabilité des fiches', 'detail': 'Proximité GPS / nom / téléphone'})
    return {'metric_label': 'Fiches à corriger', 'metric_value': str(len(items)), 'items': items}


def territory(outlets):
    from .targeting import white_space

    zones = white_space(active_outlets(outlets))['zones'][:15]
    items = [{'point_of_sale_id': None, 'merchant_id': None, 'name': f"{z['quartier']} ({z['commune']})",
              'commune': z['commune'], 'action': 'Prioriser la prospection',
              'detail': f"{z['recensed']} PDV recensés, score moyen {z['avg_score']}, "
                        + (f"présence {z['presence_rate']} %" if z['presence_rate'] is not None else "présence non contrôlée")}
             for z in zones]
    best = (active_outlets(outlets).filter(lanfia_score__isnull=False)
            .exclude(id__in=Order.objects.values('point_of_sale_id')).exclude(id__in=Order.objects.exclude(buyer_pos=None).values('buyer_pos_id'))
            .order_by('-lanfia_score__score')[:10])
    for pos in best:
        items.append({'point_of_sale_id': pos.id, 'merchant_id': pos.merchant_id, 'name': pos.name,
                      'commune': pos.commune, 'action': 'Next-best-outlet : à activer',
                      'detail': f"LanfiaScore {pos.lanfia_score.score}, aucune commande encore"})
    return {'metric_label': 'Zones prioritaires', 'metric_value': str(len(zones)), 'items': items}


def trade(outlets):
    candidates = active_outlets(outlets).filter(eligibilite_branding=True, brander=False).order_by('-score_global')
    items = [{'point_of_sale_id': p.id, 'merchant_id': p.merchant_id, 'name': p.name, 'commune': p.commune,
              'action': 'Proposer une activation / branding',
              'detail': f"Score terrain {p.score_global}, façade {p.facade_metres:g} m, visibilité {p.visibilite}"}
             for p in candidates[:30]]
    return {'metric_label': 'PDV activables', 'metric_value': str(candidates.count()), 'items': items}


def copilot(outlets):
    """Réassort : ruptures récentes et clients dont la commande habituelle est en retard."""
    today = timezone.localdate()
    items = []
    since = timezone.now() - timedelta(days=30)
    for c in latest_checks(AvailabilityCheck.objects.filter(point_of_sale__in=outlets, checked_at__gte=since)
                           .select_related('point_of_sale', 'product')):
        if c.status == 'rupture':
            items.append({'point_of_sale_id': c.point_of_sale_id, 'merchant_id': c.point_of_sale.merchant_id,
                          'name': c.point_of_sale.name, 'commune': c.point_of_sale.commune,
                          'action': 'Proposer un réassort', 'detail': f"Rupture de {c.product} le {c.checked_at:%d/%m}"})
    for pos in active_outlets(outlets)[:300]:
        dates = sorted(orders_of(pos).exclude(status='cancelled').values_list('date', flat=True))
        if len(dates) < 3:
            continue
        gaps = [(b - a).days for a, b in zip(dates, dates[1:]) if (b - a).days > 0]
        if gaps and (today - dates[-1]).days > 1.5 * median(gaps):
            items.append({'point_of_sale_id': pos.id, 'merchant_id': pos.merchant_id, 'name': pos.name,
                          'commune': pos.commune, 'action': 'Relancer la commande',
                          'detail': f"Commande habituelle tous les {round(median(gaps))} j, dernière il y a {(today - dates[-1]).days} j"})
    return {'metric_label': 'Réassorts à proposer', 'metric_value': str(len(items)), 'items': items}


def finance(outlets):
    eligible = (active_outlets(outlets).filter(lanfia_score__score__gte=60, lanfia_score__data_sufficiency__gte=60)
                .exclude(financing_dossiers__status__in=['preparation', 'transmis', 'approuve', 'decaisse'])
                .select_related('lanfia_score').order_by('-lanfia_score__score')[:30])
    items = [{'point_of_sale_id': p.id, 'merchant_id': p.merchant_id, 'name': p.name, 'commune': p.commune,
              'action': 'Préparer un dossier de financement de stock',
              'detail': f"LanfiaScore {p.lanfia_score.score} ({p.lanfia_score.grade}), données {p.lanfia_score.data_sufficiency} %"}
             for p in eligible]
    late = [d for d in FinancingDossier.objects.filter(point_of_sale__in=outlets, status='decaisse') if d.is_late]
    for d in late:
        items.insert(0, {'point_of_sale_id': d.point_of_sale_id, 'merchant_id': d.point_of_sale.merchant_id,
                         'name': d.point_of_sale.name, 'commune': d.point_of_sale.commune,
                         'action': 'Suivre un remboursement en retard', 'detail': f"Échéance {d.due_date:%d/%m/%Y}"})
    return {'metric_label': 'Éligibles au financement', 'metric_value': str(len(eligible)), 'items': items}


def compliance(outlets):
    today = timezone.localdate()
    items = []
    soon = ComplianceDossier.objects.filter(point_of_sale__in=outlets, status__in=['accorde', 'paye'],
                                            expires_at__isnull=False, expires_at__lte=today + timedelta(days=30))
    for d in soon.select_related('point_of_sale'):
        items.append({'point_of_sale_id': d.point_of_sale_id, 'merchant_id': d.point_of_sale.merchant_id,
                      'name': d.point_of_sale.name, 'commune': d.point_of_sale.commune,
                      'action': 'Renouveler' if d.expires_at >= today else 'Régulariser (expiré)',
                      'detail': f"{d.get_type_display()} — échéance {d.expires_at:%d/%m/%Y}"})
    covered = ComplianceDossier.objects.filter(status__in=['accorde', 'paye']).values('point_of_sale_id')
    for pos in active_outlets(outlets).filter(brander=True).exclude(id__in=covered)[:50]:
        items.append({'point_of_sale_id': pos.id, 'merchant_id': pos.merchant_id, 'name': pos.name,
                      'commune': pos.commune, 'action': 'Ouvrir un dossier de conformité',
                      'detail': f"PDV brandé ({pos.marque_brander or 'marque non précisée'}) sans autorisation enregistrée"})
    return {'metric_label': 'Alertes conformité', 'metric_value': str(len(items)), 'items': items}


def revenue(user_is_super):
    if not user_is_super:
        return {'metric_label': 'Mandats suivis', 'metric_value': '—', 'items': []}
    today = timezone.localdate()
    items = []
    for m in Mandate.objects.filter(status__in=['en_cours', 'livre']).select_related('client'):
        if m.status == 'livre':
            items.append({'point_of_sale_id': None, 'merchant_id': None, 'name': f"{m.client} — {m.name}",
                          'commune': '', 'action': 'Présenter le ROI et convertir', 'detail': m.get_offer_display()})
        elif m.end_date and m.end_date <= today + timedelta(days=15):
            items.append({'point_of_sale_id': None, 'merchant_id': None, 'name': f"{m.client} — {m.name}",
                          'commune': '', 'action': 'Préparer le renouvellement',
                          'detail': f"Fin le {m.end_date:%d/%m/%Y}"})
    mrr = Mandate.objects.filter(status='converti').aggregate(v=Sum('recurring_monthly'))['v'] or Decimal('0')
    return {'metric_label': 'MRR contrats', 'metric_value': f"{int(mrr):,} FCFA".replace(',', ' '), 'items': items}


AGENTS = [
    ('scout', 'Scout Agent', 'Qualité du recensement : doublons, GPS, fiches périmées'),
    ('territory', 'Territory Agent', 'Zonage, potentiel, white-spaces, next-best-outlet'),
    ('trade', 'Trade Agent', "Ciblage et plans d'activation / branding"),
    ('copilot', 'Merchant Copilot', 'Réassort : ruptures et commandes en retard'),
    ('finance', 'Finance Agent', 'Pré-éligibilité au financement de stock et suivi des remboursements'),
    ('compliance', 'Compliance Agent', 'Autorisations, taxes de branding et échéances'),
    ('revenue', 'Revenue Agent', 'Conversion des Proof of Value et renouvellements'),
]


def agents(outlets, user_is_super):
    engines = {'scout': scout, 'territory': territory, 'trade': trade, 'copilot': copilot,
               'finance': finance, 'compliance': compliance}
    out = []
    for key, name, mission in AGENTS:
        result = revenue(user_is_super) if key == 'revenue' else engines[key](outlets)
        out.append({'id': key, 'name': name, 'mission': mission, 'status': 'actif',
                    'metric_label': result['metric_label'], 'metric_value': result['metric_value'],
                    'items': result['items'][:50]})
    return out


# ── Pilotage ────────────────────────────────────────────────────────────────

def pilotage(outlets, user_is_super):
    now = timezone.now()
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    active = active_outlets(outlets)
    qualified = active.filter(fiche_complete=True)

    events_month = MerchantEvent.objects.filter(point_of_sale__in=qualified, occurred_at__gte=month_start,
                                                type__in=VERIFIABLE_EVENTS)
    north_star = events_month.values('point_of_sale').distinct().count()

    orders_month = orders_of_many(active).filter(date__gte=month_start.date()).exclude(status='cancelled')
    gmv = orders_month.aggregate(v=Sum('total'))['v'] or Decimal('0')
    paid_orders = orders_month.filter(payments__status='success').distinct().count()

    missions = Mission.objects.filter(point_of_sale__in=active, status__in=['soumise', 'validee'])
    proof_ok = missions.filter(proofs__within_geofence=True).distinct().count()

    scores = LanfiaScore.objects.filter(point_of_sale__in=active)
    eligible = scores.filter(score__gte=60, data_sufficiency__gte=60).count()
    dossiers = FinancingDossier.objects.filter(point_of_sale__in=active)
    late = sum(1 for d in dossiers.filter(status='decaisse') if d.is_late)

    mrr = Mandate.objects.filter(status='converti').aggregate(v=Sum('recurring_monthly'))['v'] or Decimal('0')
    kpis = [
        {'axis': 'Couverture', 'kpi': 'PDV qualifiés et actifs', 'value': qualified.count(),
         'why': 'Taille réelle du réseau exploitable'},
        {'axis': 'Qualité', 'kpi': 'Fiches vérifiées < 90 j',
         'value': f"{_pct(active.filter(last_verified_at__gte=now - timedelta(days=freshness_days())).count(), active.count()) or 0} %",
         'why': 'Fiabilité commerciale'},
        {'axis': 'Adoption', 'kpi': 'Marchands actifs ce mois', 'value': north_star, 'why': 'Usage réel de la plateforme'},
        {'axis': 'Commerce', 'kpi': 'GMV commandes du mois', 'value': f"{int(gmv):,} FCFA".replace(',', ' '),
         'why': "Valeur économique dans l'écosystème"},
        {'axis': 'Paiement', 'kpi': 'Commandes payées via intégration',
         'value': f"{_pct(paid_orders, orders_month.count()) or 0} %", 'why': 'Profondeur transactionnelle'},
        {'axis': 'Activation', 'kpi': 'Missions avec preuve conforme',
         'value': f"{_pct(proof_ok, missions.count()) or 0} %", 'why': "Qualité d'exécution terrain"},
        {'axis': 'Finance', 'kpi': 'PDV éligibles au financement', 'value': eligible, 'why': 'Pertinence du scoring'},
        {'axis': 'Risque', 'kpi': 'Financements en retard', 'value': late, 'why': 'Qualité du portefeuille apporté'},
    ]
    if user_is_super:
        kpis += [
            {'axis': 'Entreprise', 'kpi': 'MRR B2B (contrats convertis)', 'value': f"{int(mrr):,} FCFA".replace(',', ' '),
             'why': 'Solidité du modèle récurrent'},
            {'axis': 'Monétisation', 'kpi': 'Revenu mensuel moyen par PDV actif',
             'value': f"{int(mrr / north_star) if north_star else 0:,} FCFA".replace(',', ' '),
             'why': 'Capacité à monétiser le réseau'},
        ]
    return {
        'north_star': {'label': "PDV actifs et qualifiés avec au moins un événement vérifiable ce mois",
                       'value': north_star, 'qualified': qualified.count(),
                       'rate': _pct(north_star, qualified.count()) or 0},
        'kpis': kpis,
        'payments_month': Payment.objects.filter(point_of_sale__in=active, created_at__gte=month_start).count(),
    }
