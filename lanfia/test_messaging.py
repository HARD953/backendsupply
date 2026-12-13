"""Tests SMS / WhatsApp : provider console, commande par message via le webhook. python manage.py test lanfia"""
import hashlib
import hmac
import json

from django.contrib.auth.models import User
from django.test import override_settings
from rest_framework.test import APIClient

from api.models import Category, Order, Product, ProductVariant, UserProfile

from .services import messaging, sms_orders
from .tests import LanfiaTestCase, make_pos

SECRET = 'secret-test'


@override_settings(MESSAGING_PROVIDER='console', MESSAGING_WEBHOOK_SECRET=SECRET)
class MessagingTests(LanfiaTestCase):
    def setUp(self):
        messaging.OUTBOX.clear()
        self.supplier = make_pos(self.admin, 'Grossiste Test', nature='distributeur_secondaire', phone='0500000000')
        category = Category.objects.create(name='Boissons')
        product = Product.objects.create(name='Eau', sku='T-EAU', category=category, point_of_sale=self.supplier)
        self.water = ProductVariant.objects.create(product=product, price=500, current_stock=10, max_stock=50)
        juice = Product.objects.create(name='Jus', sku='T-JUS', category=category, point_of_sale=self.supplier)
        self.juice = ProductVariant.objects.create(product=juice, price=1000, current_stock=3, max_stock=50)
        other = make_pos(self.admin, 'Autre grossiste', nature='distributeur_principal', phone='0500000001')
        rice = Product.objects.create(name='Riz', sku='T-RIZ', category=category, point_of_sale=other)
        self.rice = ProductVariant.objects.create(product=rice, price=9000, current_stock=5, max_stock=50)
        self.shop = make_pos(self.agent, 'Boutique SMS', phone='+225 07 22 33 44 55')
        # Un superviseur rattaché à la boutique avant le commerçant ne doit pas devenir le client de la commande
        supervisor = User.objects.create_user('superviseur_sms', password='x')
        UserProfile.objects.create(user=supervisor, establishment_name='S', establishment_address='A',
                                   establishment_type='superviseur').points_of_sale.add(self.shop)
        merchant = User.objects.create_user('marchand_sms', password='x')
        profile = UserProfile.objects.create(user=merchant, establishment_name='B', establishment_address='A',
                                             establishment_type='boutique')
        profile.points_of_sale.add(self.shop)

    def webhook(self, text, sender='0722334455', channel='sms', signature=None):
        body = json.dumps({'from': sender, 'text': text, 'channel': channel}).encode()
        sig = signature if signature is not None else hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
        return APIClient().post('/api/messages/webhook/console/', body, content_type='application/json',
                                HTTP_X_LANFIA_SIGNATURE=sig)

    # --- service d'envoi
    def test_phone_normalization(self):
        self.assertEqual(messaging.normalize_phone('+225 07 22 33 44 55'), '0722334455')
        self.assertEqual(messaging.normalize_phone('002250722334455'), '0722334455')
        self.assertEqual(messaging.international('07 22 33 44 55'), '2250722334455')

    def test_console_provider_keeps_outbox(self):
        messaging.send('0722334455', 'Bonjour', channel='whatsapp')
        self.assertEqual(messaging.OUTBOX, [{'to': '2250722334455', 'text': 'Bonjour', 'channel': 'whatsapp'}])
        with self.assertRaises(ValueError):
            messaging.send('0722334455', 'x', channel='pigeon')

    # --- format de commande
    def test_parse_order_formats(self):
        self.assertEqual(sms_orders.parse_order('CMD 12x4 15x2'), ([(12, 4), (15, 2)], ''))
        self.assertEqual(sms_orders.parse_order('commande\n12 x 4\n15 2\n12*1\nNOTE: avant 10h'),
                         ([(12, 5), (15, 2)], 'avant 10h'))
        with self.assertRaises(sms_orders.OrderError):
            sms_orders.parse_order('CMD de l\'eau svp')

    # --- webhook
    def test_order_by_sms_creates_order_and_replies(self):
        response = self.webhook(f'CMD {self.water.id}x4 {self.juice.id}x2\nNOTE livrer le matin')
        self.assertEqual(response.status_code, 200, response.data)
        order = Order.objects.get(pk=response.data['order'])
        self.assertEqual((order.buyer_pos, order.point_of_sale, order.status), (self.shop, self.supplier, 'pending'))
        self.assertEqual(order.total, 4 * 500 + 2 * 1000)
        self.assertIn('livrer le matin', order.notes)
        self.assertEqual(order.customer.user.username, 'marchand_sms')
        self.assertIn(f'Commande n°{order.id}', response.data['reply'])
        self.assertIn('4 000 F', response.data['reply'])
        self.assertEqual(messaging.OUTBOX[-1]['to'], '2250722334455')
        # la commande apparaît dans l'app boutique
        client = APIClient()
        client.force_authenticate(order.customer.user)
        self.assertEqual(client.get('/api/boutique/orders/').data[0]['id'], order.id)

    def test_whatsapp_reply_uses_same_channel(self):
        self.webhook('STATUT', channel='whatsapp')
        self.assertEqual(messaging.OUTBOX[-1]['channel'], 'whatsapp')

    def test_order_errors_are_explained(self):
        too_much = self.webhook(f'CMD {self.juice.id}x9')
        self.assertIn('Stock insuffisant', too_much.data['reply'])
        mixed = self.webhook(f'CMD {self.water.id}x1 {self.rice.id}x1')
        self.assertIn('un seul distributeur', mixed.data['reply'])
        unknown = self.webhook('CMD 999999x1')
        self.assertIn('inconnu', unknown.data['reply'])
        self.assertFalse(Order.objects.filter(buyer_pos=self.shop).exists())

    def test_unknown_number_is_refused(self):
        response = self.webhook(f'CMD {self.water.id}x1', sender='0100000099')
        self.assertIn('Numéro non reconnu', response.data['reply'])
        self.assertIsNone(response.data['order'])

    def test_catalogue_status_and_help(self):
        listing = self.webhook('catalogue').data['reply']
        self.assertIn(f'{self.supplier.id} - Grossiste Test', listing)
        products = self.webhook(f'CATALOGUE {self.supplier.id}').data['reply']
        self.assertIn(f'{self.water.id} - Eau', products)
        self.assertIn('aucune commande', self.webhook('STATUT').data['reply'])
        self.webhook(f'CMD {self.water.id}x1')
        self.assertIn('En attente', self.webhook('statut').data['reply'])
        self.assertIn('CMD 12x4', self.webhook('bonjour').data['reply'])

    def test_bad_signature_is_rejected(self):
        self.assertEqual(self.webhook('STATUT', signature='faux').status_code, 403)
        self.assertEqual(APIClient().post('/api/messages/webhook/inconnu/', {}, format='json').status_code, 404)

    @override_settings(MESSAGING_WEBHOOK_SECRET='')
    def test_webhook_closed_without_secret(self):
        self.assertEqual(self.webhook('STATUT').status_code, 403)
