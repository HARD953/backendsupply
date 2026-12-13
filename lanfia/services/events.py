"""Écriture dans le journal des marchands et mise à jour de la fraîcheur des fiches."""
import threading

from django.utils import timezone

from api.models import PointOfSale

_local = threading.local()

# Confiance attribuée à une fiche selon la source de sa dernière vérification
CONFIDENCE = {'recensement': 60, 'declaration': 50, 'transaction': 80, 'visite': 90, 'visite_photo': 95}


def set_current_request(request):
    _local.request = request


def current_user():
    """Utilisateur de la requête en cours (DRF recopie l'utilisateur JWT sur la requête Django)."""
    request = getattr(_local, 'request', None)
    user = getattr(request, 'user', None)
    return user if user is not None and user.is_authenticated else None


def current_source():
    request = getattr(_local, 'request', None)
    if request is None:
        return 'systeme'
    agent = request.headers.get('User-Agent', '').lower()
    return 'mobile' if ('expo' in agent or 'okhttp' in agent or 'cfnetwork' in agent) else 'dashboard'


def log_event(point_of_sale, type_, summary, payload=None, actor=None, source=None, occurred_at=None):
    from lanfia.models import MerchantEvent

    return MerchantEvent.objects.create(
        point_of_sale=point_of_sale,
        type=type_,
        summary=summary[:255],
        payload=payload or {},
        actor=actor if actor is not None else current_user(),
        source=source or current_source(),
        occurred_at=occurred_at or timezone.now(),
    )


def mark_verified(point_of_sale, source, at=None, confidence=None):
    """Rafraîchit la date de dernière vérification sans déclencher de nouvel événement « mise à jour »."""
    at = at or timezone.now()
    current = point_of_sale.last_verified_at
    if current and current > at:
        return
    PointOfSale.objects.filter(pk=point_of_sale.pk).update(
        last_verified_at=at,
        verification_source='visite' if source.startswith('visite') else source,
        confidence=confidence if confidence is not None else CONFIDENCE.get(source, 60),
    )
