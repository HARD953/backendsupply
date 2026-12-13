"""Lecture des réglages de la plateforme, avec un cache court (invalidé à chaque enregistrement)."""
from django.core.cache import cache

CACHE_KEY = 'configuration:platform_settings'

DEFAULTS = {
    'visit_geofence_m': 30, 'max_travel_speed_kmh': 80, 'freshness_days': 90, 'payment_provider': 'sandbox', 'credit_term_days': 30,
    'require_consent_for_sharing': True, 'data_retention_days': 730, 'currency': 'XOF', 'timezone': 'Africa/Abidjan',
    'default_language': 'fr', 'organization_name': 'LanfiaLink',
}


def _values():
    data = cache.get(CACHE_KEY)
    if data is None:
        from .models import PlatformSettings
        try:
            obj = PlatformSettings.load()
            data = {k: getattr(obj, k) for k in DEFAULTS}
        except Exception:  # table pas encore créée (migrations en cours)
            data = dict(DEFAULTS)
        cache.set(CACHE_KEY, data, 60)
    return data


def setting(name):
    """Valeur d'un réglage (ex. setting('visit_geofence_m'))."""
    return _values().get(name, DEFAULTS[name])


def freshness_days():
    """Délai (jours) au-delà duquel la fiche d'une boutique est à re-vérifier."""
    return setting('freshness_days')


def invalidate():
    cache.delete(CACHE_KEY)
