"""
Orchestration des paiements (doc stratégique §5) : LanfiaLink garde la commande, le rapprochement
et le reporting ; un partenaire agréé exécute le paiement. Les partenaires sont des « providers »
interchangeables (API-first, pas de dépendance à un seul opérateur).

Partenaires branchés : Wave, Orange Money, MTN MoMo (payment_providers.py), activés dès que leurs clés
sont présentes dans l'environnement. Le simulateur « sandbox » ne fonctionne qu'en local (DEBUG) ou si
PAYMENT_ALLOW_SANDBOX=True. Pour un nouveau partenaire (PI-SPI via une banque, Moov…), ajouter une classe
Provider dans payment_providers.py et la déclarer dans ALL_PROVIDERS.
"""
import hashlib
import hmac
import secrets
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from ..models import Payment
from .events import log_event, mark_verified
from .flows import merchant_of


from .payment_providers import ALL_PROVIDERS, InvalidWebhook, ProviderError, SUCCESS, FAILED  # noqa: F401

# Tous les partenaires connus (par code). Seuls ceux configurés sont utilisés : voir available_providers().
PROVIDERS = {p.code: p for p in ALL_PROVIDERS}


def available_providers():
    return {code: p for code, p in PROVIDERS.items() if p.configured()}


def provider_for(method, preferred=None):
    """
    Partenaire qui exécutera un paiement par `method` :
    1. l'opérateur du moyen choisi s'il est configuré (Wave pour « wave », Orange pour « orange_money »…) ;
    2. sinon le partenaire par défaut (menu Configuration), s'il accepte ce moyen ;
    3. sinon le simulateur, en local uniquement.
    """
    from rest_framework.exceptions import ValidationError
    available = available_providers()
    candidates = [preferred] if preferred else []
    candidates += [code for code, p in available.items() if code != 'sandbox' and method in p.methods]
    candidates += [_default_provider(), 'sandbox']
    for code in candidates:
        provider = available.get(code)
        if provider and method in provider.methods:
            return provider
    raise ValidationError({'method': f"Aucun partenaire de paiement n'est configuré pour « {method} »."})


def _default_provider():
    """Fournisseur choisi dans Configuration ; sinon celui des réglages Django."""
    from configuration.services import setting
    code = setting('payment_provider')
    return code if code in PROVIDERS else getattr(settings, 'PAYMENT_PROVIDER', 'sandbox')


def start_with_provider(obj, method, preferred=None):
    """Envoie la demande au partenaire et enregistre sa référence et son lien sur `obj` (Payment ou CreditRepayment)."""
    from rest_framework.exceptions import APIException
    provider = provider_for(method, preferred)
    obj.provider = provider.code
    try:
        obj.provider_reference, obj.payment_link = provider.initiate(obj)
    except ProviderError as e:
        obj.status = 'failed'
        obj.note = (str(e))[:255]
        obj.save()
        error = APIException(f"Le partenaire de paiement n'a pas pu créer la demande : {e}")
        error.status_code = 502
        raise error
    obj.save(update_fields=['provider', 'provider_reference', 'payment_link', 'provider_payload'])
    return obj


OFFLINE_METHODS = ('especes', 'virement')
# Mobile Money proposé dans les applications (les quatre opérateurs utilisés en Côte d'Ivoire)
MOBILE_METHODS = ('wave', 'orange_money', 'mtn_momo', 'moov_money')


def new_reference():
    return f"PAY-{timezone.now():%y%m%d}-{secrets.token_hex(3).upper()}"


@transaction.atomic
def create_payment(order, amount, method, user, note='', provider_code=None):
    """Crée la demande de paiement. Espèces / virement sont saisis comme déjà encaissés."""
    if method not in OFFLINE_METHODS:
        provider_for(method, provider_code)  # refuse tout de suite si aucun partenaire ne gère ce moyen
    payment = Payment.objects.create(
        reference=new_reference(), order=order, point_of_sale=merchant_of(order),
        amount=Decimal(amount), method=method, note=note, created_by=user,
        provider='manuel' if method in OFFLINE_METHODS else 'en_cours',
    )
    if method in OFFLINE_METHODS:
        return confirm(payment, user=user, provider_reference='saisie manuelle')
    start_with_provider(payment, method, provider_code)
    log_event(payment.point_of_sale, 'paiement', f"Demande de paiement {payment.reference} : {payment.amount} FCFA ({payment.get_method_display()})",
              {'payment': payment.reference, 'order_id': order.id, 'status': 'pending'}, actor=user)
    return payment


@transaction.atomic
def confirm(payment, user=None, provider_reference=None, payload=None):
    if payment.status == 'success':
        return payment
    payment.status = 'success'
    payment.paid_at = timezone.now()
    if provider_reference:
        payment.provider_reference = provider_reference
    if payload:
        payment.provider_payload = payload
    payment.save()
    log_event(payment.point_of_sale, 'paiement', f"Paiement {payment.reference} reçu : {payment.amount} FCFA",
              {'payment': payment.reference, 'order_id': payment.order_id, 'status': 'success'}, actor=user)
    mark_verified(payment.point_of_sale, 'transaction')
    return payment


def fail(payment, user=None, reason=''):
    payment.status = 'failed'
    payment.note = (payment.note + ' ' + reason).strip()[:255]
    payment.save()
    log_event(payment.point_of_sale, 'paiement', f"Échec du paiement {payment.reference}",
              {'payment': payment.reference, 'status': 'failed', 'reason': reason}, actor=user)
    return payment


def refund(payment, user=None):
    payment.status = 'refunded'
    payment.save()
    log_event(payment.point_of_sale, 'paiement', f"Paiement {payment.reference} remboursé",
              {'payment': payment.reference, 'status': 'refunded'}, actor=user)
    return payment


def verify_webhook_signature(body: bytes, signature: str) -> bool:
    """Signature du simulateur (et des tests) : HMAC-SHA256 du corps avec PAYMENT_WEBHOOK_SECRET."""
    secret = getattr(settings, 'PAYMENT_WEBHOOK_SECRET', '')
    if not secret:
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature or '')


def apply_status(obj, status, user=None, provider_reference='', payload=None, reason=''):
    """Applique un statut partenaire à un Payment ou un CreditRepayment (idempotent)."""
    from . import credit
    is_repayment = obj.__class__.__name__ == 'CreditRepayment'
    if status == SUCCESS:
        if is_repayment:
            credit.confirm_repayment(obj, user=user, provider_reference=provider_reference, payload=payload)
        else:
            confirm(obj, user=user, provider_reference=provider_reference, payload=payload)
    elif status == FAILED and obj.status == 'pending':
        (credit.fail_repayment if is_repayment else fail)(obj, user=user, reason=reason)
    return obj


def sync_status(obj, user=None):
    """Redemande le statut au partenaire (notification perdue). Retourne le statut lu, ou None."""
    provider = PROVIDERS.get(obj.provider)
    if obj.status != 'pending' or provider is None or not provider.configured():
        return None
    result = provider.fetch_status(obj)
    if result is None:
        return None
    status, provider_reference = result
    apply_status(obj, status, user=user, provider_reference=provider_reference, reason='statut relu chez le partenaire')
    return status


def reconciliation(order):
    """Rapprochement d'une commande : dû, encaissé, en attente, statut."""
    total = order.total
    paid = order.payments.filter(status='success').aggregate(v=Sum('amount'))['v'] or Decimal('0')
    pending = order.payments.filter(status='pending').aggregate(v=Sum('amount'))['v'] or Decimal('0')
    if order.status == 'cancelled':
        status = 'a_rembourser' if paid > 0 else 'annule'
    elif paid > total:
        status = 'trop_percu'
    elif paid == total and total > 0:
        status = 'solde'
    elif paid > 0:
        status = 'partiel'
    elif pending > 0:
        status = 'en_cours'
    elif order.payments.filter(status='failed').exists():
        status = 'echec'
    else:
        status = 'impaye'
    return {'order_id': order.id, 'total': total, 'paid': paid, 'pending': pending,
            'balance': total - paid, 'status': status}
