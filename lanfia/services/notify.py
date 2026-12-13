"""
Notifications : une entrée dans la cloche du dashboard (api.Notification) et un message sur le téléphone des
appareils enregistrés (service de notifications d'Expo). L'envoi au téléphone ne bloque jamais l'action qui le
déclenche : une erreur réseau est simplement journalisée.

Destinataires :
  - d'un point (distributeur, boutique) : comptes rattachés à ce point et, pour un distributeur, comptes de son
    établissement ;
  - d'un commercial : son compte.
"""
import json
import logging
import threading
import urllib.request

from django.conf import settings
from django.contrib.auth.models import User
from django.db.models import Q

logger = logging.getLogger(__name__)
EXPO_URL = 'https://exp.host/--/api/v2/push/send'


def users_of(pos):
    if pos is None:
        return User.objects.none()
    q = Q(profile__points_of_sale=pos)
    if pos.establishment_id and (pos.nature or '').startswith('distributeur'):
        q |= Q(lanfia_clients=pos.establishment_id)
    return User.objects.filter(q, is_active=True).distinct()


def _send_push(messages):
    if not messages or not getattr(settings, 'PUSH_NOTIFICATIONS', True):
        return
    try:
        req = urllib.request.Request(EXPO_URL, data=json.dumps(messages).encode(), method='POST',
                                     headers={'Content-Type': 'application/json', 'Accept': 'application/json'})
        urllib.request.urlopen(req, timeout=8).read()
    except Exception as e:  # réseau, service indisponible : la notification reste dans la cloche
        logger.warning("Notification téléphone non envoyée : %s", e)


def notify(users, title, body, kind='general', order=None, data=None):
    """Cloche du dashboard + téléphone. `users` : itérable de comptes (doublons ignorés)."""
    from api.models import Notification
    from ..models import PushDevice
    users = {u.pk: u for u in users if u is not None}
    if not users:
        return
    for u in users.values():
        Notification.objects.create(user=u, type=kind if kind in dict(Notification.TYPE_CHOICES) else 'general',
                                    message=f"{title} — {body}", related_order=order)
    tokens = list(PushDevice.objects.filter(user_id__in=users).values_list('token', flat=True))
    messages = [{'to': t, 'title': title, 'body': body, 'sound': 'default', 'data': data or {}} for t in tokens]
    if messages:
        threading.Thread(target=_send_push, args=(messages,), daemon=True).start()


def _fmt(n):
    return f"{n:,.0f}".replace(',', ' ')


def order_event(order, event):
    """Commande passée (au vendeur) ; expédiée, livrée, annulée (à l'acheteur)."""
    seller, buyer = order.point_of_sale, order.buyer_pos
    label = f"Commande #{order.pk}"
    data = {'order_id': order.pk}
    if event == 'approval':
        notify(users_of(seller), "Commande à valider", f"{label} de {buyer.name if buyer else 'un client'} : "
               f"{_fmt(order.total or 0)} FCFA, au-delà du seuil de validation.", 'order_update', order, data)
        return
    if event == 'placed':
        notify(users_of(seller), "Nouvelle commande", f"{label} de {buyer.name if buyer else 'un client'} : "
               f"{_fmt(order.total or 0)} FCFA", 'order_update', order, data)
    elif event in ('confirmed', 'shipped', 'delivered', 'cancelled'):
        text = {'confirmed': 'confirmée par le fournisseur', 'shipped': 'en route vers vous',
                'delivered': 'livrée', 'cancelled': 'annulée'}[event]
        notify(users_of(buyer), label, f"{label} {text}.", 'order_update', order, data)


def restock_proposed(transfers):
    """Réassort proposé (stock faible chez un secondaire) : le gestionnaire du principal confirme ou refuse."""
    for t in transfers:
        n = t.items.count()
        notify(users_of(t.source), "Réassort à confirmer",
               f"{t.destination.name} : {n} produit{'s' if n > 1 else ''} en stock faible. Transfert #{t.pk} proposé.",
               'stock_alert', None, {'transfer_id': t.pk})


def return_decided(ret):
    order = ret.order
    text = (f"Retour accepté : avoir de {_fmt(ret.credit_amount)} FCFA" if ret.status == 'accepte'
            else "Retour refusé" + (f" ({ret.decision_note})" if ret.decision_note else ''))
    notify(users_of(order.buyer_pos), f"Commande #{order.pk}", f"{text} — {ret.item.name}.", 'dispute', order,
           {'order_id': order.pk, 'return_id': ret.pk})


def mission_rejected(mission, reason):
    notify([mission.agent] if mission.agent_id else [], "Mission à reprendre",
           f"{mission.point_of_sale.name} ({mission.campaign.name}) : {reason}", 'general', None,
           {'mission_id': mission.pk})


def run_assigned(run):
    user = run.driver.user if run.driver_id else None
    n = run.stops.count()
    notify([user] if user else [], "Tournée de livraison", f"{n} livraison{'s' if n > 1 else ''} le {run.date:%d/%m}.",
           'order_update', None, {'run_id': run.pk})
