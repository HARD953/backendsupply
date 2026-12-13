"""Chef de produit et commercial : fiche produit, jours de stock, lancement, effet des promotions, lots, fiche boutique,
mon mois, encaissement."""
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from api.models import MobileVendor, Order, Product, ProductVariant, Role, SalePOS, UserProfile, VendorActivity

from .models import AvailabilityCheck, Brand, Client, Promotion, SalesTarget, StockLot, TrackedProduct
from .services import orders as orders_service
from .services import products as svc
from .test_pilotage import make_pos


class ProductPerformanceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.team = User.objects.create_superuser('equipe', password='x')
        cls.est = Client.objects.create(name='Distrib CI', type='distributeur', offer='complet')
        cls.principal = make_pos(cls.team, 'Principal', 'distributeur_principal', 'grossiste', establishment=cls.est)
        cls.shops = [make_pos(cls.team, f'Boutique {i}', phone=f'07000000{i:02d}') for i in range(4)]
        cls.product = Product.objects.create(name='Jus 1L', sku='JUS1', point_of_sale=cls.principal)
        cls.variant = ProductVariant.objects.create(product=cls.product, price=500, current_stock=100)
        brand = Brand.objects.create(name='Jus Ivoire')
        cls.tracked = TrackedProduct.objects.create(brand=brand, name='Jus', format='1L', reference_price=550, product=cls.product)
        role = Role.objects.create(name='Gestion', commande=True, inventaire=True, distributeurs=True, tableau=True,
                                   analytique=True, commerciaux=True)
        cls.manager = User.objects.create_user('gestion', password='x')
        UserProfile.objects.create(user=cls.manager, role=role)
        cls.est.users.add(cls.manager)
        cls.rep_user = User.objects.create_user('rep', password='x')
        UserProfile.objects.create(user=cls.rep_user)
        cls.rep = MobileVendor.objects.create(user=cls.rep_user, point_of_sale=cls.principal, first_name='Moussa',
                                              last_name='K', phone='0700000099', zones=['COCODY'], status='actif')

    def api(self, user, app='dashboard'):
        client = APIClient(HTTP_X_CLIENT_APP=app)
        client.force_authenticate(user)
        return client

    def order(self, shop, qty, day=None, delivered=False):
        o = orders_service.place_order(shop, self.principal, [{'variant': self.variant.id, 'quantity': qty}], self.team)
        if delivered:
            orders_service.set_status(o, 'delivered', self.team)
        if day:
            Order.objects.filter(pk=o.pk).update(date=day)
        return o

    def check(self, shop, status, price=None):
        return AvailabilityCheck.objects.create(point_of_sale=shop, product=self.tracked, status=status, price_observed=price)

    def test_product_sheet_crosses_sales_and_shelf(self):
        self.order(self.shops[0], 10)
        self.order(self.shops[1], 4)
        self.check(self.shops[0], 'disponible', 600)
        self.check(self.shops[1], 'disponible', 500)
        self.check(self.shops[2], 'rupture')
        self.check(self.shops[3], 'non_reference')
        r = self.api(self.manager).get('/api/performance/products/').json()['rows'][0]
        self.assertEqual((r['volume'], r['ca'], r['points']), (14, 7000.0, 2))
        self.assertEqual(r['shelf_distribution_numerique'], 50.0)        # 2 sur 4 contrôlés
        self.assertEqual(r['shelf_rupture'], 33.3)                        # 1 rupture sur 3 qui le vendent d'habitude
        self.assertEqual(r['shelf_prix_constate'], 550.0)
        self.assertEqual(r['shelf_ecart_prix'], 0.0)
        self.assertGreater(r['shelf_distribution_ponderee'], 50.0)        # les deux points présents pèsent le plus
        d = self.api(self.manager).get(f'/api/performance/products/{self.product.id}/').json()
        self.assertEqual(d['by_commune'][0]['name'], 'COCODY')
        self.assertEqual(len(d['trend']), 12)

    def test_stock_cover_and_predicted_stockout_alert(self):
        for i in range(3):
            self.order(self.shops[i], 20, day=timezone.localdate() - timedelta(days=i))   # 60 vendus sur 30 jours
        rows = svc.stock_cover([self.principal.id])
        self.assertEqual(rows[0]['per_day'], 2.0)
        self.assertEqual(rows[0]['days'], 20.0)                           # 40 restants / 2 par jour
        ProductVariant.objects.filter(pk=self.variant.pk).update(current_stock=10)
        self.assertEqual(svc.stock_cover([self.principal.id])[0]['status'], 'critique')
        alerts = self.api(self.manager).get('/api/performance/report/').json()['alerts']
        self.assertIn('rupture_prevue', {a['kind'] for a in alerts})

    def test_launch_counts_repeat_buyers(self):
        today = timezone.localdate()
        start = today - timedelta(days=20)
        start -= timedelta(days=start.weekday())  # un lundi : les deux premiers achats tombent dans la même semaine
        self.order(self.shops[0], 2, day=start)
        self.order(self.shops[0], 2, day=start + timedelta(days=8))      # re-commande
        self.order(self.shops[1], 2, day=start + timedelta(days=1))
        launch = svc.launch(self.product)
        self.assertEqual((launch['buyers'], launch['repeat_buyers'], launch['repeat_rate']), (2, 1, 50.0))
        self.assertEqual(launch['weeks'][0]['buyers'], 2)
        self.assertEqual(launch['weeks'][0]['repeat_buyers'], 0)

    def test_promotion_effect_measures_cost_and_growth(self):
        today = timezone.localdate()
        self.order(self.shops[0], 4, day=today - timedelta(days=8))       # avant : 4 × 500, sans promotion
        promo = Promotion.objects.create(distributor=self.principal, name='-10 %', kind='remise', percent=10,
                                         start_date=today - timedelta(days=4), end_date=today + timedelta(days=5))
        self.order(self.shops[0], 10)                                      # pendant : 10 × 450
        r = self.api(self.manager).get(f'/api/pricing/promotions/{promo.id}/effect/').json()
        self.assertEqual((r['before']['volume'], r['during']['volume']), (4, 10))
        self.assertEqual(r['cost'], 500.0)                                 # 10 × 50 F de remise
        self.assertEqual(r['extra_ca'], 4500 - 2000)
        self.assertEqual(r['verdict'], 'rentable')

    def test_lots_first_expired_first_out(self):
        today = timezone.localdate()
        api = self.api(self.manager)
        for number, days, qty in (('A', -2, 30), ('B', 10, 40), ('C', 200, 60)):
            r = api.post('/api/stock-lots/', {'variant': self.variant.id, 'lot_number': number, 'quantity': qty,
                                              'expiry_date': (today + timedelta(days=days)).isoformat()}, format='json')
            self.assertEqual(r.status_code, 201, r.content)
        ProductVariant.objects.filter(pk=self.variant.pk).update(current_stock=75)  # 55 déjà sortis : A puis B entamé
        data = api.get('/api/stock-lots/').json()
        lots = {r['lot_number']: r for r in data['rows']}
        self.assertEqual((lots['C']['remaining'], lots['B']['remaining'], lots['A']['remaining']), (60, 15, 0))
        self.assertEqual((lots['B']['status'], lots['A']['status']), ('critique', 'ecoule'))
        self.assertTrue(lots['B'].get('sell_first'))
        self.assertEqual(data['summary']['value_at_risk'], 15 * 500)

    # ── Commercial ──────────────────────────────────────────────────────
    def test_shop_sheet_usual_order_unpaid_and_products_to_push(self):
        other = Product.objects.create(name='Eau 1,5L', sku='EAU', point_of_sale=self.principal)
        ProductVariant.objects.create(product=other, price=300, current_stock=50)
        shop = self.shops[0]
        self.order(shop, 6, delivered=True)
        self.order(shop, 4, delivered=True)
        Promotion.objects.create(distributor=self.principal, name='Eau', kind='remise', percent=10,
                                 start_date=date.today(), end_date=date.today()).products.add(other)
        sheet = self.api(self.rep_user, 'commerce').get(f'/api/mobile-vendor/shops/{shop.id}/').json()
        self.assertEqual(sheet['usual'][0]['quantity'], 5)                 # moyenne de 6 et 4
        self.assertEqual(sheet['unpaid_total'], 5000.0)
        self.assertEqual(sheet['to_push'][0]['product'], 'Eau 1,5L')
        self.assertIn('promotion', sheet['to_push'][0]['reasons'][0])

    def test_rep_month_and_cash_collection(self):
        SalesTarget.objects.create(vendor=self.rep, month=date.today().replace(day=1), metric='ca', value=10000)
        act = VendorActivity.objects.create(vendor=self.rep, activity_type='dotation', quantity_assignes=10)
        SalePOS.objects.create(product_variant=self.variant, customer=self.shops[0], quantity=4, total_amount=2000,
                               vendor=self.rep, vendor_activity=act)
        app = self.api(self.rep_user, 'commerce')
        month = app.get('/api/mobile-vendor/performance/').json()
        self.assertEqual((month['ca'], month['rank'], month['targets'][0]['percent']), (2000.0, 1, 20.0))
        order = self.order(self.shops[0], 4, delivered=True)
        r = app.post(f'/api/mobile-vendor/orders/{order.id}/payment/', {'method': 'especes', 'amount': 1500}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()['balance'], 500.0)
        r = app.post(f'/api/mobile-vendor/orders/{order.id}/payment/', {'method': 'especes', 'amount': 900}, format='json')
        self.assertEqual(r.status_code, 400)                                # plus que le reste à payer
        rival = make_pos(self.team, 'Autre dépôt', 'distributeur_principal', 'grossiste')
        foreign = Order.objects.create(point_of_sale=rival, buyer_pos=self.shops[0], total=Decimal('1000'),
                                       date=date.today(), status='delivered', customer=self.team.profile if hasattr(self.team, 'profile')
                                       else UserProfile.objects.create(user=self.team))
        self.assertEqual(app.post(f'/api/mobile-vendor/orders/{foreign.id}/payment/', {'method': 'especes'}, format='json').status_code, 404)
