"""
Circuit du stock dans le réseau : commande du secondaire → transfert → tournée du vendeur-livreur → réception ;
stock faible détecté → proposition confirmée → transfert ; chaque mouvement de stock relié à son opération.
Aussi : vendeurs-livreurs de l'établissement, comptes de distributeur et de point de vente, journal du marchand paginé.
"""
from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from api.models import MobileVendor, Order, Product, ProductVariant, Role, StockMovement, StockTransfer, UserProfile

from .models import Client, DeliveryStop
from .test_network import make_pos


class StockFlowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.lanfia = User.objects.create_superuser('equipe', password='x')
        role = Role.objects.create(name='Réseau', distributeurs=True, commande=True, inventaire=True, tableau=True)
        cls.manager = User.objects.create_user('gestion', password='x')
        UserProfile.objects.create(user=cls.manager, role=role)
        cls.est = Client.objects.create(name='Distrib CI', type='distributeur', offer='complet')
        cls.est.users.add(cls.manager)
        cls.principal = make_pos(cls.lanfia, 'Principal', 'distributeur_principal', 'grossiste', establishment=cls.est)
        cls.secondary = make_pos(cls.lanfia, 'Secondaire', 'distributeur_secondaire', 'demi_grossiste',
                                 establishment=cls.est, parent=cls.principal)
        product = Product.objects.create(name='Jus 1L', sku='JUS1', point_of_sale=cls.principal)
        cls.upstream = ProductVariant.objects.create(product=product, price=500, current_stock=100)
        own = Product.objects.create(name='Jus 1L', sku='JUS1-S', point_of_sale=cls.secondary)
        cls.local = ProductVariant.objects.create(product=own, price=500, current_stock=3, min_stock=5, max_stock=40,
                                                  source_variant=cls.upstream)
        cls.driver_user = User.objects.create_user('moussa.vl', password='x')
        UserProfile.objects.create(user=cls.driver_user)
        cls.driver = MobileVendor.objects.create(user=cls.driver_user, point_of_sale=cls.principal, first_name='Moussa',
                                                 last_name='', phone='0711', status='actif')
        # Vendeur-livreur d'un secondaire du même établissement : il peut livrer pour le principal
        cls.local_driver = MobileVendor.objects.create(point_of_sale=cls.secondary, first_name='Koné', last_name='',
                                                       phone='0733', status='actif')
        other = Client.objects.create(name='Autre', type='distributeur', offer='complet')
        other_depot = make_pos(cls.lanfia, 'Autre dépôt', 'distributeur_principal', 'grossiste', establishment=other)
        cls.foreign_driver = MobileVendor.objects.create(point_of_sale=other_depot, first_name='Ali', last_name='',
                                                         phone='0722', status='actif')

    def api(self, user):
        client = APIClient(HTTP_X_CLIENT_APP='dashboard')
        client.force_authenticate(user)
        return client

    def stock(self, variant):
        variant.refresh_from_db()
        return variant.current_stock

    def run_with(self, client, **body):
        r = client.post('/api/deliveries/runs/', {'distributor': self.principal.id, 'driver': self.driver.id, **body}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        return r.json()

    def deliver(self, client, run_id):
        stop = DeliveryStop.objects.get(run_id=run_id)
        r = client.post(f'/api/deliveries/stops/{stop.id}/deliver/', {'recipient_name': 'Awa'}, format='json')
        self.assertEqual(r.status_code, 200, r.content)

    def test_secondary_order_becomes_a_transfer_delivered_by_a_driver(self):
        client = self.api(self.manager)
        r = client.post('/api/orders/place/', {'buyer': self.secondary.id, 'supplier': self.principal.id,
                                               'items': [{'variant': self.upstream.id, 'quantity': 10}]}, format='json')
        order = Order.objects.get(pk=r.json()['id'])
        self.assertEqual(self.stock(self.upstream), 90)  # réservé une fois, par un mouvement rattaché à la commande
        self.assertTrue(StockMovement.objects.filter(order=order, type='sortie', quantity=10).exists())

        client.post(f'/api/orders/{order.id}/status/', {'status': 'confirmed'}, format='json')
        transfer = StockTransfer.objects.get(order=order)
        self.assertEqual((transfer.origin, transfer.status), ('commande', 'envoye'))
        self.assertEqual(self.stock(self.upstream), 90)  # pas de seconde sortie
        self.assertTrue(StockMovement.objects.filter(order=order, transfer=transfer, type='sortie').exists())

        run = self.run_with(client, orders=[order.id])
        self.assertEqual(run['driver_name'], 'Moussa')
        self.deliver(client, run['id'])
        transfer.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual((order.status, transfer.status), ('delivered', 'recu'))
        self.assertEqual(self.stock(self.local), 13)
        self.assertTrue(StockMovement.objects.filter(order=order, transfer=transfer, type='entree', quantity=10).exists())
        history = [h['label'] for h in client.get(f'/api/orders/{order.id}/history/').json()]
        self.assertIn(f'Livrée par le transfert #{transfer.id}', history)
        self.assertIn('Livraison prouvée', history)

    def test_cancelling_the_order_transfer_cancels_the_order_once(self):
        client = self.api(self.manager)
        r = client.post('/api/orders/place/', {'buyer': self.secondary.id, 'supplier': self.principal.id,
                                               'items': [{'variant': self.upstream.id, 'quantity': 10}]}, format='json')
        order_id = r.json()['id']
        client.post(f'/api/orders/{order_id}/status/', {'status': 'confirmed'}, format='json')
        transfer = StockTransfer.objects.get(order_id=order_id)
        client.post(f'/api/network/transfers/{transfer.id}/cancel/', {}, format='json')
        transfer.refresh_from_db()
        self.assertEqual((Order.objects.get(pk=order_id).status, transfer.status), ('cancelled', 'annule'))
        self.assertEqual(self.stock(self.upstream), 100)

    def test_low_stock_is_proposed_then_confirmed_and_delivered(self):
        client = self.api(self.manager)
        r = client.post('/api/network/transfers/proposals/', {}, format='json')
        self.assertEqual(r.json()['created'], 1)
        proposal = r.json()['transfers'][0]
        self.assertEqual((proposal['status'], proposal['origin'], proposal['items'][0]['quantity_sent']), ('propose', 'stock_faible', 37))
        self.assertEqual(self.stock(self.upstream), 100)  # rien ne bouge avant la confirmation
        # Déjà proposé : pas de doublon
        self.assertEqual(client.post('/api/network/transfers/proposals/', {}, format='json').json()['created'], 0)

        item = proposal['items'][0]['id']
        r = client.post(f"/api/network/transfers/{proposal['id']}/confirm/", {'items': {str(item): 30}}, format='json')
        self.assertEqual(r.json()['status'], 'envoye')
        self.assertEqual(self.stock(self.upstream), 70)
        transfer = StockTransfer.objects.get(pk=proposal['id'])
        self.assertTrue(StockMovement.objects.filter(transfer=transfer, type='sortie', quantity=30).exists())

        options = client.get(f'/api/deliveries/options/?distributor={self.principal.id}').json()
        self.assertEqual([t['id'] for t in options['transfers']], [transfer.id])
        self.assertEqual([d['name'] for d in options['drivers']], ['Moussa', 'Koné'])  # ceux du dépôt d'abord
        run = self.run_with(client, transfers=[transfer.id])
        self.deliver(client, run['id'])
        transfer.refresh_from_db()
        self.assertEqual(transfer.status, 'recu')
        self.assertEqual(self.stock(self.local), 33)
        self.assertTrue(StockMovement.objects.filter(transfer=transfer, type='entree', quantity=30).exists())

    def test_refused_proposal_moves_nothing(self):
        client = self.api(self.manager)
        proposal = client.post('/api/network/transfers/proposals/', {}, format='json').json()['transfers'][0]
        client.post(f"/api/network/transfers/{proposal['id']}/cancel/", {}, format='json')
        self.assertEqual(StockTransfer.objects.get(pk=proposal['id']).status, 'annule')
        self.assertEqual(self.stock(self.upstream), 100)

    def test_drivers_belong_to_the_establishment(self):
        client = self.api(self.manager)
        sent = client.post('/api/network/transfers/', {'source': self.principal.id, 'destination': self.secondary.id,
                                                       'items': [{'variant': self.upstream.id, 'quantity': 5}]}, format='json').json()
        r = client.post('/api/deliveries/runs/', {'distributor': self.principal.id, 'driver': self.foreign_driver.id,
                                                  'transfers': [sent['id']]}, format='json')
        self.assertEqual(r.status_code, 404)  # un autre établissement ne livre pas pour ce dépôt
        r = client.post('/api/deliveries/runs/', {'distributor': self.principal.id, 'driver': self.local_driver.id,
                                                  'transfers': [sent['id']]}, format='json')
        self.assertEqual((r.status_code, r.json()['driver_name']), (201, 'Koné'))

    def test_distributor_and_shop_accounts(self):
        role = Role.objects.create(name='Dépôt', distributeurs=True, commande=True, tableau=True)
        depot_user = User.objects.create_user('depot', password='x')
        UserProfile.objects.create(user=depot_user, role=role).points_of_sale.add(self.principal)
        client = self.api(depot_user)
        self.assertEqual(client.get('/api/me/').json()['account_kind'], 'distributeur_principal')
        tree = client.get('/api/network/overview/').json()
        self.assertEqual([s['name'] for s in tree['principals'][0]['secondaries']], ['Secondaire'])  # il voit ses secondaires

        shop = make_pos(self.lanfia, 'Boutique Awa')
        shop_user = User.objects.create_user('boutique', password='x')
        UserProfile.objects.create(user=shop_user, role=Role.objects.create(name='Boutique', commande=True)).points_of_sale.add(shop)
        self.assertEqual(self.api(shop_user).get('/api/me/').json()['account_kind'], 'boutique')

    def test_merchant_journal_is_paginated(self):
        from .services.events import log_event
        for i in range(25):
            log_event(self.secondary, 'visite', f'Visite {i}')
        client = self.api(self.lanfia)
        page = client.get(f'/api/merchants/{self.secondary.merchant_id}/events/?page=2&page_size=10').json()
        self.assertEqual((page['count'] >= 25, page['page'], len(page['results'])), (True, 2, 10))
        self.assertIn('visite', {t['value'] for t in page['types']})
        self.assertIsInstance(client.get(f'/api/merchants/{self.secondary.merchant_id}/events/').json(), list)  # apps mobiles

    def test_driver_sees_and_delivers_his_run_in_the_app(self):
        client = self.api(self.manager)
        sent = client.post('/api/network/transfers/', {'source': self.principal.id, 'destination': self.secondary.id,
                                                       'items': [{'variant': self.upstream.id, 'quantity': 5}]}, format='json').json()
        self.run_with(client, transfers=[sent['id']])
        app = APIClient(HTTP_X_CLIENT_APP='commerce')
        app.force_authenticate(self.driver_user)
        runs = app.get('/api/mobile-vendor/deliveries/').json()
        stop = runs[0]['stops'][0]
        self.assertEqual((stop['kind'], stop['reference'], stop['shop']['name'], stop['pickup']['name']),
                         ('transfert', sent['id'], 'Secondaire', 'Principal'))
        r = app.post(f"/api/mobile-vendor/deliveries/stops/{stop['id']}/deliver/", {'recipient_name': 'Awa'}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(StockTransfer.objects.get(pk=sent['id']).status, 'recu')
        self.assertEqual(self.stock(self.local), 8)


class MobileAppsTests(TestCase):
    """Ce que les apps mobiles appellent, avec leurs propres comptes (sans droits de menu)."""

    @classmethod
    def setUpTestData(cls):
        from datetime import date as day
        from api.models import Campaign, Mission, MobileVendor
        cls.lanfia = User.objects.create_superuser('equipe', password='x')
        est = Client.objects.create(name='Distrib CI', type='distributeur', offer='complet')
        cls.principal = make_pos(cls.lanfia, 'Principal', 'distributeur_principal', 'grossiste', establishment=est)
        cls.secondary = make_pos(cls.lanfia, 'Secondaire', 'distributeur_secondaire', 'demi_grossiste',
                                 establishment=est, parent=cls.principal)
        cls.shop = make_pos(cls.lanfia, 'Boutique Awa')
        product = Product.objects.create(name='Jus 1L', sku='JUS1-S', point_of_sale=cls.secondary)
        cls.variant = ProductVariant.objects.create(product=product, price=500, current_stock=50)
        cls.shop_user = User.objects.create_user('awa', password='x')
        UserProfile.objects.create(user=cls.shop_user).points_of_sale.add(cls.shop)
        cls.rep = User.objects.create_user('koffi', password='x')
        UserProfile.objects.create(user=cls.rep)
        cls.vendor = MobileVendor.objects.create(user=cls.rep, point_of_sale=cls.secondary, first_name='Koffi', last_name='A',
                                                 phone='0755', zones=['COCODY'], is_approved=True)
        cls.agent = User.objects.create_user('agent', password='x')
        UserProfile.objects.create(user=cls.agent)
        campaign = Campaign.objects.create(client_name='Distrib CI', name='Challenge', start_date=day.today(),
                                           end_date=day.today(), goal_kind='ca', goal_value=1000)
        campaign.distributors.add(cls.secondary)
        cls.campaign = campaign
        Mission.objects.create(campaign=campaign, point_of_sale=cls.shop, agent=cls.agent, distributor=cls.secondary)

    def app(self, user, name):
        client = APIClient(HTTP_X_CLIENT_APP=name)
        client.force_authenticate(user)
        return client

    def test_shop_and_commercial_follow_their_orders(self):
        rep = self.app(self.rep, 'commerce')
        r = rep.post('/api/mobile-vendor/orders/', {'shop': self.shop.id, 'items': [{'variant': self.variant.id, 'quantity': 2}]},
                     format='json')
        self.assertEqual(r.status_code, 201, r.content)
        order_id = r.json()['id']
        history = rep.get(f'/api/mobile-vendor/orders/{order_id}/history/').json()
        self.assertEqual(history[0]['label'], 'Commande passée')
        shop = self.app(self.shop_user, 'commerce')
        self.assertEqual(shop.get(f'/api/boutique/orders/{order_id}/history/').status_code, 200)
        self.assertEqual(shop.post(f'/api/boutique/orders/{order_id}/confirm-delivery/', {}, format='json').status_code, 200)
        labels = [h['label'] for h in shop.get(f'/api/boutique/orders/{order_id}/history/').json()]
        self.assertIn('Livrée', labels)
        moves = shop.get('/api/boutique/stock/').json()['movements']
        self.assertTrue(any(m['origin'] == f'Commande #{order_id}' for m in moves))
        # Pas l'historique d'une commande d'un autre
        other = User.objects.create_user('autre', password='x')
        UserProfile.objects.create(user=other).points_of_sale.add(make_pos(self.lanfia, 'Autre boutique'))
        self.assertEqual(self.app(other, 'commerce').get(f'/api/boutique/orders/{order_id}/history/').status_code, 404)

    def test_field_agent_sees_his_distributor_mission(self):
        agent = self.app(self.agent, 'terrain')
        missions = agent.get('/api/activations/missions/').json()
        rows = missions['results'] if isinstance(missions, dict) else missions
        self.assertEqual([(m['pos_name'], m['distributor_name']) for m in rows], [('Boutique Awa', 'Secondaire')])
        self.assertEqual(agent.get(f'/api/activations/campaigns/{self.campaign.id}/').status_code, 200)
        stranger = User.objects.create_user('inconnu', password='x')
        UserProfile.objects.create(user=stranger)
        self.assertEqual(self.app(stranger, 'terrain').get(f'/api/activations/campaigns/{self.campaign.id}/').status_code, 404)
