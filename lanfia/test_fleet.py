"""
Véhicules et capacité : un chargement (camion d'un commercial, commande confiée, tournée) doit tenir dans le véhicule.
"""
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from api.models import MobileVendor, Product, ProductVariant, Role, UserProfile

from .models import Client, Vehicle
from .services import orders as service
from .test_network import make_pos


class FleetTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.lanfia = User.objects.create_superuser('equipe', password='x')
        role = Role.objects.create(name='Réseau', distributeurs=True, commande=True, inventaire=True, commerciaux=True, tableau=True)
        cls.manager = User.objects.create_user('gestion', password='x')
        UserProfile.objects.create(user=cls.manager, role=role)
        est = Client.objects.create(name='Distrib CI', type='distributeur', offer='complet')
        est.users.add(cls.manager)
        cls.depot = make_pos(cls.lanfia, 'Dépôt Cocody', 'distributeur_secondaire', 'demi_grossiste', establishment=est)
        cls.shop = make_pos(cls.lanfia, 'Boutique Mohamed')
        # Pack d'eau : 9 kg, 10 L ; jus sans encombrement renseigné
        cls.water = ProductVariant.objects.create(product=Product.objects.create(name='Eau pack 6', sku='EAU6', point_of_sale=cls.depot),
                                                  price=1800, current_stock=500, unit_weight_kg=9, unit_volume_l=10)
        cls.juice = ProductVariant.objects.create(product=Product.objects.create(name='Jus 1L', sku='JUS', point_of_sale=cls.depot),
                                                  price=900, current_stock=500)
        rep = User.objects.create_user('franck', password='x')
        UserProfile.objects.create(user=rep)
        cls.rep = rep
        cls.vendor = MobileVendor.objects.create(user=rep, point_of_sale=cls.depot, first_name='Franck', last_name='K',
                                                 phone='0756', zones=['COCODY'], is_approved=True)

    def setUp(self):
        cache.clear()

    def api(self):
        client = APIClient(HTTP_X_CLIENT_APP='dashboard')
        client.force_authenticate(self.manager)
        return client

    def tricycle(self, **kw):
        r = self.api().post('/api/fleet/vehicles/', {'distributor': self.depot.id, 'name': 'Tricycle 1', 'kind': 'tricycle',
                                                     'vendor': self.vendor.id, **kw}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        return r.json()

    def test_vehicle_gets_default_capacity_and_its_commercial(self):
        v = self.tricycle()
        self.assertEqual((v['max_weight_kg'], v['max_volume_l'], v['vendor']['name']), (500.0, 1500.0, 'Franck K'))
        self.assertEqual(v['fill']['pct'], 0.0)

    def test_van_load_refused_when_too_heavy(self):
        self.tricycle(max_weight_kg=450)
        client = self.api()
        load = lambda qty: client.post('/api/network/commercials/vans/load/', {
            'vendor': self.vendor.id, 'lines': [{'variant': self.water.id, 'quantity': qty}]}, format='json')
        r = load(60)  # 540 kg pour 450 kg
        self.assertEqual(r.status_code, 400)
        self.assertIn('ne peut pas tout porter', str(r.json()))
        self.water.refresh_from_db()
        self.assertEqual(self.water.current_stock, 500)  # rien n'est sorti du dépôt
        self.assertEqual(load(40).status_code, 201)       # 360 kg : passe
        van = APIClient(HTTP_X_CLIENT_APP='commerce')
        van.force_authenticate(self.rep)
        vehicle = van.get('/api/mobile-vendor/van/').json()['vehicle']
        self.assertEqual((vehicle['load']['weight_kg'], vehicle['fill']['pct']), (360.0, 80.0))

    def test_entrusted_order_counts_in_the_vehicle(self):
        self.tricycle(max_weight_kg=100)
        order = service.place_order(self.shop, self.depot, [{'variant': self.water.id, 'quantity': 12},
                                                            {'variant': self.juice.id, 'quantity': 5}], self.manager)
        client = self.api()
        check = client.post('/api/fleet/check/', {'vendor': self.vendor.id, 'orders': [order.id]}, format='json').json()
        self.assertEqual((check['load']['weight_kg'], check['fill']['over'], check['load']['unknown']), (108.0, True, ['Jus 1L']))
        r = client.post(f'/api/orders/{order.id}/assign/', {'vendor': self.vendor.id}, format='json')
        self.assertEqual(r.status_code, 400)
        Vehicle.objects.update(max_weight_kg=200)
        self.assertEqual(client.post(f'/api/orders/{order.id}/assign/', {'vendor': self.vendor.id}, format='json').status_code, 201)

    def test_delivery_run_must_fit_its_vehicle(self):
        moto = self.api().post('/api/fleet/vehicles/', {'distributor': self.depot.id, 'name': 'Moto 2', 'kind': 'moto',
                                                        'max_weight_kg': 100}, format='json').json()
        orders = [service.place_order(self.shop, self.depot, [{'variant': self.water.id, 'quantity': 8}], self.manager) for _ in range(2)]
        for o in orders:
            service.set_status(o, 'confirmed', self.manager)
        client = self.api()
        body = {'distributor': self.depot.id, 'orders': [o.id for o in orders], 'fleet_vehicle': moto['id']}
        self.assertEqual(client.post('/api/deliveries/runs/', body, format='json').status_code, 400)  # 144 kg
        r = client.post('/api/deliveries/runs/', {**body, 'orders': [orders[0].id]}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        run = client.get(f"/api/deliveries/runs/{r.json()['id']}/").json()
        self.assertEqual(r.json()['load']['fill']['pct'], 72.0)
        self.assertEqual(run['vehicle'], 'Moto 2')
        plan = client.get(f'/api/fleet/vehicles/?depot={self.depot.id}').json()
        self.assertEqual({v['name']: v['load']['weight_kg'] for v in plan}, {'Moto 2': 72.0})
