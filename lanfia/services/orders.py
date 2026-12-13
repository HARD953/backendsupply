"""
Commandes dans le réseau, et leurs effets sur le stock.

Qui commande à qui :
  - un distributeur secondaire commande à son distributeur principal (approvisionnement) ;
  - un point de vente ou un pushcart commande à un distributeur secondaire ou principal
    (ceux d'un établissement en offre Complète, ou hors établissement) ;
  - le principal ne commande pas dans le réseau : ses produits sont créés chez lui.

Stock :
  - à la création, la quantité est réservée chez le vendeur (OrderItem.save décrémente son stock) ;
  - à l'annulation avant livraison, elle lui revient ;
  - à la livraison, l'acheteur confirme les quantités reçues et son stock augmente d'autant
    (variante créée chez lui au premier achat, liée à celle du vendeur).
"""
from decimal import Decimal

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from api.models import Order, OrderItem, PointOfSale, ProductVariant, StockMovement, UserProfile

from .events import log_event
from .network import PRINCIPAL, SECONDARY, destination_variant, order_suppliers

STATUS_FLOW = {
    'pending': {'confirmed', 'shipped', 'delivered', 'cancelled'},
    'confirmed': {'shipped', 'delivered', 'cancelled'},
    'shipped': {'delivered', 'cancelled'},
    'delivered': set(),
    'cancelled': set(),
}


def suppliers_for(buyer):
    """Distributeurs auxquels `buyer` peut commander."""
    if buyer.nature == PRINCIPAL:
        return PointOfSale.objects.none()
    if buyer.nature == SECONDARY:
        principals = PointOfSale.objects.filter(nature=PRINCIPAL, merged_into__isnull=True)
        if buyer.parent_id:
            return principals.filter(pk=buyer.parent_id)
        return principals.filter(establishment_id=buyer.establishment_id) if buyer.establishment_id else principals.none()
    return order_suppliers().exclude(status='suspendu')


# ─── Règles de commande du fournisseur ──────────────────────────────────────

CANCEL_REASONS = ['Rupture de stock', 'Client injoignable ou absent', 'Erreur de saisie', 'Prix ou conditions refusés',
                  'Doublon', 'Délai trop long', 'Autre']


def policy_of(supplier):
    from ..models import OrderPolicy
    return OrderPolicy.objects.filter(distributor=supplier).first()


def next_delivery_day(policy, start=None):
    """Prochain jour de livraison autorisé à partir de demain (tous les jours si aucun n'est fixé)."""
    from datetime import timedelta
    day = (start or timezone.localdate()) + timedelta(days=1)
    days = set(policy.delivery_weekdays or []) if policy else set()
    if not days:
        return day
    for _ in range(7):
        if day.weekday() in days:
            return day
        day += timedelta(days=1)
    return day


def unpaid_too_long(buyer, supplier, days):
    """Commande livrée à ce client, encore impayée après `days` jours (la plus ancienne), ou None."""
    from datetime import timedelta
    from .payments import reconciliation
    limit = timezone.localdate() - timedelta(days=days)
    for order in Order.objects.filter(buyer_pos=buyer, point_of_sale=supplier, status='delivered',
                                      delivery_date__lte=limit, kind='commande').order_by('delivery_date')[:50]:
        if reconciliation(order)['balance'] > 0:
            return order
    return None


def check_policy(policy, buyer, supplier, delivery_date):
    """Règles à vérifier avant de prendre la commande : impayé ancien, jour de livraison. Renvoie la date de livraison."""
    if policy is None:
        return delivery_date
    if policy.block_unpaid_days:
        late = unpaid_too_long(buyer, supplier, policy.block_unpaid_days)
        if late is not None:
            raise ValidationError({'buyer': f"Commande impossible : la commande #{late.pk} livrée le "
                                            f"{late.delivery_date:%d/%m/%Y} n'est pas encore payée. Réglez-la d'abord."})
    days = policy.delivery_weekdays or []
    if delivery_date and days and delivery_date.weekday() not in days:
        names = ['lundi', 'mardi', 'mercredi', 'jeudi', 'vendredi', 'samedi', 'dimanche']
        raise ValidationError({'delivery_date': "Ce distributeur livre le " + ', '.join(names[d] for d in sorted(days)) + "."})
    return delivery_date or (next_delivery_day(policy) if days else None)


@transaction.atomic
def place_order(buyer, supplier, lines, user, notes='', delivery_date=None, source='dashboard', presale=False,
                partial=False, kind='commande', unit_prices=None, backorder_of=None):
    """
    lines : [{'variant': id, 'quantity': n}]. Crée la commande et réserve le stock chez le vendeur.
    presale : commande prise par un commercial de `supplier` pour une boutique (prévente) — permise quelle que soit
    l'offre de l'établissement, puisque c'est le distributeur qui vend.
    partial : s'il manque du stock, la commande prend ce qui est disponible et le reste devient un reliquat.
    kind 'dotation' : chargement du camion d'un commercial (ni client ni règles de commande).
    unit_prices : {variant: prix} imposés (reliquat livré au prix de la commande d'origine).
    """
    if kind == 'commande':
        if presale:
            if supplier.nature not in (PRINCIPAL, SECONDARY) or buyer.nature != 'pdv':
                raise ValidationError({'supplier': "Une prévente se fait d'un distributeur vers un point de vente."})
        elif backorder_of is None and not suppliers_for(buyer).filter(pk=supplier.pk).exists():
            if buyer.nature == PRINCIPAL:
                raise ValidationError({'buyer': "Un distributeur principal ne commande pas dans le réseau : ses produits se créent dans l'inventaire."})
            if buyer.nature == SECONDARY:
                raise ValidationError({'supplier': "Un distributeur secondaire commande à son distributeur principal."})
            raise ValidationError({'supplier': "Ce distributeur ne reçoit pas de commandes de votre part."})
    if not lines:
        raise ValidationError({'items': "Ajoutez au moins un produit."})
    policy = policy_of(supplier) if kind == 'commande' and backorder_of is None else None
    delivery_date = check_policy(policy, buyer, supplier, delivery_date)
    from .pricing import active_promotions, quote_line
    promos = active_promotions(supplier, buyer) if buyer is not None and unit_prices is None else []
    profile, _ = UserProfile.objects.get_or_create(user=user)
    order = Order.objects.create(customer=profile, point_of_sale=supplier, buyer_pos=buyer, total=0, kind=kind,
                                 date=timezone.localdate(), delivery_date=delivery_date, status='pending',
                                 notes=notes or '', stock_out_at=timezone.now(), backorder_of=backorder_of)
    total = Decimal('0')
    owed = []
    for line in lines:
        qty = int(line.get('quantity') or 0)
        variant = (ProductVariant.objects.select_for_update(of=('self',)).select_related('product', 'format')
                   .filter(pk=line.get('variant'), product__point_of_sale=supplier).first())
        if variant is None:
            raise ValidationError({'items': "Un produit n'est pas au catalogue de ce distributeur."})
        if qty <= 0:
            raise ValidationError({'items': f"Quantité invalide pour {variant.product.name}."})
        available = variant.current_stock
        take = min(qty, available) if partial else qty
        name = f"{variant.product.name} {variant.format.name}".strip() if variant.format else variant.product.name
        if unit_prices is not None:
            price = Decimal(str(unit_prices.get(variant.pk, unit_prices.get(str(variant.pk), variant.price))))
            q = {'unit_price': price, 'total': price * take, 'free_quantity': 0, 'discount_percent': 0, 'promotions': []}
        else:
            # Tarif du client et promotions du distributeur ; les unités offertes sont prises sur le stock
            q = quote_line(variant, buyer, take, promos) if take else {'unit_price': variant.price, 'total': Decimal('0'),
                                                                        'free_quantity': 0, 'discount_percent': 0, 'promotions': []}
        if partial:
            q['free_quantity'] = min(q['free_quantity'], max(0, available - take))
        elif qty + q['free_quantity'] > available:
            raise ValidationError({'items': f"Stock insuffisant pour {variant.product.name} ({available} disponible(s))."})
        label = f"{name} ({', '.join(p['label'] for p in q['promotions'] if '%' in p['label'])})" if q['discount_percent'] else name
        OrderItem.objects.create(order=order, product_variant=variant, name=label[:200], quantity=take,
                                 price=q['unit_price'], total=q['total'], quantity_backorder=qty - take)
        if qty - take:
            owed.append(f"{qty - take} × {name}")
        total += q['total']
        if q['free_quantity']:
            OrderItem.objects.create(order=order, product_variant=variant, name=f"{name} — offert"[:200],
                                     quantity=q['free_quantity'], price=Decimal('0'), total=Decimal('0'))
    if not order.items.filter(quantity__gt=0).exists():
        raise ValidationError({'items': "Aucun produit n'est disponible : rien à commander pour l'instant."})
    if policy is not None:
        if policy.min_amount and total < policy.min_amount:
            raise ValidationError({'items': f"Commande minimum chez ce distributeur : {policy.min_amount:,.0f} FCFA "
                                            f"(ici {total:,.0f} FCFA).".replace(',', ' ')})
        if policy.delivery_fee and (not policy.free_delivery_from or total < policy.free_delivery_from):
            OrderItem.objects.create(order=order, product_variant=None, name="Frais de livraison", quantity=1,
                                     price=policy.delivery_fee, total=policy.delivery_fee)
            total += policy.delivery_fee
        if policy.approval_threshold and total >= policy.approval_threshold:
            order.approval_status = 'a_valider'
    order.total = total
    order.save(update_fields=['total', 'approval_status'])
    if owed:
        log_event(supplier, 'commande', f"Commande #{order.pk} : reliquat de {', '.join(owed)}"[:255],
                  {'order_id': order.pk, 'backorder': True})
    from .notify import order_event
    if kind == 'commande':
        transaction.on_commit(lambda: order_event(order, 'approval' if order.approval_status == 'a_valider' else 'placed'))
    return order


@transaction.atomic
def approve(order, user, accept, note=''):
    """Un responsable du fournisseur valide (ou refuse) une commande au-delà du seuil. Refusée = annulée."""
    order = Order.objects.select_for_update().get(pk=order.pk)
    if order.approval_status != 'a_valider':
        raise ValidationError({'approval': "Cette commande n'attend pas de validation."})
    if order.customer.user_id == user.id:
        raise PermissionDenied("La personne qui a passé la commande ne peut pas la valider elle-même.")
    order.approval_status = 'validee' if accept else 'refusee'
    order.approved_by, order.approved_at, order.approval_note = user, timezone.now(), (note or '')[:255]
    order.save(update_fields=['approval_status', 'approved_by', 'approved_at', 'approval_note'])
    log_event(order.point_of_sale, 'commande', f"Commande #{order.pk} {'validée' if accept else 'refusée'} par un responsable"
              + (f" : {note}" if note else ''), {'order_id': order.pk, 'approval': order.approval_status})
    if not accept:
        set_status(order, 'cancelled', user, reason=f"Refusée à la validation{f' : {note}' if note else ''}")
    return Order.objects.get(pk=order.pk)


def _transfer_id(order):
    from api.models import StockTransfer
    return StockTransfer.objects.filter(order=order).values_list('pk', flat=True).first()


def _unreserve(item, quantity):
    from django.db.models import F
    from django.db.models.functions import Greatest
    ProductVariant.objects.filter(pk=item.product_variant_id).update(reserved_stock=Greatest(F('reserved_stock') - quantity, 0))


def _release(order, user):
    """
    Le stock réservé quitte le dépôt (départ en tournée ou livraison) : il n'est plus « réservé », et les lots d'où il
    part sont enregistrés (premier périmé, premier sorti) pour pouvoir tracer un lot jusqu'aux clients.
    """
    if order.stock_released_at:
        return
    from .products import ship_lots
    for item in order.items.select_related('product_variant'):
        if item.product_variant_id and item.quantity:
            ship_lots(item)
            _unreserve(item, item.quantity)
    order.stock_released_at = timezone.now()


def _restore_seller_stock(order, user):
    """Annulation : la quantité revient au disponible (et n'est plus réservée si elle n'était pas encore partie)."""
    transfer_id = _transfer_id(order)
    for item in order.items.select_related('product_variant'):
        if item.product_variant_id and item.quantity:
            StockMovement.objects.create(product_variant=item.product_variant, type='entree', quantity=item.quantity,
                                         user=user, order=order, transfer_id=transfer_id,
                                         reason=f"Annulation de la commande #{order.pk}")
            if not order.stock_released_at:
                _unreserve(item, item.quantity)
            else:
                from ..models import OrderItemLot
                OrderItemLot.objects.filter(order_item=item).delete()  # la marchandise est revenue


def buyer_credited(order):
    """{variante du client: unités déjà entrées dans son stock pour cette commande}."""
    from django.db.models import Sum
    if not order.buyer_pos_id:
        return {}
    return dict(StockMovement.objects.filter(order=order, type='entree', product_variant__product__point_of_sale=order.buyer_pos)
                .values('product_variant_id').annotate(n=Sum('quantity')).values_list('product_variant_id', 'n'))


def _stock_in_buyer(order, user, received, backorder=True):
    buyer = order.buyer_pos
    transfer_id = _transfer_id(order)
    gap = False
    credited = buyer_credited(order)
    for item in order.items.select_related('product_variant__product', 'product_variant__format'):
        if not item.product_variant_id:
            continue
        qty = int(received.get(str(item.pk), received.get(item.pk, item.quantity)))
        if qty < 0 or qty > item.quantity:
            raise ValidationError({'items': f"Quantité reçue invalide pour {item.name}."})
        gap |= qty != item.quantity
        item.quantity_received = qty
        missing = item.quantity - qty if backorder and item.price else 0  # un produit offert manquant n'est pas dû
        OrderItem.objects.filter(pk=item.pk).update(quantity_received=qty,
                                                    quantity_backorder=item.quantity_backorder + missing)
        if buyer and qty:
            target = destination_variant(item.product_variant, buyer)
            # Déjà entré chez le client (commande confiée à un commercial : entrée vente après vente)
            used = min(qty, credited.get(target.pk, 0))
            credited[target.pk] = credited.get(target.pk, 0) - used
            qty -= used
            if qty:
                StockMovement.objects.create(product_variant=target, type='entree', quantity=qty, user=user, order=order,
                                             transfer_id=transfer_id,
                                             reason=f"Réception de la commande #{order.pk} ({order.point_of_sale.name})")
    return gap


@transaction.atomic
def set_status(order, new_status, user, received=None, actor_side=None, reason='', backorder=True):
    """
    Fait avancer la commande. `actor_side` : 'seller' ou 'buyer' (qui agit) — seul l'acheteur confirme la réception
    de quantités différentes ; seul le vendeur confirme ou expédie. `reason` : motif, obligatoire pour annuler.
    `backorder` : à la réception avec écart, ce qui manque devient un reliquat dû au client.
    """
    order = Order.objects.select_for_update().get(pk=order.pk)
    if new_status == order.status:
        return order
    if new_status not in STATUS_FLOW.get(order.status, set()):
        raise ValidationError({'status': f"Passage impossible de « {order.get_status_display()} » à « {dict(Order.STATUS_CHOICES).get(new_status, new_status)} »."})
    if new_status in ('confirmed', 'shipped') and actor_side == 'buyer':
        raise PermissionDenied("C'est le fournisseur qui confirme et expédie la commande.")
    if new_status in ('confirmed', 'shipped', 'delivered') and order.approval_status == 'a_valider':
        raise ValidationError({'approval': "Cette commande dépasse le seuil du fournisseur : un responsable doit d'abord la valider."})
    if new_status == 'cancelled':
        reason = (reason or '').strip()
        if not reason:
            raise ValidationError({'reason': "Indiquez le motif de l'annulation."})
        order.cancel_reason, order.cancelled_by = reason[:255], user
    from .network import close_order_transfer, transfer_for_order
    if new_status in ('confirmed', 'shipped', 'delivered'):
        transfer_for_order(order, user)  # commande d'un secondaire : elle part en transfert dès sa confirmation
    if new_status == 'cancelled':
        if order.stock_out_at and not order.stock_in_at:
            _restore_seller_stock(order, user)
        OrderItem.objects.filter(order=order).update(quantity_backorder=0)  # plus rien n'est dû
    if new_status in ('shipped', 'delivered'):
        _release(order, user)
    gap = False
    if new_status == 'delivered':
        gap = _stock_in_buyer(order, user, received or {}, backorder=backorder and order.kind == 'commande')
        order.stock_in_at = timezone.now()
        order.delivery_date = timezone.localdate()
    order.status = new_status
    order.save()
    if new_status in ('delivered', 'cancelled'):
        close_order_transfer(order, new_status)
    if new_status == 'delivered' and order.buyer_pos_id and order.kind == 'commande':
        from .network import is_network_order
        policy = policy_of(order.point_of_sale)
        if is_network_order(order) and policy is not None and not policy.invoice_secondaries:
            # Secondaire du même groupe : bon de transfert, pas de facture (réglage du principal)
            log_event(order.point_of_sale, 'commande', f"Commande #{order.pk} livrée sans facture (transfert interne)",
                      {'order_id': order.pk})
        else:
            from .billing import issue_for_order
            issue_for_order(order, user)  # facture émise à la livraison
    if gap:
        for pos in filter(None, [order.point_of_sale, order.buyer_pos]):
            log_event(pos, 'commande', f"Commande #{order.pk} reçue avec écart", {'order_id': order.pk})
    if new_status == 'cancelled':
        log_event(order.point_of_sale, 'commande', f"Commande #{order.pk} annulée : {order.cancel_reason}"[:255],
                  {'order_id': order.pk, 'cancel_reason': order.cancel_reason})
    from .notify import order_event
    transaction.on_commit(lambda: order_event(order, new_status))
    return order


# ─── Reliquats ──────────────────────────────────────────────────────────────

@transaction.atomic
def deliver_backorder(order, user):
    """
    Crée la commande qui livre le reliquat d'une commande, au prix de la commande d'origine (le prix est figé à la
    commande), avec ce qui est disponible maintenant. Ce qui manque encore reste dû.
    """
    order = Order.objects.select_for_update().get(pk=order.pk)
    items = [i for i in order.items.select_related('product_variant') if i.quantity_backorder and i.product_variant_id]
    if not items:
        raise ValidationError({'backorder': "Rien n'est dû sur cette commande."})
    lines, prices = [], {}
    for item in items:
        lines.append({'variant': item.product_variant_id, 'quantity': item.quantity_backorder})
        prices[item.product_variant_id] = item.price
    new = place_order(order.buyer_pos, order.point_of_sale, lines, user, partial=True, unit_prices=prices,
                      backorder_of=order, delivery_date=None,
                      notes=f"Reliquat de la commande #{order.pk}")
    taken = {}
    for i in new.items.all():
        taken[i.product_variant_id] = taken.get(i.product_variant_id, 0) + i.quantity
    for item in items:
        sent = min(item.quantity_backorder, taken.get(item.product_variant_id, 0))
        taken[item.product_variant_id] = taken.get(item.product_variant_id, 0) - sent
        OrderItem.objects.filter(pk=item.pk).update(quantity_backorder=item.quantity_backorder - sent)
    OrderItem.objects.filter(order=new).update(quantity_backorder=0)  # le reste est toujours dû sur l'origine
    log_event(order.point_of_sale, 'commande', f"Reliquat de la commande #{order.pk} : commande #{new.pk}",
              {'order_id': order.pk, 'backorder_order': new.pk})
    return new


def drop_backorder(order, user, reason=''):
    """Le reliquat n'est plus dû (le client n'en veut plus, produit arrêté…)."""
    if not order.items.filter(quantity_backorder__gt=0).exists():
        raise ValidationError({'backorder': "Rien n'est dû sur cette commande."})
    OrderItem.objects.filter(order=order).update(quantity_backorder=0)
    log_event(order.point_of_sale, 'commande', f"Reliquat de la commande #{order.pk} abandonné"
              + (f" : {reason}" if reason else ''), {'order_id': order.pk})
    return order


# ─── Expiration des commandes jamais confirmées ─────────────────────────────

def expire_pending(hours=None, now=None):
    """Annule les commandes restées « en attente » trop longtemps : leur stock réservé redevient disponible."""
    from datetime import timedelta
    from django.conf import settings
    hours = hours or getattr(settings, 'ORDER_PENDING_TTL_HOURS', 72)
    if not hours:
        return 0
    limit = (now or timezone.now()) - timedelta(hours=hours)
    expired = 0
    for order in Order.objects.filter(status='pending', kind='commande', created_at__lt=limit):
        set_status(order, 'cancelled', None, reason=f"Expirée : non confirmée en {hours} h")
        expired += 1
    return expired


def housekeeping():
    """Tâches de fond des commandes (au plus toutes les 10 minutes) : expirations et commandes programmées."""
    from django.core.cache import cache
    if not cache.add('orders-housekeeping', 1, 600):
        return
    expire_pending()
    from .schedules import run_due
    run_due()


def side_of(order, user):
    """'seller', 'buyer' ou None selon ce que le compte représente dans la commande."""
    from api.scoping import establishments_of, is_super_user
    if is_super_user(user):
        return 'admin'
    profile = getattr(user, 'profile', None)
    mine = set(profile.points_of_sale.values_list('id', flat=True)) if profile else set()
    ests = set(establishments_of(user).values_list('id', flat=True))

    def owns(pos):
        return pos is not None and (pos.id in mine or (pos.establishment_id in ests and pos.establishment_id is not None)
                                    or pos.user_id == user.id)
    if owns(order.point_of_sale):
        return 'seller'
    if owns(order.buyer_pos):
        return 'buyer'
    return None


def buyers_for(user):
    """Points qui peuvent commander pour ce compte : ses distributeurs secondaires, boutiques, pushcarts."""
    from api.scoping import establishments_of, is_super_user
    qs = PointOfSale.objects.filter(merged_into__isnull=True).exclude(nature=PRINCIPAL)
    if is_super_user(user):
        return qs
    profile = getattr(user, 'profile', None)
    q = Q(pk__in=profile.points_of_sale.values('id')) if profile else Q(pk__in=[])
    q |= Q(nature=SECONDARY, establishment__in=establishments_of(user))
    return qs.filter(q).distinct()


def orders_visible_to(user):
    """Commandes vendues ou achetées par le réseau du compte."""
    from api.scoping import establishments_of, is_super_user, points_of_sale_for
    if is_super_user(user):
        return Order.objects.all()
    profile = getattr(user, 'profile', None)
    establishments = establishments_of(user)
    own = Q(user=user) | Q(establishment__in=establishments)
    if profile:
        own |= Q(pk__in=profile.points_of_sale.values('id'))
    network = PointOfSale.objects.filter(own)
    visible = Q(point_of_sale__in=network) | Q(buyer_pos__in=network)
    if not establishments.exists():
        # compte sans établissement (superviseur, gérant historique) : périmètre des points de vente du compte
        visible |= Q(point_of_sale__in=points_of_sale_for(user))
    return Order.objects.filter(visible)


def _who(user):
    return (user.get_full_name() or user.username) if user else None


def order_history(order):
    """
    Historique d'une commande, du plus ancien au plus récent : chaque changement de statut (avec qui et d'où),
    l'écart à la réception, la livraison prouvée, la facture, les paiements et les retours.
    Les statuts viennent du journal du vendeur (MerchantEvent), écrit à chaque enregistrement de la commande.
    """
    from lanfia.models import MerchantEvent
    labels = dict(Order.STATUS_CHOICES)
    created_label = {'pending': 'Commande passée'}
    out = []
    events = (MerchantEvent.objects.filter(point_of_sale_id=order.point_of_sale_id, type='commande',
                                           payload__order_id=order.pk)
              .select_related('actor').order_by('occurred_at', 'id'))
    seen_status = None
    for e in events:
        status, p = e.payload.get('status'), e.payload
        who, source = _who(e.actor), e.get_source_display()
        if status:
            first = seen_status is None
            seen_status = status
            out.append({'at': e.occurred_at, 'kind': 'statut', 'status': status,
                        'label': created_label.get(status, 'Commande créée') if first else labels.get(status, status),
                        'detail': (f"Montant : {order.total} FCFA" if first else
                                   f"Motif : {order.cancel_reason}" if status == 'cancelled' and order.cancel_reason else ''),
                        'actor': who, 'source': source})
        elif 'cancel_reason' in p:
            continue  # motif déjà porté par le statut « Annulée »
        elif p.get('backorder'):
            out.append({'at': e.occurred_at, 'kind': 'livraison', 'status': None, 'label': 'Reliquat noté',
                        'detail': e.summary.split(' : ', 1)[-1].removeprefix('reliquat de '), 'actor': who, 'source': source})
        elif 'backorder_order' in p:
            out.append({'at': e.occurred_at, 'kind': 'livraison', 'status': None, 'label': 'Reliquat en livraison',
                        'detail': f"Commande #{p['backorder_order']}", 'actor': who, 'source': source})
        elif 'approval' in p:
            out.append({'at': e.occurred_at, 'kind': 'statut', 'status': None,
                        'label': 'Validée par un responsable' if p['approval'] == 'validee' else 'Refusée par un responsable',
                        'detail': '', 'actor': who, 'source': source})
        elif 'écart' in e.summary:
            out.append({'at': e.occurred_at, 'kind': 'ecart', 'status': None, 'label': 'Réception avec écart',
                        'detail': "Quantités reçues différentes des quantités livrées.", 'actor': who, 'source': source})
        else:
            out.append({'at': e.occurred_at, 'kind': 'statut', 'status': None, 'label': e.summary.split(' : ', 1)[-1][:80],
                        'detail': '', 'actor': who, 'source': source})
    if seen_status is None:  # commande antérieure au journal : on part de sa création
        out.insert(0, {'at': order.created_at, 'kind': 'statut', 'status': 'pending', 'label': 'Commande créée',
                       'detail': f"Montant : {order.total} FCFA", 'actor': _who(order.customer.user), 'source': None})
        seen_status = 'pending'
    if seen_status != order.status:
        out.append({'at': order.updated_at, 'kind': 'statut', 'status': order.status, 'label': labels.get(order.status),
                    'detail': "Date de la dernière modification (changement antérieur au journal).", 'actor': None,
                    'source': None})

    from api.models import StockTransfer
    transfer = StockTransfer.objects.filter(order=order).select_related('source', 'destination', 'sent_by').first()
    if transfer is not None:
        out.append({'at': transfer.sent_at, 'kind': 'livraison', 'status': None, 'label': f"Livrée par le transfert #{transfer.pk}",
                    'detail': f"Du principal {transfer.source.name} vers {transfer.destination.name} · {transfer.get_status_display()}",
                    'actor': _who(transfer.sent_by), 'source': None})
    for stop in order.delivery_stops.select_related('run'):
        who = stop.run.driver_name or 'livreur non renseigné'
        out.append({'at': stop.run.created_at, 'kind': 'livraison', 'status': None, 'label': 'Mise en tournée',
                    'detail': f"Tournée #{stop.run_id} du {stop.run.date:%d/%m/%Y} · {who}", 'actor': None, 'source': None})
        if stop.delivered_at:
            done = stop.status == 'livree'
            out.append({'at': stop.delivered_at, 'kind': 'livraison' if done else 'ecart',
                        'status': None, 'label': 'Livraison prouvée' if done else 'Livraison échouée',
                        'detail': (f"Par {who} · reçue par {stop.recipient_name}" if done else f"{who} : {stop.failure_reason}"),
                        'actor': None, 'source': 'Livreur'})
    for inv in order.invoices.all():
        out.append({'at': inv.created_at, 'kind': 'facture', 'status': None,
                    'label': 'Avoir émis' if inv.kind == 'avoir' else 'Facture émise',
                    'detail': f"N° {inv.number}", 'actor': None, 'source': None})
    for pay in order.payments.select_related('created_by'):
        state = {'success': 'reçu', 'pending': 'demandé', 'failed': 'échoué', 'refunded': 'remboursé'}.get(pay.status, pay.status)
        out.append({'at': pay.paid_at or pay.created_at, 'kind': 'paiement', 'status': pay.status,
                    'label': f"Paiement {state}", 'detail': f"{pay.amount} FCFA · {pay.get_method_display()} · {pay.reference}",
                    'actor': _who(pay.created_by), 'source': None})
    for ret in order.returns.select_related('item', 'created_by', 'decided_by'):
        out.append({'at': ret.created_at, 'kind': 'retour', 'status': None, 'label': 'Retour demandé',
                    'detail': f"{ret.quantity} × {ret.item.name} ({ret.get_reason_display()})",
                    'actor': _who(ret.created_by), 'source': None})
        if ret.decided_at:
            out.append({'at': ret.decided_at, 'kind': 'retour', 'status': None,
                        'label': 'Retour accepté' if ret.status == 'accepte' else 'Retour refusé',
                        'detail': f"Avoir : {ret.credit_amount} FCFA" if ret.status == 'accepte' else ret.decision_note,
                        'actor': _who(ret.decided_by), 'source': None})
    from datetime import datetime, time
    def when(row):
        at = row['at']
        if not isinstance(at, datetime):
            at = timezone.make_aware(datetime.combine(at, time.min))
        return at
    out.sort(key=when)
    return out
