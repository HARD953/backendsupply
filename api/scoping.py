"""
Périmètre de données d'un utilisateur : quels points de vente il peut voir et modifier.
Toutes les vues sur les points de vente doivent passer par points_of_sale_for().
"""
from django.db.models import Q
from rest_framework.exceptions import NotFound

from .models import PointOfSale


def is_super_user(user):
    """SuperU (rôle applicatif) ou superutilisateur Django : accès à toute la plateforme."""
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser:
        return True
    profile = getattr(user, "profile", None)
    return bool(profile and profile.role and profile.role.name == "SuperU")


def can_supervise(user):
    """SuperU ou rôle avec le droit « Commerciaux » ou « Activations » : supervise les équipes terrain."""
    if is_super_user(user):
        return True
    profile = getattr(user, "profile", None) if user and user.is_authenticated else None
    role = profile.role if profile else None
    return bool(role and (role.commerciaux or role.activations))


def points_of_sale_for(user, market=True):
    """
    - SuperU : tous les points de vente
    - Commercial mobile : PDV (nature 'pdv') de ses communes + ceux qu'il a collectés
    - Profil établissement : ses PDV directs + ceux de son portefeuille
    - Autre utilisateur : les PDV qu'il a collectés
    - Anonyme : rien
    market=False : sans la base terrain ouverte par l'offre Marché / Complète (stocks, catalogues : seul le réseau
    propre de l'établissement compte, jamais l'inventaire d'autres commerces)
    """
    if not user or not user.is_authenticated:
        return PointOfSale.objects.none()
    if is_super_user(user):
        return PointOfSale.objects.all()

    scope = Q(user=user)

    vendor = getattr(user, "mobile_vendor", None)
    if vendor is not None:
        scope |= Q(nature="pdv", commune__in=vendor.zones or [])

    profile = getattr(user, "profile", None)
    if profile is not None:
        scope |= Q(users=profile)
        if profile.portefeuille_id:
            scope |= Q(portefeuilles=profile.portefeuille_id)
        # Compte d'un distributeur principal : ses secondaires (réassort, transferts, classement)
        scope |= Q(parent__in=profile.points_of_sale.filter(nature="distributeur_principal"))

    # Établissement : ses distributeurs, et la base terrain que son offre ouvre
    establishments = list(establishments_of(user))
    if establishments:
        scope |= Q(establishment__in=establishments)
        if market and any(e.sees_points_of_sale for e in establishments):
            scope |= Q(nature="pdv") & ~Q(type="pushcart")
        if market and any(e.sees_pushcarts for e in establishments):
            scope |= Q(type="pushcart")

    return PointOfSale.objects.filter(scope).distinct()


DISTRIBUTOR_NATURES = ("distributeur_principal", "distributeur_secondaire")


def stock_points_of_sale_for(user):
    """
    Périmètre de l'écran Stock & produits (produits, variantes, mouvements, vue d'ensemble) :
    - SuperU : tout
    - Établissement : ses distributeurs (et leurs secondaires), jamais les boutiques ni les pushcarts
    - Distributeur : ses dépôts et les secondaires de ses principaux
    - Boutique / pushcart : ses propres points de vente
    Contrairement à points_of_sale_for(), ni les PDV collectés, ni le portefeuille, ni les communes d'un
    commercial n'ouvrent l'accès à un stock : on ne voit que l'inventaire de son propre réseau.
    """
    if not user or not user.is_authenticated:
        return PointOfSale.objects.none()
    if is_super_user(user):
        return PointOfSale.objects.all()

    scope = Q(pk__in=[])
    establishments = list(establishments_of(user))
    if establishments:
        scope |= Q(establishment__in=establishments) | Q(parent__establishment__in=establishments)
    profile = getattr(user, "profile", None)
    if profile is not None:
        mine = profile.points_of_sale.all()
        scope |= Q(pk__in=mine) | Q(parent__in=mine.filter(nature="distributeur_principal"))

    qs = PointOfSale.objects.filter(scope)
    if account_kind(user) != "boutique":
        qs = qs.filter(nature__in=DISTRIBUTOR_NATURES)
    return qs.distinct()


def establishments_of(user):
    """Établissements auxquels le compte est rattaché (Comptes & accès)."""
    from lanfia.models import Client
    if not user or not user.is_authenticated:
        return Client.objects.none()
    return Client.objects.filter(users=user)


def account_kind(user):
    """
    Ce que représente le compte (mêmes règles que l'accueil) : 'equipe' (LanfiaLink), 'etablissement',
    'distributeur_principal', 'distributeur_secondaire', 'boutique' (point de vente ou pushcart) ou 'autre'.
    Le dashboard n'affiche à chacun que les écrans de son métier (en plus de ses droits).
    """
    if is_super_user(user):
        return 'equipe'
    if establishments_of(user).exists():
        return 'etablissement'
    profile = getattr(user, 'profile', None)
    mine = profile.points_of_sale.filter(merged_into__isnull=True) if profile else PointOfSale.objects.none()
    natures = set(mine.values_list('nature', flat=True))
    if 'distributeur_principal' in natures:
        return 'distributeur_principal'
    if 'distributeur_secondaire' in natures:
        return 'distributeur_secondaire'
    if natures and not can_supervise(user):
        return 'boutique'
    return 'autre'


def offer_rights(user):
    """Ce que l'offre des établissements du compte ouvre (l'équipe LanfiaLink a tout)."""
    if is_super_user(user):
        return {'network': True, 'points_of_sale': True, 'pushcarts': True, 'app_orders': True}
    establishments = list(establishments_of(user))
    return {
        'network': any(e.has_network for e in establishments),
        'points_of_sale': any(e.sees_points_of_sale for e in establishments),
        'pushcarts': any(e.sees_pushcarts for e in establishments),
        'app_orders': any(e.receives_app_orders for e in establishments),
    }


def current_vendor(user):
    """Profil commercial mobile de l'utilisateur, ou 404 explicite s'il n'en a pas."""
    vendor = getattr(user, "mobile_vendor", None)
    if vendor is None:
        raise NotFound("Aucun profil commercial n'est associé à cet utilisateur.")
    return vendor


def team_users(user):
    """
    Utilisateurs qu'un compte peut voir dans les listes d'agents (affectation de missions, tournées) :
    SuperU tous ; superviseur ses commerciaux, les comptes qu'il a créés et lui-même ; sinon lui-même.
    """
    from django.contrib.auth.models import User
    users = User.objects.filter(is_active=True)
    if is_super_user(user):
        return users
    if not can_supervise(user):
        return users.filter(pk=user.pk)
    return users.filter(
        Q(pk=user.pk) | Q(mobile_vendor__point_of_sale__in=points_of_sale_for(user)) | Q(profile__owner=user)
    ).distinct()


def own_brands(user):
    """
    Marques qu'un compte établissement peut voir : les siennes et les concurrents anonymes de ses catégories.
    None = pas de restriction (équipe LanfiaLink, agents et comptes sans établissement).
    """
    from lanfia.models import Brand
    if is_super_user(user):
        return None
    establishments = establishments_of(user)
    if not establishments.exists():
        return None
    own = Brand.objects.filter(client__in=establishments)
    if not own.exists():
        return None  # distributeur multimarque, sans marque propre : pas de restriction
    # Concurrents anonymes, seulement sur ses catégories (ou sans catégorie renseignée)
    categories = [c for c in own.values_list('category', flat=True).distinct() if c]
    return Brand.objects.filter(Q(client__in=establishments)
                                | Q(is_competitor=True, client__isnull=True, category__in=categories)
                                | Q(is_competitor=True, client__isnull=True, category=''))
