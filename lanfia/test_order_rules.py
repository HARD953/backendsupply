"""
Règles des commandes : stock réservé / en dépôt, expiration, reliquats, règles du fournisseur (minimum, frais, jours,
impayés, validation), motif d'annulation, lots, facturation des secondaires, commandes programmées, stock camion.
"""
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from api.models import MobileVendor, Order, OrderItem, Product, ProductVariant, Role, SalePOS, UserProfile, VendorActivity

from .models import Client, Invoice, OrderPolicy, OrderSchedule, StockLot
from .services import orders as service
from .services.schedules import run_due
from .test_network import make_pos


class OrderRulesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.lanfia = User.objects.create_superuser('equipe', password='x')
        role = Role.objects.create(name='Réseau', distributeurs=True, commande=True, inventaire=True, commerciaux=True,
                                   prospects=True, tableau=True)
        cls.manager = User.objects.create_user('gestion', password='x')
        UserProfile.objects.create(user=cls.manager, role=role)
        cls.boss = User.objects.create_user('chef', password='x')
        UserProfile.objects.create(user=cls.boss, role=role)
        cls.est = Client.objects.create(name='Distrib CI', type='distributeur', offer='complet')
        cls.est.users.add(cls.manager, cls.boss)
        cls.principal = make_pos(cls.lanfia, 'Principal', 'distributeur_principal', 'grossiste', establishment=cls.est)
        cls.secondary = make_pos(cls.lanfia, 'Secondaire', 'distributeur_secondaire', 'demi_grossiste',
                                 establishment=cls.est, parent=cls.principal)
        cls.shop = make_pos(cls.lanfia, 'Boutique Awa')
        product = Product.objects.create(name='Jus 1L', sku='JUS1', point_of_sale=cls.secondary)
        cls.variant = ProductVariant.objects.create(product=product, price=500, current_stock=100)
        up = Product.objects.create(name='Jus 1L', sku='JUS1-P', point_of_sale=cls.principal)
        cls.upstream = ProductVariant.objects.create(product=up, price=400, current_stock=100)

    def setUp(self):
        cache.clear()

    def api(self, user):
        client = APIClient(HTTP_X_CLIENT_APP='dashboard')
        client.force_authenticate(user)
        return client

    def place(self, qty=10, **kw):
        return service.place_order(self.shop, self.secondary, [{'variant': self.variant.id, 'quantity': qty}],
                                   self.manager, **kw)

    def stock(self):
        self.variant.refresh_from_db()
        return self.variant.current_stock, self.variant.reserved_stock

    # 1. Réservé / en dépôt / disponible, expiration ────────────────────────
    def test_reserved_stock_stays_on_hand_until_it_leaves(self):
        order = self.place(10)
        self.assertEqual(self.stock(), (90, 10))  # disponible 90, réservé 10 : 100 en dépôt
        service.set_status(order, 'shipped', self.manager)
        self.assertEqual(self.stock(), (90, 0))   # parti en tournée
        other = self.place(5)
        service.set_status(other, 'cancelled', self.manager, reason='Erreur de saisie')
        self.assertEqual(self.stock(), (90, 0))
        self.assertEqual(Order.objects.get(pk=other.pk).cancel_reason, 'Erreur de saisie')

    def test_pending_orders_expire_and_free_their_stock(self):
        order = self.place(10)
        Order.objects.filter(pk=order.pk).update(created_at=timezone.now() - timedelta(hours=80))
        self.assertEqual(service.expire_pending(hours=72), 1)
        order.refresh_from_db()
        self.assertEqual((order.status, order.cancel_reason[:7]), ('cancelled', 'Expirée'))
        self.assertEqual(self.stock(), (100, 0))

    def test_inventory_expects_reserved_stock_on_hand(self):
        self.place(10)
        r = self.api(self.manager).post('/api/stock-counts/', {'distributor': self.secondary.id}, format='json')
        line = next(l for l in r.json()['lines'] if l['variant'] == self.variant.id)
        self.assertEqual(line['expected'], 100)

    # 2. Livraison partielle et reliquat ───────────────────────────────────
    def test_partial_order_and_backorder_delivery(self):
        order = self.place(130, partial=True)
        item = order.items.get()
        self.assertEqual((item.quantity, item.quantity_backorder), (100, 30))
        self.assertEqual(self.stock(), (0, 100))
        service.set_status(order, 'delivered', self.manager, received={str(item.pk): 95})
        item.refresh_from_db()
        self.assertEqual(item.quantity_backorder, 35)  # 30 non disponibles + 5 non reçus
        invoice = Invoice.objects.get(order=order)
        self.assertEqual(invoice.total_ttc > 0, True)
        ProductVariant.objects.filter(pk=self.variant.pk).update(current_stock=20)
        r = self.api(self.manager).post(f'/api/orders/{order.id}/backorder/', {'action': 'deliver'}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        new = Order.objects.get(pk=r.json()['id'])
        self.assertEqual((new.backorder_of_id, new.items.get().quantity, new.items.get().price), (order.id, 20, Decimal('500')))
        item.refresh_from_db()
        self.assertEqual(item.quantity_backorder, 15)
        self.api(self.manager).post(f'/api/orders/{order.id}/backorder/', {'action': 'drop', 'reason': 'Client servi ailleurs'}, format='json')
        item.refresh_from_db()
        self.assertEqual(item.quantity_backorder, 0)

    # 5. Règles du fournisseur ─────────────────────────────────────────────
    def test_supplier_rules(self):
        policy = OrderPolicy.objects.create(distributor=self.secondary, min_amount=3000, delivery_fee=500,
                                            free_delivery_from=10000, delivery_weekdays=[0, 3], approval_threshold=8000)
        with self.assertRaisesMessage(Exception, 'Commande minimum'):
            self.place(2)
        order = self.place(10)  # 5 000 FCFA + 500 de livraison
        self.assertTrue(order.items.filter(name='Frais de livraison', price=500).exists())
        self.assertEqual(order.total, Decimal('5500'))
        self.assertIn(order.delivery_date.weekday(), (0, 3))
        with self.assertRaisesMessage(Exception, 'livre le'):
            tuesday = timezone.localdate() + timedelta(days=(1 - timezone.localdate().weekday()) % 7 or 7)
            self.place(10, delivery_date=tuesday)
        big = self.place(20)  # 10 000 : livraison offerte, mais validation demandée
        self.assertEqual((big.total, big.approval_status), (Decimal('10000'), 'a_valider'))
        r = self.api(self.manager).post(f'/api/orders/{big.id}/status/', {'status': 'confirmed'}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.api(self.manager).post(f'/api/orders/{big.id}/approve/', {'accept': True}).status_code, 403)
        self.assertEqual(self.api(self.boss).post(f'/api/orders/{big.id}/approve/', {'accept': True}, format='json').status_code, 200)
        self.assertEqual(self.api(self.manager).post(f'/api/orders/{big.id}/status/', {'status': 'confirmed'}, format='json').status_code, 200)

        # Impayé de plus de 7 jours : nouvelle commande refusée
        policy.block_unpaid_days, policy.min_amount, policy.approval_threshold, policy.delivery_weekdays = 7, 0, 0, []
        policy.save()
        old = self.place(4)
        service.set_status(old, 'delivered', self.manager)
        Order.objects.filter(pk=old.pk).update(delivery_date=timezone.localdate() - timedelta(days=10))
        with self.assertRaisesMessage(Exception, "n'est pas encore payée"):
            self.place(2)

    def test_network_order_can_skip_invoice(self):
        OrderPolicy.objects.create(distributor=self.principal, invoice_secondaries=False)
        order = service.place_order(self.secondary, self.principal, [{'variant': self.upstream.id, 'quantity': 5}], self.manager)
        service.set_status(order, 'delivered', self.manager)
        self.assertFalse(Invoice.objects.filter(order=order).exists())

    # 6. Lots ───────────────────────────────────────────────────────────────
    def test_lots_leave_first_expiring_first_and_can_be_traced(self):
        today = timezone.localdate()
        old = StockLot.objects.create(variant=self.variant, lot_number='A', expiry_date=today + timedelta(days=30),
                                      quantity=40, received_at=today)
        StockLot.objects.create(variant=self.variant, lot_number='B', expiry_date=today + timedelta(days=90),
                                quantity=60, received_at=today)
        order = self.place(50)
        service.set_status(order, 'shipped', self.manager)
        lots = {l.lot.lot_number: l.quantity for l in order.items.get().lots.select_related('lot')}
        self.assertEqual(lots, {'A': 40, 'B': 10})
        trace = self.api(self.manager).get(f'/api/stock-lots/{old.id}/trace/').json()
        self.assertEqual((trace['shipped'], trace['rows'][0]['buyer']['name']), (40, 'Boutique Awa'))

    # 10. Commandes programmées ───────────────────────────────────────────
    def test_scheduled_order_is_placed_on_its_day(self):
        order = self.place(4)
        today = timezone.localdate()
        r = self.api(self.manager).post('/api/orders/schedules/', {'from_order': order.id, 'weekdays': [today.weekday()]},
                                        format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(run_due(today), 1)
        self.assertEqual(run_due(today), 0)  # une seule fois par jour
        s = OrderSchedule.objects.get()
        self.assertEqual((s.last_order.buyer_pos, s.last_order.items.get().quantity), (self.shop, 4))

    # 3 et 4. Stock camion et livraison par le commercial ─────────────────
    def test_van_load_sales_and_closing_with_gap(self):
        user = User.objects.create_user('koffi', password='x')
        UserProfile.objects.create(user=user)
        vendor = MobileVendor.objects.create(user=user, point_of_sale=self.secondary, first_name='Koffi', last_name='A',
                                             phone='0755', zones=['COCODY'], is_approved=True)
        client = self.api(self.manager)
        r = client.post('/api/network/commercials/vans/load/', {'vendor': vendor.id,
                                                                'lines': [{'variant': self.variant.id, 'quantity': 20}]}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(self.stock(), (80, 0))  # le stock a quitté le dépôt
        order_id = r.json()['order']
        activity = VendorActivity.objects.get(related_order_id=order_id)
        SalePOS.objects.create(product_variant=self.variant, customer=self.shop, quantity=12, total_amount=6000,
                               vendor=vendor, vendor_activity=activity)
        van = client.get('/api/network/commercials/vans/').json()[0]
        self.assertEqual((van['loaded'], van['sold'], van['remaining']), (20, 12, 8))
        r = client.post(f'/api/network/commercials/vans/{order_id}/close/', {'returned': {str(self.variant.id): 6}}, format='json')
        self.assertEqual(r.json()['gaps'], ['2 × Jus 1L'])
        self.assertEqual(self.stock(), (86, 0))  # 6 rendus rentrent au dépôt
        self.assertEqual(Order.objects.get(pk=order_id).status, 'delivered')

    def test_order_entrusted_to_a_commercial_is_delivered_by_his_sales(self):
        user = User.objects.create_user('koffi', password='x')
        UserProfile.objects.create(user=user)
        vendor = MobileVendor.objects.create(user=user, point_of_sale=self.secondary, first_name='Koffi', last_name='A',
                                             phone='0755', zones=['COCODY'], is_approved=True)
        order = self.place(10)
        service.set_status(order, 'confirmed', self.manager)
        r = self.api(self.manager).post('/api/vendor-activities/', {
            'vendor': vendor.id, 'activity_type': 'stock_replenishment', 'related_order': order.id,
            'quantity_assignes': 10}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        activity = VendorActivity.objects.get(related_order=order)
        from .services.operations import deliverable_orders
        self.assertFalse(deliverable_orders(self.secondary).filter(pk=order.pk).exists())  # pas aussi en tournée
        SalePOS.objects.create(product_variant=self.variant, customer=self.shop, quantity=4, total_amount=2000,
                               vendor=vendor, vendor_activity=activity)
        self.assertEqual(Order.objects.get(pk=order.pk).status, 'shipped')
        SalePOS.objects.create(product_variant=self.variant, customer=self.shop, quantity=6, total_amount=3000,
                               vendor=vendor, vendor_activity=activity)
        self.assertEqual(Order.objects.get(pk=order.pk).status, 'delivered')

    def test_whole_order_entrusted_keeps_each_product_quantity(self):
        """Commande de 4 eaux + 3 jus confiée à un commercial : l'app voit 4 et 3, jamais le total ni l'autre produit."""
        user = User.objects.create_user('franck', password='x')
        UserProfile.objects.create(user=user)
        vendor = MobileVendor.objects.create(user=user, point_of_sale=self.secondary, first_name='Franck', last_name='K',
                                             phone='0756', zones=['COCODY'], is_approved=True)
        water = ProductVariant.objects.create(product=Product.objects.create(name='Eau 1,5L', sku='EAU', point_of_sale=self.secondary),
                                              price=450, current_stock=50)
        order = service.place_order(self.shop, self.secondary, [{'variant': water.id, 'quantity': 4},
                                                                 {'variant': self.variant.id, 'quantity': 3}], self.manager)
        client = self.api(self.manager)
        r = client.post(f'/api/orders/{order.id}/assign/', {'vendor': vendor.id}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()['assigned_vendor']['name'], 'Franck K')
        self.assertEqual(client.post(f'/api/orders/{order.id}/assign/', {'vendor': vendor.id}, format='json').status_code, 400)
        from .services.operations import deliverable_orders
        self.assertFalse(deliverable_orders(self.secondary).filter(pk=order.pk).exists())

        app = APIClient(HTTP_X_CLIENT_APP='commerce')
        app.force_authenticate(user)
        [activity] = app.get('/api/vendor-activities/').json()
        self.assertEqual({l['variant']: l['remaining'] for l in activity['lines']}, {water.id: 4, self.variant.id: 3})
        self.assertEqual(activity['quantity_restante'], 7)  # compteur « restants » juste dès l'affectation
        sale = {'customer': self.shop.id, 'vendor_activity': activity['id'], 'total_amount': '1800.00'}
        r = app.post('/api/salespos/', {**sale, 'product_variant': water.id, 'quantity': 5}, format='json')
        self.assertEqual(r.status_code, 400, r.content)  # 4 eaux au plus, même si la commande compte 7 unités
        r = app.post('/api/salespos/', {**sale, 'product_variant': water.id, 'quantity': 4}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        # Remis au client : dans son stock tout de suite, sans attendre le reste de la commande
        shop_stock = lambda: {v.source_variant_id: v.current_stock for v in ProductVariant.objects.filter(product__point_of_sale=self.shop)}
        self.assertEqual(shop_stock(), {water.id: 4})
        [activity] = app.get('/api/vendor-activities/').json()
        self.assertEqual({l['variant']: l['remaining'] for l in activity['lines']}, {water.id: 0, self.variant.id: 3})
        self.assertEqual(Order.objects.get(pk=order.pk).status, 'shipped')
        r = app.post('/api/salespos/', {**sale, 'product_variant': self.variant.id, 'quantity': 3, 'total_amount': '1500.00'},
                     format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(Order.objects.get(pk=order.pk).status, 'delivered')
        self.assertEqual(shop_stock(), {water.id: 4, self.variant.id: 3})  # la livraison n'ajoute rien de plus


    def test_entrusted_order_outside_his_communes_can_be_delivered(self):
        """Commande d'une boutique hors des communes du livreur, confiée à lui : il la livre, et à ce seul client."""
        user = User.objects.create_user('aziz_livreur', password='x')
        UserProfile.objects.create(user=user)
        vendor = MobileVendor.objects.create(user=user, point_of_sale=self.secondary, first_name='Koné', last_name='L',
                                             phone='0757', zones=['ADJAME'], is_approved=True)
        far_shop = make_pos(self.lanfia, 'Boutique Abdoul Aziz')
        other_far = make_pos(self.lanfia, 'Boutique Yop 2')  # COCODY : hors de ses communes (ADJAME)
        order = service.place_order(far_shop, self.secondary, [{'variant': self.variant.id, 'quantity': 3}], self.manager)
        self.assertEqual(self.api(self.manager).post(f'/api/orders/{order.id}/assign/', {'vendor': vendor.id},
                                                     format='json').status_code, 201)
        app = APIClient(HTTP_X_CLIENT_APP='commerce')
        app.force_authenticate(user)
        [activity] = app.get('/api/vendor-activities/').json()
        sale = {'vendor_activity': activity['id'], 'product_variant': self.variant.id, 'quantity': 1, 'total_amount': '500.00'}
        r = app.post('/api/salespos/', {**sale, 'customer': other_far.id}, format='json')
        self.assertIn(r.status_code, (400, 403), r.content)  # pas un autre client hors de ses communes
        r = app.post('/api/salespos/', {**sale, 'customer': far_shop.id, 'quantity': 3, 'total_amount': '1500.00'}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(Order.objects.get(pk=order.pk).status, 'delivered')

    def test_sale_on_order_entrusted_line_by_line_before_the_change(self):
        """Ancienne affectation ligne par ligne (4 eaux, 3 jus) : vendre 4 eaux sur l'activité « 3 » passe, sans 500."""
        user = User.objects.create_user('franck', password='x')
        UserProfile.objects.create(user=user)
        vendor = MobileVendor.objects.create(user=user, point_of_sale=self.secondary, first_name='Franck', last_name='K',
                                             phone='0756', zones=['COCODY'], is_approved=True)
        water = ProductVariant.objects.create(product=Product.objects.create(name='Eau 1,5L', sku='EAU', point_of_sale=self.secondary),
                                              price=450, current_stock=50)
        order = service.place_order(self.shop, self.secondary, [{'variant': water.id, 'quantity': 4},
                                                                 {'variant': self.variant.id, 'quantity': 3}], self.manager)
        manager = self.api(self.manager)
        ids = [manager.post('/api/vendor-activities/', {'vendor': vendor.id, 'activity_type': 'sale', 'related_order': order.id,
                                                        'quantity_assignes': q, 'quantity_sales': 0}, format='json').json()['id']
               for q in (4, 3)]
        app = APIClient(HTTP_X_CLIENT_APP='commerce')
        app.force_authenticate(user)
        sale = {'customer': self.shop.id, 'vendor_activity': ids[1], 'total_amount': '1800.00'}
        r = app.post('/api/salespos/', {**sale, 'product_variant': water.id, 'quantity': 4}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        # Vente faite avant le correctif : rien dans le stock de la boutique ; la commande du jour rattrape
        from api.models import StockMovement
        StockMovement.objects.filter(order=order, product_variant__product__point_of_sale=self.shop).delete()
        ProductVariant.objects.filter(product__point_of_sale=self.shop).update(current_stock=0)
        from django.core.management import call_command
        call_command('commandes_du_jour', stdout=open('/dev/null', 'w'))
        self.assertEqual([v.current_stock for v in ProductVariant.objects.filter(product__point_of_sale=self.shop)], [4])
        r = app.post('/api/salespos/', {**sale, 'product_variant': self.variant.id, 'quantity': 3}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(Order.objects.get(pk=order.pk).status, 'delivered')
        self.assertEqual(sum(VendorActivity.objects.filter(related_order=order).values_list('quantity_assignes', flat=True)), 7)
        r = app.post('/api/salespos/', {**sale, 'product_variant': water.id, 'quantity': 1}, format='json')
        self.assertEqual(r.status_code, 400)  # plus rien à vendre : refus lisible, pas une erreur serveur

class AppOrderRulesTests(TestCase):
    """Ce que l'app Commerce appelle pour les règles de commande, le reliquat, l'annulation et le camion."""

    @classmethod
    def setUpTestData(cls):
        cls.lanfia = User.objects.create_superuser('equipe', password='x')
        est = Client.objects.create(name='Distrib CI', type='distributeur', offer='complet')
        cls.secondary = make_pos(cls.lanfia, 'Secondaire', 'distributeur_secondaire', 'demi_grossiste', establishment=est)
        cls.shop = make_pos(cls.lanfia, 'Boutique Awa')
        product = Product.objects.create(name='Jus 1L', sku='JUS1', point_of_sale=cls.secondary)
        cls.variant = ProductVariant.objects.create(product=product, price=500, current_stock=10)
        cls.shop_user = User.objects.create_user('awa', password='x')
        UserProfile.objects.create(user=cls.shop_user).points_of_sale.add(cls.shop)
        OrderPolicy.objects.create(distributor=cls.secondary, min_amount=2000, delivery_fee=300, delivery_weekdays=[1, 4])
        cls.rep = User.objects.create_user('koffi', password='x')
        UserProfile.objects.create(user=cls.rep)
        cls.vendor = MobileVendor.objects.create(user=cls.rep, point_of_sale=cls.secondary, first_name='Koffi', last_name='A',
                                                 phone='0755', zones=['COCODY'], is_approved=True)

    def setUp(self):
        cache.clear()

    def app(self, user):
        client = APIClient(HTTP_X_CLIENT_APP='commerce')
        client.force_authenticate(user)
        return client

    def test_shop_sees_rules_orders_partially_and_cancels_with_a_reason(self):
        shop = self.app(self.shop_user)
        options = shop.get(f'/api/boutique/order-options/?supplier={self.secondary.id}').json()
        self.assertEqual((options['rules']['min_amount'], options['rules']['delivery_days']), (2000.0, ['mardi', 'vendredi']))
        self.assertIn('Rupture de stock', options['cancel_reasons'])
        r = shop.post('/api/boutique/orders/', {'supplier': self.secondary.id, 'items': [{'variant': self.variant.id, 'quantity': 15}]},
                      format='json')
        self.assertEqual(r.status_code, 400)  # plus que le stock, sans livraison partielle
        r = shop.post('/api/boutique/orders/', {'supplier': self.secondary.id, 'partial': True,
                                                'items': [{'variant': self.variant.id, 'quantity': 15}]}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        order = r.json()
        self.assertEqual((order['backorder_units'], float(order['total'])), (5, 5300.0))  # 10 × 500 + 300 de livraison
        r = shop.post(f"/api/boutique/orders/{order['id']}/cancel/", {'reason': 'Délai trop long'}, format='json')
        self.assertEqual(r.json()['cancel_reason'], 'Délai trop long')
        self.assertEqual(r.json()['backorder_units'], 0)

    def test_commercial_sees_his_van(self):
        from .services.vans import load_van
        rep = self.app(self.rep)
        self.assertIsNone(rep.get('/api/mobile-vendor/van/').json()['current'])
        load_van(self.vendor, [{'variant': self.variant.id, 'quantity': 6}], self.lanfia)
        van = rep.get('/api/mobile-vendor/van/').json()['current']
        self.assertEqual((van['loaded'], van['sold'], van['remaining']), (6, 0, 6))


    def test_history_reads_backorder_and_cancel_notes_correctly(self):
        shop = self.app(self.shop_user)
        order = shop.post('/api/boutique/orders/', {'supplier': self.secondary.id, 'partial': True,
                                                    'items': [{'variant': self.variant.id, 'quantity': 15}]}, format='json').json()
        shop.post(f"/api/boutique/orders/{order['id']}/cancel/", {'reason': 'Doublon'}, format='json')
        labels = [(h['label'], h['detail']) for h in shop.get(f"/api/boutique/orders/{order['id']}/history/").json()]
        self.assertNotIn('Réception avec écart', [l for l, _ in labels])
        self.assertIn(('Reliquat noté', '5 × Jus 1L'), labels)
        self.assertIn(('Annulée', 'Motif : Doublon'), labels)
