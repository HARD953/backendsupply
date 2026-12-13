from .services.events import set_current_request


class CurrentRequestMiddleware:
    """Mémorise la requête en cours pour attribuer les événements et l'audit au bon utilisateur."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        set_current_request(request)
        try:
            return self.get_response(request)
        finally:
            set_current_request(None)
