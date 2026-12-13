"""Tests des modules métier. Lancer : python manage.py test lanfia"""
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from api.models import Order, PointOfSale, Role, UserProfile

from .models import (ApiClient, AvailabilityCheck, Brand, DuplicateCandidate, FinancingPartner, MerchantEvent, Payment, Route,
                     TrackedProduct, Visit)


def make_pos(user, name, lat=5.36, lng=-3.97, commune='COCODY', phone='0101010101', **extra):
    return PointOfSale.objects.create(
        user=user, name=name, owner='Propriétaire', phone=phone, address='Adresse', district='ABIDJAN',
        region='ABIDJAN', commune=commune, quartier='Riviera', type='boutique', registration_date=date.today(),
        latitude=lat, longitude=lng, **{'nature': 'pdv', **extra})


@override_settings(PAYMENT_ALLOW_SANDBOX=True)  # simulateur de paiement (désactivé hors DEBUG)
class LanfiaTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        role = Role.objects.create(name='SuperU', **{n: True for n in Role.MENU_PERMISSIONS})
        cls.admin = User.objects.create_user('admin_t', password='x')
        UserProfile.objects.create(user=cls.admin, role=role, establishment_name='L', establishment_address='A',
                                   establishment_type='x')
        # Utilisateurs du dashboard (distributeurs) : droits de menu métier, sans les fonctions réservées à LanfiaLink.
        business = Role.objects.create(name='Distributeur', **{n: True for n in Role.MENU_PERMISSIONS
                                                                if n not in ('configuration', 'api', 'clients')})
        cls.agent = User.objects.create_user('agent_t', password='x')
        cls.agent_profile = UserProfile.objects.create(user=cls.agent, role=business, establishment_name='A',
                                                       establishment_address='A', establishment_type='x')
        cls.other = User.objects.create_user('other_t', password='x')
        UserProfile.objects.create(user=cls.other, role=business, establishment_name='O', establishment_address='A',
                                   establishment_type='x')

        cls.pos1 = make_pos(cls.agent, 'Boutique Awa', phone='0711111111')
        cls.pos2 = make_pos(cls.agent, 'Boutique Chez Awa', lat=5.36005, lng=-3.97003, phone='0711111111')
        cls.pos3 = make_pos(cls.other, 'Supérette Lointaine', lat=5.40, lng=-4.02, commune='ABOBO')
        cls.agent_profile.points_of_sale.add(cls.pos1, cls.pos2)

        brand = Brand.objects.create(name='Eau Ivoire', category='eau minérale')
        cls.competitor = Brand.objects.create(name='Eau Rivale', category='eau minérale', is_competitor=True)
        cls.product = TrackedProduct.objects.create(brand=brand, name='Eau', format='1,5 L', reference_price=500)
        cls.rival = TrackedProduct.objects.create(brand=cls.competitor, name='Eau', format='1,5 L')

    def api(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client


class MerchantGraphTests(LanfiaTestCase):
    def test_merchant_id_and_census_event(self):
        self.assertTrue(self.pos1.merchant_id.startswith('LL-CI-'))
        self.assertTrue(MerchantEvent.objects.filter(point_of_sale=self.pos1, type='recensement').exists())

    def test_journal_is_immutable_and_chained(self):
        event = MerchantEvent.objects.filter(point_of_sale=self.pos1).first()
        with self.assertRaises(RuntimeError):
            event.save()
        self.pos1.name = 'Boutique Awa Plus'
        self.pos1.save()
        last = MerchantEvent.objects.filter(point_of_sale=self.pos1).order_by('-id').first()
        self.assertEqual(last.type, 'mise_a_jour')
        self.assertTrue(last.prev_hash)

    def test_visit_on_site_refreshes_freshness(self):
        PointOfSale.objects.filter(pk=self.pos1.pk).update(last_verified_at=None)
        response = self.api(self.agent).post('/api/visits/', {
            'point_of_sale': self.pos1.id, 'purpose': 'verification', 'outlet_status': 'ouvert',
            'latitude': 5.36001, 'longitude': -3.97001}, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        self.assertTrue(response.data['within_geofence'])
        self.pos1.refresh_from_db()
        self.assertIsNotNone(self.pos1.last_verified_at)
        self.assertEqual(self.pos1.verification_source, 'visite')

    def test_visit_far_away_is_not_a_proof(self):
        response = self.api(self.agent).post('/api/visits/', {
            'point_of_sale': self.pos1.id, 'latitude': 5.50, 'longitude': -3.90}, format='json')
        self.assertFalse(response.data['within_geofence'])

    def test_cannot_visit_outlet_outside_scope(self):
        response = self.api(self.agent).post('/api/visits/', {'point_of_sale': self.pos3.id}, format='json')
        self.assertEqual(response.status_code, 403)

    def test_passport_and_events(self):
        client = self.api(self.agent)
        passport = client.get(f'/api/merchants/{self.pos1.merchant_id}/')
        self.assertEqual(passport.status_code, 200)
        self.assertEqual(passport.data['identity']['name'], 'Boutique Awa')
        self.assertGreaterEqual(len(client.get(f'/api/merchants/{self.pos1.merchant_id}/events/').data), 1)
        self.assertEqual(client.get(f'/api/merchants/{self.pos3.merchant_id}/').status_code, 404)

    def test_duplicate_detection_and_merge(self):
        client = self.api(self.agent)
        self.assertEqual(client.post('/api/duplicates/detect/').data['created'], 1)
        candidate = DuplicateCandidate.objects.get()
        response = client.post(f'/api/duplicates/{candidate.id}/resolve/',
                               {'decision': 'doublon', 'keep_id': self.pos1.id}, format='json')
        self.assertEqual(response.status_code, 200)
        self.pos2.refresh_from_db()
        self.assertEqual(self.pos2.merged_into_id, self.pos1.id)
        self.assertEqual(self.pos2.status, 'suspendu')


class AvailabilityTests(LanfiaTestCase):
    def test_report_distinguishes_rupture_and_never_distributed(self):
        client = self.api(self.agent)
        response = client.post('/api/availability/checks/', [
            {'point_of_sale': self.pos1.id, 'product': self.product.id, 'status': 'disponible', 'price_observed': 500,
             'visibility': 'refrigerateur'},
            {'point_of_sale': self.pos2.id, 'product': self.product.id, 'status': 'rupture', 'reason': 'livraison'},
            {'point_of_sale': self.pos1.id, 'product': self.rival.id, 'status': 'disponible'},
        ], format='json')
        self.assertEqual(response.status_code, 201, response.data)
        report = client.get(f'/api/availability/report/?products={self.product.id}').data
        self.assertEqual(report['kpis']['presence_rate'], 50.0)
        self.assertEqual(report['kpis']['rupture_rate'], 50.0)
        self.assertEqual(report['scope']['recensed'], 2)
        actions = {a['action'] for a in report['actions']}
        self.assertIn('reapprovisionner', actions)
        self.assertEqual({c['brand'] for c in report['competition']}, {'Eau Ivoire', 'Eau Rivale'})

    def test_cannot_record_check_outside_scope(self):
        response = self.api(self.agent).post('/api/availability/checks/', {
            'point_of_sale': self.pos3.id, 'product': self.product.id, 'status': 'disponible'}, format='json')
        self.assertEqual(response.status_code, 403)


class TargetingAndRouteTests(LanfiaTestCase):
    def test_segment_preview_and_route(self):
        client = self.api(self.admin)
        preview = client.post('/api/segments/preview/', {'criteria': {'communes': ['COCODY']}}, format='json')
        self.assertEqual(preview.data['count'], 2)
        route = client.post('/api/routes/', {'name': 'Tournée test', 'agent': self.agent.id,
                                             'point_of_sale_ids': [self.pos1.id, self.pos2.id, self.pos3.id]},
                            format='json')
        self.assertEqual(route.status_code, 201, route.data)
        self.assertEqual(len(route.data['stops']), 3)
        self.assertGreater(route.data['distance_km'], 0)
        mine = self.api(self.agent).get('/api/routes/?mine=true').data
        self.assertEqual(len(mine if isinstance(mine, list) else mine['results']), 1)

    def test_white_space_and_scores(self):
        client = self.api(self.admin)
        self.assertIn('zones', client.get('/api/white-space/').data)
        result = client.post('/api/scores/recompute/').data
        self.assertEqual(result['computed'], 3)
        score = client.get(f'/api/scores/by-pos/{self.pos1.id}/').data
        self.assertEqual(len(score['breakdown']), 5)
        self.assertEqual(sum(line['weight'] for line in score['breakdown']), 100)


class PaymentAndFinanceTests(LanfiaTestCase):
    def setUp(self):
        self.order = Order.objects.create(customer=self.agent_profile, point_of_sale=self.pos1, total=10000, date=date.today(), status='confirmed')

    def test_payment_flow_and_reconciliation(self):
        client = self.api(self.agent)
        created = client.post('/api/payments/', {'order': self.order.id, 'amount': 4000, 'method': 'wave'}, format='json')
        self.assertEqual(created.status_code, 201, created.data)
        self.assertEqual(created.data['status'], 'pending')
        self.assertIn('PISPI', created.data['payment_link'])
        client.post(f"/api/payments/{created.data['id']}/confirm/")
        cash = client.post('/api/payments/', {'order': self.order.id, 'amount': 6000, 'method': 'especes'}, format='json')
        self.assertEqual(cash.data['status'], 'success')
        reco = client.get('/api/payments/reconciliation/').data['orders'][0]
        self.assertEqual(reco['status'], 'solde')
        self.assertTrue(MerchantEvent.objects.filter(point_of_sale=self.pos1, type='paiement').exists())

    def test_cannot_pay_order_outside_scope(self):
        other_order = Order.objects.create(customer=self.agent_profile, point_of_sale=self.pos3, total=500, date=date.today())
        response = self.api(self.agent).post('/api/payments/', {'order': other_order.id, 'amount': 500,
                                                                 'method': 'wave'}, format='json')
        self.assertEqual(response.status_code, 404)

    def test_financing_dossier_lifecycle(self):
        client = self.api(self.agent)
        dossier = client.post('/api/financing/dossiers/', {'point_of_sale': self.pos1.id, 'requested_amount': 50000},
                              format='json')
        self.assertEqual(dossier.status_code, 201, dossier.data)
        url = f"/api/financing/dossiers/{dossier.data['id']}/transition/"
        # Les étapes se suivent dans l'ordre (sauter au décaissement est refusé).
        self.assertEqual(client.post(url, {'status': 'decaisse'}, format='json').status_code, 400)
        partner = FinancingPartner.objects.create(name='MFI', min_score=0)
        for step in ('transmis', 'approuve', 'decaisse'):
            moved = client.post(url, {'status': step, 'partner': partner.id}, format='json')
            self.assertEqual(moved.status_code, 200, moved.data)
        self.assertEqual(moved.data['status'], 'decaisse')
        self.assertEqual(Decimal(moved.data['disbursed_amount']), Decimal('50000'))
        self.assertEqual(len(moved.data['history']), 4)
        self.assertIsNotNone(moved.data['due_date'])

    def test_compliance_summary(self):
        client = self.api(self.agent)
        PointOfSale.objects.filter(pk=self.pos1.pk).update(brander=True)
        client.post('/api/compliance/dossiers/', {'point_of_sale': self.pos1.id, 'type': 'taxe_publicite',
                                                  'status': 'accorde', 'amount_due': 25000,
                                                  'expires_at': str(date.today() + timedelta(days=10))}, format='json')
        summary = client.get('/api/compliance/dossiers/summary/').data
        self.assertEqual(summary['expiring_30d'], 1)
        self.assertEqual(summary['branded_without_authorization'], 0)


class PartnerApiTests(LanfiaTestCase):
    def test_only_consented_merchants_are_exposed(self):
        admin = self.api(self.admin)
        created = admin.post('/api/api-clients/', {'name': 'PSP test', 'scopes': ['merchants:read', 'events:read']},
                             format='json')
        self.assertEqual(created.status_code, 201, created.data)
        key = created.data['api_key']
        self.assertFalse(ApiClient.objects.filter(key_hash=key).exists())  # jamais stockée en clair

        self.api(self.agent).post(f'/api/merchants/{self.pos1.merchant_id}/consent/', {'granted': True}, format='json')
        partner = APIClient()
        partner.credentials(HTTP_AUTHORIZATION=f'ApiKey {key}')
        listing = partner.get('/api/partner/v1/merchants/').data
        self.assertEqual([m['merchant_id'] for m in listing['results']], [self.pos1.merchant_id])
        self.assertIn('events', partner.get(f'/api/partner/v1/merchants/{self.pos1.merchant_id}/').data)
        self.assertEqual(partner.get(f'/api/partner/v1/merchants/{self.pos2.merchant_id}/').status_code, 404)

        anonymous = APIClient()
        self.assertEqual(anonymous.get('/api/partner/v1/merchants/').status_code, 401)

    def test_api_keys_reserved_to_super_user(self):
        self.assertEqual(self.api(self.agent).get('/api/api-clients/').status_code, 403)


class IntelligenceTests(LanfiaTestCase):
    def test_health_agents_pilotage_and_dashboard(self):
        Visit.objects.create(point_of_sale=self.pos1, agent=self.agent, latitude=5.36, longitude=-3.97)
        client = self.api(self.agent)
        health = client.get('/api/intelligence/health/').data
        self.assertEqual(set(health), {'freshness', 'geo_accuracy', 'duplicates', 'proof_rate'})
        agents = client.get('/api/intelligence/agents/').data
        self.assertEqual(len(agents), 7)
        pilotage = client.get('/api/intelligence/pilotage/').data
        self.assertEqual(pilotage['north_star']['qualified'], PointOfSale.objects.filter(
            pk__in=[self.pos1.pk, self.pos2.pk], fiche_complete=True).count())
        dashboard = client.get('/api/dashboard/').data
        self.assertIn('merchant_graph_health', dashboard)
        self.assertEqual(len(dashboard['agents']), 7)

    def test_payments_are_scoped(self):
        order = Order.objects.create(customer=self.agent_profile, point_of_sale=self.pos3, total=100, date=date.today())
        Payment.objects.create(reference='PAY-X', order=order, point_of_sale=self.pos3, amount=100, method='wave')
        data = self.api(self.agent).get('/api/payments/').data
        rows = data if isinstance(data, list) else data['results']
        self.assertEqual(rows, [])
        self.assertEqual(Route.objects.count(), 0)
        self.assertEqual(AvailabilityCheck.objects.count(), 0)


class MerchantAppTests(LanfiaTestCase):
    """API de l'app commerçant : la boutique ne voit que ses propres données."""

    def setUp(self):
        from api.models import Category, Product, ProductVariant

        self.supplier = make_pos(self.admin, 'Grossiste Test', nature='distributeur_secondaire')
        product = Product.objects.create(name='Eau', sku='T-EAU', category=Category.objects.create(name='Boissons'),
                                         point_of_sale=self.supplier)
        self.variant = ProductVariant.objects.create(product=product, price=500, current_stock=10, max_stock=50)
        self.merchant = User.objects.create_user('marchand_t', password='x')
        profile = UserProfile.objects.create(user=self.merchant, establishment_name='B', establishment_address='A',
                                             establishment_type='boutique')
        profile.points_of_sale.add(self.pos1)

    def test_order_pay_receive_flow(self):
        client = self.api(self.merchant)
        self.assertEqual(client.get('/api/boutique/me/').data['shop']['merchant_id'], self.pos1.merchant_id)
        self.assertEqual([s['id'] for s in client.get('/api/boutique/suppliers/').data], [self.supplier.id])
        too_much = client.post('/api/boutique/orders/', {'supplier': self.supplier.id,
                                                         'items': [{'variant': self.variant.id, 'quantity': 11}]}, format='json')
        self.assertEqual(too_much.status_code, 400)
        order = client.post('/api/boutique/orders/', {'supplier': self.supplier.id,
                                                      'items': [{'variant': self.variant.id, 'quantity': 4}]}, format='json')
        self.assertEqual(order.status_code, 201, order.data)
        self.assertEqual(float(order.data['total']), 2000.0)
        created = Order.objects.get(pk=order.data['id'])
        self.assertEqual((created.buyer_pos_id, created.point_of_sale_id), (self.pos1.id, self.supplier.id))

        paid = client.post(f"/api/boutique/orders/{created.id}/pay/", {'method': 'orange_money'}, format='json')
        self.assertEqual(paid.data['payments'][0]['status'], 'pending')
        self.assertEqual(Payment.objects.get().point_of_sale_id, self.pos1.id)  # le payeur est la boutique
        received = client.post(f"/api/boutique/orders/{created.id}/confirm-delivery/")
        self.assertEqual(received.data['status'], 'delivered')
        self.assertTrue(MerchantEvent.objects.filter(point_of_sale=self.pos1, type='commande').exists())

    def test_merchant_cannot_touch_other_shop_orders(self):
        other = Order.objects.create(customer=self.agent_profile, point_of_sale=self.supplier, buyer_pos=self.pos3,
                                     total=100, date=date.today())
        client = self.api(self.merchant)
        self.assertEqual(client.post(f'/api/boutique/orders/{other.id}/cancel/').status_code, 404)
        self.assertEqual(client.get('/api/boutique/orders/').data, [])

    def test_consent_and_financing_eligibility(self):
        client = self.api(self.merchant)
        self.assertTrue(client.post('/api/boutique/consent/', {'granted': True}, format='json').data['consent_data_sharing'])
        financing = client.get('/api/boutique/financing/').data
        self.assertIn('eligible', financing)
        self.assertEqual(client.post('/api/boutique/financing/', {'amount': 0}, format='json').status_code, 400)
        # Même hors critères, la demande part : le gestionnaire l'étudie
        sent = client.post('/api/boutique/financing/', {'amount': 1000}, format='json')
        self.assertEqual(sent.status_code, 201, sent.data)
        if not financing['eligible']:
            from lanfia.models import FinancingDossier
            self.assertIn('hors critères', FinancingDossier.objects.get(pk=sent.data['id']).note)
        self.assertEqual(client.post('/api/boutique/financing/', {'amount': 1000}, format='json').status_code, 400)  # déjà en cours

    def test_account_without_shop_gets_clear_error(self):
        self.assertEqual(self.api(self.other).get('/api/boutique/me/').status_code, 404)


class ShopCreditTests(LanfiaTestCase):
    """Crédit boutique : plafond, échéance, remboursement Orange Money, gestion depuis le dashboard."""

    def setUp(self):
        from api.models import Category, Product, ProductVariant

        self.supplier = make_pos(self.admin, 'Grossiste Crédit', nature='distributeur_secondaire')
        product = Product.objects.create(name='Riz', sku='T-RIZ', category=Category.objects.create(name='Épicerie'),
                                         point_of_sale=self.supplier)
        self.variant = ProductVariant.objects.create(product=product, price=1000, current_stock=100, max_stock=200)
        self.merchant = User.objects.create_user('credit_t', password='x')
        profile = UserProfile.objects.create(user=self.merchant, establishment_name='B', establishment_address='A',
                                             establishment_type='boutique')
        profile.points_of_sale.add(self.pos1)
        self.shop = self.api(self.merchant)

    def order(self, quantity):
        response = self.shop.post('/api/boutique/orders/', {'supplier': self.supplier.id,
                                                            'items': [{'variant': self.variant.id, 'quantity': quantity}]},
                                  format='json')
        self.assertEqual(response.status_code, 201, response.data)
        return response.data['id']

    def pay_credit(self, order_id):
        return self.shop.post(f'/api/boutique/orders/{order_id}/pay/', {'method': 'credit'}, format='json')

    def open_line(self, limit=3000, term_days=30):
        response = self.api(self.admin).post('/api/credit/lines/', {'point_of_sale': self.pos1.id, 'limit': limit,
                                                                    'term_days': term_days}, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        return response.data

    def test_no_credit_without_open_line(self):
        self.assertEqual(self.shop.get('/api/boutique/credit/').data['status'], 'aucun')
        response = self.pay_credit(self.order(2))
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Payment.objects.filter(method='credit').exists())

    def test_credit_purchase_settles_order_and_respects_limit(self):
        self.open_line(limit=3000)
        paid = self.pay_credit(self.order(2))
        self.assertEqual(paid.status_code, 200, paid.data)
        self.assertEqual(paid.data['payment_status'], 'solde')  # le distributeur est réglé
        self.assertIsNotNone(paid.data['payments'][0]['due_date'])
        mine = self.shop.get('/api/boutique/credit/').data
        self.assertEqual((float(mine['outstanding']), float(mine['available'])), (2000.0, 1000.0))
        self.assertIsNone(mine['block_reason'])

        over = self.pay_credit(self.order(2))
        self.assertEqual(over.status_code, 400)
        self.assertIn('Plafond', str(over.data))

    def test_overdue_blocks_until_repaid_by_orange_money(self):
        line = self.open_line(limit=10000)
        self.pay_credit(self.order(2))
        Payment.objects.filter(method='credit').update(due_date=date.today() - timedelta(days=3))
        mine = self.shop.get('/api/boutique/credit/').data
        self.assertEqual(mine['overdue_count'], 1)
        self.assertEqual(mine['max_days_late'], 3)
        blocked = self.pay_credit(self.order(1))
        self.assertEqual(blocked.status_code, 400)
        self.assertIn('Échéance', str(blocked.data))

        too_much = self.shop.post('/api/boutique/credit/repay/', {'amount': 5000}, format='json')
        self.assertEqual(too_much.status_code, 400)
        repay = self.shop.post('/api/boutique/credit/repay/', {'amount': 2000}, format='json')
        self.assertEqual(repay.status_code, 201, repay.data)
        self.assertEqual(repay.data['status'], 'pending')
        self.assertIn('M=orange_money', repay.data['payment_link'])
        self.assertEqual(self.shop.post('/api/boutique/credit/repay/', {'amount': 1}, format='json').status_code, 400)

        admin = self.api(self.admin)
        late = admin.get('/api/credit/lines/?late=1').data
        self.assertEqual([r['id'] for r in late], [line['id']])
        repayment_id = admin.get('/api/credit/repayments/?status=pending').data[0]['id']
        self.assertEqual(admin.post(f'/api/credit/repayments/{repayment_id}/confirm/').status_code, 200)

        mine = self.shop.get('/api/boutique/credit/').data
        self.assertEqual((float(mine['outstanding']), mine['overdue_count']), (0.0, 0))
        self.assertEqual(self.shop.get(f"/api/boutique/credit/repayments/{repay.data['reference']}/").data['status'],
                         'success')
        self.assertEqual(self.pay_credit(self.order(1)).status_code, 200)
        self.assertEqual(admin.get('/api/credit/lines/summary/').data['late_lines'], 0)

    def test_repayment_confirmed_by_signed_webhook(self):
        import hashlib
        import hmac
        import json

        from django.test import override_settings

        self.open_line()
        self.pay_credit(self.order(2))
        reference = self.shop.post('/api/boutique/credit/repay/', {'amount': 1500}, format='json').data['reference']
        body = json.dumps({'reference': reference, 'status': 'success', 'provider_reference': 'OM-1'}).encode()
        with override_settings(PAYMENT_WEBHOOK_SECRET='s3cret'):
            signature = hmac.new(b's3cret', body, hashlib.sha256).hexdigest()
            response = APIClient().post('/api/payments/webhook/sandbox/', body, content_type='application/json',
                                        HTTP_X_LANFIA_SIGNATURE=signature)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(float(self.shop.get('/api/boutique/credit/').data['outstanding']), 500.0)

    def test_cancelling_order_cancels_credit_purchase(self):
        self.open_line()
        order_id = self.order(2)
        self.pay_credit(order_id)
        self.shop.post(f'/api/boutique/orders/{order_id}/cancel/')
        self.assertEqual(float(self.shop.get('/api/boutique/credit/').data['outstanding']), 0.0)

    def test_suspended_line_blocks_and_history_is_kept(self):
        line = self.open_line()
        moved = self.api(self.admin).patch(f"/api/credit/lines/{line['id']}/", {'status': 'suspendu', 'limit': 5000},
                                           format='json')
        self.assertEqual(moved.status_code, 200, moved.data)
        self.assertEqual(len(moved.data['history']), 2)
        self.assertEqual(float(moved.data['available']), 0.0)
        self.assertEqual(self.pay_credit(self.order(1)).status_code, 400)

    def test_credit_management_requires_financing_right(self):
        self.agent_profile.role = Role.objects.create(name='Commercial seul', commerciaux=True)
        self.agent_profile.save()
        self.assertEqual(self.api(self.agent).get('/api/credit/lines/').status_code, 403)
        self.assertEqual(self.api(self.merchant).get('/api/credit/lines/').status_code, 403)
        role = Role.objects.create(name='Analyste crédit', financement=True)
        self.agent_profile.role = role
        self.agent_profile.save()
        self.assertEqual(self.api(self.agent).get('/api/credit/lines/').status_code, 200)
        # hors périmètre : la boutique pos3 n'appartient pas à l'agent
        self.assertEqual(self.api(self.agent).post('/api/credit/lines/', {'point_of_sale': self.pos3.id},
                                                   format='json').status_code, 404)

    def test_suggested_limit_follows_score_and_purchases(self):
        from .services import credit

        for weeks in (2, 6, 10):
            Order.objects.create(customer=self.agent_profile, point_of_sale=self.supplier, buyer_pos=self.pos1,
                                 total=90000, date=date.today() - timedelta(weeks=weeks), status='delivered')
        suggestion = credit.suggested_limit(self.pos1)
        self.assertEqual(suggestion['monthly_purchases'], 90000)
        self.assertLessEqual(suggestion['limit'], 90000)
        self.assertEqual(suggestion['limit'] % 5000, 0)
        if suggestion['limit'] > 0:
            requested = self.shop.post('/api/boutique/credit/request/')
            self.assertEqual(requested.status_code, 201, requested.data)
            self.assertEqual(requested.data['status'], 'demande')
            self.assertEqual(self.pay_credit(self.order(1)).status_code, 400)  # pas encore validé
