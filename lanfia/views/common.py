from rest_framework import permissions
from rest_framework.exceptions import PermissionDenied

from api.scoping import is_super_user, points_of_sale_for


class IsSuperUser(permissions.BasePermission):
    """Réservé à l'équipe LanfiaLink (rôle SuperU) : clients, partenaires, clés API, audit."""
    message = "Réservé aux administrateurs LanfiaLink."

    def has_permission(self, request, view):
        return is_super_user(request.user)


class ReadAllWriteSuperUser(permissions.BasePermission):
    """Lecture pour tout utilisateur connecté, écriture réservée à SuperU."""

    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False
        return request.method in permissions.SAFE_METHODS or is_super_user(request.user)


class CanManageCredit(permissions.BasePermission):
    """Crédit boutique : SuperU ou rôle avec le droit « Financement »."""
    message = "Réservé aux rôles ayant le droit « Financement »."

    def has_permission(self, request, view):
        if is_super_user(request.user):
            return True
        profile = getattr(request.user, 'profile', None) if request.user and request.user.is_authenticated else None
        return bool(profile and profile.role and profile.role.financement)


def outlets_for(request):
    return points_of_sale_for(request.user)


def ensure_outlet_in_scope(request, point_of_sale):
    if not outlets_for(request).filter(pk=point_of_sale.pk).exists():
        raise PermissionDenied("Ce point de vente n'est pas dans votre périmètre.")


def csv_list(value):
    return [v.strip() for v in (value or '').split(',') if v.strip()]
