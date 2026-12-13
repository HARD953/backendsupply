"""
Parcours d'un dossier de financement de stock, du dépôt au remboursement.

    préparation ──transmettre──▶ transmis ──décision──▶ approuvé ──décaissement──▶ décaissé ──remboursements──▶ remboursé
         │                          │  └──refus──▶ refusé          │                    │  ▲
         └──────refus───────────────┘                              └──refus             ▼  │ reprise
                                                                                    suspendu (incident)

Chaque étape crée un FinancingEvent (qui, quand, d'où : équipe LanfiaLink, partenaire via l'API, boutique),
complète l'historique du dossier et le journal du marchand. Les étapes hors ordre sont refusées.
Les retours du partenaire passent par les mêmes fonctions (API partenaire ou saisie par l'équipe).
"""
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from ..models import FinancingEvent
from .events import log_event

ACTIVE = ('preparation', 'transmis', 'approuve', 'decaisse', 'suspendu')


def to_amount(value, field='amount', required=True):
    if value in (None, ''):
        if required:
            raise ValidationError({field: 'Montant requis.'})
        return None
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError):
        raise ValidationError({field: 'Montant invalide.'})
    if amount <= 0:
        raise ValidationError({field: 'Le montant doit être positif.'})
    return amount


def to_date(value, field):
    if value in (None, ''):
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        raise ValidationError({field: 'Date invalide (AAAA-MM-JJ).'})


def _expect(dossier, *statuses, action):
    if dossier.status not in statuses:
        raise ValidationError(
            f"Impossible de {action} : le dossier est « {dossier.get_status_display()} ».")


def _record(dossier, kind, new_status, *, source, by, amount=None, reference='', occurred_on=None, comment=''):
    """Enregistre l'étape : événement, statut, historique, journal du marchand."""
    username = getattr(by, 'username', None) or source
    event = FinancingEvent.objects.create(
        dossier=dossier, kind=kind, source=source, amount=amount, reference=reference or '',
        occurred_on=occurred_on or timezone.localdate(), comment=(comment or '')[:255],
        created_by=by if getattr(by, 'pk', None) else None)
    dossier.status = new_status
    dossier.history = dossier.history + [{
        'status': new_status, 'event': kind, 'at': timezone.now().isoformat(), 'by': username, 'source': source,
        **({'amount': str(amount)} if amount is not None else {}), **({'comment': comment} if comment else {})}]
    dossier.save()
    summary = f"Financement : {event.get_kind_display()}" + (f" ({amount:,.0f} FCFA)".replace(',', ' ') if amount else '')
    log_event(dossier.point_of_sale, 'financement', summary,
              {'dossier_id': dossier.id, 'event': kind, 'status': new_status},
              actor=by if getattr(by, 'pk', None) else None,
              source='partenaire' if source == 'partenaire' else 'dashboard' if source == 'lanfialink' else 'mobile')
    return event


@transaction.atomic
def transmit(dossier, *, partner, by, requested_amount=None, comment='', source='lanfialink'):
    """L'équipe LanfiaLink transmet le dossier complet à un partenaire."""
    _expect(dossier, 'preparation', action='transmettre le dossier')
    if partner is None or not partner.active:
        raise ValidationError({'partner': 'Choisissez un partenaire actif.'})
    amount = to_amount(requested_amount, 'requested_amount', required=False) or dossier.requested_amount
    if not amount or amount <= 0:
        raise ValidationError({'requested_amount': 'Indiquez le montant demandé.'})
    if amount > partner.max_amount:
        raise ValidationError({'requested_amount': f"{partner.name} finance au plus {partner.max_amount:,.0f} FCFA."
                               .replace(',', ' ')})
    dossier.partner = partner
    dossier.requested_amount = amount
    return _record(dossier, 'transmission', 'transmis', source=source, by=by, amount=amount, comment=comment)


@transaction.atomic
def decide(dossier, *, approve, by, source, amount=None, reason='', partner_reference='', due_date=None):
    """Décision du partenaire : accord (montant accordé) ou refus (motif)."""
    _expect(dossier, 'transmis', action='enregistrer la décision du partenaire')
    if partner_reference:
        dossier.partner_reference = partner_reference[:80]
    if not approve:
        if not (reason or '').strip():
            raise ValidationError({'reason': 'Indiquez le motif du refus.'})
        dossier.decision_reason = reason.strip()[:255]
        return _record(dossier, 'refus', 'refuse', source=source, by=by, comment=reason)
    approved = to_amount(amount, 'approved_amount', required=False) or dossier.requested_amount
    if dossier.partner and approved > dossier.partner.max_amount:
        raise ValidationError({'approved_amount': 'Montant supérieur au plafond du partenaire.'})
    dossier.approved_amount = approved
    dossier.decision_reason = (reason or '').strip()[:255]
    if due_date:
        dossier.due_date = to_date(due_date, 'due_date')
    return _record(dossier, 'approbation', 'approuve', source=source, by=by, amount=approved, comment=reason,
                   reference=partner_reference)


@transaction.atomic
def disburse(dossier, *, by, source, amount=None, on=None, reference='', due_date=None):
    """Le partenaire a versé les fonds (au distributeur ou à la boutique)."""
    _expect(dossier, 'approuve', action='enregistrer le décaissement')
    paid = to_amount(amount, 'amount', required=False) or dossier.approved_amount
    if paid > dossier.approved_amount:
        raise ValidationError({'amount': 'Le décaissement dépasse le montant accordé.'})
    day = to_date(on, 'disbursed_at') or timezone.localdate()
    dossier.disbursed_amount = paid
    dossier.disbursed_at = day
    term = dossier.partner.max_duration_days if dossier.partner else 30
    dossier.due_date = to_date(due_date, 'due_date') or dossier.due_date or day + timedelta(days=term)
    return _record(dossier, 'decaissement', 'decaisse', source=source, by=by, amount=paid, reference=reference,
                   occurred_on=day)


@transaction.atomic
def repay(dossier, *, amount, by, source, reference='', on=None, comment=''):
    """Remboursement reçu par le partenaire. Le dossier passe « Remboursé » quand tout est réglé.
    Une référence déjà enregistrée n'est pas comptée deux fois (renvoi du même retour par le partenaire)."""
    if reference and dossier.events.filter(kind='remboursement', reference=reference).exists():
        return None
    _expect(dossier, 'decaisse', 'suspendu', action='enregistrer un remboursement')
    paid = to_amount(amount)
    if paid > dossier.amount_due:
        raise ValidationError({'amount': f"Reste à rembourser : {dossier.amount_due:,.0f} FCFA.".replace(',', ' ')})
    dossier.repaid_amount += paid
    new_status = 'rembourse' if dossier.amount_due == 0 else dossier.status
    return _record(dossier, 'remboursement', new_status, source=source, by=by, amount=paid, reference=reference,
                   occurred_on=to_date(on, 'paid_at'), comment=comment)


@transaction.atomic
def suspend(dossier, *, reason, by, source):
    """Incident après décaissement (retard important, litige, fermeture de la boutique…)."""
    _expect(dossier, 'decaisse', action='signaler un incident')
    if not (reason or '').strip():
        raise ValidationError({'reason': "Décrivez l'incident."})
    return _record(dossier, 'incident', 'suspendu', source=source, by=by, comment=reason)


@transaction.atomic
def resume(dossier, *, by, source, comment=''):
    _expect(dossier, 'suspendu', action='reprendre le suivi')
    return _record(dossier, 'reprise', 'decaisse', source=source, by=by, comment=comment)


@transaction.atomic
def reject(dossier, *, reason, by, source='lanfialink'):
    """L'équipe LanfiaLink classe la demande sans suite (avant décaissement)."""
    _expect(dossier, 'preparation', 'transmis', 'approuve', action='refuser le dossier')
    if not (reason or '').strip():
        raise ValidationError({'reason': 'Indiquez le motif.'})
    dossier.decision_reason = reason.strip()[:255]
    return _record(dossier, 'refus', 'refuse', source=source, by=by, comment=reason)


@transaction.atomic
def add_note(dossier, *, comment, by, source='lanfialink'):
    if not (comment or '').strip():
        raise ValidationError({'comment': 'Note vide.'})
    return _record(dossier, 'note', dossier.status, source=source, by=by, comment=comment)


def next_actions(dossier):
    """Actions possibles selon le statut (affichées par le dashboard)."""
    return {
        'preparation': ['transmit', 'reject'],
        'transmis': ['approve', 'refuse', 'reject'],
        'approuve': ['disburse', 'reject'],
        'decaisse': ['repay', 'suspend'],
        'suspendu': ['repay', 'resume'],
    }.get(dossier.status, [])
