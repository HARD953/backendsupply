"""Stock & produits : un compte ne voit que le stock de ses propres distributeurs."""
from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from api.models import Product, ProductVariant, Role, StockMovement, UserProfile

from .models import Client
from .test_pilotage import make_pos


class StockScopeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.team = User.objects.create_superuser('equipe', password='x')
        cls.brand = Client.objects.create(name='Marque A', type='fabricant', offer='complet')
        other = Client.objects.create(name='Marque B', type='fabricant', offer='complet')
        cls.principal = make_pos(cls.team, 'Dépôt A', 'distributeur_principal', 'grossiste', establishment=cls.brand)
        cls.secondary = make_pos(cls.team, 'Secondaire A', 'distributeur_secondaire', 'grossiste', parent=cls.principal,
                                 phone='0700000001')
        cls.other_depot = make_pos(cls.team, 'Dépôt B', 'distributeur_principal', 'grossiste', establishment=other,
                                   phone='0700000002')

        role = Role.objects.create(name='Gestionnaire réseau', inventaire=True, commerciaux=True)
        cls.manager = User.objects.create_user('gestion', password='x')
        profile = UserProfile.objects.create(user=cls.manager, role=role)
        cls.brand.users.add(cls.manager)
        # Les cas qui faisaient fuiter le stock : boutique rattachée au compte, boutique collectée par lui
        cls.linked_shop = make_pos(cls.team, 'Boutique rattachée', phone='0700000003')
        cls.linked_shop.users.add(profile)
        cls.collected_shop = make_pos(cls.manager, 'Boutique collectée', phone='0700000004')

        cls.products = {}
        for pos in (cls.principal, cls.secondary, cls.other_depot, cls.linked_shop, cls.collected_shop):
            p = Product.objects.create(name=f'Produit {pos.name}', sku=f'SKU{pos.id}', point_of_sale=pos)
            v = ProductVariant.objects.create(product=p, price=100, current_stock=5)
            StockMovement.objects.create(product_variant=v, type='entree', quantity=5, user=cls.team)
            cls.products[pos.name] = p

    def api(self, user):
        client = APIClient(HTTP_X_CLIENT_APP='dashboard')
        client.force_authenticate(user)
        return client

    def rows(self, res):
        data = res.json()
        return data['results'] if isinstance(data, dict) and 'results' in data else data

    def test_brand_sees_only_its_distributors_stock(self):
        res = self.api(self.manager).get('/api/products/')
        self.assertEqual(res.status_code, 200)
        self.assertEqual({r['name'] for r in self.rows(res)}, {'Produit Dépôt A', 'Produit Secondaire A'})

    def test_movements_limited_to_its_distributors(self):
        res = self.api(self.manager).get('/api/stock-movements/', {'page': 1, 'page_size': 50})
        self.assertEqual(res.status_code, 200)
        allowed = {self.products['Dépôt A'].id, self.products['Secondaire A'].id}
        seen = {m.product_variant.product_id for m in StockMovement.objects.filter(id__in=[r['id'] for r in self.rows(res)])}
        self.assertEqual(seen, allowed)

    def test_overview_counts_only_its_distributors(self):
        res = self.api(self.manager).get('/api/stock-overview/')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()['cumulative']['total_products'], 2)

    def test_boutique_account_keeps_its_own_stock(self):
        owner = User.objects.create_user('boutique', password='x')
        profile = UserProfile.objects.create(user=owner, role=Role.objects.create(name='Boutique', inventaire=True))
        self.linked_shop.users.add(profile)
        res = self.api(owner).get('/api/products/')
        self.assertEqual({r['name'] for r in self.rows(res)}, {'Produit Boutique rattachée'})


class ClientLogoTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.team = User.objects.create_superuser('equipe', password='x')
        cls.member = User.objects.create_user('membre', password='x')
        UserProfile.objects.create(user=cls.member)
        cls.client_obj = Client.objects.create(name='Marque A', type='fabricant', offer='complet')
        cls.client_obj.users.add(cls.member)

    def png(self, name='logo.png'):
        import io
        from PIL import Image
        from django.core.files.uploadedfile import SimpleUploadedFile
        buf = io.BytesIO()
        Image.new('RGB', (40, 20), (200, 30, 30)).save(buf, 'PNG')
        return SimpleUploadedFile(name, buf.getvalue(), content_type='image/png')

    def api(self, user):
        client = APIClient(HTTP_X_CLIENT_APP='dashboard')
        client.force_authenticate(user)
        return client

    def test_team_uploads_logo_and_account_gets_it(self):
        url = f'/api/clients/{self.client_obj.id}/logo/'
        res = self.api(self.team).post(url, {'logo': self.png()}, format='multipart')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertIn('logo-', res.json()['brand_logo'])
        me = self.api(self.member).get('/api/me/').json()
        self.assertIn('logo-', me['branding']['logo'])
        self.assertEqual(self.api(self.team).delete(url).status_code, 200)
        self.client_obj.refresh_from_db()
        self.assertFalse(self.client_obj.brand_logo)

    def test_rejects_non_image_and_non_team(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        url = f'/api/clients/{self.client_obj.id}/logo/'
        bad = SimpleUploadedFile('logo.png', b'pas une image', content_type='image/png')
        self.assertEqual(self.api(self.team).post(url, {'logo': bad}, format='multipart').status_code, 400)
        self.assertEqual(self.api(self.member).post(url, {'logo': self.png()}, format='multipart').status_code, 403)
