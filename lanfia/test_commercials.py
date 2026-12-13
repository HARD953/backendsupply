"""Commerciaux : vente réservée au client qui a commandé, vente libre sinon, activation / désactivation."""
from datetime import date
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from api.models import (MobileVendor, Order, OrderItem, PointOfSale, Product, ProductVariant, Purchase, SalePOS,
                        UserProfile, VendorActivity)

from .models import Client


def make_pos(user, name, nature='pdv', type_='boutique', **extra):
    return PointOfSale.objects.create(user=user, name=name, owner='O', phone=extra.pop('phone', '0700000000'),
                                      address='A', district='ABIDJAN', region='ABIDJAN', commune='COCODY', type=type_,
                                      nature=nature, registration_date=date.today(), **extra)


class CommercialSalesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.team = User.objects.create_superuser('equipe', password='x')
        est = Client.objects.create(name='Distrib', type='distributeur', offer='complet')
        cls.secondary = make_pos(cls.team, 'Secondaire', 'distributeur_secondaire', 'demi_grossiste', establishment=est)
        cls.awa = make_pos(cls.team, 'Boutique Awa')
        cls.other = make_pos(cls.team, 'Boutique Koffi')
        cls.cart = make_pos(cls.team, 'Pushcart Ali', type_='pushcart', pushcart_type='pushcart', phone='0711223344')
        product = Product.objects.create(name='Jus', sku='J1', point_of_sale=cls.secondary)
        cls.variant = ProductVariant.objects.create(product=product, price=500, current_stock=500)
        cls.agent = User.objects.create_user('koffi', password='x')
        UserProfile.objects.create(user=cls.agent)
        cls.vendor = MobileVendor.objects.create(user=cls.agent, point_of_sale=cls.secondary, first_name='Koffi',
                                                 last_name='A', phone='0755', zones=['COCODY'], is_approved=True)
        profile = UserProfile.objects.create(user=User.objects.create_user('buyer', password='x'))

        def order_for(buyer):
            order = Order.objects.create(customer=profile, point_of_sale=cls.secondary, buyer_pos=buyer, total=0,
                                         date=date.today(), status='confirmed')
            OrderItem.objects.create(order=order, product_variant=cls.variant, name='Jus', quantity=10, price=500, total=5000)
            return VendorActivity.objects.create(vendor=cls.vendor, activity_type='stock_replenishment',
                                                 related_order=order, quantity_assignes=10, quantity_restante=10)
        cls.for_awa = order_for(cls.awa)
        cls.for_cart = order_for(cls.cart)
        cls.free = VendorActivity.objects.create(vendor=cls.vendor, activity_type='stock_replenishment',
                                                 quantity_assignes=10, quantity_restante=10)

    def app(self):
        client = APIClient(HTTP_X_CLIENT_APP='commerce')
        client.force_authenticate(self.agent)
        return client

    def sell_pos(self, activity, customer):
        return self.app().post('/api/salespos/', {'product_variant': self.variant.id, 'customer': customer.id, 'quantity': 1,
                                                  'total_amount': '500', 'vendor_activity': activity.id}, format='json')

    def test_order_stock_only_sold_to_the_shop_that_ordered(self):
        refused = self.sell_pos(self.for_awa, self.other)
        self.assertEqual(refused.status_code, 400)
        self.assertIn('Boutique Awa', refused.content.decode())
        self.assertEqual(self.sell_pos(self.for_awa, self.awa).status_code, 201)

    def test_free_stock_sold_to_anyone(self):
        self.assertEqual(self.sell_pos(self.free, self.other).status_code, 201)

    def test_pushcart_order_stock_only_sold_to_that_pushcart(self):
        stranger = Purchase.objects.create(vendor=self.vendor, first_name='Autre', last_name='P', zone='Z', base='COCODY',
                                           amount=Decimal('0'), phone='0799000000', pushcard_type='pushcart')
        ali = Purchase.objects.create(vendor=self.vendor, first_name='Ali', last_name='P', zone='Z', base='COCODY',
                                      amount=Decimal('0'), phone='+225 07 11 22 33 44', pushcard_type='pushcart')
        body = {'product_variant': self.variant.id, 'quantity': 1, 'total_amount': '500', 'vendor_activity': self.for_cart.id}
        self.assertEqual(self.app().post('/api/sales/', {**body, 'customer': stranger.id}, format='json').status_code, 400)
        self.assertEqual(self.app().post('/api/sales/', {**body, 'customer': ali.id}, format='json').status_code, 201)
        dotation = self.app().get(f'/api/vendor-activities/{self.for_cart.id}/').json()
        self.assertEqual(dotation['reserved_for']['name'], 'Pushcart Ali')

    def test_deactivated_commercial_cannot_sell_or_log_in(self):
        admin = APIClient()
        admin.force_authenticate(self.team)
        r = admin.post(f'/api/network/commercials/{self.vendor.id}/deactivate/', {}, format='json')
        self.assertEqual((r.status_code, r.json()['active']), (200, False))
        self.agent.refresh_from_db()
        self.assertFalse(self.agent.is_active)
        login = APIClient().post('/api/token/', {'username': 'koffi', 'password': 'x'}, format='json')
        self.assertEqual(login.status_code, 401)
        r = admin.post(f'/api/network/commercials/{self.vendor.id}/activate/', {}, format='json')
        self.assertTrue(r.json()['active'])

    def test_commercials_view_shows_real_figures(self):
        self.sell_pos(self.for_awa, self.awa)
        admin = APIClient()
        admin.force_authenticate(self.team)
        row = admin.get('/api/network/commercials/').json()['rows'][0]
        self.assertEqual(row['distributor']['name'], 'Secondaire')
        self.assertEqual(row['reserved_deliveries'], 2)
        self.assertEqual(row['stock_in_hand'], 29)
        self.assertEqual(row['sales_count'], 1)
        detail = admin.get(f"/api/network/commercials/{row['id']}/").json()
        reserved = {e['to']['name'] for e in detail['entrusted'] if e['mission'] == 'vendre' and e['to']}
        self.assertEqual(reserved, {'Boutique Awa', 'Pushcart Ali'})
        self.assertEqual(SalePOS.objects.count(), 1)
