"""Pushcarts dans le Merchant Graph : recensement Terrain, clients pushcart de Commerce, visites."""
from datetime import date
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from api.models import MobileVendor, PointOfSale, Purchase

from .models import Visit
from .services.pushcarts import PUSHCART_GEOFENCE_M


class PushcartTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.agent = User.objects.create_user('agent_pc', password='x')
        cls.home = PointOfSale.objects.create(
            user=cls.agent, name='Dépôt', owner='G', phone='0700000000', address='A', district='ABIDJAN',
            region='ABIDJAN', commune='COCODY', type='boutique', nature='pdv', registration_date=date.today())
        cls.vendor = MobileVendor.objects.create(user=cls.agent, point_of_sale=cls.home, first_name='Ali',
                                                 last_name='K', phone='0711111111', zones=['COCODY'], is_approved=True)

    def api(self):
        client = APIClient()
        client.force_authenticate(self.agent)
        return client

    def pushcart_payload(self, **extra):
        return {'name': 'Pushcart Koné', 'owner': 'Moussa Koné', 'phone': '07 22 33 44 55', 'address': 'Carrefour Riviera 2',
                'district': 'ABIDJAN', 'region': 'ABIDJAN', 'commune': 'COCODY', 'quartier': 'Riviera 2',
                'latitude': 5.36, 'longitude': -3.97, 'type': 'pushcart', 'nature': 'pdv',
                'registration_date': str(date.today()), 'pushcart_base': 'Carrefour Riviera 2',
                'etat_branding': 'bon', **extra}

    def test_terrain_census_requires_type_and_joins_graph(self):
        client = self.api()
        self.assertEqual(client.post('/api/points-of-vente/', self.pushcart_payload(), format='json').status_code, 400)
        r = client.post('/api/points-of-vente/', self.pushcart_payload(pushcart_type='toptop'), format='json')
        self.assertEqual(r.status_code, 201, r.data)
        pos = PointOfSale.objects.get(type='pushcart')
        self.assertTrue(pos.merchant_id.startswith('LL-CI-'))
        self.assertTrue(pos.events.filter(type='recensement').exists())
        listed = client.get('/api/points-vente/?type=pushcart').data
        rows = listed['results'] if isinstance(listed, dict) else listed
        self.assertEqual(rows[0]['pushcart_base'], 'Carrefour Riviera 2')

    def test_commerce_purchase_reuses_census_record_by_phone(self):
        self.api().post('/api/points-of-vente/', self.pushcart_payload(pushcart_type='pushcart'), format='json')
        purchase = Purchase.objects.create(vendor=self.vendor, first_name='Moussa', last_name='Koné', zone='Riviera 2',
                                           base='COCODY', amount=Decimal('5000'), phone='+225 0722334455',
                                           pushcard_type='pushcart')
        purchase.refresh_from_db()
        self.assertEqual(PointOfSale.objects.filter(type='pushcart').count(), 1)
        self.assertEqual(purchase.merchant.name, 'Pushcart Koné')
        self.assertTrue(purchase.merchant.events.filter(type='commande').exists())

    def test_commerce_purchase_creates_record_when_unknown(self):
        purchase = Purchase.objects.create(vendor=self.vendor, first_name='Awa', last_name='T', zone='Angré',
                                           base='cocody', amount=Decimal('3000'), phone='0799999999',
                                           pushcard_type='TopTop', latitude=5.39, longitude=-3.98)
        pos = Purchase.objects.get(pk=purchase.pk).merchant
        self.assertEqual((pos.type, pos.pushcart_type, pos.commune, pos.quartier), ('pushcart', 'toptop', 'COCODY', 'Angré'))
        self.assertEqual(pos.verification_source, 'transaction')

    def test_visit_geofence_is_wider_around_pushcart_base(self):
        r = self.api().post('/api/points-of-vente/', self.pushcart_payload(pushcart_type='owner'), format='json')
        pushcart = PointOfSale.objects.get(pk=r.data['id']) if 'id' in r.data else PointOfSale.objects.get(type='pushcart')
        # ~100 m de la base : preuve valable pour un pushcart, pas pour une boutique
        visit = Visit.objects.create(point_of_sale=pushcart, agent=self.agent, latitude=5.3609, longitude=-3.97)
        self.assertTrue(visit.within_geofence)
        self.assertLess(visit.distance_m, PUSHCART_GEOFENCE_M)
        self.home.latitude, self.home.longitude = 5.36, -3.97
        self.home.save()
        far = Visit.objects.create(point_of_sale=self.home, agent=self.agent, latitude=5.3609, longitude=-3.97)
        self.assertFalse(far.within_geofence)
