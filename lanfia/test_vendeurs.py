"""
Vendeur-livreur partagé entre plusieurs distributeurs, et tout ce qui lui est confié (stock à vendre et livraisons).
"""
from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from api.models import MobileVendor, Product, ProductVariant, Role, Supplier, UserProfile

from .models import Client
from .services import orders as orders_service
from .test_network import make_pos


class SharedVendorTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.team = User.objects.create_superuser('equipe', password='x')
        cls.est = Client.objects.create(name='Distrib CI', type='distributeur', offer='complet')
        cls.depot_a = make_pos(cls.team, 'Dépôt A', 'distributeur_principal', 'grossiste', establishment=cls.est)
        cls.depot_b = make_pos(cls.team, 'Dépôt B', 'distributeur_principal', 'grossiste', establishment=cls.est)
        cls.shop = make_pos(cls.team, 'Boutique Awa')
        cls.variant_b = ProductVariant.objects.create(product=Product.objects.create(name='Riz 5 kg', sku='RIZ5', point_of_sale=cls.depot_b),
                                                      price=4000, current_stock=50)
        role = Role.objects.create(name='Gestion', commande=True, inventaire=True, distributeurs=True, commerciaux=True, tableau=True)
        cls.manager = User.objects.create_user('gestion', password='x')
        UserProfile.objects.create(user=cls.manager, role=role)
        cls.est.users.add(cls.manager)
        cls.rep_user = User.objects.create_user('moussa', password='x')
        UserProfile.objects.create(user=cls.rep_user).points_of_sale.add(cls.shop)
        cls.variant_a = ProductVariant.objects.create(product=Product.objects.create(name='Huile 1 L', sku='HUI1', point_of_sale=cls.depot_a),
                                                      price=1500, current_stock=40)
        cls.rep = MobileVendor.objects.create(user=cls.rep_user, point_of_sale=cls.depot_a, first_name='Moussa', last_name='K',
                                              phone='0700000099', zones=['COCODY'], status='actif', is_approved=True)

    def api(self, user, app='dashboard'):
        client = APIClient(HTTP_X_CLIENT_APP=app)
        client.force_authenticate(user)
        return client

    def test_vendor_works_for_a_linked_distributor(self):
        api = self.api(self.manager)
        order = orders_service.place_order(self.shop, self.depot_b, [{'variant': self.variant_b.id, 'quantity': 3}], self.team)
        orders_service.set_status(order, 'confirmed', self.team)
        # Pas encore lié au dépôt B : on ne peut pas lui confier sa commande, ni charger son camion depuis B
        self.assertEqual(api.post(f'/api/orders/{order.id}/assign/', {'vendor': self.rep.id}, format='json').status_code, 400)
        self.assertEqual(api.post('/api/network/commercials/vans/load/', {'vendor': self.rep.id, 'distributor': self.depot_b.id,
                                                                          'lines': [{'variant': self.variant_b.id, 'quantity': 5}]},
                                  format='json').status_code, 400)

        r = api.post(f'/api/network/commercials/{self.rep.id}/distributors/', {'distributors': [self.depot_b.id]}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual([d['name'] for d in r.json()['other_distributors']], ['Dépôt B'])

        r = api.post(f'/api/orders/{order.id}/assign/', {'vendor': self.rep.id}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        r = api.post('/api/network/commercials/vans/load/', {'vendor': self.rep.id, 'distributor': self.depot_b.id,
                                                             'lines': [{'variant': self.variant_b.id, 'quantity': 5}]}, format='json')
        self.assertEqual(r.status_code, 201, r.content)

        # Dans l'application : il choisit le distributeur pour lequel il prend la commande
        app = self.api(self.rep_user, 'commerce')
        catalog = app.get(f'/api/mobile-vendor/catalog/?shop={self.shop.id}&distributor={self.depot_b.id}')
        self.assertEqual(catalog.status_code, 200, catalog.content)
        self.assertEqual(catalog.json()['distributor']['name'], 'Dépôt B')
        self.assertEqual([d['name'] for d in catalog.json()['distributors']], ['Dépôt A', 'Dépôt B'])
        self.assertEqual([p['product'] for p in catalog.json()['products']], ['Riz 5 kg'])
        presale = app.post('/api/mobile-vendor/orders/', {'shop': self.shop.id, 'distributor': self.depot_b.id,
                                                          'items': [{'variant': self.variant_b.id, 'quantity': 2}]}, format='json')
        self.assertEqual(presale.status_code, 201, presale.content)
        # Un distributeur auquel il n'est pas lié est refusé
        other = make_pos(self.team, 'Dépôt C', 'distributeur_principal', 'grossiste')
        self.assertEqual(app.get(f'/api/mobile-vendor/catalog/?shop={self.shop.id}&distributor={other.id}').status_code, 400)

    def test_entrusted_lists_stock_to_sell_and_deliveries(self):
        api = self.api(self.manager)
        supplier = Supplier.objects.create(name='Fabricant X')
        po = api.post('/api/supplier-orders/', {'distributor': self.depot_a.id, 'supplier': supplier.id,
                                                'lines': [{'variant': self.variant_a.id, 'quantity': 10, 'unit_cost': 1000}]},
                      format='json')
        self.assertEqual(po.status_code, 201, po.content)
        po = po.json()
        r = api.post('/api/network/commercials/vans/load/', {'vendor': self.rep.id, 'lines': [{'variant': self.variant_a.id, 'quantity': 4}]},
                     format='json')
        self.assertEqual(r.status_code, 201, r.content)
        api.post(f"/api/supplier-orders/{po['id']}/send/")
        r = api.post('/api/deliveries/runs/', {'distributor': self.depot_a.id, 'purchases': [po['id']], 'driver': self.rep.id}, format='json')
        self.assertEqual(r.status_code, 201, r.content)

        detail = api.get(f'/api/network/commercials/{self.rep.id}/').json()
        self.assertEqual(detail['deliveries_open'], 1)
        missions = {(e['mission'], e['origin']) for e in detail['entrusted']}
        self.assertIn(('livrer', 'achat'), missions)
        self.assertIn(('vendre', 'camion'), missions)
        purchase = next(e for e in detail['entrusted'] if e['origin'] == 'achat')
        self.assertEqual((purchase['from'], purchase['to']['name'], purchase['remaining']), ('Fabricant X', 'Dépôt A', 10))
