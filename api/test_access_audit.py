"""
Audit des droits d'accès, endpoint par endpoint et rôle par rôle.

Jeu de données : les commandes de démo (setup_local, setup_demo, deux boutiques, un commercial).
Pour chaque rôle « terrain » (boutique, commercial) :
  1. chaque liste de l'API est lue et ne doit contenir aucune donnée d'un autre commerçant
     (nom, téléphone ou Merchant ID d'une boutique hors de son périmètre, identifiant d'un autre utilisateur) ;
  2. chaque objet visible par l'admin mais pas par ce rôle doit rester introuvable en lecture,
     modification et suppression ;
  3. les référentiels (produits, rôles, utilisateurs, découpage…) ne sont modifiables que par l'équipe LanfiaLink.
Un visiteur anonyme ne doit rien obtenir (401).

Lancer : python manage.py test api.test_access_audit
"""
import io
import re

from django.db.models import Q

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import URLPattern, URLResolver, get_resolver
from rest_framework.test import APIClient

from api.models import PointOfSale, Role, UserProfile
from api.scoping import points_of_sale_for

PASSWORD = 'Audit-acces-2026'

# Routes publiques par conception (authentification propre ou signature) ou hors périmètre de l'audit.
SKIP = ('api/token', 'api/payments/webhook', 'api/messages/webhook', 'api/partner/', 'api/configuration/export')

# Listes de référence lisibles par tout compte connecté (catalogue, découpage, fournisseurs).
SHARED_READ = {
    'api/categories/', 'api/suppliers/', 'api/products/', 'api/products-formats/', 'api/product-variants/',
    'api/districts/', 'api/villes/', 'api/quartiers/', 'api/brands/', 'api/tracked-products/',
    'api/boutique/suppliers/', 'api/boutique/catalog/', 'api/financing/partners/',
}

# Référentiels : création réservée à l'équipe LanfiaLink.
REFERENTIALS = {
    'api/categories/': {'name': 'Piratée'},
    'api/products/': {'name': 'Piraté'},
    'api/roles/': {'name': 'Pirate'},
    'api/permissions/': {'name': 'pirate'},
    'api/users/': {'username': 'pirate'},
    'api/districts/': {'name': 'PIRATE'},
    'api/villes/': {'name': 'PIRATE'},
    'api/quartiers/': {'name': 'PIRATE'},
    'api/brands/': {'name': 'Pirate'},
    'api/clients/': {'name': 'Pirate'},
    'api/api-clients/': {'name': 'Pirate'},
    'api/financing/partners/': {'name': 'Pirate'},
    'api/portefeuilles/': {'name': 'Pirate'},
    'api/activations/campaigns/': {'name': 'Pirate'},
    'api/segments/': {'name': 'Pirate'},
}


# Variantes paginées des listes (autre chemin de code dans la même vue) : auditées comme les listes.
PAGINATED = ['api/orders/?page=1&page_size=200', 'api/points-of-vente/?page=1&page_size=200',
             'api/stock-movements/?page=1&page_size=200', 'api/payments/?page=1&page_size=200',
             'api/payments/receivables/?page=1&page_size=200', 'api/payments/by-pos/?page=1&page_size=200']

STAFF_ONLY = ['api/categories/', 'api/roles/', 'api/permissions/', 'api/districts/', 'api/villes/', 'api/quartiers/',
              'api/brands/', 'api/clients/', 'api/api-clients/', 'api/financing/partners/']


def routes():
    """(chemin, a_un_parametre) pour toutes les routes de l'API (format DRF exclu)."""
    out = []

    def walk(patterns, prefix):
        for p in patterns:
            if isinstance(p, URLResolver):
                walk(p.url_patterns, prefix + str(p.pattern))
            elif isinstance(p, URLPattern):
                path = prefix + str(p.pattern)
                if not path.startswith('api/') or 'format' in path:
                    continue
                out.append(path)
    walk(get_resolver().url_patterns, '')
    clean = []
    for path in out:
        path = path.replace('^', '').replace('$', '')
        if path.startswith(SKIP):
            continue
        clean.append(path)
    return sorted(set(clean))


def rows_of(data):
    if isinstance(data, dict) and isinstance(data.get('results'), list):
        return data['results']
    return data if isinstance(data, list) else []


@override_settings(DEBUG=True)
class AccessAuditTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        out = io.StringIO()
        with override_settings(DEBUG=True):
            call_command('setup_local', password=PASSWORD, stdout=out)
            call_command('setup_demo', outlets=24, stdout=out)
            call_command('setup_local_merchant', username='shop_cocody_a', password=PASSWORD, commune='COCODY', stdout=out)
            call_command('setup_local_merchant', username='shop_abobo_b', password=PASSWORD, commune='ABOBO', stdout=out)
            call_command('setup_local_vendor', username='agent_terrain_c', password=PASSWORD, stdout=out)
        cls.admin = User.objects.get(username='admin')
        # Distributeur utilisant le dashboard : droits de menu « métier », périmètre = son dépôt d'Abobo.
        role = Role.objects.create(name='Distributeur (audit)', **{n: True for n in Role.MENU_PERMISSIONS
                                                                   if n not in ('configuration', 'api', 'clients')})
        distributor = User.objects.create_user('distrib_abobo_d', password=PASSWORD)
        profile = UserProfile.objects.create(user=distributor, role=role, establishment_name='Dépôt audit',
                                             establishment_address='Abobo', establishment_type='grossiste')
        profile.points_of_sale.set(PointOfSale.objects.filter(name='Distributeur Démo Abobo'))
        cls.roles = {name: User.objects.get(username=name)
                     for name in ('shop_cocody_a', 'agent_terrain_c', 'distrib_abobo_d')}

    def client_for(self, user):
        client = APIClient()
        if user:
            client.force_authenticate(user)
        return client

    def foreign_markers(self, user):
        """Chaînes qui ne doivent jamais apparaître dans les réponses données à `user`."""
        visible = set(points_of_sale_for(user).values_list('id', flat=True))
        # Contreparties légitimes : le client d'un distributeur, le fournisseur d'une boutique.
        from api.models import Order
        orders = Order.objects.filter(Q(point_of_sale__in=visible) | Q(buyer_pos__in=visible))
        visible |= set(orders.values_list('point_of_sale', flat=True)) | set(
            orders.exclude(buyer_pos=None).values_list('buyer_pos', flat=True))
        markers = set()
        # Boutiques (nature pdv) hors périmètre ; les distributeurs sont publics (on leur commande).
        for pos in PointOfSale.objects.filter(nature='pdv').exclude(id__in=visible):
            for value in (pos.name, pos.phone, pos.merchant_id):
                if value and len(str(value)) >= 6:
                    markers.add(str(value))
        markers -= {str(v) for p in PointOfSale.objects.filter(id__in=visible)
                    for v in (p.name, p.phone, p.merchant_id) if v}
        for other in User.objects.exclude(pk=user.pk).exclude(username='admin'):
            if len(other.username) >= 6:
                markers.add(f'"{other.username}"')
        return markers

    def list_routes(self):
        return [r for r in routes() if '<' not in r and '(?P' not in r] + PAGINATED

    def test_anonymous_gets_nothing(self):
        client = self.client_for(None)
        open_routes = []
        for route in self.list_routes():
            r = client.get('/' + route)
            if r.status_code not in (401, 403, 405):
                open_routes.append(f'{route} → {r.status_code}')
        self.assertEqual(open_routes, [], 'Routes accessibles sans connexion')

    def test_lists_do_not_leak_other_merchants(self):
        leaks = []
        for name, user in self.roles.items():
            client = self.client_for(user)
            markers = self.foreign_markers(user)
            for route in self.list_routes():
                if route in SHARED_READ:
                    continue
                r = client.get('/' + route)
                if r.status_code != 200 or 'json' not in r.get('Content-Type', ''):
                    continue
                body = r.content.decode('utf-8')
                found = sorted(m for m in markers if m in body)
                if found:
                    leaks.append(f'[{name}] {route} expose {len(found)} donnée(s) étrangère(s), ex. {found[:3]}')
        self.assertEqual(leaks, [], '\n'.join(leaks))

    def test_foreign_objects_are_unreachable(self):
        admin = self.client_for(self.admin)
        problems = []
        detail_routes = [r for r in routes() if re.search(r'\(\?P<pk>|<int:pk>|<int:id>', r)
                         and r.rstrip('/').endswith(('>[^/.]+)', '>', ')'))]
        for name, user in self.roles.items():
            client = self.client_for(user)
            for route in detail_routes:
                base = re.split(r'\(\?P<|<int:', route)[0]
                listing = admin.get('/' + base)
                if listing.status_code != 200:
                    continue
                admin_ids = {row.get('id') for row in rows_of(listing.json()) if isinstance(row, dict)}
                mine = client.get('/' + base)
                my_ids = ({row.get('id') for row in rows_of(mine.json()) if isinstance(row, dict)}
                          if mine.status_code == 200 else set())
                foreign = sorted(i for i in admin_ids - my_ids if i is not None)[:2]
                if base in SHARED_READ:
                    foreign = sorted(i for i in admin_ids if i is not None)[:1]
                for obj_id in foreign:
                    url = f'/{base}{obj_id}/'
                    if base not in SHARED_READ:
                        g = client.get(url)
                        if g.status_code == 200:
                            problems.append(f'[{name}] GET {url} → 200')
                    p = client.patch(url, {}, format='json')
                    if p.status_code in (200, 201):
                        problems.append(f'[{name}] PATCH {url} → {p.status_code}')
                    d = client.delete(url)
                    if d.status_code in (200, 202, 204):
                        problems.append(f'[{name}] DELETE {url} → {d.status_code}')
        self.assertEqual(problems, [], '\n'.join(problems))

    def test_referentials_are_reserved_to_staff(self):
        problems = []
        for name, user in self.roles.items():
            client = self.client_for(user)
            # Le distributeur gère ses utilisateurs, produits, campagnes et ciblages (droits de menu) ;
            # les référentiels communs restent réservés à l'équipe LanfiaLink.
            routes_to_check = (STAFF_ONLY if name.startswith('distrib') else REFERENTIALS)
            for route, payload in ((r, REFERENTIALS[r]) for r in routes_to_check):
                r = client.post('/' + route, payload, format='json')
                if r.status_code not in (401, 403, 405):
                    problems.append(f'[{name}] POST /{route} → {r.status_code}')
        self.assertEqual(problems, [], '\n'.join(problems))

    def test_no_privilege_escalation_through_users_or_portfolios(self):
        distributor = self.roles['distrib_abobo_d']
        client = self.client_for(distributor)
        superu = Role.objects.get(name='SuperU')
        foreign = PointOfSale.objects.exclude(id__in=points_of_sale_for(distributor)).filter(nature='pdv').first()
        new_user = {'username': 'sous_compte_x', 'email': 'x@example.com', 'password': PASSWORD}
        r = client.post('/api/users/', {'user': new_user, 'role_id': superu.id,
                                        'establishment_name': 'X', 'establishment_address': 'A',
                                        'establishment_type': 'x'}, format='json')
        self.assertEqual(r.status_code, 400, 'Un distributeur ne doit pas pouvoir créer un SuperU')
        r = client.post('/api/users/', {'user': new_user, 'points_of_sale_ids': [foreign.id],
                                        'establishment_name': 'X', 'establishment_address': 'A',
                                        'establishment_type': 'x'}, format='json')
        self.assertEqual(r.status_code, 400, "Rattacher un sous-compte à une boutique étrangère doit être refusé")
        r = client.post('/api/portefeuilles/', {'name': 'P', 'points_of_sale_ids': [foreign.id]}, format='json')
        self.assertEqual(r.status_code, 400, 'Un portefeuille ne peut pas contenir de boutique étrangère')
        r = client.patch(f'/api/roles/{superu.id}/', {'name': 'Renommé'}, format='json')
        self.assertIn(r.status_code, (403, 404))
