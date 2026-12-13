"""
Partenaires de paiement réels (Wave, Orange Money, MTN MoMo) : création de la demande et notifications.
Les appels HTTP sont simulés (aucune clé réelle) ; on vérifie ce qui est envoyé et ce qui est accepté.
Lancer : python manage.py test lanfia.test_payment_providers
"""
import hashlib
import hmac
import json
import time
from datetime import date
from unittest import mock

from django.test import override_settings
from rest_framework.test import APIClient

from api.models import Order

from .models import Payment
from .tests import LanfiaTestCase

HTTP = 'lanfia.services.payment_providers.http'
WAVE = dict(WAVE_API_KEY='wave_ci_test', WAVE_WEBHOOK_SECRET='wave_secret', PUBLIC_API_URL='https://api.example.ci')
ORANGE = dict(ORANGE_MONEY_CLIENT_ID='id', ORANGE_MONEY_CLIENT_SECRET='secret', ORANGE_MONEY_MERCHANT_KEY='mk',
              PUBLIC_API_URL='https://api.example.ci')
MTN = dict(MTN_MOMO_SUBSCRIPTION_KEY='sub', MTN_MOMO_API_USER='user', MTN_MOMO_API_KEY='key',
           PUBLIC_API_URL='https://api.example.ci')


class ProviderTestCase(LanfiaTestCase):
    def setUp(self):
        self.order = Order.objects.create(customer=self.agent_profile, point_of_sale=self.pos1, total=10000,
                                          date=date.today(), status='confirmed')

    def pay(self, method, amount=4000):
        return self.api(self.agent).post('/api/payments/', {'order': self.order.id, 'amount': amount,
                                                             'method': method}, format='json')

    def webhook(self, provider, body, headers=None):
        raw = json.dumps(body)
        return APIClient().post(f'/api/payments/webhook/{provider}/', raw, content_type='application/json',
                                **{f"HTTP_{k.upper().replace('-', '_')}": v for k, v in (headers or {}).items()})


@override_settings(PAYMENT_ALLOW_SANDBOX=False)
class ProviderSelectionTests(ProviderTestCase):
    def test_no_configured_partner_refuses_mobile_money(self):
        r = self.pay('wave')
        self.assertEqual(r.status_code, 400)
        self.assertFalse(Payment.objects.exists())

    def test_cash_never_needs_a_partner(self):
        self.assertEqual(self.pay('especes').data['status'], 'success')

    @override_settings(**WAVE)
    def test_configuration_lists_only_configured_partners(self):
        data = self.api(self.admin).get('/api/configuration/').data
        self.assertEqual([p['code'] for p in data['payment_providers']], ['wave'])

    @override_settings(**WAVE)
    def test_partner_unreachable_is_reported(self):
        from .services.payment_providers import ProviderError
        with mock.patch(HTTP, side_effect=ProviderError('Partenaire injoignable')):
            r = self.pay('wave')
        self.assertEqual(r.status_code, 502)


@override_settings(PAYMENT_ALLOW_SANDBOX=False, **WAVE)
class WaveTests(ProviderTestCase):
    def created(self):
        with mock.patch(HTTP, return_value=(200, {'id': 'cos-1', 'wave_launch_url': 'https://pay.wave.com/c/cos-1'})) as http:
            r = self.pay('wave')
        self.assertEqual(r.status_code, 201, r.data)
        method, url, headers = http.call_args.args[:3]
        body = http.call_args.kwargs['body']
        self.assertEqual((method, url), ('POST', 'https://api.wave.com/v1/checkout/sessions'))
        self.assertEqual(headers['Authorization'], 'Bearer wave_ci_test')
        self.assertEqual((body['amount'], body['currency'], body['client_reference']), ('4000', 'XOF', r.data['reference']))
        return r.data

    def signed(self, body, secret='wave_secret', at=None):
        at = str(int(at or time.time()))
        raw = json.dumps(body).encode()
        sig = hmac.new(secret.encode(), at.encode() + raw, hashlib.sha256).hexdigest()
        return {'Wave-Signature': f't={at},v1={sig}'}

    def event(self, reference, kind='checkout.session.completed', status='succeeded', amount='4000'):
        return {'type': kind, 'data': {'id': 'cos-1', 'client_reference': reference, 'payment_status': status,
                                       'amount': amount, 'transaction_id': 'T_WAVE_1'}}

    def test_checkout_link_then_signed_webhook_confirms(self):
        payment = self.created()
        self.assertEqual((payment['provider'], payment['payment_link']), ('wave', 'https://pay.wave.com/c/cos-1'))
        body = self.event(payment['reference'])
        self.assertEqual(self.webhook('wave', body, self.signed(body)).status_code, 200)
        stored = Payment.objects.get(reference=payment['reference'])
        self.assertEqual((stored.status, stored.provider_reference), ('success', 'T_WAVE_1'))

    def test_forged_or_replayed_webhooks_are_rejected(self):
        payment = self.created()
        body = self.event(payment['reference'])
        self.assertEqual(self.webhook('wave', body, self.signed(body, secret='faux')).status_code, 403)
        self.assertEqual(self.webhook('wave', body, self.signed(body, at=time.time() - 3600)).status_code, 403)
        self.assertEqual(self.webhook('wave', body).status_code, 403)
        self.assertEqual(Payment.objects.get(reference=payment['reference']).status, 'pending')

    def test_amount_mismatch_is_refused(self):
        payment = self.created()
        body = self.event(payment['reference'], amount='10')
        self.assertEqual(self.webhook('wave', body, self.signed(body)).status_code, 400)
        self.assertEqual(Payment.objects.get(reference=payment['reference']).status, 'pending')

    def test_failed_payment(self):
        payment = self.created()
        body = self.event(payment['reference'], kind='checkout.session.payment_failed', status='processing')
        self.webhook('wave', body, self.signed(body))
        self.assertEqual(Payment.objects.get(reference=payment['reference']).status, 'failed')

    def test_manual_status_check(self):
        payment = self.created()
        with mock.patch(HTTP, return_value=(200, {'payment_status': 'succeeded', 'transaction_id': 'T2'})):
            r = self.api(self.agent).post(f"/api/payments/{payment['id']}/sync/")
        self.assertEqual(r.data['status'], 'success')


@override_settings(PAYMENT_ALLOW_SANDBOX=False, **ORANGE)
class OrangeMoneyTests(ProviderTestCase):
    def created(self):
        responses = [(200, {'access_token': 'tok'}),
                     (201, {'pay_token': 'PT1', 'payment_url': 'https://webpayment.orange-money.com/PT1',
                            'notif_token': 'NT-secret'})]
        with mock.patch(HTTP, side_effect=responses) as http:
            r = self.pay('orange_money')
        self.assertEqual(r.status_code, 201, r.data)
        init = http.call_args_list[1]
        self.assertIn('/orange-money-webpay/dev/v1/webpayment', init.args[1])
        self.assertEqual(init.kwargs['body']['notif_url'], 'https://api.example.ci/api/payments/webhook/orange_money/')
        self.assertEqual(init.kwargs['body']['currency'], 'OUV')  # devise du bac à sable Orange
        return r.data

    def test_notification_with_its_token_confirms(self):
        payment = self.created()
        self.assertEqual(payment['payment_link'], 'https://webpayment.orange-money.com/PT1')
        r = self.webhook('orange_money', {'status': 'SUCCESS', 'notif_token': 'NT-secret', 'txnid': 'MP1'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(Payment.objects.get(reference=payment['reference']).status, 'success')

    def test_unknown_token_changes_nothing(self):
        payment = self.created()
        r = self.webhook('orange_money', {'status': 'SUCCESS', 'notif_token': 'devine', 'txnid': 'MP1'})
        self.assertEqual(r.status_code, 404)
        self.assertEqual(Payment.objects.get(reference=payment['reference']).status, 'pending')


@override_settings(PAYMENT_ALLOW_SANDBOX=False, **MTN)
class MtnMomoTests(ProviderTestCase):
    def created(self):
        with mock.patch(HTTP, side_effect=[(200, {'access_token': 'tok'}), (202, {})]) as http:
            r = self.pay('mtn_momo')
        self.assertEqual(r.status_code, 201, r.data)
        request = http.call_args_list[1]
        self.assertEqual(request.kwargs['body']['payer'], {'partyIdType': 'MSISDN', 'partyId': '2250711111111'})
        self.assertEqual(request.args[2]['X-Callback-Url'], 'https://api.example.ci/api/payments/webhook/mtn_momo/')
        return r.data

    def test_callback_is_verified_with_mtn_before_confirming(self):
        payment = self.created()
        body = {'externalId': payment['reference'], 'status': 'SUCCESSFUL', 'amount': '4000'}
        # Le rappel affirme « réussi » mais MTN répond « échoué » : c'est MTN qui fait foi.
        with mock.patch(HTTP, side_effect=[(200, {'access_token': 'tok'}), (200, {'status': 'FAILED'})]):
            self.webhook('mtn_momo', body)
        self.assertEqual(Payment.objects.get(reference=payment['reference']).status, 'failed')

    def test_successful_request_to_pay(self):
        payment = self.created()
        body = {'externalId': payment['reference'], 'status': 'SUCCESSFUL'}
        with mock.patch(HTTP, side_effect=[(200, {'access_token': 'tok'}),
                                           (200, {'status': 'SUCCESSFUL', 'financialTransactionId': 'F1'})]):
            self.assertEqual(self.webhook('mtn_momo', body).status_code, 200)
        stored = Payment.objects.get(reference=payment['reference'])
        self.assertEqual((stored.status, stored.provider_reference), ('success', 'F1'))
