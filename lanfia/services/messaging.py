"""
Envoi et réception de SMS / WhatsApp. Comme pour les paiements, les opérateurs sont des « providers »
interchangeables : le code métier appelle send() sans connaître le fournisseur.

- « console » (défaut, local) : écrit le message dans les logs et le garde dans OUTBOX (tests, démo).
- Pour brancher un vrai fournisseur (Orange SMS API, agrégateur local, WhatsApp Business Cloud API…) :
  ajouter une classe Provider (send + parse_inbound) et la déclarer dans PROVIDERS, puis régler
  MESSAGING_PROVIDER dans .env.

Réglages : MESSAGING_PROVIDER (console), MESSAGING_WEBHOOK_SECRET (signature HMAC des messages entrants).
"""
import hashlib
import hmac
import logging
import re
from dataclasses import dataclass

from django.conf import settings

logger = logging.getLogger('lanfia.messaging')

CHANNELS = ('sms', 'whatsapp')


@dataclass
class Inbound:
    sender: str
    text: str
    channel: str = 'sms'


def normalize_phone(raw):
    """Numéro ivoirien sur 10 chiffres (« +225 07 11 11 11 11 » → « 0711111111 »)."""
    digits = re.sub(r'\D', '', str(raw or ''))
    if digits.startswith('00'):
        digits = digits[2:]
    if digits.startswith('225') and len(digits) == 13:
        digits = digits[3:]
    return digits


def international(raw):
    """Format international sans « + » attendu par wa.me et la plupart des fournisseurs (2250711111111)."""
    local = normalize_phone(raw)
    return f'225{local}' if len(local) == 10 else local


class Provider:
    code = 'base'

    def send(self, to, text, channel):
        """Envoie le message ; retourne l'identifiant du fournisseur."""
        raise NotImplementedError

    def parse_inbound(self, data):
        """Transforme la charge utile du webhook en Inbound (format propre à chaque fournisseur)."""
        raise NotImplementedError


class ConsoleProvider(Provider):
    """Fournisseur local : rien ne part réellement, tout est visible dans le terminal de runserver."""
    code = 'console'

    def send(self, to, text, channel):
        OUTBOX.append({'to': to, 'text': text, 'channel': channel})
        logger.warning('[%s → %s]\n%s', channel.upper(), to, text)
        return f'console-{len(OUTBOX)}'

    def parse_inbound(self, data):
        return Inbound(sender=data.get('from', ''), text=data.get('text', ''),
                       channel=data.get('channel', 'sms') if data.get('channel') in CHANNELS else 'sms')


OUTBOX = []  # messages « envoyés » par le provider console
PROVIDERS = {p.code: p for p in (ConsoleProvider(),)}


def provider(code=None):
    return PROVIDERS[code or getattr(settings, 'MESSAGING_PROVIDER', 'console')]


def send(to, text, channel='sms', provider_code=None):
    if channel not in CHANNELS:
        raise ValueError(f'Canal inconnu : {channel}')
    return provider(provider_code).send(international(to), text, channel)


def verify_signature(body: bytes, signature: str) -> bool:
    secret = getattr(settings, 'MESSAGING_WEBHOOK_SECRET', '')
    if not secret:
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature or '')
