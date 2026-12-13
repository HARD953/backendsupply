from django.apps import AppConfig


class LanfiaConfig(AppConfig):
    """
    Modules métier de la plateforme : Merchant Graph, disponibilité produits, ciblage,
    tournées, LanfiaScore, paiements, financement, conformité, API partenaires, agents.
    """
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'lanfia'
    verbose_name = 'LanfiaLink — modules métier'

    def ready(self):
        from . import signals  # noqa: F401
