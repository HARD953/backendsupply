"""Pilotage commercial : tarifs et promotions, retours, objectifs et indicateurs, prévente, inscription par SMS."""
from datetime import date, timedelta
from io import StringIO
from unittest import mock

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase
from rest_framework.test import APIClient

from api.models import MobileVendor, Order, PointOfSale, Product, ProductVariant, Role, SalePOS, UserProfile, VendorActivity

from .models import Client, PriceTier, Promotion, ReturnRequest, SignupCode
from .services import orders as orders_service
from .services import performance as perf


def make_pos(user, name, nature='pdv', type_='boutique', **extra):
    fields = dict(user=user, name=name, owner='O', phone='0700000000', address='A', district='ABIDJAN',
                  region='ABIDJAN', commune='COCODY', type=type_, nature=nature, registration_date=date.today())
    fields.update(extra)
    return PointOfSale.objects.create(**fields)


class PilotageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.team = User.objects.create_superuser('equipe', password='x')
        cls.est = Client.objects.create(name='Distrib CI', type='distributeur', offer='complet')
        cls.principal = make_pos(cls.team, 'Principal', 'distributeur_principal', 'grossiste', establishment=cls.est)
        cls.shop = make_pos(cls.team, 'Boutique Awa', phone='0711223344')
        cls.wholesaler = make_pos(cls.team, 'Grossiste Koffi', type_='grossiste', phone='0755667788')
        cls.product = Product.objects.create(name='Jus 1L', sku='JUS1', point_of_sale=cls.principal)
        cls.variant = ProductVariant.objects.create(product=cls.product, price=500, current_stock=100)

        cls.manager_role = Role.objects.create(name='Gestion', commande=True, createcommande=True, inventaire=True,
                                               distributeurs=True, tableau=True, analytique=True, commerciaux=True)
        cls.manager = User.objects.create_user('gestion', password='x')
        UserProfile.objects.create(user=cls.manager, role=cls.manager_role)
        cls.est.users.add(cls.manager)
        cls.viewer = User.objects.create_user('lecteur', password='x')
        UserProfile.objects.create(user=cls.viewer, role=Role.objects.create(name='Lecture', tableau=True))
        cls.est.users.add(cls.viewer)
        cls.shop_user = User.objects.create_user('awa', password='x')
        UserProfile.objects.create(user=cls.shop_user).points_of_sale.add(cls.shop)

        cls.rep_user = User.objects.create_user('rep', password='x')
        UserProfile.objects.create(user=cls.rep_user)
        cls.rep = MobileVendor.objects.create(user=cls.rep_user, point_of_sale=cls.principal, first_name='Moussa',
                                              last_name='K', phone='0700000099', zones=['COCODY'], status='actif')

    def api(self, user, app='dashboard'):
        client = APIClient(HTTP_X_CLIENT_APP=app)
        client.force_authenticate(user)
        return client

    def stock(self):
        return ProductVariant.objects.get(pk=self.variant.pk).current_stock

    def order(self, buyer, qty, user=None):
        return orders_service.place_order(buyer, self.principal, [{'variant': self.variant.id, 'quantity': qty}],
                                          user or self.team)

    # ── Tarifs et promotions ────────────────────────────────────────────
    def test_category_price_and_best_discount_without_stacking(self):
        PriceTier.objects.create(variant=self.variant, category='grossiste', price=450)
        today = date.today()
        Promotion.objects.create(distributor=self.principal, name='Remise', kind='remise', percent=5,
                                 start_date=today, end_date=today)
        Promotion.objects.create(distributor=self.principal, name='Palier', kind='palier', percent=10, min_quantity=20,
                                 start_date=today, end_date=today)
        small = self.order(self.wholesaler, 10)
        self.assertEqual(small.items.get().price, 428)          # 450 − 5 % (arrondi au franc)
        big = self.order(self.wholesaler, 20)
        self.assertEqual(big.items.get().price, 405)            # le palier à 10 % l'emporte, pas de cumul
        retail = self.order(self.shop, 10)
        self.assertEqual(retail.items.get().price, 475)         # détaillant : prix du produit − 5 %

    def test_free_units_are_added_and_taken_from_stock(self):
        today = date.today()
        Promotion.objects.create(distributor=self.principal, name='10+1', kind='gratuite', min_quantity=10,
                                 free_quantity=1, start_date=today, end_date=today)
        order = self.order(self.shop, 25)
        lines = {i.name: (i.quantity, i.price) for i in order.items.all()}
        self.assertEqual(lines['Jus 1L — offert'], (2, 0))
        self.assertEqual(order.total, 25 * 500)
        self.assertEqual(self.stock(), 100 - 27)

    def test_promotion_for_loyal_customers_only_and_rights(self):
        today = date.today()
        payload = {'distributor': self.principal.id, 'name': 'Or -15 %', 'kind': 'remise', 'percent': 15,
                   'loyalty_level': 'or', 'start_date': today.isoformat(), 'end_date': today.isoformat()}
        self.assertEqual(self.api(self.viewer).post('/api/pricing/promotions/', payload, format='json').status_code, 403)
        r = self.api(self.manager).post('/api/pricing/promotions/', payload, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(self.order(self.shop, 1).items.get().price, 500)  # boutique pas encore « Or »
        old = self.order(self.shop, 60)
        orders_service.set_status(old, 'delivered', self.team)
        Order.objects.filter(pk=old.pk).update(total=600_000)           # 600 points sur 90 jours : niveau Or
        self.assertEqual(self.order(self.shop, 1).items.get().price, 425)

    # ── Retours ─────────────────────────────────────────────────────────
    def test_return_credit_note_and_stock(self):
        order = self.order(self.shop, 10)
        orders_service.set_status(order, 'delivered', self.team)
        app = self.api(self.shop_user, 'commerce')
        item = order.items.get()
        r = app.post(f'/api/boutique/orders/{order.id}/return/', {'item': item.id, 'quantity': 11, 'reason': 'casse'}, format='json')
        self.assertEqual(r.status_code, 400)
        r = app.post(f'/api/boutique/orders/{order.id}/return/', {'item': item.id, 'quantity': 3, 'reason': 'defaut'}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['returnable'][str(item.id)], 7)
        ret = ReturnRequest.objects.get()
        self.assertEqual(self.api(self.shop_user, 'commerce').post(f'/api/returns/{ret.id}/accept/').status_code, 403)
        r = self.api(self.manager).post(f'/api/returns/{ret.id}/accept/', {'note': 'ok'}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(Order.objects.get(pk=order.pk).total, 7 * 500)            # avoir déduit
        self.assertEqual(self.stock(), 90 + 3)                                     # défaut : retour en stock
        shop_variant = ProductVariant.objects.get(source_variant=self.variant, product__point_of_sale=self.shop)
        self.assertEqual(shop_variant.current_stock, 7)
        app.post(f'/api/boutique/orders/{order.id}/return/', {'item': item.id, 'quantity': 2, 'reason': 'perime'}, format='json')
        self.api(self.manager).post(f'/api/returns/{ReturnRequest.objects.latest("id").id}/accept/')
        self.assertEqual(self.stock(), 93)                                         # périmé : détruit, pas de retour

    # ── Rapports de performance ─────────────────────────────────────────
    def test_report_matches_indicators_and_splits_every_axis(self):
        from api.models import Order
        free = VendorActivity.objects.create(vendor=self.rep, activity_type='dotation', quantity_assignes=20)
        self.order(self.shop, 4)
        SalePOS.objects.create(product_variant=self.variant, customer=self.wholesaler, quantity=3, total_amount=1500,
                               vendor=self.rep, vendor_activity=free)
        # Ancienne commande saisie sans détail de produits : comptée pour son total
        Order.objects.create(customer=self.manager.profile, point_of_sale=self.principal, buyer_pos=self.wholesaler,
                             total=1000, date=date.today())
        r = self.api(self.manager).get('/api/performance/reports/')
        self.assertEqual(r.status_code, 200, r.content)
        data = r.json()
        self.assertEqual(data['summary']['ca'], 2000 + 1500 + 1000)
        self.assertEqual(data['summary']['ca'], data['indicators']['ca'])
        self.assertEqual(data['summary']['transactions'], data['indicators']['transactions'])
        for dim, rows in data['breakdowns'].items():
            self.assertEqual(sum(row['ca'] for row in rows), 4500, dim)
        self.assertEqual(sum(p['ca'] for p in data['series']), 4500)
        commercials = {row['label']: row['ca'] for row in data['breakdowns']['commercial']}
        self.assertEqual(commercials['Moussa K'], 1500)
        # Filtre par commune : seules les ventes des points de cette commune
        r = self.api(self.manager).get('/api/performance/reports/', {'communes': 'NULLE-PART'}).json()
        self.assertEqual(r['summary']['ca'], 0)
        # Sans le droit « Objectifs & performance », pas de rapport
        self.assertEqual(self.api(self.viewer).get('/api/performance/reports/').status_code, 403)

    # ── Objectifs et indicateurs ────────────────────────────────────────
    def test_targets_count_orders_and_direct_sales_without_double_count(self):
        free = VendorActivity.objects.create(vendor=self.rep, activity_type='dotation', quantity_assignes=20)
        delivery_order = self.order(self.shop, 4)
        linked = VendorActivity.objects.create(vendor=self.rep, activity_type='dotation', quantity_assignes=4,
                                               related_order=delivery_order)
        SalePOS.objects.create(product_variant=self.variant, customer=self.wholesaler, quantity=3, total_amount=1500,
                               vendor=self.rep, vendor_activity=free)
        SalePOS.objects.create(product_variant=self.variant, customer=self.shop, quantity=4, total_amount=2000,
                               vendor=self.rep, vendor_activity=linked)  # livraison de la commande : déjà comptée
        manager = self.api(self.manager)
        r = manager.post('/api/performance/targets/', {'scope': 'etablissement', 'scope_id': self.est.id, 'metric': 'ca',
                                                       'value': 7000}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()['done'], 2000 + 1500)
        self.assertEqual(r.json()['percent'], 50.0)
        r = manager.post('/api/performance/targets/', {'scope': 'commercial', 'scope_id': self.rep.id, 'metric': 'nouveaux_pdv',
                                                       'value': 4}, format='json')
        self.assertEqual(r.json()['done'], 2)
        # Fixer un objectif demande le droit « Objectifs & performance » (analytique), pas seulement la Vue d'ensemble
        self.assertEqual(self.api(self.viewer).post('/api/performance/targets/', {'scope': 'etablissement', 'scope_id': self.est.id,
                                                                                    'metric': 'ca', 'value': 1}, format='json').status_code, 403)
        r = manager.get('/api/performance/kpis/').json()
        self.assertEqual(r['current']['points_actifs'], 2)
        self.assertEqual(r['current']['transactions'], 2)       # 1 commande + 1 ticket de vente directe
        self.assertEqual(r['commercials'][0]['name'], 'Moussa K')

    def test_coverage_and_new_points(self):
        scope = perf.Scope(universe=PointOfSale.objects.filter(pk__in=[self.shop.pk, self.wholesaler.pk]))
        old = self.order(self.shop, 1)
        Order.objects.filter(pk=old.pk).update(date=date.today() - timedelta(days=40))
        self.order(self.shop, 1)
        self.order(self.wholesaler, 1)
        k = perf.compute(scope, date.today().replace(day=1), date.today())
        self.assertEqual(k['couverture'], 100.0)
        self.assertEqual(k['nouveaux_pdv'], 1)

    # ── Prévente par le commercial ──────────────────────────────────────
    def test_rep_takes_order_for_shop_in_sector(self):
        app = self.api(self.rep_user, 'commerce')
        shops = app.get('/api/mobile-vendor/shops/').json()
        self.assertIn(self.shop.id, [s['id'] for s in shops])
        catalog = app.get(f'/api/mobile-vendor/catalog/?shop={self.shop.id}').json()
        self.assertEqual(catalog['products'][0]['price'], 500)
        r = app.post('/api/mobile-vendor/orders/', {'shop': self.shop.id, 'items': [{'variant': self.variant.id, 'quantity': 6}]},
                     format='json')
        self.assertEqual(r.status_code, 201, r.content)
        order = Order.objects.get(pk=r.json()['id'])
        self.assertEqual((order.buyer_pos, order.customer.user), (self.shop, self.rep_user))
        far = make_pos(self.team, 'Hors secteur', commune='YOPOUGON')
        r = app.post('/api/mobile-vendor/orders/', {'shop': far.id, 'items': [{'variant': self.variant.id, 'quantity': 1}]}, format='json')
        self.assertEqual(r.status_code, 404)

    # ── Inscription par code SMS ────────────────────────────────────────
    def test_shop_signs_up_with_sms_code(self):
        Role.objects.create(name='Commerçant')
        anon = APIClient(HTTP_X_CLIENT_APP='commerce')
        with mock.patch('lanfia.views.mobile.secrets.randbelow', return_value=123456), \
                mock.patch('lanfia.views.mobile.messaging.send') as sent:
            r = anon.post('/api/auth/signup/request/', {'phone': '+225 07 55 66 77 88'}, format='json')
        self.assertEqual(r.status_code, 200)
        self.assertIn('123456', sent.call_args[0][1])
        r = anon.post('/api/auth/signup/verify/', {'phone': '0755667788', 'code': '000000', 'password': 'Boutique-2026!'}, format='json')
        self.assertEqual(r.status_code, 400)
        r = anon.post('/api/auth/signup/verify/', {'phone': '0755667788', 'code': '123456', 'password': 'Boutique-2026!'}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        user = User.objects.get(username='0755667788')
        self.assertTrue(user.profile.access_commerce)
        self.assertFalse(user.profile.access_dashboard)
        self.assertEqual(list(user.profile.points_of_sale.all()), [self.wholesaler])
        self.assertIsNotNone(SignupCode.objects.get().used_at)
        # boutique déjà équipée d'un compte : aucun code n'est envoyé (réponse identique, sans rien révéler)
        with mock.patch('lanfia.views.mobile.messaging.send') as sent:
            r = anon.post('/api/auth/signup/request/', {'phone': '0711223344'}, format='json')
        self.assertEqual(r.status_code, 200)
        sent.assert_not_called()

    # ── Rapport et alertes ──────────────────────────────────────────────
    def test_weekly_report_and_alerts(self):
        old = self.order(self.shop, 2)
        orders_service.set_status(old, 'delivered', self.team)
        Order.objects.filter(pk=old.pk).update(delivery_date=date.today() - timedelta(days=45))
        r = self.api(self.manager).get('/api/performance/report/').json()
        kinds = {a['kind'] for a in r['alerts']}
        self.assertIn('impaye', kinds)
        self.assertIn('commercial_inactif', kinds)
        self.assertIn('Rapport de la semaine', r['message'])
        out = StringIO()
        call_command('send_weekly_report', '--dry-run', stdout=out)
        self.assertIn('Distrib CI', out.getvalue())
