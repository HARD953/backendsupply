"""
Crédit boutique : la boutique paie une commande « à crédit » (le distributeur est réglé) et rembourse
ensuite par Orange Money, dans un délai fixé par sa ligne de crédit.

- Tirage = Payment(method='credit') réussi, avec une échéance (due_date).
- Encours = tirages − remboursements réussis, imputés du plus ancien tirage au plus récent.
- Nouveau tirage refusé si la ligne n'est pas active, si une échéance est dépassée ou si le plafond l'est.
- Plafond suggéré = achats mensuels moyens (90 j) × coefficient selon la classe LanfiaScore.
"""
import secrets
from datetime import timedelta
from decimal import ROUND_DOWN, Decimal

from django.conf import settings
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from ..models import CreditLine, CreditRepayment, Payment
from . import payments as pay
from .events import log_event

GRADE_FACTOR = {'A': Decimal('1.0'), 'B': Decimal('0.6'), 'C': Decimal('0.3'), 'D': Decimal('0')}
MIN_DATA_SUFFICIENCY = 40
ROUNDING = Decimal('5000')


def max_limit():
    return Decimal(str(getattr(settings, 'CREDIT_MAX_LIMIT', 1000000)))


def suggested_limit(shop):
    """Plafond proposé à partir du LanfiaScore et des achats de la boutique (explicable)."""
    from api.models import Order

    from . import scoring

    score = getattr(shop, 'lanfia_score', None) or scoring.compute(shop)
    since = timezone.localdate() - timedelta(days=90)
    purchases = (Order.objects.filter(buyer_pos=shop, date__gte=since).exclude(status='cancelled')
                 .aggregate(v=Sum('total'))['v'] or Decimal('0'))
    monthly = (Decimal(purchases) / 3).quantize(Decimal('1'))
    factor = GRADE_FACTOR[score.grade] if score.data_sufficiency >= MIN_DATA_SUFFICIENCY else Decimal('0')
    limit = min(monthly * factor, max_limit())
    limit = (limit / ROUNDING).to_integral_value(rounding=ROUND_DOWN) * ROUNDING
    if score.data_sufficiency < MIN_DATA_SUFFICIENCY:
        reason = "Historique insuffisant pour proposer un plafond."
    elif factor == 0:
        reason = f"LanfiaScore {score.score}/100 (classe D) : pas de crédit proposé."
    else:
        reason = (f"{int(factor * 100)} % des achats mensuels moyens ({monthly} FCFA sur 90 j), "
                  f"classe {score.grade} ({score.score}/100).")
    return {'limit': limit, 'score': score.score, 'grade': score.grade, 'monthly_purchases': monthly,
            'factor': factor, 'reason': reason}


def drawdowns(line, today=None):
    """Tirages de la ligne avec ce qui reste à rembourser sur chacun (imputation du plus ancien au plus récent)."""
    today = today or timezone.localdate()
    draws = list(Payment.objects.filter(point_of_sale=line.point_of_sale, method='credit', status='success')
                 .select_related('order', 'order__point_of_sale').order_by('paid_at', 'id'))
    repaid = (line.repayments.filter(status='success').aggregate(v=Sum('amount'))['v'] or Decimal('0'))
    rows = []
    for p in draws:
        applied = min(repaid, p.amount)
        repaid -= applied
        remaining = p.amount - applied
        late = remaining > 0 and p.due_date is not None and p.due_date < today
        rows.append({'reference': p.reference, 'order': p.order_id, 'supplier': p.order.point_of_sale.name,
                     'amount': p.amount, 'repaid': applied, 'remaining': remaining, 'drawn_at': p.paid_at,
                     'due_date': p.due_date, 'late': late,
                     'days_late': (today - p.due_date).days if late else 0})
    return rows


def summary(line, today=None):
    rows = drawdowns(line, today)
    outstanding = sum((r['remaining'] for r in rows), Decimal('0'))
    overdue = [r for r in rows if r['late']]
    upcoming = sorted((r for r in rows if r['remaining'] > 0 and not r['late']), key=lambda r: r['due_date'])
    available = max(line.limit - outstanding, Decimal('0')) if line.status == 'active' else Decimal('0')
    pending = line.repayments.filter(status='pending').aggregate(v=Sum('amount'))['v'] or Decimal('0')
    return {
        'id': line.id, 'status': line.status, 'status_label': line.get_status_display(), 'limit': line.limit,
        'term_days': line.term_days, 'outstanding': outstanding, 'available': available,
        'overdue_amount': sum((r['remaining'] for r in overdue), Decimal('0')), 'overdue_count': len(overdue),
        'max_days_late': max((r['days_late'] for r in overdue), default=0),
        'next_due_date': upcoming[0]['due_date'] if upcoming else None,
        'next_due_amount': upcoming[0]['remaining'] if upcoming else Decimal('0'),
        'pending_repayment': pending, 'block_reason': block_reason(line, outstanding, overdue),
        'drawdowns': rows,
    }


def block_reason(line, outstanding, overdue, amount=Decimal('0')):
    """Pourquoi un nouvel achat à crédit est refusé (None s'il est possible)."""
    if line.status != 'active':
        return {'demande': "Votre demande d'ouverture de crédit est en cours d'étude.",
                'suspendu': "Votre crédit est suspendu. Contactez LanfiaLink.",
                'cloture': "Votre ligne de crédit est clôturée."}[line.status]
    if overdue:
        due = sum((r['remaining'] for r in overdue), Decimal('0'))
        return f"Échéance dépassée : remboursez {due:.0f} FCFA pour acheter de nouveau à crédit."
    if outstanding + amount > line.limit:
        return f"Plafond dépassé : crédit disponible {max(line.limit - outstanding, 0):.0f} FCFA."
    return None


@transaction.atomic
def draw(order, amount, user):
    """Paie (tout ou partie d') une commande à crédit : le distributeur est réglé, la boutique doit le montant."""
    shop = order.buyer_pos
    line = CreditLine.objects.select_for_update().filter(point_of_sale=shop).first() if shop else None
    if line is None:
        raise ValidationError({'method': "Aucun crédit n'est ouvert pour votre boutique."})
    rows = drawdowns(line)
    outstanding = sum((r['remaining'] for r in rows), Decimal('0'))
    reason = block_reason(line, outstanding, [r for r in rows if r['late']], amount)
    if reason:
        raise ValidationError({'method': reason})
    payment = Payment.objects.create(
        reference=pay.new_reference(), order=order, point_of_sale=shop, amount=amount, method='credit',
        provider='credit', created_by=user, note='Achat à crédit',
        due_date=timezone.localdate() + timedelta(days=line.term_days))
    pay.confirm(payment, user=user, provider_reference=f'CREDIT-{line.id}')
    log_event(shop, 'financement', f"Achat à crédit : {amount} FCFA, à rembourser avant le {payment.due_date:%d/%m/%Y}",
              {'payment': payment.reference, 'order_id': order.id, 'due_date': str(payment.due_date)}, actor=user)
    return payment


@transaction.atomic
def request_repayment(line, amount, user, method='orange_money'):
    """Crée la demande de remboursement auprès du partenaire de paiement du moyen choisi (Orange Money par défaut)."""
    pay.provider_for(method)  # refuse tout de suite si aucun partenaire ne gère ce moyen
    outstanding = summary(line)['outstanding']
    pending = line.repayments.filter(status='pending').aggregate(v=Sum('amount'))['v'] or Decimal('0')
    if amount <= 0 or amount > outstanding - pending:
        raise ValidationError({'amount': f"Le montant doit être compris entre 1 et {max(outstanding - pending, 0):.0f} FCFA."})
    repayment = CreditRepayment.objects.create(
        reference=f"RMB-{timezone.now():%y%m%d}-{secrets.token_hex(3).upper()}", credit_line=line,
        point_of_sale=line.point_of_sale, amount=amount, method=method, created_by=user,
        provider='en_cours', note='Remboursement du crédit boutique')
    pay.start_with_provider(repayment, method)
    log_event(line.point_of_sale, 'paiement', f"Demande de remboursement du crédit {repayment.reference} : {amount} FCFA",
              {'repayment': repayment.reference, 'status': 'pending'}, actor=user)
    return repayment


@transaction.atomic
def confirm_repayment(repayment, user=None, provider_reference=None, payload=None):
    if repayment.status == 'success':
        return repayment
    repayment.status = 'success'
    repayment.paid_at = timezone.now()
    if provider_reference:
        repayment.provider_reference = provider_reference
    if payload:
        repayment.provider_payload = payload
    repayment.save()
    log_event(repayment.point_of_sale, 'paiement', f"Crédit remboursé : {repayment.amount} FCFA ({repayment.reference})",
              {'repayment': repayment.reference, 'status': 'success'}, actor=user)
    return repayment


def fail_repayment(repayment, user=None, reason=''):
    repayment.status = 'failed'
    repayment.note = (repayment.note + ' ' + reason).strip()[:255]
    repayment.save()
    log_event(repayment.point_of_sale, 'paiement', f"Échec du remboursement {repayment.reference}",
              {'repayment': repayment.reference, 'status': 'failed', 'reason': reason}, actor=user)
    return repayment


def update_line(line, user, **changes):
    """Modifie plafond / délai / statut en gardant l'historique (dashboard)."""
    from . import scoring

    previous = {'limit': str(line.limit), 'term_days': line.term_days, 'status': line.status}
    for field, value in changes.items():
        setattr(line, field, value)
    score = getattr(line.point_of_sale, 'lanfia_score', None) or scoring.compute(line.point_of_sale)
    line.score_at_review = score.score
    line.updated_by = user
    line.history = line.history + [{'at': timezone.now().isoformat(), 'by': user.username if user else None,
                                    'from': previous, 'limit': str(line.limit), 'term_days': line.term_days,
                                    'status': line.status}]
    line.save()
    log_event(line.point_of_sale, 'financement',
              f"Crédit boutique {line.get_status_display().lower()} : plafond {line.limit:.0f} FCFA, {line.term_days} j",
              {'credit_line': line.id, 'status': line.status, 'limit': str(line.limit)}, actor=user)
    return line
