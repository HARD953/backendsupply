"""Opérations du dépôt et du terrain : factures et avoirs, tournées, remise des espèces, inventaire, achats,
export comptable, notifications, concurrence."""
import json
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from api.models import MobileVendor, Notification, Order, Product, ProductVariant, Role, Supplier, UserProfile

from .models import (AvailabilityCheck, BillingProfile, Brand, Client, Invoice, PushDevice, StockLot, TrackedProduct)
from .services import orders as orders_service
from .services import returns as returns_service
from .test_pilotage import make_pos


class OperationsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.team = User.objects.create_superuser('equipe', password='x')
        cls.est = Client.objects.create(name='Distrib CI', type='distributeur', offer='complet')
        cls.depot = make_pos(cls.team, 'Dépôt Cocody', 'distributeur_principal', 'grossiste', establishment=cls.est)
        cls.shop = make_pos(cls.team, 'Boutique Awa', phone='0700000011')
        cls.shop2 = make_pos(cls.team, 'Boutique Koné', phone='0700000012')
        cls.product = Product.objects.create(name='Jus 1L', sku='JUS1', point_of_sale=cls.depot)
        cls.variant = ProductVariant.objects.create(product=cls.product, price=1180, current_stock=100)
        role = Role.objects.create(name='Gestion', commande=True, inventaire=True, distributeurs=True, paiements=True,
                                   commerciaux=True, tableau=True, disponibilite=True)
        cls.manager = User.objects.create_user('gestion', password='x')
        UserProfile.objects.create(user=cls.manager, role=role)
        cls.est.users.add(cls.manager)
        cls.owner = User.objects.create_user('awa', password='x')
        UserProfile.objects.create(user=cls.owner).points_of_sale.add(cls.shop)
        cls.rep_user = User.objects.create_user('rep', password='x')
        UserProfile.objects.create(user=cls.rep_user)
        cls.rep = MobileVendor.objects.create(user=cls.rep_user, point_of_sale=cls.depot, first_name='Moussa',
                                              last_name='K', phone='0700000099', zones=['COCODY'], status='actif')
        BillingProfile.objects.create(point_of_sale=cls.depot, legal_name='DISTRIB CI SARL', ncc='1234567A',
                                      rccm='CI-ABJ-2020-B-1', payment_terms_days=15)

    def api(self, user, app='dashboard'):
        client = APIClient(HTTP_X_CLIENT_APP=app)
        client.force_authenticate(user)
        return client

    def order(self, shop=None, qty=10):
        return orders_service.place_order(shop or self.shop, self.depot, [{'variant': self.variant.id, 'quantity': qty}], self.team)

    # ── Facturation ─────────────────────────────────────────────────────
    def test_invoice_issued_on_delivery_with_vat_and_credit_note_on_return(self):
        first, second = self.order(qty=10), self.order(qty=5)
        first = orders_service.set_status(first, 'delivered', self.team)
        orders_service.set_status(second, 'delivered', self.team)
        inv = Invoice.objects.get(order=first, kind='facture')
        year = timezone.localdate().year
        self.assertEqual(inv.number, f'FAC-{year}-00001')
        self.assertEqual(Invoice.objects.get(order=second, kind='facture').number, f'FAC-{year}-00002')
        self.assertEqual((inv.total_ttc, inv.total_ht, inv.total_vat), (Decimal('11800'), Decimal('10000.00'), Decimal('1800.00')))
        self.assertEqual(inv.seller_snapshot['ncc'], '1234567A')
        self.assertEqual(inv.due_date, inv.issued_at + timedelta(days=15))

        ret = returns_service.request_return(first, first.items.first().id, 2, 'casse', self.owner)
        returns_service.decide(ret, True, self.manager)
        credit = Invoice.objects.get(return_request=ret)
        self.assertEqual((credit.number, credit.related_id, credit.total_ttc), (f'AV-{year}-00001', inv.id, Decimal('2360')))

        data = self.api(self.manager).get('/api/invoices/').json()
        self.assertEqual((data['summary']['factures'], data['summary']['avoirs']), (2, 1))
        self.assertEqual(data['summary']['ttc'], 11800 + 5900 - 2360)
        # le client voit ses factures, pas celles de l'autre boutique
        other = self.order(self.shop2, 1)
        orders_service.set_status(other, 'delivered', self.team)
        numbers = {r['number'] for r in self.api(self.owner, 'commerce').get('/api/invoices/').json()['rows']}
        self.assertNotIn(Invoice.objects.get(order=other).number, numbers)
        printable = self.api(self.manager).get(f'/api/invoices/{inv.id}/').json()
        self.assertEqual(printable['seller']['name'], 'DISTRIB CI SARL')

    def test_billing_profile_without_vat(self):
        api = self.api(self.manager)
        r = api.put('/api/billing/profile/', {'distributor': self.depot.id, 'legal_name': 'DISTRIB CI', 'vat_registered': False,
                                              'invoice_prefix': 'F'}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        o = self.order(qty=1)
        orders_service.set_status(o, 'delivered', self.team)
        inv = Invoice.objects.get(order=o)
        self.assertTrue(inv.number.startswith('F-'))
        self.assertEqual((inv.total_vat, inv.total_ht), (0, Decimal('1180')))

    # ── Livraisons ──────────────────────────────────────────────────────
    def test_delivery_run_from_planning_to_proof_of_delivery(self):
        a, b = self.order(qty=3), self.order(self.shop2, 2)
        api = self.api(self.manager)
        options = api.get(f'/api/deliveries/options/?distributor={self.depot.id}').json()
        self.assertEqual({o['id'] for o in options['orders']}, {a.id, b.id})
        with self.captureOnCommitCallbacks(execute=True):
            r = api.post('/api/deliveries/runs/', {'distributor': self.depot.id, 'orders': [a.id, b.id], 'driver': self.rep.id,
                                                   'vehicle': 'Tricycle 2'}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        run = r.json()
        self.assertTrue(Notification.objects.filter(user=self.rep_user, message__startswith='Tournée').exists())
        self.assertEqual(api.get(f'/api/deliveries/options/?distributor={self.depot.id}').json()['orders'], [])

        api.post(f"/api/deliveries/runs/{run['id']}/start/")
        self.assertEqual(Order.objects.get(pk=a.pk).status, 'shipped')
        driver = self.api(self.rep_user, 'commerce')
        mine = driver.get('/api/mobile-vendor/deliveries/').json()
        stops = {s['order']: s['id'] for s in mine[0]['stops']}
        self.assertEqual(driver.post(f"/api/mobile-vendor/deliveries/stops/{stops[a.id]}/deliver/", {}).status_code, 400)
        r = driver.post(f"/api/mobile-vendor/deliveries/stops/{stops[a.id]}/deliver/",
                        {'recipient_name': 'Awa', 'latitude': 5.35, 'longitude': -3.98})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(Order.objects.get(pk=a.pk).status, 'delivered')
        self.assertTrue(Invoice.objects.filter(order=a).exists())
        driver.post(f"/api/mobile-vendor/deliveries/stops/{stops[b.id]}/fail/", {'reason': 'Boutique fermée'})
        done = api.get(f"/api/deliveries/runs/{run['id']}/").json()
        self.assertEqual((done['status'], done['stops_done'], done['stops_failed']), ('terminee', 1, 1))
        # la commande non livrée peut repartir dans une autre tournée
        self.assertEqual([o['id'] for o in api.get(f'/api/deliveries/options/?distributor={self.depot.id}').json()['orders']], [b.id])

    # ── Remise des espèces ──────────────────────────────────────────────
    def test_cash_handover_records_gap_and_clears_pending(self):
        o = self.order(qty=2)
        orders_service.set_status(o, 'delivered', self.team)
        app = self.api(self.rep_user, 'commerce')
        app.post(f'/api/mobile-vendor/orders/{o.id}/payment/', {'method': 'especes', 'amount': 1500}, format='json')
        app.post(f'/api/mobile-vendor/orders/{o.id}/payment/', {'method': 'especes', 'amount': 860}, format='json')
        self.assertEqual(app.get('/api/mobile-vendor/cash/').json()['amount'], 2360.0)
        api = self.api(self.manager)
        pending = api.get('/api/cash/pending/').json()
        self.assertEqual((pending['total'], pending['rows'][0]['payments']), (2360.0, 2))
        r = api.post('/api/cash/handovers/', {'vendor': self.rep.id, 'amount_counted': 2300}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()['gap'], -60.0)
        self.assertEqual(app.get('/api/mobile-vendor/cash/').json()['amount'], 0.0)
        self.assertEqual(api.post('/api/cash/handovers/', {'vendor': self.rep.id, 'amount_counted': 0}, format='json').status_code, 400)

    # ── Inventaire physique ─────────────────────────────────────────────
    def test_stock_count_applies_gap_to_current_stock(self):
        api = self.api(self.manager)
        count = api.post('/api/stock-counts/', {'distributor': self.depot.id}, format='json').json()
        line = count['lines'][0]
        self.assertEqual(line['expected'], 100)
        self.assertEqual(api.post('/api/stock-counts/', {'distributor': self.depot.id}, format='json').status_code, 400)
        self.order(qty=10)                                               # vente pendant le comptage : 90 en stock
        api.patch(f"/api/stock-counts/{count['id']}/", {'values': {line['id']: 97}}, format='json')
        r = api.post(f"/api/stock-counts/{count['id']}/validate/").json()
        self.assertEqual((r['status'], r['lines'][0]['gap'], r['shortage_value']), ('valide', -3, 3 * 1180))
        self.assertEqual(ProductVariant.objects.get(pk=self.variant.pk).current_stock, 87)

    # ── Achats au fabricant ─────────────────────────────────────────────
    def test_supplier_order_reception_with_lot(self):
        api = self.api(self.manager)
        r = api.post('/api/supplier-orders/', {'distributor': self.depot.id, 'supplier_name': 'Jus Ivoire Industrie',
                                               'lines': [{'variant': self.variant.id, 'quantity': 50, 'unit_cost': 900}]},
                     format='json')
        self.assertEqual(r.status_code, 201, r.content)
        po = r.json()
        self.assertEqual((po['number'], po['amount']), (f'BC-{timezone.localdate().year}-00001', 45000.0))
        self.assertEqual(api.post(f"/api/supplier-orders/{po['id']}/receive/", {}, format='json').status_code, 400)
        api.post(f"/api/supplier-orders/{po['id']}/send/")
        expiry = (timezone.localdate() + timedelta(days=180)).isoformat()
        line = po['lines'][0]['id']
        # Un achat se livre : pas de réception tant qu'il n'est confié à personne
        r = api.post(f"/api/supplier-orders/{po['id']}/receive/", {'receipts': [{'line': line, 'quantity': 30}]}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertIn('delivery', r.json())
        # Confié au commercial : il l'enlève chez le fabricant et le livre au dépôt (preuve, quantités, lot)
        options = api.get(f'/api/deliveries/options/?distributor={self.depot.id}').json()
        self.assertEqual([p['id'] for p in options['purchases']], [po['id']])
        run = api.post('/api/deliveries/runs/', {'distributor': self.depot.id, 'purchases': [po['id']], 'driver': self.rep.id},
                       format='json').json()
        self.assertEqual(api.get(f'/api/deliveries/options/?distributor={self.depot.id}').json()['purchases'], [])
        mine = self.api(self.rep_user, 'commerce').get('/api/mobile-vendor/deliveries/').json()
        stop = mine[0]['stops'][0]
        self.assertEqual((stop['kind'], stop['pickup']['name'], stop['shop']['name']), ('achat', 'Jus Ivoire Industrie', 'Dépôt Cocody'))
        self.assertEqual(stop['items'][0]['quantity'], 50)
        r = self.api(self.rep_user, 'commerce').post(
            f"/api/mobile-vendor/deliveries/stops/{stop['id']}/deliver/",
            {'recipient_name': 'Magasinier Yao', 'receipts': [{'line': line, 'quantity': 30, 'lot_number': 'L24', 'expiry_date': expiry}]},
            format='json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(api.get(f"/api/supplier-orders/{po['id']}/").json()['status'], 'partielle')
        self.assertEqual(ProductVariant.objects.get(pk=self.variant.pk).current_stock, 130)
        self.assertTrue(StockLot.objects.filter(variant=self.variant, lot_number='L24', quantity=30).exists())
        self.assertEqual(api.get(f"/api/deliveries/runs/{run['id']}/").json()['status'], 'terminee')
        # Le reste repart en livraison ; cette fois, le dépôt confirme lui-même la réception à l'arrivée
        api.post('/api/deliveries/runs/', {'distributor': self.depot.id, 'purchases': [po['id']], 'driver': self.rep.id}, format='json')
        self.assertEqual(api.post(f"/api/supplier-orders/{po['id']}/receive/",
                                  {'receipts': [{'line': line, 'quantity': 30}]}, format='json').status_code, 400)
        r = api.post(f"/api/supplier-orders/{po['id']}/receive/", {'receipts': [{'line': line, 'quantity': 20}]}, format='json')
        self.assertEqual(r.json()['status'], 'recue')
        self.assertFalse(api.get(f"/api/supplier-orders/{po['id']}/").json()['to_assign'])
        self.assertTrue(Supplier.objects.filter(name='Jus Ivoire Industrie').exists())

    def test_app_delivery_sends_received_quantities_with_photo_form(self):
        """Depuis l'app (envoi multipart avec photo), les quantités reçues arrivent en JSON : l'écart est tracé."""
        api = self.api(self.manager)
        po = api.post('/api/supplier-orders/', {'distributor': self.depot.id, 'supplier_name': 'Fabricant X',
                                                'lines': [{'variant': self.variant.id, 'quantity': 40, 'unit_cost': 500}]},
                      format='json').json()
        api.post(f"/api/supplier-orders/{po['id']}/send/")
        self.assertTrue(api.get(f"/api/supplier-orders/{po['id']}/").json()['to_assign'])
        api.post('/api/deliveries/runs/', {'distributor': self.depot.id, 'purchases': [po['id']], 'driver': self.rep.id}, format='json')
        stop = self.api(self.rep_user, 'commerce').get('/api/mobile-vendor/deliveries/').json()[0]['stops'][0]
        r = self.api(self.rep_user, 'commerce').post(
            f"/api/mobile-vendor/deliveries/stops/{stop['id']}/deliver/",
            {'recipient_name': 'Yao', 'received': json.dumps({str(stop['items'][0]['id']): 35})}, format='multipart')
        self.assertEqual(r.status_code, 200, r.content)
        po = api.get(f"/api/supplier-orders/{po['id']}/").json()
        self.assertEqual((po['status'], po['received'], po['to_assign']), ('partielle', 35, True))  # le reste est à relivrer
        self.assertEqual(ProductVariant.objects.get(pk=self.variant.pk).current_stock, 135)

    # ── Export comptable ────────────────────────────────────────────────
    def test_accounting_export_is_balanced(self):
        o = orders_service.set_status(self.order(qty=10), 'delivered', self.team)
        self.api(self.rep_user, 'commerce').post(f'/api/mobile-vendor/orders/{o.id}/payment/', {'method': 'especes', 'amount': 5000},
                                                 format='json')
        ret = returns_service.request_return(o, o.items.first().id, 1, 'defaut', self.owner)
        returns_service.decide(ret, True, self.manager)
        api = self.api(self.manager)
        data = api.get('/api/accounting/export/').json()
        for journal in ('VT', 'EN'):
            self.assertAlmostEqual(data['totals'][journal]['debit'], data['totals'][journal]['credit'], places=2)
        self.assertEqual(data['totals']['EN']['debit'], 5000.0)
        self.assertEqual(data['totals']['VT']['lines'], 6)               # facture et avoir : client, ventes, TVA
        csv_text = api.get('/api/accounting/export/?as=csv').content.decode('utf-8-sig')
        self.assertTrue(csv_text.startswith('Journal;Date;N° pièce'))
        self.assertIn(';4431;', csv_text)

    # ── Notifications ───────────────────────────────────────────────────
    def test_order_notifications_reach_seller_and_buyer_phones(self):
        self.api(self.manager).post('/api/push/devices/', {'token': 'ExponentPushToken[gestion]', 'app': 'dashboard'}, format='json')
        app = self.api(self.owner, 'commerce')
        self.assertEqual(app.post('/api/push/devices/', {'token': 'nimporte'}, format='json').status_code, 400)
        app.post('/api/push/devices/', {'token': 'ExponentPushToken[awa]', 'app': 'commerce'}, format='json')
        self.assertEqual(PushDevice.objects.count(), 2)
        with mock.patch('lanfia.services.notify.threading.Thread') as thread, self.captureOnCommitCallbacks(execute=True):
            o = self.order(qty=1)
        self.assertTrue(Notification.objects.filter(user=self.manager, related_order=o, message__startswith='Nouvelle commande').exists())
        self.assertFalse(Notification.objects.filter(user=self.owner, related_order=o).exists())
        messages = thread.call_args.kwargs['args'][0]
        self.assertEqual([m['to'] for m in messages], ['ExponentPushToken[gestion]'])
        with mock.patch('lanfia.services.notify.threading.Thread') as thread, self.captureOnCommitCallbacks(execute=True):
            orders_service.set_status(o, 'shipped', self.manager)
        self.assertEqual([m['to'] for m in thread.call_args.kwargs['args'][0]], ['ExponentPushToken[awa]'])
        self.assertTrue(Notification.objects.filter(user=self.owner, message__contains='en route').exists())

    # ── Concurrence ─────────────────────────────────────────────────────
    def test_competitor_observations_and_share_of_shelf(self):
        ours = TrackedProduct.objects.create(brand=Brand.objects.create(name='Jus Lanfia'), name='Jus', format='1L')
        AvailabilityCheck.objects.create(point_of_sale=self.shop, product=ours, status='disponible', price_observed=1200,
                                         quantity_visible=6)
        UserProfile.objects.get(user=self.rep_user).points_of_sale.add(self.shop)
        app = self.api(self.rep_user, 'terrain')
        r = app.post('/api/competition/observations/', {'point_of_sale': self.shop.id, 'items': [
            {'brand_name': 'Jus Rival', 'product': 'Jus orange', 'format': '1L', 'price': 1000, 'facings': 3, 'on_promotion': True},
            {'brand_name': 'Jus Rival', 'product': 'Jus mangue', 'format': '1L', 'price': 1100, 'facings': 1}]}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertTrue(Brand.objects.get(name='Jus Rival').is_competitor)
        far = make_pos(self.team, 'Boutique Yopougon', commune='YOPOUGON', phone='0700000013')
        self.assertEqual(app.post('/api/competition/observations/', {'point_of_sale': far.id, 'brand_name': 'X',
                                                                     'product': 'Y'}, format='json').status_code, 404)
        s = self.api(self.manager).get('/api/competition/summary/').json()
        self.assertEqual(s['shelf'], {'ours': 6, 'competitors': 4, 'share': 60.0})
        self.assertEqual((s['brands'][0]['avg_price'], s['brands'][0]['promo_rate']), (1050, 50.0))
        self.assertEqual(s['our_products'][0]['avg_price'], 1200)
