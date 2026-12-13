from django.db import IntegrityError, transaction
from django.http import HttpResponse, JsonResponse
from rest_framework.exceptions import APIException
from rest_framework_simplejwt.authentication import JWTAuthentication

from .models import IdempotentRequest

HEADER = 'Idempotency-Key'
MAX_KEY_LENGTH = 100
UNSAFE_METHODS = {'POST', 'PUT', 'PATCH', 'DELETE'}


def _jwt_user(request):
    """Utilisateur du jeton JWT (l'authentification DRF n'a pas encore eu lieu à ce stade)."""
    try:
        result = JWTAuthentication().authenticate(request)
    except APIException:
        return None
    return result[0] if result else None


def _replay(record, request):
    if record.method != request.method or record.path != request.path:
        return JsonResponse(
            {'detail': "Cet identifiant d'envoi a déjà servi pour une autre opération."}, status=422)
    response = HttpResponse(bytes(record.body), status=record.status_code, content_type=record.content_type or None)
    response['Idempotent-Replayed'] = 'true'
    return response


class IdempotencyMiddleware:
    """
    Exécute une seule fois une requête d'écriture portant l'en-tête ``Idempotency-Key``.

    - Première réception : la vue s'exécute dans une transaction avec l'enregistrement de la clé ;
      une réponse 2xx est mémorisée, une erreur serveur (5xx) annule tout pour permettre un nouvel essai,
      une erreur de saisie (4xx) n'est pas mémorisée.
    - Réceptions suivantes (même utilisateur, même clé) : la réponse mémorisée est renvoyée telle quelle,
      avec l'en-tête ``Idempotent-Replayed: true``.
    Les requêtes sans en-tête ou sans jeton valide sont traitées normalement.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        key = request.headers.get(HEADER, '').strip()
        if request.method not in UNSAFE_METHODS or not key:
            return self.get_response(request)
        if len(key) > MAX_KEY_LENGTH:
            return JsonResponse({'detail': f"En-tête {HEADER} trop long ({MAX_KEY_LENGTH} caractères au plus)."},
                                status=400)
        user = _jwt_user(request)
        if user is None:
            return self.get_response(request)

        existing = IdempotentRequest.objects.filter(user=user, key=key).first()
        if existing:
            return _replay(existing, request)

        with transaction.atomic():
            response = self.get_response(request)
            if response.status_code >= 500:
                transaction.set_rollback(True)
                return response
            if not 200 <= response.status_code < 300 or getattr(response, 'streaming', False):
                return response
            try:
                with transaction.atomic():
                    IdempotentRequest.objects.create(
                        user=user, key=key, method=request.method, path=request.path,
                        status_code=response.status_code, content_type=response.get('Content-Type', ''),
                        body=response.content)
            except IntegrityError:
                # Le même envoi a abouti entre-temps (deux essais simultanés) : on annule celui-ci.
                transaction.set_rollback(True)
                existing = IdempotentRequest.objects.filter(user=user, key=key).first()
                return _replay(existing, request) if existing else response
        return response
