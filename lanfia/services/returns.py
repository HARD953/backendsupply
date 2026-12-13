"""
Retours de produits livrés (casse, périmé, défaut, erreur de livraison).

  - Le client (boutique, distributeur acheteur) demande le retour d'une quantité reçue, avec un motif.
  - Le vendeur accepte ou refuse. Accepté :
      * avoir = prix payé × quantité, déduit du montant de la commande (le reste à payer baisse d'autant) ;
      * la marchandise sort du stock du client ;
      * défaut ou erreur de livraison : elle revient en stock chez le vendeur ;
        casse ou périmé : elle est détruite (perte, rien ne revient en stock).
"""
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from api.models import Order, OrderItem, StockMovement

from ..models import ReturnRequest
from .events import log_event
from .network import destination_variant

RESTOCKED = ('defaut', 'erreur')


def returnable_quantity(item):
    received = item.quantity_received if item.quantity_received is not None else item.quantity
    taken = (ReturnRequest.objects.filter(item=item).exclude(status='refuse').aggregate(n=Sum('quantity'))['n'] or 0)
    return max(0, received - taken)


@transaction.atomic
def request_return(order, item_id, quantity, reason, user, expiry_date=None, note='', photo=None):
    if order.status != 'delivered':
        raise ValidationError({'order': "Seule une commande livrée peut faire l'objet d'un retour."})
    item = OrderItem.objects.filter(order=order, pk=item_id).first()
    if item is None:
        raise ValidationError({'item': "Ce produit ne fait pas partie de la commande."})
    if reason not in dict(ReturnRequest.REASONS):
        raise ValidationError({'reason': 'Motif inconnu.'})
    try:
        quantity = int(quantity)
    except (TypeError, ValueError):
        raise ValidationError({'quantity': 'Quantité invalide.'})
    available = returnable_quantity(item)
    if quantity <= 0 or quantity > available:
        raise ValidationError({'quantity': f"Quantité à retourner : entre 1 et {available}."})
    ret = ReturnRequest.objects.create(order=order, item=item, quantity=quantity, reason=reason, expiry_date=expiry_date,
                                       note=(note or '')[:300], photo=photo, created_by=user)
    for pos in filter(None, [order.point_of_sale, order.buyer_pos]):
        log_event(pos, 'commande', f"Retour demandé sur la commande #{order.pk} : {quantity} × {item.name} ({ret.get_reason_display()})",
                  {'order_id': order.pk, 'return_id': ret.pk})
    return ret


@transaction.atomic
def decide(ret, accept, user, note=''):
    ret = ReturnRequest.objects.select_for_update().get(pk=ret.pk)
    if ret.status != 'demande':
        raise ValidationError({'status': 'Ce retour a déjà été traité.'})
    ret.decided_by, ret.decided_at, ret.decision_note = user, timezone.now(), (note or '')[:300]
    if not accept:
        ret.status = 'refuse'
        ret.save()
        from .notify import return_decided
        transaction.on_commit(lambda: return_decided(ret))
        return ret
    item, order = ret.item, Order.objects.select_for_update().get(pk=ret.order_id)
    ret.status = 'accepte'
    ret.credit_amount = (item.price or Decimal('0')) * ret.quantity
    ret.save()
    reason = f"Retour #{ret.pk} ({ret.get_reason_display()}) sur la commande #{order.pk}"
    if item.product_variant_id and order.buyer_pos_id:
        target = destination_variant(item.product_variant, order.buyer_pos)
        StockMovement.objects.create(product_variant=target, type='sortie', quantity=ret.quantity, user=user, order=order,
                                     reason=reason)
    if item.product_variant_id and ret.reason in RESTOCKED:
        StockMovement.objects.create(product_variant=item.product_variant, type='entree', quantity=ret.quantity,
                                     user=user, order=order, reason=reason)
    if ret.credit_amount:
        Order.objects.filter(pk=order.pk).update(total=max(Decimal('0'), (order.total or 0) - ret.credit_amount))
        from .billing import issue_credit_note
        issue_credit_note(ret, user)  # avoir rattaché à la facture de la commande
    for pos in filter(None, [order.point_of_sale, order.buyer_pos]):
        log_event(pos, 'commande', f"Retour accepté : avoir de {ret.credit_amount:,.0f} FCFA sur la commande #{order.pk}".replace(',', ' '),
                  {'order_id': order.pk, 'return_id': ret.pk})
    from .notify import return_decided
    transaction.on_commit(lambda: return_decided(ret))
    return ret


def return_data(r):
    return {
        'id': r.id, 'order': r.order_id, 'item': r.item_id, 'product': r.item.name, 'quantity': r.quantity,
        'unit_price': float(r.item.price or 0), 'reason': r.reason, 'reason_label': r.get_reason_display(),
        'expiry_date': r.expiry_date, 'note': r.note, 'status': r.status, 'status_label': r.get_status_display(),
        'credit_amount': float(r.credit_amount), 'created_at': r.created_at,
        'seller': r.order.point_of_sale.name if r.order.point_of_sale_id else None,
        'buyer': r.order.buyer_pos.name if r.order.buyer_pos_id else None,
        'decided_at': r.decided_at, 'decision_note': r.decision_note,
        'restocked': r.reason in RESTOCKED,
    }
