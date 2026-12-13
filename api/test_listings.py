"""
Listes paginées et indicateurs calculés en base (api/listings.py) : commandes, points de vente, mouvements de stock,
ventes des commerciaux. Lancer : python manage.py test api.test_listings
"""
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from .models import (MobileVendor, Order, PointOfSale, Product, ProductVariant, Purchase, Role, StockMovement,
                     UserProfile)
from .tests import make_pos, make_profile


class ListingTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        role = Role.objects.create(name='Distributeur', tableau=True, distributeurs=True, commande=True,
                                   vuecommande=True, inventaire=True, commerciaux=True)
        cls.alice = User.objects.create_user('alice_l', password='x')
        cls.alice_profile = make_profile(cls.alice, role)
        cls.bob = User.objects.create_user('bob_l', password='x')
        cls.bob_profile = make_profile(cls.bob, role)
        cls.depot = make_pos(cls.alice, 'Dépôt Alice', nature='distributeur_secondaire')
        cls.shop = make_pos(cls.alice, 'Boutique Awa', commune='ABOBO')
        cls.foreign = make_pos(cls.bob, 'Dépôt Bob', nature='distributeur_secondaire')
        cls.alice_profile.points_of_sale.add(cls.depot, cls.shop)
        cls.bob_profile.points_of_sale.add(cls.foreign)

    def client_for(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client


class OrderListingTests(ListingTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        today = timezone.localdate()
        cls.today = today
        mk = lambda pos, status, total, days: Order.objects.create(  # noqa: E731
            customer=cls.alice_profile, point_of_sale=pos, status=status, total=Decimal(total),
            date=today - timedelta(days=days))
        cls.o_today = mk(cls.depot, 'pending', '1000', 0)
        cls.o_old_pending = mk(cls.depot, 'pending', '5000', 20)
        cls.o_delivered = mk(cls.shop, 'delivered', '3000', 2)
        cls.o_cancelled = mk(cls.shop, 'cancelled', '9000', 1)
        cls.o_foreign = Order.objects.create(customer=cls.bob_profile, point_of_sale=cls.foreign, status='pending',
                                             total=Decimal('7777'), date=today)

    def page(self, **params):
        r = self.client_for(self.alice).get('/api/orders/', {'page': 1, **params})
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def test_paginated_list_stays_in_scope_and_sorted(self):
        data = self.page(page_size=2)
        self.assertEqual(data['count'], 4)
        self.assertEqual(data['page_size'], 2)
        self.assertEqual(len(data['results']), 2)
        ids = [o['id'] for o in self.page(page_size=10)['results']]
        self.assertNotIn(self.o_foreign.id, ids)
        self.assertEqual(ids[0], self.o_today.id)  # plus récentes d'abord
        by_total = [o['id'] for o in self.page(ordering='-total')['results']]
        self.assertEqual(by_total[0], self.o_cancelled.id)

    def test_filters(self):
        self.assertEqual({o['id'] for o in self.page(status='pending')['results']},
                         {self.o_today.id, self.o_old_pending.id})
        self.assertEqual([o['id'] for o in self.page(period='today')['results']], [self.o_today.id])
        self.assertEqual(self.page(period='week')['count'], 3)
        self.assertEqual({o['id'] for o in self.page(search='awa')['results']},
                         {self.o_delivered.id, self.o_cancelled.id})
        self.assertEqual([o['id'] for o in self.page(search=f'CMD-{self.o_delivered.id}')['results']],
                         [self.o_delivered.id])

    def test_legacy_list_is_unchanged(self):
        r = self.client_for(self.alice).get('/api/orders/')
        self.assertIsInstance(r.json(), list)
        self.assertEqual(len(r.json()), 4)

    def test_overview(self):
        r = self.client_for(self.alice).get('/api/orders/overview/')
        self.assertEqual(r.status_code, 200)
        k = r.json()
        self.assertEqual(k['total'], 4)
        self.assertEqual(k['pending'], 2)
        self.assertEqual(k['stale_pending'], 1)
        self.assertEqual(k['delivered'], 1)
        self.assertEqual(Decimal(str(k['revenue'])), Decimal('9000'))  # annulée exclue
        bob = self.client_for(self.bob).get('/api/orders/overview/').json()
        self.assertEqual(bob['total'], 1)


class PointOfSaleListingTests(ListingTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        PointOfSale.objects.filter(pk=cls.shop.pk).update(
            orange=True, mtn=True, wave=True, score_global=85, gps_valid=True, brander=True, marque_brander='Orange',
            phone='0707070707', eligibilite_branding=True, status='actif')
        PointOfSale.objects.filter(pk=cls.depot.pk).update(orange=True, score_global=40, latitude=0, gps_valid=False)

    def get(self, url, **params):
        r = self.client_for(self.alice).get(url, params)
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def test_paginated_filters_and_sort(self):
        data = self.get('/api/points-of-vente/', page=1, page_size=1, sort='score')
        self.assertEqual(data['count'], 2)
        self.assertEqual(data['results'][0]['name'], 'Boutique Awa')
        names = lambda **p: [r['name'] for r in self.get('/api/points-of-vente/', page=1, **p)['results']]  # noqa: E731
        self.assertEqual(names(nature='pdv'), ['Boutique Awa'])
        self.assertEqual(names(operator='mtn'), ['Boutique Awa'])
        self.assertEqual(names(digit_min=75), ['Boutique Awa'])
        self.assertEqual(names(quality='gps'), ['Dépôt Alice'])
        self.assertEqual(len(names(quality='photos')), 2)  # aucune photo
        self.assertEqual(names(marque='Orange'), ['Boutique Awa'])
        self.assertEqual(names(search='0707'), ['Boutique Awa'])
        self.assertEqual(names(sort='digital')[0], 'Boutique Awa')
        self.assertEqual(names(sort='name'), ['Boutique Awa', 'Dépôt Alice'])
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        self.assertEqual(names(reg_from=tomorrow), [])
        self.assertEqual(len(names(cre_to=tomorrow)), 2)
        self.assertNotIn('Dépôt Bob', names())

    def test_overview_counts_the_whole_scope(self):
        k = self.get('/api/points-of-vente/overview/')
        self.assertEqual(k['total'], 2)
        self.assertEqual(k['natures'], {'all': 2, 'distributeur_principal': 0, 'distributeur_secondaire': 1, 'pdv': 1})
        self.assertEqual(k['operators'], {'orange': 2, 'mtn': 1, 'moov': 0, 'wave': 1})
        self.assertEqual(k['premium'], 1)
        self.assertEqual(k['score'], round((85 + 40) / 2))
        self.assertEqual(k['marques'], ['Orange'])
        self.assertEqual(k['communes'], ['ABOBO', 'COCODY'])
        self.assertEqual(self.get('/api/points-of-vente/overview/', district='AUTRE')['communes'], [])

    def test_map_only_returns_geolocated_points(self):
        data = self.get('/api/points-of-vente/map/')
        self.assertEqual(data['count'], 2)
        self.assertEqual([r['name'] for r in data['results']], ['Boutique Awa'])


class StockAndVendorTests(ListingTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        product = Product.objects.create(name='Riz', sku='RIZ-1', point_of_sale=cls.depot)
        cls.variant = ProductVariant.objects.create(product=product, price=Decimal('100'))
        for i in range(3):
            StockMovement.objects.create(product_variant=cls.variant, type='entree', quantity=i + 1, reason=f'r{i}')
        foreign_product = Product.objects.create(name='Sucre', sku='SUC-1', point_of_sale=cls.foreign)
        StockMovement.objects.create(product_variant=ProductVariant.objects.create(product=foreign_product,
                                                                                   price=Decimal('1')),
                                     type='entree', quantity=9)
        cls.vendor = MobileVendor.objects.create(point_of_sale=cls.depot, first_name='Koffi', last_name='K',
                                                 phone='0101010101')
        Purchase.objects.create(vendor=cls.vendor, first_name='A', last_name='B', zone='Z', amount=Decimal('2500'),
                                phone='p1')
        Purchase.objects.create(vendor=cls.vendor, first_name='C', last_name='D', zone='Z', amount=Decimal('500'),
                                phone='p2')
        other = MobileVendor.objects.create(point_of_sale=cls.foreign, first_name='X', last_name='Y', phone='0202')
        Purchase.objects.create(vendor=other, first_name='E', last_name='F', zone='Z', amount=Decimal('99999'),
                                phone='p3')

    def test_movements_are_paginated_in_scope(self):
        r = self.client_for(self.alice).get('/api/stock-movements/', {'page': 1, 'page_size': 2})
        data = r.json()
        self.assertEqual(data['count'], 3)
        self.assertEqual(len(data['results']), 2)
        self.assertIsInstance(self.client_for(self.alice).get('/api/stock-movements/').json(), list)

    def test_vendors_sales_overview(self):
        data = self.client_for(self.alice).get('/api/mobile-vendors/sales-overview/').json()
        self.assertEqual(data['pushcart']['count'], 2)
        self.assertEqual(Decimal(str(data['pushcart']['amount'])), Decimal('3000'))
        self.assertEqual(data['pos']['count'], 0)
        filtered = self.client_for(self.alice).get('/api/mobile-vendors/sales-overview/',
                                                   {'point_of_sale': self.shop.id}).json()
        self.assertEqual(filtered['pushcart']['count'], 0)
