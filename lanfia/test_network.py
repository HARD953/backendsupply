"""Réseau de distribution, offres des établissements, comptes & accès, journal de connexion."""
from datetime import date
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from api.models import (AccessEvent, MobileVendor, PointOfSale, Product, ProductVariant, Purchase, Role, Sale,
                        SalePOS, UserProfile, VendorActivity)

from .models import Client


def make_pos(user, name, nature='pdv', type_='boutique', **extra):
    return PointOfSale.objects.create(user=user, name=name, owner='O', phone='0700000000', address='A',
                                      district='ABIDJAN', region='ABIDJAN', commune='COCODY', type=type_,
                                      nature=nature, registration_date=date.today(), **extra)


class NetworkTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.lanfia = User.objects.create_superuser('equipe', password='x')
        cls.role = Role.objects.create(name='Gestionnaire', distributeurs=True, inventaire=True, utilisateur=True,
                                       tableau=True, prospects=True)
        cls.manager = User.objects.create_user('gestion', password='x')
        UserProfile.objects.create(user=cls.manager, role=cls.role)
        cls.est = Client.objects.create(name='Distrib CI', type='distributeur', offer='reseau')
        cls.est.users.add(cls.manager)
        cls.principal = make_pos(cls.lanfia, 'Principal', 'distributeur_principal', 'grossiste', establishment=cls.est)
        cls.secondary = make_pos(cls.lanfia, 'Secondaire', 'distributeur_secondaire', 'demi_grossiste',
                                 establishment=cls.est, parent=cls.principal)
        cls.shop = make_pos(cls.lanfia, 'Boutique Awa')
        cls.cart = make_pos(cls.lanfia, 'Pushcart Ali', type_='pushcart', pushcart_type='pushcart')
        product = Product.objects.create(name='Jus 1L', sku='JUS1', point_of_sale=cls.principal)
        cls.variant = ProductVariant.objects.create(product=product, price=500, current_stock=100)

    def api(self, user, app='dashboard'):
        client = APIClient(HTTP_X_CLIENT_APP=app)
        client.force_authenticate(user)
        return client

    def kinds(self, user, kind):
        data = self.api(user).get(f'/api/points-of-vente/?kind={kind}&page_size=100').json()
        return {row['name'] for row in (data['results'] if isinstance(data, dict) else data)}

    # ── Offres ──────────────────────────────────────────────────────────────
    def test_offer_opens_the_field_base(self):
        self.assertEqual(self.kinds(self.manager, 'distributeurs'), {'Principal', 'Secondaire'})
        self.assertEqual(self.kinds(self.manager, 'boutiques'), set())
        Client.objects.filter(pk=self.est.pk).update(offer='reseau_marche')
        self.assertEqual(self.kinds(self.manager, 'boutiques'), {'Boutique Awa'})
        self.assertEqual(self.kinds(self.manager, 'pushcarts'), set())
        Client.objects.filter(pk=self.est.pk).update(offer='complet')
        self.assertEqual(self.kinds(self.manager, 'pushcarts'), {'Pushcart Ali'})
        me = self.api(self.manager).get('/api/me/').json()
        self.assertTrue(me['offer']['pushcarts'])

    def test_secondary_must_hang_under_a_principal(self):
        r = self.api(self.manager).post('/api/points-of-vente/', {
            'name': 'Sec 2', 'owner': 'O', 'phone': '0701', 'address': 'A', 'district': 'ABIDJAN', 'region': 'ABIDJAN',
            'commune': 'COCODY', 'type': 'demi_grossiste', 'nature': 'distributeur_secondaire',
            'registration_date': str(date.today()), 'parent': self.secondary.id}, format='json')
        self.assertEqual(r.status_code, 400)
        r = self.api(self.manager).post('/api/points-of-vente/', {
            'name': 'Sec 2', 'owner': 'O', 'phone': '0701', 'address': 'A', 'district': 'ABIDJAN', 'region': 'ABIDJAN',
            'commune': 'COCODY', 'type': 'demi_grossiste', 'nature': 'distributeur_secondaire',
            'registration_date': str(date.today()), 'parent': self.principal.id}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(PointOfSale.objects.get(name='Sec 2').establishment, self.est)  # rattachement automatique

    # ── Transferts ──────────────────────────────────────────────────────────
    def test_transfer_with_reception_and_gap(self):
        client = self.api(self.manager)
        r = client.post('/api/network/transfers/', {'source': self.principal.id, 'destination': self.secondary.id,
                                                    'items': [{'variant': self.variant.id, 'quantity': 30}]}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.variant.refresh_from_db()
        self.assertEqual(self.variant.current_stock, 70)
        item, transfer_id = r.json()['items'][0]['id'], r.json()['id']
        # Un transfert entre dépôts se livre : pas de réception tant qu'il n'est confié à personne
        r = client.post(f"/api/network/transfers/{transfer_id}/receive/", {'items': {str(item): 28}}, format='json')
        self.assertEqual(r.status_code, 400)
        r = client.post('/api/deliveries/runs/', {'distributor': self.principal.id, 'transfers': [transfer_id],
                                                  'driver_name': 'Livreur Bamba'}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        r = client.post(f"/api/network/transfers/{transfer_id}/receive/", {'items': {str(item): 28}}, format='json')
        self.assertEqual(r.json()['status'], 'recu_ecart')
        from lanfia.models import DeliveryStop
        stop = DeliveryStop.objects.get(transfer_id=transfer_id)
        self.assertEqual((stop.status, stop.run.status), ('livree', 'terminee'))  # la réception a clos la livraison
        received = ProductVariant.objects.get(source_variant=self.variant)
        self.assertEqual((received.current_stock, received.product.point_of_sale), (28, self.secondary))
        self.assertTrue(self.secondary.events.filter(type='transfert').exists())

    def test_transfer_rejects_overdraw_and_cancel_restores_stock(self):
        client = self.api(self.manager)
        r = client.post('/api/network/transfers/', {'source': self.principal.id, 'destination': self.secondary.id,
                                                    'items': [{'variant': self.variant.id, 'quantity': 500}]}, format='json')
        self.assertEqual(r.status_code, 400)
        r = client.post('/api/network/transfers/', {'source': self.principal.id, 'destination': self.secondary.id,
                                                    'items': [{'variant': self.variant.id, 'quantity': 10}]}, format='json')
        client.post(f"/api/network/transfers/{r.json()['id']}/cancel/", {}, format='json')
        self.variant.refresh_from_db()
        self.assertEqual(self.variant.current_stock, 100)

    # ── Ventes terrain ──────────────────────────────────────────────────────
    def test_field_sales_show_client_and_distributor(self):
        vendor_user = User.objects.create_user('com1', password='x')
        vendor = MobileVendor.objects.create(user=vendor_user, point_of_sale=self.secondary, first_name='Koffi',
                                             last_name='A', phone='0755', zones=['COCODY'], is_approved=True)
        activity = VendorActivity.objects.create(vendor=vendor, activity_type='sale', quantity_assignes=10)
        SalePOS.objects.create(product_variant=self.variant, customer=self.shop, quantity=2, total_amount=1000,
                               vendor=vendor, vendor_activity=activity)
        buyer = Purchase.objects.create(vendor=vendor, first_name='Ali', last_name='P', zone='Riviera', base='COCODY',
                                        amount=Decimal('0'), phone='0799887766', pushcard_type='pushcart')
        Sale.objects.create(product_variant=self.variant, customer=buyer, quantity=3, total_amount=1500, vendor=vendor,
                            vendor_activity=activity)
        data = self.api(self.manager).get('/api/network/field-sales/?group=client').json()
        self.assertEqual(data['totals']['sales'], 2)
        by_kind = {r['kind']: r for r in data['rows']}
        self.assertEqual(by_kind['pdv']['client_name'], 'Boutique Awa')
        self.assertEqual(by_kind['pushcart']['distributors'], ['Principal'])
        self.assertTrue(by_kind['pushcart']['merchant_id'].startswith('LL-CI-'))
        self.assertTrue(self.shop.events.filter(type='vente').exists())
        # le commercial ne voit que ses ventes, depuis l'app
        own = self.api(vendor_user, 'terrain').get('/api/network/field-sales/').json()
        self.assertEqual(own['totals']['sales'], 2)

    # ── Comptes & accès ─────────────────────────────────────────────────────
    def test_accounts_single_place_and_app_access(self):
        admin = self.api(self.manager)
        r = admin.post('/api/accounts/', {'username': 'boutique_awa', 'password': 'Awa-2026!secret',
                                          'first_name': 'Awa', 'points_of_sale': [self.secondary.id],
                                          'establishments': [self.est.id], 'access_dashboard': False,
                                          'access_terrain': False, 'access_commerce': True}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()['kind'], 'distributeur')
        login = APIClient(HTTP_X_CLIENT_APP='dashboard')
        r = login.post('/api/token/', {'username': 'boutique_awa', 'password': 'Awa-2026!secret'}, format='json')
        self.assertEqual(r.status_code, 403)
        login = APIClient(HTTP_X_CLIENT_APP='commerce')
        self.assertEqual(login.post('/api/token/', {'username': 'boutique_awa', 'password': 'Awa-2026!secret'},
                                    format='json').status_code, 200)
        login.post('/api/token/', {'username': 'boutique_awa', 'password': 'mauvais'}, format='json')
        events = list(AccessEvent.objects.filter(username='boutique_awa').values_list('app', 'event'))
        self.assertIn(('dashboard', 'refus'), events)
        self.assertIn(('commerce', 'connexion'), events)
        self.assertIn(('commerce', 'echec'), events)
        journal = admin.get('/api/accounts/events/?search=boutique_awa').json()
        self.assertEqual(len(journal), 3)

    def test_establishment_admin_cannot_reach_other_accounts_or_give_superu(self):
        stranger = User.objects.create_user('autre', password='x')
        admin = self.api(self.manager)
        self.assertEqual(admin.get(f'/api/accounts/{stranger.id}/').status_code, 404)
        superu = Role.objects.create(name='SuperU')
        r = admin.post('/api/accounts/', {'username': 'pirate', 'password': 'Pirate-2026!x', 'role': superu.id},
                       format='json')
        self.assertEqual(r.status_code, 403)

    def test_suspension_and_commercial_profile(self):
        admin = self.api(self.manager)
        r = admin.post('/api/accounts/', {'username': 'koffi', 'password': 'Koffi-2026!x', 'first_name': 'Koffi',
                                          'establishments': [self.est.id],
                                          'commercial': {'distributor': self.secondary.id, 'phone': '0711223344',
                                                         'zones': ['cocody']}}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()['commercial']['zones'], ['COCODY'])
        uid = r.json()['id']
        admin.patch(f'/api/accounts/{uid}/', {'is_active': False}, format='json')
        login = APIClient(HTTP_X_CLIENT_APP='terrain')
        self.assertEqual(login.post('/api/token/', {'username': 'koffi', 'password': 'Koffi-2026!x'},
                                    format='json').status_code, 401)

    def test_app_orders_only_with_complete_offer(self):
        shop_user = User.objects.create_user('shop', password='x')
        profile = UserProfile.objects.create(user=shop_user)
        profile.points_of_sale.add(self.shop)
        app = self.api(shop_user, 'commerce')
        self.assertEqual(app.get('/api/boutique/suppliers/').json(), [])
        Client.objects.filter(pk=self.est.pk).update(offer='complet')
        self.assertEqual([s['name'] for s in app.get('/api/boutique/suppliers/').json()], ['Principal'])
