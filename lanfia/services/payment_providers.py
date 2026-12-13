"""
Partenaires de paiement (mobile money) : Wave, Orange Money, MTN MoMo, et le simulateur « sandbox ».

Chaque partenaire sait :
  - initiate(obj)        créer la demande de paiement → (référence partenaire, lien de paiement) ;
                         `obj` est un Payment ou un CreditRepayment (reference, amount, point_of_sale, provider_payload) ;
  - parse_webhook(req)   vérifier puis lire une notification → WebhookEvent (ou InvalidWebhook) ;
  - fetch_status(obj)    redemander le statut au partenaire (notification perdue, contrôle manuel).

Sécurité des notifications :
  - Wave        : signature HMAC-SHA256 de l'en-tête « Wave-Signature » (horodatée, 5 min de tolérance) ;
  - Orange      : le « notif_token » renvoyé à la création, connu seulement d'Orange et de LanfiaLink ;
  - MTN MoMo    : le rappel n'est pas signé → le statut est TOUJOURS relu auprès de l'API MTN ;
  - sandbox     : HMAC-SHA256 avec PAYMENT_WEBHOOK_SECRET (en-tête X-Lanfia-Signature), en local uniquement.

Toute la configuration vient des variables d'environnement (voir .env.example) ; un partenaire non configuré
n'est pas proposé. Aucune dépendance externe : appels HTTP via urllib.
"""
import base64
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field

from django.conf import settings

logger = logging.getLogger(__name__)

SUCCESS, FAILED, PENDING = 'success', 'failed', 'pending'


class ProviderError(Exception):
    """Le partenaire est injoignable ou a refusé la demande."""


class InvalidWebhook(Exception):
    """Notification non authentique ou illisible : à rejeter."""


@dataclass
class WebhookEvent:
    status: str                      # success | failed | pending
    reference: str = ''              # notre référence (PAY-… / RMB-…), si le partenaire la renvoie
    lookup: dict = field(default_factory=dict)  # sinon, filtre pour retrouver l'objet (ex. notif_token)
    provider_reference: str = ''
    amount: str = ''
    reason: str = ''
    payload: dict = field(default_factory=dict)


def conf(name, default=''):
    return getattr(settings, name, default) or default


def callback_url(code):
    base = conf('PUBLIC_API_URL').rstrip('/')
    return f"{base}/api/payments/webhook/{code}/" if base else ''


def http(method, url, headers=None, body=None, form=None, timeout=20):
    """Appel HTTP JSON. Retourne (statut, contenu décodé). Lève ProviderError si le partenaire est injoignable."""
    headers = dict(headers or {})
    data = None
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        headers.setdefault('Content-Type', 'application/x-www-form-urlencoded')
    elif body is not None:
        data = json.dumps(body).encode()
        headers.setdefault('Content-Type', 'application/json')
    headers.setdefault('Accept', 'application/json')
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw, code = response.read(), response.status
    except urllib.error.HTTPError as e:
        raw, code = e.read(), e.code
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise ProviderError(f"Partenaire injoignable ({url.split('/')[2]}) : {e}") from e
    try:
        content = json.loads(raw.decode() or '{}')
    except ValueError:
        content = {'raw': raw.decode(errors='replace')[:500]}
    return code, content


def amount_str(obj):
    """Montant en FCFA, entier (le franc CFA n'a pas de centimes)."""
    return str(int(round(float(obj.amount))))


def msisdn(phone, country_code='225'):
    """Numéro au format international sans « + » (Côte d'Ivoire : 225 + 10 chiffres)."""
    digits = re.sub(r'\D', '', phone or '')
    if digits.startswith('00'):
        digits = digits[2:]
    if not digits.startswith(country_code):
        digits = country_code + digits
    return digits


class Provider:
    code = 'base'
    label = ''
    methods = ()

    def configured(self):
        return True

    def initiate(self, obj):
        raise NotImplementedError

    def parse_webhook(self, request):
        raise InvalidWebhook('Notifications non prises en charge')

    def fetch_status(self, obj):
        """Statut actuel chez le partenaire : (success|failed|pending, référence partenaire) ou None."""
        return None


class SandboxProvider(Provider):
    """PSP simulé (développement et tests) : génère une demande au format QR marchand PI-SPI."""
    code = 'sandbox'
    label = 'Simulateur (sans argent réel)'
    methods = ('wave', 'orange_money', 'mtn_momo', 'moov_money', 'pispi')

    def configured(self):
        return bool(settings.DEBUG or conf('PAYMENT_ALLOW_SANDBOX', False))

    def initiate(self, obj):
        ref = f"SBX-{secrets.token_hex(5).upper()}"
        qr = (f"PISPI|MERCHANT={obj.point_of_sale.merchant_id}|AMOUNT={obj.amount}|REF={obj.reference}"
              f"|M={obj.method}")
        return ref, qr

    def parse_webhook(self, request):
        secret = conf('PAYMENT_WEBHOOK_SECRET')
        signature = request.headers.get('X-Lanfia-Signature', '')
        expected = hmac.new(secret.encode(), request.body, hashlib.sha256).hexdigest() if secret else ''
        if not secret or not hmac.compare_digest(expected, signature):
            raise InvalidWebhook('Signature invalide')
        data = request.data
        status = {'success': SUCCESS, 'failed': FAILED}.get(data.get('status'), PENDING)
        return WebhookEvent(status=status, reference=data.get('reference', ''),
                            provider_reference=data.get('provider_reference', ''), reason=data.get('reason', ''),
                            amount=str(data.get('amount', '')), payload=dict(data))


class WaveProvider(Provider):
    """Wave Business — API Checkout (https://docs.wave.com/checkout)."""
    code = 'wave'
    label = 'Wave'
    methods = ('wave',)
    base = 'https://api.wave.com'

    def configured(self):
        return bool(conf('WAVE_API_KEY') and conf('WAVE_WEBHOOK_SECRET'))

    def headers(self, idempotency_key=None):
        h = {'Authorization': f"Bearer {conf('WAVE_API_KEY')}"}
        if idempotency_key:
            h['Idempotency-Key'] = idempotency_key
        return h

    def initiate(self, obj):
        return_url = conf('PAYMENT_RETURN_URL', conf('PUBLIC_DASHBOARD_URL', 'https://lanfialink.com'))
        code, data = http('POST', f'{self.base}/v1/checkout/sessions', self.headers(obj.reference), body={
            'amount': amount_str(obj), 'currency': 'XOF', 'client_reference': obj.reference,
            'success_url': return_url, 'error_url': return_url,
        })
        if code >= 300 or not data.get('wave_launch_url'):
            raise ProviderError(f"Wave a refusé la demande ({code}) : {data.get('message') or data}")
        obj.provider_payload = {'checkout_session_id': data.get('id')}
        return data.get('id', ''), data['wave_launch_url']

    def parse_webhook(self, request):
        pairs = [p.split('=', 1) for p in request.headers.get('Wave-Signature', '').split(',') if '=' in p]
        timestamp = next((v for k, v in pairs if k.strip() == 't'), '')
        signatures = [v for k, v in pairs if k.strip() == 'v1']
        if not timestamp.isdigit() or abs(time.time() - int(timestamp)) > 300:
            raise InvalidWebhook('Horodatage absent ou trop ancien')
        expected = hmac.new(conf('WAVE_WEBHOOK_SECRET').encode(), timestamp.encode() + request.body,
                            hashlib.sha256).hexdigest()
        if not any(hmac.compare_digest(expected, s) for s in signatures):
            raise InvalidWebhook('Signature Wave invalide')
        event = json.loads(request.body or b'{}')
        data = event.get('data', {})
        kind = event.get('type', '')
        if kind == 'checkout.session.completed' and data.get('payment_status') == 'succeeded':
            status = SUCCESS
        elif kind in ('checkout.session.payment_failed',) or data.get('payment_status') == 'cancelled':
            status = FAILED
        else:
            status = PENDING
        return WebhookEvent(status=status, reference=data.get('client_reference', ''),
                            provider_reference=data.get('transaction_id') or data.get('id', ''),
                            amount=str(data.get('amount', '')), reason=kind, payload=event)

    def fetch_status(self, obj):
        session = (obj.provider_payload or {}).get('checkout_session_id') or obj.provider_reference
        if not session:
            return None
        code, data = http('GET', f'{self.base}/v1/checkout/sessions/{session}', self.headers())
        if code >= 300:
            raise ProviderError(f"Wave : statut indisponible ({code})")
        status = {'succeeded': SUCCESS, 'cancelled': FAILED}.get(data.get('payment_status'), PENDING)
        if data.get('checkout_status') == 'expired' and status == PENDING:
            status = FAILED
        return status, data.get('transaction_id', '')


class OrangeMoneyProvider(Provider):
    """Orange Money — API Web Payment (developer.orange.com), Côte d'Ivoire."""
    code = 'orange_money'
    label = 'Orange Money'
    methods = ('orange_money',)
    base = 'https://api.orange.com'

    def configured(self):
        return bool(conf('ORANGE_MONEY_CLIENT_ID') and conf('ORANGE_MONEY_CLIENT_SECRET')
                    and conf('ORANGE_MONEY_MERCHANT_KEY'))

    @property
    def dev(self):
        return conf('ORANGE_MONEY_ENV', 'dev') == 'dev'

    def url(self, path):
        country = 'dev' if self.dev else conf('ORANGE_MONEY_COUNTRY', 'ci')
        return f'{self.base}/orange-money-webpay/{country}/v1/{path}'

    def token(self):
        basic = base64.b64encode(
            f"{conf('ORANGE_MONEY_CLIENT_ID')}:{conf('ORANGE_MONEY_CLIENT_SECRET')}".encode()).decode()
        code, data = http('POST', f'{self.base}/oauth/v3/token', {'Authorization': f'Basic {basic}'},
                          form={'grant_type': 'client_credentials'})
        if code >= 300 or 'access_token' not in data:
            raise ProviderError(f"Orange Money : authentification refusée ({code})")
        return data['access_token']

    def initiate(self, obj):
        return_url = conf('PAYMENT_RETURN_URL', conf('PUBLIC_DASHBOARD_URL', 'https://lanfialink.com'))
        code, data = http('POST', self.url('webpayment'), {'Authorization': f'Bearer {self.token()}'}, body={
            'merchant_key': conf('ORANGE_MONEY_MERCHANT_KEY'), 'currency': 'OUV' if self.dev else 'XOF',
            'order_id': obj.reference, 'amount': int(amount_str(obj)), 'return_url': return_url,
            'cancel_url': return_url, 'notif_url': callback_url(self.code), 'lang': 'fr',
            'reference': 'LanfiaLink',
        })
        if code >= 300 or not data.get('payment_url'):
            raise ProviderError(f"Orange Money a refusé la demande ({code}) : {data.get('message') or data}")
        obj.provider_payload = {'pay_token': data.get('pay_token'), 'notif_token': data.get('notif_token')}
        return data.get('pay_token', ''), data['payment_url']

    def parse_webhook(self, request):
        data = request.data
        token = data.get('notif_token')
        if not token:
            raise InvalidWebhook('notif_token absent')
        status = {'SUCCESS': SUCCESS, 'FAILED': FAILED, 'EXPIRED': FAILED}.get(str(data.get('status')).upper(), PENDING)
        # Le jeton est propre à chaque paiement : seul Orange le connaît (vérifié à la recherche de l'objet).
        return WebhookEvent(status=status, lookup={'provider_payload__notif_token': token},
                            provider_reference=data.get('txnid', ''), payload=dict(data))

    def fetch_status(self, obj):
        payload = obj.provider_payload or {}
        if not payload.get('pay_token'):
            return None
        code, data = http('POST', self.url('transactionstatus'), {'Authorization': f'Bearer {self.token()}'}, body={
            'order_id': obj.reference, 'amount': int(amount_str(obj)), 'pay_token': payload['pay_token']})
        if code >= 300:
            raise ProviderError(f"Orange Money : statut indisponible ({code})")
        status = {'SUCCESS': SUCCESS, 'FAILED': FAILED, 'EXPIRED': FAILED}.get(str(data.get('status')).upper(), PENDING)
        return status, data.get('txnid', '')


class MtnMomoProvider(Provider):
    """MTN Mobile Money — API Collection « Request to Pay » (momodeveloper.mtn.com)."""
    code = 'mtn_momo'
    label = 'MTN MoMo'
    methods = ('mtn_momo',)

    def configured(self):
        return bool(conf('MTN_MOMO_SUBSCRIPTION_KEY') and conf('MTN_MOMO_API_USER') and conf('MTN_MOMO_API_KEY'))

    @property
    def base(self):
        return conf('MTN_MOMO_BASE_URL', 'https://sandbox.momodeveloper.mtn.com').rstrip('/')

    @property
    def environment(self):
        return conf('MTN_MOMO_TARGET_ENV', 'sandbox')

    def headers(self, token=None):
        h = {'Ocp-Apim-Subscription-Key': conf('MTN_MOMO_SUBSCRIPTION_KEY'), 'X-Target-Environment': self.environment}
        if token:
            h['Authorization'] = f'Bearer {token}'
        return h

    def token(self):
        basic = base64.b64encode(f"{conf('MTN_MOMO_API_USER')}:{conf('MTN_MOMO_API_KEY')}".encode()).decode()
        code, data = http('POST', f'{self.base}/collection/token/',
                          {**self.headers(), 'Authorization': f'Basic {basic}'}, body={})
        if code >= 300 or 'access_token' not in data:
            raise ProviderError(f"MTN MoMo : authentification refusée ({code})")
        return data['access_token']

    def initiate(self, obj):
        reference_id = str(uuid.uuid4())
        payer = msisdn(obj.point_of_sale.phone)
        headers = {**self.headers(self.token()), 'X-Reference-Id': reference_id}
        if callback_url(self.code):
            headers['X-Callback-Url'] = callback_url(self.code)
        code, data = http('POST', f'{self.base}/collection/v1_0/requesttopay', headers, body={
            'amount': amount_str(obj), 'currency': 'EUR' if self.environment == 'sandbox' else 'XOF',
            'externalId': obj.reference, 'payer': {'partyIdType': 'MSISDN', 'partyId': payer},
            'payerMessage': f'LanfiaLink {obj.reference}', 'payeeNote': obj.reference,
        })
        if code != 202:
            raise ProviderError(f"MTN MoMo a refusé la demande ({code}) : {data.get('message') or data}")
        obj.provider_payload = {'reference_id': reference_id, 'payer': payer}
        # Pas de lien : le client valide la demande sur son téléphone (code secret MoMo).
        return reference_id, f'Demande envoyée au +{payer} : à valider sur le téléphone'

    def parse_webhook(self, request):
        data = request.data
        external = data.get('externalId') or ''
        if not external:
            raise InvalidWebhook('externalId absent')
        # Rappel non signé : le statut réel est relu auprès de MTN par le webhook (fetch_status).
        return WebhookEvent(status=PENDING, reference=external, payload=dict(data), reason='verify')

    def fetch_status(self, obj):
        reference_id = (obj.provider_payload or {}).get('reference_id') or obj.provider_reference
        if not reference_id:
            return None
        code, data = http('GET', f'{self.base}/collection/v1_0/requesttopay/{reference_id}',
                          self.headers(self.token()))
        if code >= 300:
            raise ProviderError(f"MTN MoMo : statut indisponible ({code})")
        status = {'SUCCESSFUL': SUCCESS, 'FAILED': FAILED, 'REJECTED': FAILED, 'TIMEOUT': FAILED}.get(
            data.get('status'), PENDING)
        return status, data.get('financialTransactionId', '')


ALL_PROVIDERS = (SandboxProvider(), WaveProvider(), OrangeMoneyProvider(), MtnMomoProvider())
