from django.apps import AppConfig

class ApiConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'api'

    def ready(self):
        import api.signals
        from .access import install
        install()  # contrôle d'accès par module sur toutes les vues de l'API
