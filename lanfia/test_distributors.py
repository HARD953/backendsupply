"""Fiche distributeur, classement des secondaires, campagnes de distributeurs, historique des commandes."""
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from api.models import Campaign, Mission, Order, OrderItem, Product, ProductVariant, Role, UserProfile

from .models import Client
from .test_network import make_pos


class DistributorTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.lanfia = User.objects.create_superuser('equipe', password='x')
        role = Role.objects.create(name='Réseau', distributeurs=True, commande=True, activations=True, tableau=True)
        cls.manager = User.objects.create_user('gestion', password='x')
        cls.profile = UserProfile.objects.create(user=cls.manager, role=role)
        cls.est = Client.objects.create(name='Distrib CI', type='distributeur', offer='complet')
        cls.est.users.add(cls.manager)
        cls.principal = make_pos(cls.lanfia, 'Principal', 'distributeur_principal', 'grossiste', establishment=cls.est)
        cls.sec_a = make_pos(cls.lanfia, 'Secondaire A', 'distributeur_secondaire', 'demi_grossiste',
                             establishment=cls.est, parent=cls.principal)
        cls.sec_b = make_pos(cls.lanfia, 'Secondaire B', 'distributeur_secondaire', 'demi_grossiste',
                             establishment=cls.est, parent=cls.principal)
        other = Client.objects.create(name='Concurrent', type='distributeur', offer='complet')
        cls.foreign = make_pos(cls.lanfia, 'Autre réseau', 'distributeur_secondaire', 'demi_grossiste', establishment=other)
        cls.shop1 = make_pos(cls.lanfia, 'Boutique 1', gps_valid=True)
        cls.shop2 = make_pos(cls.lanfia, 'Boutique 2', gps_valid=True)
        product = Product.objects.create(name='Jus 1L', sku='JUS1', point_of_sale=cls.principal)
        cls.upstream = ProductVariant.objects.create(product=product, price=500, current_stock=100)
        own = Product.objects.create(name='Jus 1L', sku='JUS1-A', point_of_sale=cls.sec_a)
        cls.variant_a = ProductVariant.objects.create(product=own, price=500, current_stock=40, source_variant=cls.upstream)
        cls.today = timezone.localdate()

    def api(self, user):
        client = APIClient(HTTP_X_CLIENT_APP='dashboard')
        client.force_authenticate(user)
        return client

    def sell(self, seller, buyer, amount, variant=None, day=None):
        order = Order.objects.create(customer=self.profile, point_of_sale=seller, buyer_pos=buyer, total=amount,
                                     date=day or self.today, status='delivered')
        if variant is not None:
            OrderItem.objects.create(order=order, product_variant=variant, name='Jus 1L', quantity=int(amount / 500),
                                     price=500, total=amount)
        return order

    # ── Classement ──────────────────────────────────────────────────────────
    def test_ranking_orders_secondaries_within_their_principal(self):
        self.sell(self.sec_a, self.shop1, Decimal('5000'))
        self.sell(self.sec_b, self.shop1, Decimal('9000'))
        self.sell(self.sec_b, self.shop2, Decimal('1000'))
        data = self.api(self.manager).get('/api/network/ranking/').json()
        self.assertEqual(len(data['groups']), 1)  # le distributeur d'un autre établissement n'apparaît pas
        group = data['groups'][0]
        self.assertEqual(group['principal']['name'], 'Principal')
        self.assertEqual([(r['rank'], r['name'], r['ca'], r['points_servis']) for r in group['secondaries']],
                         [(1, 'Secondaire B', 10000.0, 2), (2, 'Secondaire A', 5000.0, 1)])
        self.assertEqual(group['ca'], 15000.0)

    # ── Fiche ───────────────────────────────────────────────────────────────
    def test_sheet_shows_network_products_and_points(self):
        self.sell(self.sec_a, self.shop1, Decimal('1500'), self.variant_a)
        r = self.api(self.manager).get(f'/api/network/distributors/{self.sec_a.id}/')
        self.assertEqual(r.status_code, 200, r.content)
        data = r.json()
        self.assertEqual(data['principal']['name'], 'Principal')
        self.assertEqual(data['kpis']['ca'], 1500.0)
        row = data['products'][0]
        self.assertEqual((row['stock'], row['upstream_stock'], row['sold_qty']), (37, 100, 3))  # 3 réservées par la commande
        self.assertEqual([p['name'] for p in data['points']], ['Boutique 1'])
        principal = self.api(self.manager).get(f'/api/network/distributors/{self.principal.id}/').json()
        self.assertEqual({s['name'] for s in principal['secondaries']}, {'Secondaire A', 'Secondaire B'})

    def test_sheet_of_another_network_is_hidden(self):
        r = self.api(self.manager).get(f'/api/network/distributors/{self.foreign.id}/')
        self.assertEqual(r.status_code, 404)

    # ── Campagnes de distributeurs ─────────────────────────────────────────
    def campaign_payload(self, **extra):
        return {'client_name': 'Distrib CI', 'name': 'Challenge Jus', 'start_date': str(self.today - timedelta(days=5)),
                'end_date': str(self.today + timedelta(days=5)), 'distributors': [self.sec_a.id, self.sec_b.id],
                'goal_kind': 'ca', 'goal_value': '4000', **extra}

    def test_campaign_only_targets_own_secondaries_with_a_goal(self):
        client = self.api(self.manager)
        r = client.post('/api/activations/campaigns/', self.campaign_payload(distributors=[self.foreign.id]), format='json')
        self.assertEqual(r.status_code, 400)
        r = client.post('/api/activations/campaigns/', self.campaign_payload(distributors=[self.principal.id]), format='json')
        self.assertEqual(r.status_code, 400)
        r = client.post('/api/activations/campaigns/', self.campaign_payload(goal_kind=''), format='json')
        self.assertEqual(r.status_code, 400)
        r = client.post('/api/activations/campaigns/', self.campaign_payload(), format='json')
        self.assertEqual(r.status_code, 201, r.content)
        options = client.get('/api/activations/campaigns/distributor-options/').json()
        self.assertEqual({d['name'] for d in options['distributors']}, {'Secondaire A', 'Secondaire B'})

    def test_campaign_tracking_says_who_succeeded_down_to_the_point_of_sale(self):
        client = self.api(self.manager)
        self.sell(self.sec_a, self.shop1, Decimal('1000'), day=self.today - timedelta(days=30))  # avant : déjà client
        self.sell(self.sec_a, self.shop1, Decimal('4500'))
        self.sell(self.sec_b, self.shop2, Decimal('1000'))
        camp = client.post('/api/activations/campaigns/', self.campaign_payload(), format='json').json()

        preview = client.post('/api/activations/campaigns/preview-distributors/',
                              {'distributors': [self.sec_a.id, self.sec_b.id]}, format='json').json()
        self.assertEqual({(r['name'], r['distributor']) for r in preview['results']},
                         {('Boutique 1', 'Secondaire A'), ('Boutique 2', 'Secondaire B')})
        r = client.post(f"/api/activations/campaigns/{camp['id']}/generate-missions/",
                        {'pos_ids': [self.shop1.id, self.shop2.id]}, format='json')
        self.assertEqual(r.json()['created'], 2)
        self.assertEqual(Mission.objects.get(point_of_sale=self.shop1).distributor, self.sec_a)

        track = client.get(f"/api/activations/campaigns/{camp['id']}/tracking/").json()
        rows = {r['name']: r for r in track['distributors']}
        self.assertTrue(rows['Secondaire A']['success'])
        self.assertEqual(rows['Secondaire A']['rank'], 1)
        self.assertEqual(rows['Secondaire B']['success'], False)
        self.assertEqual(track['totals']['reussis'], 1)

        points = client.get(f"/api/activations/campaigns/{camp['id']}/tracking/?distributor={self.sec_a.id}").json()
        self.assertEqual([(p['name'], p['ca'], p['nouveau'], p['mission']['status']) for p in points['rows']],
                         [('Boutique 1', 4500.0, False, 'a_faire')])

        ranking = client.get('/api/network/ranking/').json()['groups'][0]['secondaries']
        self.assertEqual({r['name']: r['campagnes'] for r in ranking}['Secondaire A'], {'total': 0, 'reussies': 0})
        Campaign.objects.filter(pk=camp['id']).update(status='en_cours')
        ranking = client.get('/api/network/ranking/').json()['groups'][0]['secondaries']
        self.assertEqual({r['name']: r['campagnes'] for r in ranking}['Secondaire A'], {'total': 1, 'reussies': 1})

    def test_campaigns_of_another_establishment_are_hidden(self):
        outsider = User.objects.create_user('autre', password='x')
        UserProfile.objects.create(user=outsider, role=Role.objects.create(name='Autre', activations=True))
        camp = self.api(self.manager).post('/api/activations/campaigns/', self.campaign_payload(), format='json').json()
        names = [c['name'] for c in self.api(outsider).get('/api/activations/campaigns/').json()]
        self.assertNotIn('Challenge Jus', names)
        self.assertEqual(self.api(outsider).get(f"/api/activations/campaigns/{camp['id']}/tracking/").status_code, 404)

    # ── Historique d'une commande ──────────────────────────────────────────
    def test_order_history_lists_each_status_with_who_did_it(self):
        client = self.api(self.manager)
        # Le secondaire se réapprovisionne chez son principal
        r = client.post('/api/orders/place/', {'buyer': self.sec_a.id, 'supplier': self.principal.id,
                                               'items': [{'variant': self.upstream.id, 'quantity': 2}]}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        order = Order.objects.get(pk=r.json()['id'])
        for status in ('confirmed', 'delivered'):
            self.assertEqual(client.post(f'/api/orders/{order.id}/status/', {'status': status}, format='json').status_code, 200)
        history = client.get(f'/api/orders/{order.id}/history/').json()
        statuses = [(h['label'], h['actor']) for h in history if h['kind'] == 'statut']
        self.assertEqual(statuses, [('Commande passée', 'gestion'), ('Confirmée', 'gestion'), ('Livrée', 'gestion')])
        self.assertTrue(any(h['kind'] == 'facture' for h in history))
        outsider = User.objects.create_user('curieux', password='x')
        UserProfile.objects.create(user=outsider, role=Role.objects.create(name='Curieux', commande=True))
        self.assertEqual(self.api(outsider).get(f'/api/orders/{order.id}/history/').status_code, 404)
