"""
Simule un SMS / WhatsApp reçu d'une boutique (en local, sans fournisseur ni signature).

    python manage.py simulate_message 0722334455 "CMD 12x4 15x2"
    python manage.py simulate_message 0722334455 "CATALOGUE" --channel whatsapp
"""
from django.core.management.base import BaseCommand

from lanfia.services import messaging, sms_orders


class Command(BaseCommand):
    help = "Traite un message entrant comme le ferait le webhook /api/messages/webhook/<provider>/"

    def add_arguments(self, parser):
        parser.add_argument('sender', help="Numéro de l'expéditeur (téléphone de la fiche boutique)")
        parser.add_argument('text', help='Texte du message (AIDE, CATALOGUE, CMD 12x4, STATUT)')
        parser.add_argument('--channel', default='sms', choices=messaging.CHANNELS)

    def handle(self, *args, **opts):
        reply, order = sms_orders.handle(messaging.Inbound(opts['sender'], opts['text'], opts['channel']))
        messaging.send(opts['sender'], reply, channel=opts['channel'])
        if order:
            self.stdout.write(self.style.SUCCESS(f'Commande n°{order.id} créée'))
