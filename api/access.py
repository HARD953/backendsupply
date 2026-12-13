"""
Contrôle d'accès par module, appliqué à TOUTES les vues DRF (voir ApiConfig.ready).

Trois profils d'utilisateurs connectés :
  - équipe LanfiaLink (SuperU) : tout ;
  - utilisateurs du dashboard : chaque route, en lecture comme en écriture, demande le droit d'un des modules qui
    l'utilisent (DASHBOARD_RULES). Retirer un droit coupe donc aussi les données, pas seulement le menu. Écrire
    demande en plus l'action cochée (créer, modifier, supprimer) ; exporter, l'action « exporter ». Une route qui
    n'est dans aucune règle est refusée ;
  - comptes des applications (Terrain, Commerce) : routes de leur application ; un commercial qui a aussi des
    droits de menu (superviseur) garde dans l'app les règles historiques (MOBILE_WRITE_RULES).

Le périmètre des données (quels points de vente, quelles commandes) reste géré dans chaque vue via
api.scoping.points_of_sale_for ; ce module décide seulement qui peut appeler quoi.
"""
import re

from rest_framework import permissions

from .scoping import is_super_user

# Routes publiques ou protégées autrement (jeton, signature de webhook, clé partenaire).
EXEMPT = ('token/', 'auth/', 'payments/webhook/', 'messages/webhook/', 'partner/')

# Routes ouvertes à tout compte connecté (son propre compte, ses notifications).
ALWAYS = ('me/', 'home/', 'configuration/', 'notifications/', 'boutique/', 'mobile-vendor/', 'dashboard/', 'push/')

# Routes des applications mobiles, ouvertes à tout compte connecté : chaque vue filtre déjà sur l'utilisateur
# (ses missions, ses visites, les boutiques de son périmètre) et contrôle elle-même les actions de supervision.
APP_ROUTES = (
    # LanfiaLink Terrain (commercial)
    'activations/missions/', 'activations/proofs/', 'availability/checks/', 'merchants/', 'points-of-vente/',
    'routes/', 'visits/', 'purchases/', 'sales/', 'vendor-activities/', 'audit/equipment/', 'audit/field-config/',
    # LanfiaLink Commerce (boutique)
    'points-vente/', 'salespos/',
    # Relevés de la concurrence (Terrain) : la vue limite aux points du périmètre
    'competition/',
)
# Lecture seule pour les applications (référentiels utiles au terrain).
APP_READ_ROUTES = ('activations/campaigns/', 'tracked-products/', 'districts/', 'villes/', 'quartiers/',
                   'network/field-sales/', 'performance/commissions/', 'invoices/')

SUPER = 'SuperU'
SHARED = 'partagé'  # lecture ouverte à tout compte du dashboard (référentiels utilisés par plusieurs écrans)

# Routes du dashboard : (préfixes, droits qui ouvrent la lecture, droits qui ouvrent l'écriture). Première règle qui
# correspond. Les écrans qui lisent une route sont listés pour chaque règle : ajouter un écran = ajouter son droit ici.
_PDV_READ = ('marche', 'distributeurs', 'dashboard_analytique', 'commande', 'commerciaux', 'prospects', 'financement',
             'inventaire', 'ciblage', 'activations', 'disponibilite', 'positions', 'paiements', 'analytique')
_PASSPORT_READ = ('dashboard_analytique', 'marche', 'ciblage', 'conformite', 'disponibilite', 'intelligence',
                  'prospects', 'activations', 'commerciaux')
DASHBOARD_RULES = [
    # Comptes & accès
    (('roles/', 'permissions/'), ('utilisateur',), (SUPER,)),
    (('users/', 'portefeuilles/', 'accounts/'), ('utilisateur',), ('utilisateur',)),
    # Référentiels communs : zones, catégories, marques, établissements, listes de filtres
    (('districts/', 'villes/', 'quartiers/', 'categories/'), (SHARED,), (SUPER,)),
    (('brands/', 'tracked-products/'), (SHARED,), ('disponibilite',)),  # Présence en rayon › Produits suivis
    (('clients/', 'mandates/'), (SHARED,), (SUPER,)),
    (('points-of-vente/filter-options/', 'performance/options/', 'performance/kpis/', 'performance/report/'),
     (SHARED,), (SUPER,)),
    (('performance/targets/',), (SHARED,), ('analytique',)),
    # Réseau
    (('network/commercials/',), ('commerciaux',), ('commerciaux',)),
    (('network/field-sales/',), ('prospects', 'commerciaux'), (SUPER,)),
    (('network/',), ('distributeurs', 'inventaire', 'marche', 'commande'), ('distributeurs', 'inventaire')),
    # Points de vente, fiches marchands, fiabilité des fiches (Analyse des points de vente › Merchant Graph)
    (('points-of-vente/agents-performance/',), ('dashboard_analytique',), (SUPER,)),
    (('duplicates/', 'intelligence/health/'), ('dashboard_analytique',), ('dashboard_analytique', 'marche')),
    (('points-vente/', 'points-of-vente/'), _PDV_READ,
     ('distributeurs', 'marche', 'positions', 'commerciaux', 'dashboard_analytique')),
    (('merchants/',), _PASSPORT_READ, ('dashboard_analytique', 'marche', 'distributeurs', 'positions', 'commerciaux',
                                       'activations')),
    (('visits/', 'scores/'), ('dashboard_analytique', 'ciblage', 'commerciaux', 'activations', 'disponibilite', 'marche'),
     ('dashboard_analytique', 'ciblage', 'distributeurs', 'positions', 'commerciaux', 'activations')),
    # Catalogue et stock
    (('products/', 'products-formats/', 'product-variants/', 'stock-movements/', 'stock-overview/', 'suppliers/'),
     ('inventaire', 'commande', 'analytique', 'disponibilite', 'commerciaux'), ('inventaire',)),
    (('pricing/',), ('inventaire', 'commande'), ('inventaire',)),
    (('stock-lots/', 'stock-counts/', 'supplier-orders/'), ('inventaire',), ('inventaire',)),
    # Commandes, livraisons, retours, factures, encaissements
    (('orders/', 'disputes/'), ('commande', 'paiements', 'financement'), ('commande',)),
    (('returns/',), ('commande',), ('commande',)),
    (('deliveries/',), ('commande', 'inventaire'), ('commande', 'inventaire')),
    (('fleet/',), ('commande', 'inventaire', 'distributeurs'), ('commande', 'inventaire', 'distributeurs')),
    (('invoices/', 'billing/', 'accounting/'), ('commande', 'paiements'), ('commande', 'paiements')),
    (('payments/',), ('paiements', 'commande', 'financement'), ('paiements',)),
    (('cash/',), ('paiements', 'commerciaux'), ('paiements', 'commerciaux')),
    (('financing/partners/',), ('financement',), (SUPER,)),
    (('financing/', 'credit/'), ('financement',), ('financement',)),
    # Commerciaux (stock confié, ventes terrain)
    (('mobile-vendors/', 'vendors/', 'vendor-performances/', 'vendor-activities/', 'purchases/', 'sales/',
      'salespos/'), ('commerciaux', 'prospects', 'commande'), ('commerciaux', 'prospects', 'commande')),
    # Terrain : tournées, campagnes, présence en rayon, audits
    (('segments/', 'routes/', 'white-space/'), ('ciblage', 'commerciaux', 'activations', 'disponibilite'),
     ('ciblage', 'commerciaux', 'activations', 'disponibilite')),
    (('activations/',), ('activations',), ('activations',)),
    (('availability/', 'audit/', 'competition/'), ('disponibilite',), ('disponibilite',)),
    # Pilotage
    (('performance/reports/',), ('analytique',), (SUPER,)),
    (('performance/campaigns/',), ('activations', 'analytique'), (SUPER,)),
    (('performance/',), ('analytique', 'commerciaux'), ('analytique', 'commerciaux')),
    (('intelligence/',), ('intelligence',), ('intelligence',)),
    # Administration
    (('compliance/',), ('conformite',), ('conformite',)),
    (('api-clients/',), ('api',), (SUPER,)),
    (('audit-log/', 'tokens/', 'token-transactions/'), (SUPER,), (SUPER,)),
]

# Applications mobiles : règles d'écriture historiques (lecture libre pour un compte qui a des droits de menu).
MOBILE_WRITE_RULES = [
    (('roles/', 'permissions/', 'districts/', 'villes/', 'quartiers/', 'tokens/', 'token-transactions/',
      'categories/'), (SUPER,)),
    (('users/', 'portefeuilles/', 'accounts/'), ('utilisateur',)),
    (('network/commercials/',), ('commerciaux',)),
    (('network/',), ('distributeurs', 'inventaire')),
    (('points-vente/', 'points-of-vente/', 'duplicates/'), ('distributeurs', 'marche', 'positions', 'commerciaux',
                                                            'dashboard_analytique')),
    (('products/', 'products-formats/', 'product-variants/', 'stock-movements/', 'suppliers/'), ('inventaire',)),
    (('orders/', 'disputes/'), ('commande',)),
    (('mobile-vendors/', 'vendors/', 'vendor-performances/', 'vendor-activities/', 'purchases/', 'sales/',
      'salespos/'), ('commerciaux', 'prospects')),
    (('activations/',), ('activations',)),
    (('segments/', 'routes/'), ('ciblage', 'commerciaux', 'activations')),
    (('availability/', 'tracked-products/', 'audit/'), ('disponibilite',)),
    (('visits/', 'merchants/', 'scores/'), ('distributeurs', 'dashboard_analytique', 'positions', 'commerciaux',
                                             'activations')),
    (('payments/',), ('paiements',)),
    (('performance/',), ('analytique', 'commerciaux', 'tableau')),
    (('cash/',), ('paiements', 'commerciaux')),
    (('clients/', 'mandates/', 'brands/', 'api-clients/', 'audit-log/', 'financing/partners/'), (SUPER,)),
]


def action_of(method, path):
    """create / update / delete selon la méthode ; un POST sur un objet existant (…/12/receive/) est une modification."""
    if method == 'DELETE':
        return 'delete'
    if method in ('PUT', 'PATCH'):
        return 'update'
    return 'update' if re.search(r'/\d+/', path) else 'create'


def is_export(path):
    return any(word in path for word in ('export', 'csv', 'download', 'print'))


def role_of(user):
    profile = getattr(user, 'profile', None)
    return profile.role if profile else None


def menu_flags(user):
    """Droits de menu du rôle de l'utilisateur (ensemble vide pour un compte d'application)."""
    from .models import Role
    profile = getattr(user, 'profile', None)
    role = profile.role if profile else None
    if not role:
        return set()
    return {name for name in Role.MENU_PERMISSIONS if getattr(role, name, False)}


def api_path(request):
    path = request.path
    return path.split('/api/', 1)[1] if '/api/' in path else None


def is_app_route(path, write):
    if path.startswith(APP_ROUTES):
        return True
    return not write and path.startswith(APP_READ_ROUTES)


def dashboard_rule(path):
    for prefixes, read, write in DASHBOARD_RULES:
        if path.startswith(prefixes):
            return read, write
    return None


def mobile_flags(path):
    for prefixes, flags in MOBILE_WRITE_RULES:
        if path.startswith(prefixes):
            return flags
    return None


def allowed(user, method, path, app='dashboard'):
    """True si `user` peut appeler `method` sur la route `path` (relative à /api/) depuis l'application `app`."""
    if path is None or path.startswith(EXEMPT):
        return True
    if not user or not user.is_authenticated:
        return True  # l'authentification est vérifiée par les autres permissions de la vue
    if is_super_user(user) or path == '' or path.startswith(ALWAYS):
        return True
    write = method not in permissions.SAFE_METHODS
    flags = menu_flags(user)
    role = role_of(user)
    if app in ('terrain', 'commerce'):
        if is_app_route(path, write):
            return True  # routes des applications : chaque vue ne renvoie que les données de l'utilisateur
        if not flags:
            return False
        needed = mobile_flags(path)
        if not write:
            return True
        if needed is None:
            return True
        if SUPER in needed:
            return False
        return any(role.can(f, action_of(method, path)) for f in flags & set(needed))
    # Dashboard (ou client qui ne s'annonce pas)
    if not flags:
        return is_app_route(path, write)  # compte d'application ouvert sur le dashboard : rien de plus
    rule = dashboard_rule(path)
    if rule is None:
        return False
    read, write_flags = rule
    if not write:
        if SHARED in read:
            return True
        if SUPER in read:
            return False
        if is_export(path):
            return any(role.can(f, 'export') for f in flags & set(read))
        return bool(flags & set(read))
    if SUPER in write_flags:
        return False
    action = 'export' if is_export(path) and method == 'POST' else action_of(method, path)
    return any(role.can(f, action) for f in flags & set(write_flags))


class ModuleAccess(permissions.BasePermission):
    message = "Votre rôle ne donne pas accès à cette fonction."

    def has_permission(self, request, view):
        from .auth_views import app_allowed, client_app
        if request.user and request.user.is_authenticated and not app_allowed(request.user, client_app(request)):
            self.message = "Ce compte n'a plus accès à cette application."
            return False
        return allowed(request.user, request.method, api_path(request), client_app(request))


def install():
    """Ajoute ModuleAccess aux permissions de toutes les vues DRF (y compris celles qui fixent les leurs)."""
    from rest_framework.views import APIView
    if getattr(APIView, '_module_access_installed', False):
        return
    original = APIView.get_permissions

    def get_permissions(self):
        return [*original(self), ModuleAccess()]

    APIView.get_permissions = get_permissions
    APIView._module_access_installed = True
