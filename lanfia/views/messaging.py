"""Webhook des messages entrants (SMS / WhatsApp) : commande par message, catalogue, statut."""
from rest_framework import permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from ..services import messaging, sms_orders


class MessageWebhookView(APIView):
    """
    POST /api/messages/webhook/<provider>/ : message reçu par le fournisseur SMS/WhatsApp.
    Signé HMAC-SHA256 du corps avec MESSAGING_WEBHOOK_SECRET (en-tête X-Lanfia-Signature).
    Corps (provider console) : {"from": "0711111111", "text": "CMD 12x4", "channel": "sms" | "whatsapp"}.
    La réponse est renvoyée à l'expéditeur par le même canal, et aussi dans la réponse HTTP (« reply »).
    """
    authentication_classes = []
    permission_classes = [permissions.AllowAny]

    def post(self, request, provider):
        if provider not in messaging.PROVIDERS:
            return Response({'error': 'Fournisseur inconnu'}, status=status.HTTP_404_NOT_FOUND)
        if not messaging.verify_signature(request.body, request.headers.get('X-Lanfia-Signature', '')):
            return Response({'error': 'Signature invalide'}, status=status.HTTP_403_FORBIDDEN)
        inbound = messaging.PROVIDERS[provider].parse_inbound(request.data)
        if not inbound.sender:
            return Response({'error': 'Expéditeur manquant'}, status=status.HTTP_400_BAD_REQUEST)
        reply, order = sms_orders.handle(inbound)
        messaging.send(inbound.sender, reply, channel=inbound.channel, provider_code=provider)
        return Response({'reply': reply, 'order': order.id if order else None})
