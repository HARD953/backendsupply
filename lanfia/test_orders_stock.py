"""Commandes dans le réseau et stock, produits chez le principal, droits d'action, tableau de bord par compte."""
from datetime import date

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from api.models import Category, Order, PointOfSale, Product, ProductVariant, Role, Supplier, UserProfile

from .models import Client


def make_pos(user, name, nature='pdv', type_='boutique', **extra):
    return PointOfSale.objects.create(user=user, name=name, owner='O', phone='0700000000', address='A',
                                      district='ABIDJAN', region='ABIDJAN', commune='COCODY', type=type_,
                                      nature=nature, registration_date=date.today(), **extra)


class OrderStockTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.team = User.objects.create_superuser('equipe', password='x')
        cls.est = Client.objects.create(name='Distrib CI', type='distributeur', offer='complet')
        cls.principal = make_pos(cls.team, 'Principal', 'distributeur_principal', 'grossiste', establishment=cls.est)
        cls.secondary = make_pos(cls.team, 'Secondaire', 'distributeur_secondaire', 'demi_grossiste',
                                 establishment=cls.est, parent=cls.principal)
        cls.shop = make_pos(cls.team, 'Boutique Awa')
        product = Product.objects.create(name='Jus 1L', sku='JUS1', point_of_sale=cls.principal)
        cls.variant = ProductVariant.objects.create(product=product, price=500, current_stock=100)

        role = Role.objects.create(name='Gestion', commande=True, createcommande=True, inventaire=True,
                                   distributeurs=True, tableau=True)
        cls.manager = User.objects.create_user('gestion', password='x')
        UserProfile.objects.create(user=cls.manager, role=role)
        cls.est.users.add(cls.manager)
        cls.secondary_user = User.objects.create_user('sec', password='x')
        UserProfile.objects.create(user=cls.secondary_user, role=role).points_of_sale.add(cls.secondary)
        cls.shop_user = User.objects.create_user('awa', password='x')
        UserProfile.objects.create(user=cls.shop_user).points_of_sale.add(cls.shop)

    def api(self, user, app='dashboard'):
        client = APIClient(HTTP_X_CLIENT_APP=app)
        client.force_authenticate(user)
        return client

    def stock(self, variant=None):
        return ProductVariant.objects.get(pk=(variant or self.variant).pk).current_stock

    def test_products_only_created_at_principal(self):
        client = self.api(self.manager)
        refs = {'category_id': Category.objects.create(name='Boissons').id,
                'supplier_id': Supplier.objects.create(name='Usine', types='fabricant').id}

        def photo():
            from io import BytesIO
            from django.core.files.uploadedfile import SimpleUploadedFile
            from PIL import Image
            buf = BytesIO()
            Image.new('RGB', (40, 40), 'blue').save(buf, 'JPEG')
            return SimpleUploadedFile('eau.jpg', buf.getvalue(), content_type='image/jpeg')
        r = client.post('/api/products/', {'name': 'Eau', 'sku': 'EAU0', 'point_of_sale_id': self.principal.id, **refs},
                        format='multipart')
        self.assertIn('photo', r.content.decode())  # image obligatoire
        r = client.post('/api/products/', {'name': 'Eau', 'sku': 'EAU', 'point_of_sale_id': self.secondary.id, **refs,
                                           'main_image': photo()}, format='multipart')
        self.assertEqual(r.status_code, 400)
        self.assertIn('principal', r.content.decode())
        r = client.post('/api/products/', {'name': 'Eau', 'sku': 'EAU', 'point_of_sale_id': self.principal.id, **refs,
                                           'main_image': photo()}, format='multipart')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertTrue(r.json()['thumbnail'].endswith('.jpg'))  # vignette légère fabriquée

    def test_secondary_supplies_from_principal_with_reception_gap(self):
        client = self.api(self.secondary_user)
        partners = client.get('/api/orders/partners/').json()
        self.assertEqual([s['name'] for s in partners[0]['suppliers']], ['Principal'])
        r = client.post('/api/orders/place/', {'buyer': self.secondary.id, 'supplier': self.principal.id,
                                               'items': [{'variant': self.variant.id, 'quantity': 40}]}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(self.stock(), 60)  # réservé chez le principal
        order = Order.objects.get(pk=r.json()['id'])
        # le secondaire ne peut pas « expédier » sa propre commande
        self.assertEqual(client.post(f'/api/orders/{order.id}/status/', {'status': 'shipped'}, format='json').status_code, 403)
        self.api(self.manager).post(f'/api/orders/{order.id}/status/', {'status': 'shipped'}, format='json')
        item = order.items.get()
        r = client.post(f'/api/orders/{order.id}/status/', {'status': 'delivered', 'items': {str(item.id): 38}}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        received = ProductVariant.objects.get(source_variant=self.variant, product__point_of_sale=self.secondary)
        self.assertEqual(received.current_stock, 38)

    def test_cancel_returns_reserved_stock_and_principal_cannot_order(self):
        client = self.api(self.secondary_user)
        r = client.post('/api/orders/place/', {'buyer': self.secondary.id, 'supplier': self.principal.id,
                                               'items': [{'variant': self.variant.id, 'quantity': 10}]}, format='json')
        refused = client.post(f"/api/orders/{r.json()['id']}/status/", {'status': 'cancelled'}, format='json')
        self.assertEqual(refused.status_code, 400)  # le motif est obligatoire
        client.post(f"/api/orders/{r.json()['id']}/status/", {'status': 'cancelled', 'reason': 'Erreur de saisie'}, format='json')
        self.assertEqual(self.stock(), 100)
        r = self.api(self.team).post('/api/orders/place/', {'buyer': self.principal.id, 'supplier': self.principal.id,
                                                            'items': [{'variant': self.variant.id, 'quantity': 1}]}, format='json')
        self.assertEqual(r.status_code, 404)  # un principal n'est pas un acheteur

    def test_shop_orders_in_app_then_tracks_stock_and_sales(self):
        app = self.api(self.shop_user, 'commerce')
        r = app.post('/api/boutique/orders/', {'supplier': self.principal.id,
                                               'items': [{'variant': self.variant.id, 'quantity': 12}]}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        app.post(f"/api/boutique/orders/{r.json()['id']}/confirm-delivery/", {}, format='json')
        stock = app.get('/api/boutique/stock/').json()
        self.assertEqual(stock['items'][0]['stock'], 12)
        r = app.post('/api/boutique/stock/sale/', {'variant': stock['items'][0]['variant'], 'quantity': 5}, format='json')
        self.assertEqual(r.json()['items'][0]['stock'], 7)
        self.assertEqual(r.json()['items'][0]['sold'], 5)
        self.assertTrue(self.shop.events.filter(type='vente').exists())

    def test_action_rights_and_export(self):
        role = Role.objects.create(name='Lecture stock', inventaire=True,
                                   rights={'inventaire': {'create': False, 'update': True, 'delete': False, 'export': False}})
        reader = User.objects.create_user('lecteur', password='x')
        UserProfile.objects.create(user=reader, role=role)
        self.est.users.add(reader)
        client = self.api(reader)
        self.assertEqual(client.get('/api/products/').status_code, 200)
        r = client.post('/api/products/', {'name': 'X', 'sku': 'X1', 'point_of_sale_id': self.principal.id}, format='json')
        self.assertEqual(r.status_code, 403)
        self.assertEqual(client.patch(f'/api/product-variants/{self.variant.id}/', {'min_stock': 5}, format='json').status_code, 200)
        self.assertEqual(client.delete(f'/api/product-variants/{self.variant.id}/').status_code, 403)

    def test_home_depends_on_account(self):
        self.assertEqual(self.api(self.team).get('/api/home/').json()['kind'], 'equipe')
        home = self.api(self.manager).get('/api/home/').json()
        self.assertEqual(home['kind'], 'etablissement')
        self.assertIn('pushcarts', {c['key'] for c in home['cards']})  # offre Complète
        Client.objects.filter(pk=self.est.pk).update(offer='reseau')
        keys = {c['key'] for c in self.api(self.manager).get('/api/home/').json()['cards']}
        self.assertFalse(keys & {'pdv', 'pushcarts', 'app_orders'})
        self.assertEqual(self.api(self.secondary_user).get('/api/home/').json()['kind'], 'distributeur')
        self.assertEqual(self.api(self.shop_user, 'commerce').get('/api/home/').json()['kind'], 'boutique')
