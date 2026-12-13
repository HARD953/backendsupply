"""
Connexion et déconnexion, avec contrôle de l'application utilisée et journal (AccessEvent).

Chaque client s'annonce avec l'en-tête X-Client-App : « dashboard », « terrain » ou « commerce ».
Un compte n'entre que dans les applications que « Comptes & accès » lui ouvre.
"""
from django.contrib.auth.models import User
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.views import TokenObtainPairView

from .models import AccessEvent
from .scoping import is_super_user

APPS = {code for code, _ in AccessEvent.APPS}
APP_FLAGS = {'dashboard': 'access_dashboard', 'terrain': 'access_terrain', 'commerce': 'access_commerce'}


def client_app(request):
    app = (request.headers.get('X-Client-App') or '').strip().lower()
    return app if app in APPS else 'autre'


def app_allowed(user, app):
    """
    L'équipe LanfiaLink entre partout ; sinon selon les accès du profil (sans profil : accès par défaut).
    Un client qui ne s'annonce pas est traité comme le dashboard : omettre l'en-tête ne contourne rien.
    """
    if is_super_user(user):
        return True
    app = app if app in APP_FLAGS else 'dashboard'
    profile = getattr(user, 'profile', None)
    return True if profile is None else getattr(profile, APP_FLAGS[app])


def record(request, event, user=None, username=''):
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '')
    AccessEvent.objects.create(
        user=user, username=(user.username if user else username)[:150], app=client_app(request), event=event,
        ip=(forwarded.split(',')[0].strip() or request.META.get('REMOTE_ADDR')) or None,
        user_agent=request.META.get('HTTP_USER_AGENT', '')[:255],
    )


class LoginView(TokenObtainPairView):
    """POST /api/token/ : jetons JWT si les identifiants sont bons ET l'application est ouverte au compte."""

    def post(self, request, *args, **kwargs):
        username = str(request.data.get('username', ''))
        try:
            response = super().post(request, *args, **kwargs)
        except Exception:
            record(request, 'echec', username=username)
            raise
        user = User.objects.get(username=username)
        if not app_allowed(user, client_app(request)):
            record(request, 'refus', user=user)
            return Response({'detail': "Ce compte n'a pas accès à cette application. Contactez votre administrateur."},
                            status=status.HTTP_403_FORBIDDEN)
        record(request, 'connexion', user=user)
        return response


class LogoutView(APIView):
    """POST /api/auth/logout/ : trace la déconnexion (les jetons sont supprimés côté application)."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        record(request, 'deconnexion', user=request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)



from rest_framework_simplejwt.exceptions import InvalidToken  # noqa: E402
from rest_framework_simplejwt.serializers import TokenRefreshSerializer  # noqa: E402


class SafeTokenRefreshSerializer(TokenRefreshSerializer):
    """Jeton d'un compte supprimé : refus propre (401) au lieu d'une erreur serveur, le dashboard renvoie à la connexion."""

    def validate(self, attrs):
        try:
            return super().validate(attrs)
        except User.DoesNotExist:
            raise InvalidToken("Ce compte n'existe plus.")
