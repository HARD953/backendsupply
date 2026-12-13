"""
LanfiaScore v1 — score de capacité commerciale d'un PDV (doc stratégique §4).
  Potentiel commercial 30 · Régularité opérationnelle 25 · Fiabilité de paiement 25
  · Qualité / conformité 10 · Dynamique de croissance 10
Sert d'abord à la segmentation. Ce n'est pas un score de crédit : son usage financier
doit être validé statistiquement et contractualisé avec un partenaire.
"""
from datetime import timedelta
from decimal import Decimal

from django.db.models import Count, Q, Sum
from django.utils import timezone

from api.models import PointOfSale

from ..models import CreditLine, CreditRepayment, FinancingDossier, LanfiaScore, Payment, Visit
from .flows import orders_of

from configuration.services import freshness_days



def grade_of(score):
    return 'A' if score >= 75 else 'B' if score >= 60 else 'C' if score >= 45 else 'D'


def _line(key, label, weight, ratio, detail, has_data):
    ratio = max(0.0, min(1.0, ratio))
    return {'key': key, 'label': label, 'weight': weight, 'points': round(ratio * weight, 1),
            'detail': detail, 'has_data': has_data}


def compute(pos, now=None):
    now = now or timezone.now()
    today = now.date()
    orders = orders_of(pos).exclude(status='cancelled')
    lines = []

    # 1. Potentiel commercial (30) — scores terrain A/D/E du recensement
    lines.append(_line('potentiel', 'Potentiel commercial', 30, pos.score_global / 100,
                       f"Score terrain A-D-E : {pos.score_global}/100 ({pos.get_potentiel_display()})",
                       pos.fiche_complete))

    # 2. Régularité opérationnelle (25) — mois actifs en commandes + visites récentes
    months_active = sum(
        orders.filter(date__gte=today - timedelta(days=30 * (k + 1)), date__lt=today - timedelta(days=30 * k)).exists()
        for k in range(3)
    )
    visits_90 = Visit.objects.filter(point_of_sale=pos, visited_at__gte=now - timedelta(days=90)).count()
    has_activity = months_active > 0 or visits_90 > 0
    lines.append(_line('regularite', 'Régularité opérationnelle', 25,
                       (months_active / 3) * 0.6 + min(visits_90, 3) / 3 * 0.4,
                       f"{months_active}/3 mois avec commande, {visits_90} visite(s) en 90 j", has_activity))

    # 3. Fiabilité de paiement (25) — taux de réussite des règlements + retards de financement
    # (un achat à crédit n'est pas un paiement : seul son remboursement compte)
    payments = Payment.objects.filter(point_of_sale=pos, created_at__gte=now - timedelta(days=180)).exclude(method='credit')
    stats = payments.aggregate(total=Count('id'), ok=Count('id', filter=Q(status='success')),
                               ko=Count('id', filter=Q(status='failed')))
    repayments = CreditRepayment.objects.filter(point_of_sale=pos, created_at__gte=now - timedelta(days=180))
    stats['total'] += repayments.count()
    stats['ok'] += repayments.filter(status='success').count()
    late = sum(1 for d in FinancingDossier.objects.filter(point_of_sale=pos, status='decaisse') if d.is_late)
    line = CreditLine.objects.filter(point_of_sale=pos).first()
    if line is not None:
        from .credit import drawdowns
        late += sum(1 for r in drawdowns(line, today) if r['late'])
    if stats['total']:
        ratio = stats['ok'] / stats['total'] - 0.25 * late
        detail = f"{stats['ok']}/{stats['total']} paiements réussis" + (f", {late} remboursement(s) en retard" if late else '')
        lines.append(_line('paiement', 'Fiabilité de paiement', 25, ratio, detail, True))
    else:
        lines.append(_line('paiement', 'Fiabilité de paiement', 25, 0.5 - 0.25 * late,
                           "Pas encore de paiement tracé : valeur neutre", False))

    # 4. Qualité / conformité (10)
    fresh = pos.last_verified_at and pos.last_verified_at >= now - timedelta(days=freshness_days())
    open_disputes = orders.filter(disputes__status__in=['en_attente', 'en_cours']).distinct().count()
    quality = (0.3 * pos.fiche_complete + 0.2 * pos.gps_valid + 0.3 * bool(fresh) + 0.2 * (open_disputes == 0))
    lines.append(_line('qualite', 'Qualité / conformité', 10, quality,
                       f"Fiche {'complète' if pos.fiche_complete else 'incomplète'}, GPS {'valide' if pos.gps_valid else 'à vérifier'}, "
                       f"{'vérifiée' if fresh else 'non vérifiée'} < {freshness_days()} j, {open_disputes} litige(s) ouvert(s)", True))

    # 5. Dynamique de croissance (10) — GMV 30 derniers jours vs 30 précédents
    recent = orders.filter(date__gte=today - timedelta(days=30)).aggregate(v=Sum('total'))['v'] or Decimal('0')
    before = orders.filter(date__gte=today - timedelta(days=60), date__lt=today - timedelta(days=30)).aggregate(v=Sum('total'))['v'] or Decimal('0')
    if before > 0:
        growth = float((recent - before) / before)
        lines.append(_line('croissance', 'Dynamique de croissance', 10, 0.5 + growth / 2,
                           f"{'+' if growth >= 0 else ''}{round(growth * 100)} % de volume sur 30 j", True))
    else:
        lines.append(_line('croissance', 'Dynamique de croissance', 10, 0.7 if recent > 0 else 0.5,
                           "Nouveau flux de commandes" if recent > 0 else "Historique insuffisant : valeur neutre",
                           recent > 0))

    score = round(sum(line['points'] for line in lines))
    sufficiency = round(100 * sum(line['has_data'] for line in lines) / len(lines))
    obj, _ = LanfiaScore.objects.update_or_create(
        point_of_sale=pos,
        defaults={'score': score, 'grade': grade_of(score), 'breakdown': lines, 'data_sufficiency': sufficiency},
    )
    return obj


def recompute_all(queryset=None):
    queryset = queryset if queryset is not None else PointOfSale.objects.filter(merged_into__isnull=True)
    now = timezone.now()
    return [compute(pos, now) for pos in queryset]
