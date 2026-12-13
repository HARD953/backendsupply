"""
Réseau de distribution d'un établissement : distributeurs principaux et secondaires, transferts de stock
entre eux (envoi puis réception confirmée), et ventes terrain des commerciaux aux PDV et pushcarts.
"""
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from api.models import (PointOfSale, Product, ProductVariant, Sale, SalePOS, StockMovement, StockTransfer,
                        StockTransferItem)
from api.product_images import variant_thumb

from .events import log_event

PRINCIPAL, SECONDARY = 'distributeur_principal', 'distributeur_secondaire'
DISTRIBUTOR_NATURES = (PRINCIPAL, SECONDARY)


def order_suppliers():
    """
    Distributeurs auxquels boutiques et pushcarts peuvent commander depuis l'app Commerce :
    ceux d'un établissement en offre Complète (et ceux qui ne relèvent d'aucun établissement).
    """
    from django.db.models import Q
    return PointOfSale.objects.filter(nature__in=DISTRIBUTOR_NATURES, merged_into__isnull=True).filter(
        Q(establishment__isnull=True) | Q(establishment__offer='complet'))


def is_distributor(pos):
    return pos.nature in DISTRIBUTOR_NATURES


def validate_hierarchy(nature, parent, establishment):
    """Un secondaire est rattaché à un principal du même établissement ; un principal n'a pas de parent."""
    if nature != SECONDARY:
        if parent is not None:
            raise ValidationError({'parent': "Seul un distributeur secondaire a un distributeur principal."})
        return
    if parent is None:
        return
    if parent.nature != PRINCIPAL:
        raise ValidationError({'parent': "Le rattachement doit être un distributeur principal."})
    if establishment and parent.establishment_id and parent.establishment_id != establishment.id:
        raise ValidationError({'parent': "Le distributeur principal doit appartenir au même établissement."})


# ─── Transferts ────────────────────────────────────────────────────────────
#
# Le principal approvisionne ses secondaires par un transfert, qui naît de trois façons :
#   - « commande » : le secondaire passe commande à son principal ; à la confirmation, la commande devient un
#     transfert (mêmes articles, même stock réservé : aucun mouvement en double) ;
#   - « stock_faible » : la détection propose un transfert (statut « proposé », rien ne bouge) que le gestionnaire
#     confirme, avec les quantités qu'il veut ;
#   - « manuel » : le principal envoie directement.
# Envoyé, le transfert part en tournée avec un livreur ; la réception (par le secondaire ou à la livraison) fait
# entrer le stock chez le secondaire. Chaque mouvement de stock porte le transfert (et la commande s'il y en a une).

def _check_route(source, destination):
    if source.nature != PRINCIPAL:
        raise ValidationError({'source': "Un transfert part d'un distributeur principal."})
    if destination.nature != SECONDARY:
        raise ValidationError({'destination': "Un transfert va vers un distributeur secondaire."})
    if destination.parent_id and destination.parent_id != source.id:
        raise ValidationError({'destination': "Ce secondaire est rattaché à un autre distributeur principal."})


def _ship_line(transfer, variant, qty, user):
    """Une ligne envoyée : contrôle du stock du principal et mouvement de sortie rattaché au transfert."""
    if qty <= 0:
        raise ValidationError({'items': f"Quantité invalide pour {variant.product.name}."})
    if qty > variant.current_stock:
        raise ValidationError({'items': f"Stock insuffisant pour {variant.product.name} ({variant.current_stock} disponible(s))."})
    StockMovement.objects.create(product_variant=variant, type='sortie', quantity=qty, user=user, transfer=transfer,
                                 reason=f"Transfert #{transfer.pk} vers {transfer.destination.name}")


def _log_sent(transfer):
    total = sum(i.quantity_sent for i in transfer.items.all())
    log_event(transfer.source, 'transfert', f"Transfert #{transfer.pk} envoyé à {transfer.destination.name} ({total} unités)",
              {'transfer_id': transfer.pk})
    log_event(transfer.destination, 'transfert', f"Transfert #{transfer.pk} en route depuis {transfer.source.name} ({total} unités)",
              {'transfer_id': transfer.pk})


@transaction.atomic
def send_transfer(source, destination, lines, user, note=''):
    """
    lines : [{'variant': id, 'quantity': n}]. Le stock du principal baisse tout de suite ;
    celui du secondaire montera à la réception.
    """
    _check_route(source, destination)
    if not lines:
        raise ValidationError({'items': "Ajoutez au moins un produit."})
    transfer = StockTransfer.objects.create(source=source, destination=destination, sent_by=user, note=note[:255])
    for line in lines:
        variant = (ProductVariant.objects.select_for_update(of=('self',)).select_related('product')
                   .filter(pk=line.get('variant'), product__point_of_sale=source).first())
        if variant is None:
            raise ValidationError({'items': "Un produit n'appartient pas au stock du distributeur principal."})
        qty = int(line.get('quantity') or 0)
        StockTransferItem.objects.create(transfer=transfer, variant=variant, quantity_sent=qty)
        _ship_line(transfer, variant, qty, user)
    _log_sent(transfer)
    return transfer


def is_network_order(order):
    """Commande d'un secondaire à son distributeur principal : elle se livre par un transfert."""
    seller, buyer = order.point_of_sale, order.buyer_pos
    return (buyer is not None and seller.nature == PRINCIPAL and buyer.nature == SECONDARY
            and buyer.parent_id in (None, seller.id))


def transfer_for_order(order, user):
    """
    Transfert d'une commande de secondaire (créé à sa confirmation, une seule fois). Le stock a déjà été réservé
    chez le principal par la commande : ses mouvements sont rattachés au transfert, sans nouvelle sortie.
    """
    existing = StockTransfer.objects.filter(order=order).first()
    if existing or not is_network_order(order):
        return existing
    transfer = StockTransfer.objects.create(source=order.point_of_sale, destination=order.buyer_pos, origin='commande',
                                            order=order, sent_by=user, note=f"Commande #{order.pk}")
    for item in order.items.select_related('product_variant'):
        if item.product_variant_id and item.quantity:
            StockTransferItem.objects.create(transfer=transfer, variant=item.product_variant, order_item=item,
                                             quantity_sent=item.quantity)
    StockMovement.objects.filter(order=order, transfer__isnull=True).update(transfer=transfer)
    _log_sent(transfer)
    return transfer


def close_order_transfer(order, status):
    """La commande liée est livrée ou annulée : son transfert suit (les mouvements sont faits par la commande)."""
    transfer = StockTransfer.objects.filter(order=order).first()
    if transfer is None or transfer.status not in ('propose', 'envoye'):
        return
    if status == 'cancelled':
        transfer.status = 'annule'
        transfer.save(update_fields=['status'])
        return
    gap = False
    for item in transfer.items.select_related('order_item', 'variant'):
        received = item.order_item.quantity_received if item.order_item_id else None
        item.quantity_received = item.quantity_sent if received is None else received
        item.received_variant = destination_variant(item.variant, transfer.destination)
        item.save(update_fields=['quantity_received', 'received_variant'])
        gap |= item.quantity_received != item.quantity_sent
    StockMovement.objects.filter(order=order, transfer__isnull=True).update(transfer=transfer)
    transfer.status = 'recu_ecart' if gap else 'recu'
    transfer.received_at = timezone.now()
    from .events import current_user
    transfer.received_by = current_user()
    transfer.save()
    for pos in (transfer.source, transfer.destination):
        log_event(pos, 'transfert', f"Transfert #{transfer.pk} {'reçu avec écart' if gap else 'reçu'}", {'transfer_id': transfer.pk})


def destination_variant(source_variant, destination):
    """Variante correspondante dans le stock du secondaire (créée au premier transfert)."""
    existing = ProductVariant.objects.filter(source_variant=source_variant, product__point_of_sale=destination).first()
    if existing:
        return existing
    src = source_variant.product
    product, _ = Product.objects.get_or_create(
        point_of_sale=destination, sku=f"{src.sku}-D{destination.pk}",
        defaults={'name': src.name, 'category': src.category, 'description': src.description,
                  'main_image': src.main_image, 'supplier': src.supplier},
    )
    return ProductVariant.objects.create(
        product=product, format=source_variant.format, price=source_variant.price, current_stock=0,
        min_stock=source_variant.min_stock, max_stock=source_variant.max_stock, image=source_variant.image,
        source_variant=source_variant,
    )


@transaction.atomic
def receive_transfer(transfer, received, user, note='', via_delivery=False):
    """
    received : {item_id: quantité reçue} (absent = quantité envoyée). Un transfert entre dépôts se livre : sa réception
    vient de la livraison d'une tournée (`via_delivery`), ou du dépôt destinataire qui la confirme une fois confié.
    """
    transfer = StockTransfer.objects.select_for_update().get(pk=transfer.pk)
    if transfer.status != 'envoye':
        raise ValidationError({'status': "Ce transfert n'est pas en route." if transfer.status == 'propose'
                               else "Ce transfert a déjà été traité."})
    if not via_delivery and not transfer.order_id:
        from .operations import active_stop, deliver_stop
        stop = active_stop(transfer=transfer)
        if stop is None:
            raise ValidationError({'delivery': "Confiez d'abord ce transfert à un livreur ou à un commercial (Livraisons › "
                                               "Nouvelle tournée) : la réception se confirme à sa livraison."})
        deliver_stop(stop, user, recipient_name=user.get_full_name() or user.username, received=received)
        if note:
            StockTransfer.objects.filter(pk=transfer.pk).update(reception_note=note[:255])
        return StockTransfer.objects.get(pk=transfer.pk)
    if transfer.order_id:
        # Livraison d'une commande : la commande fait entrer le stock et clôt le transfert
        from .orders import set_status
        by_item = {}
        for item in transfer.items.all():
            if item.order_item_id:
                by_item[str(item.order_item_id)] = int(received.get(str(item.pk), received.get(item.pk, item.quantity_sent)))
        set_status(transfer.order, 'delivered', user, received=by_item)
        if note:
            StockTransfer.objects.filter(pk=transfer.pk).update(reception_note=note[:255])
        return StockTransfer.objects.get(pk=transfer.pk)
    gap = False
    for item in transfer.items.select_related('variant__product'):
        qty = int(received.get(str(item.pk), received.get(item.pk, item.quantity_sent)))
        if qty < 0 or qty > item.quantity_sent:
            raise ValidationError({'items': f"Quantité reçue invalide pour {item.variant.product.name}."})
        gap |= qty != item.quantity_sent
        target = destination_variant(item.variant, transfer.destination)
        if qty:
            StockMovement.objects.create(product_variant=target, type='entree', quantity=qty, user=user, transfer=transfer,
                                         reason=f"Réception du transfert #{transfer.pk} de {transfer.source.name}")
        item.quantity_received, item.received_variant = qty, target
        item.save(update_fields=['quantity_received', 'received_variant'])
    transfer.status = 'recu_ecart' if gap else 'recu'
    transfer.received_by, transfer.received_at, transfer.reception_note = user, timezone.now(), note[:255]
    transfer.save()
    label = 'reçu avec écart' if gap else 'reçu'
    for pos in (transfer.source, transfer.destination):
        log_event(pos, 'transfert', f"Transfert #{transfer.pk} {label}", {'transfer_id': transfer.pk})
    return transfer


@transaction.atomic
def cancel_transfer(transfer, user):
    """Annulation avant réception : le stock envoyé revient au principal (une proposition est simplement refusée)."""
    transfer = StockTransfer.objects.select_for_update().get(pk=transfer.pk)
    if transfer.status not in ('envoye', 'propose'):
        raise ValidationError({'status': "Seul un transfert pas encore reçu peut être annulé."})
    if transfer.order_id:
        from .orders import set_status
        set_status(transfer.order, 'cancelled', user, reason="Transfert annulé par le distributeur principal")  # la commande rend son stock
        return StockTransfer.objects.get(pk=transfer.pk)
    if transfer.status == 'envoye':
        for item in transfer.items.select_related('variant'):
            StockMovement.objects.create(product_variant=item.variant, type='entree', quantity=item.quantity_sent,
                                         user=user, transfer=transfer, reason=f"Annulation du transfert #{transfer.pk}")
    label = 'refusé' if transfer.status == 'propose' else 'annulé'
    transfer.status = 'annule'
    transfer.save(update_fields=['status'])
    from .operations import drop_pending_stops
    drop_pending_stops("Transfert annulé", transfer=transfer)
    log_event(transfer.source, 'transfert', f"Transfert #{transfer.pk} {label}", {'transfer_id': transfer.pk})
    return transfer


# ─── Réassort des secondaires : détection des stocks faibles ───────────────

def restock_need(variant):
    """Quantité à envoyer pour remonter un stock faible : jusqu'au stock maximum, à défaut deux fois le minimum."""
    target = variant.max_stock if variant.max_stock > variant.min_stock else max(variant.min_stock * 2, 1)
    return max(target - variant.current_stock, 0)


@transaction.atomic
def propose_restock(principals, user=None):
    """
    Pour chaque secondaire des principaux donnés : produits reçus du principal dont le stock est au minimum ou en
    dessous, sans transfert ni commande déjà en cours pour eux. Un transfert « proposé » par secondaire, à confirmer
    par le gestionnaire. Renvoie les propositions créées.
    """
    from api.models import Order, OrderItem
    created = []
    for principal in principals:
        if principal.nature != PRINCIPAL:
            continue
        for secondary in principal.secondaries.filter(merged_into__isnull=True).exclude(status='suspendu'):
            open_transfers = set(StockTransferItem.objects.filter(
                transfer__destination=secondary, transfer__status__in=('propose', 'envoye')).values_list('variant_id', flat=True))
            open_orders = set(OrderItem.objects.filter(
                order__buyer_pos=secondary, order__status__in=('pending', 'confirmed', 'shipped')).values_list('product_variant_id', flat=True))
            lines = []
            for v in (ProductVariant.objects.filter(product__point_of_sale=secondary, source_variant__product__point_of_sale=principal)
                      .select_related('source_variant', 'product')):
                src = v.source_variant
                if v.current_stock > v.min_stock or src.id in open_transfers or src.id in open_orders:
                    continue
                qty = min(restock_need(v), src.current_stock)
                if qty > 0:
                    lines.append((src, qty, v))
            if not lines:
                continue
            transfer = StockTransfer.objects.create(
                source=principal, destination=secondary, status='propose', origin='stock_faible', sent_by=None,
                note=f"Stock faible : {len(lines)} produit(s) au minimum ou en dessous")
            for src, qty, _ in lines:
                StockTransferItem.objects.create(transfer=transfer, variant=src, quantity_sent=qty)
            log_event(principal, 'transfert', f"Réassort proposé pour {secondary.name} ({len(lines)} produit(s) en stock faible)",
                      {'transfer_id': transfer.pk}, actor=user)
            created.append(transfer)
    if created:
        from .notify import restock_proposed
        transaction.on_commit(lambda: restock_proposed(created))
    return created


@transaction.atomic
def confirm_transfer(transfer, user, quantities=None):
    """Le gestionnaire confirme une proposition (quantités modifiables, 0 = retirer) : le stock part du principal."""
    transfer = StockTransfer.objects.select_for_update().get(pk=transfer.pk)
    if transfer.status != 'propose':
        raise ValidationError({'status': "Seule une proposition se confirme."})
    quantities = quantities or {}
    kept = 0
    for item in transfer.items.select_related('variant__product'):
        qty = int(quantities.get(str(item.pk), quantities.get(item.pk, item.quantity_sent)) or 0)
        if qty <= 0:
            item.delete()
            continue
        variant = ProductVariant.objects.select_for_update(of=('self',)).select_related('product').get(pk=item.variant_id)
        _ship_line(transfer, variant, qty, user)
        item.quantity_sent = qty
        item.save(update_fields=['quantity_sent'])
        kept += 1
    if not kept:
        raise ValidationError({'items': "Gardez au moins un produit, ou refusez la proposition."})
    transfer.status, transfer.sent_by, transfer.sent_at = 'envoye', user, timezone.now()
    transfer.save(update_fields=['status', 'sent_by', 'sent_at'])
    _log_sent(transfer)
    return transfer


# ─── Ventes terrain ────────────────────────────────────────────────────────

def distributor_of(variant):
    """Distributeur dont provient le produit vendu (le stock confié au commercial vient de lui)."""
    return variant.product.point_of_sale


def field_sales(scope_ids=None, vendor_ids=None, network_vendor_ids=()):
    """
    Ventes des commerciaux, en une liste homogène : aux PDV (SalePOS) et aux pushcarts (Sale → client pushcart).
    scope_ids : distributeurs visibles (None = tous) ; vendor_ids : commerciaux visibles (None = tous) ;
    network_vendor_ids : commerciaux du réseau, dont toutes les ventes comptent (quel que soit le produit vendu).
    """
    from django.db.models import Q
    pos_sales = SalePOS.objects.select_related('customer', 'vendor', 'product_variant__product__point_of_sale',
                                               'product_variant__format')
    cart_sales = Sale.objects.select_related('customer__merchant', 'vendor', 'product_variant__product__point_of_sale',
                                             'product_variant__format')
    if scope_ids is not None:
        visible = Q(product_variant__product__point_of_sale_id__in=scope_ids) | Q(vendor_id__in=list(network_vendor_ids))
        pos_sales = pos_sales.filter(visible)
        cart_sales = cart_sales.filter(visible)
    if vendor_ids is not None:
        pos_sales = pos_sales.filter(vendor_id__in=vendor_ids)
        cart_sales = cart_sales.filter(vendor_id__in=vendor_ids)

    def row(sale, kind, client_id, client_name, merchant_id, commune, client_coords=(None, None)):
        variant = sale.product_variant
        dist = distributor_of(variant)
        # Position de la vente (GPS du commercial) ; à défaut, celle du client
        lat, lng, geo = sale.latitude, sale.longitude, 'vente'
        if lat is None or lng is None:
            (lat, lng), geo = client_coords, 'client'
        return {
            'latitude': lat, 'longitude': lng, 'geo_source': geo if lat is not None and lng is not None else None,
            'id': f"{kind}-{sale.pk}", 'date': sale.created_at, 'kind': kind,
            'client_id': client_id, 'client_name': client_name, 'merchant_id': merchant_id, 'commune': commune,
            'commercial_id': sale.vendor_id, 'commercial': sale.vendor.full_name if sale.vendor_id else '',
            'product': variant.product.name + (f" {variant.format.name}" if getattr(variant.format, 'name', None) else ''),
            'thumbnail': variant_thumb(variant),
            'quantity': sale.quantity, 'amount': sale.total_amount,
            'distributor_id': dist.pk, 'distributor': dist.name, 'distributor_nature': dist.nature,
        }

    rows = [row(s, 'pdv', s.customer_id, s.customer.name, s.customer.merchant_id, s.customer.commune,
                (s.customer.latitude, s.customer.longitude)) for s in pos_sales]
    for s in cart_sales:
        merchant = s.customer.merchant
        coords = ((merchant.latitude, merchant.longitude) if merchant and merchant.latitude is not None
                  else (s.customer.latitude, s.customer.longitude))
        rows.append(row(s, 'pushcart', merchant.pk if merchant else None,
                        merchant.name if merchant else s.customer.full_name,
                        merchant.merchant_id if merchant else None,
                        merchant.commune if merchant else s.customer.base, coords))
    rows.sort(key=lambda r: r['date'], reverse=True)
    return rows


def summarize_by_client(rows):
    """Une ligne par PDV / pushcart : nombre de ventes, quantités, montant, commerciaux et distributeurs."""
    clients = {}
    for r in rows:
        key = (r['kind'], r['client_id'] or r['client_name'])
        c = clients.setdefault(key, {'kind': r['kind'], 'client_id': r['client_id'], 'client_name': r['client_name'],
                                     'merchant_id': r['merchant_id'], 'commune': r['commune'], 'sales': 0,
                                     'quantity': 0, 'amount': 0, 'commercials': set(), 'distributors': set(),
                                     'last_sale': r['date']})
        c['sales'] += 1
        c['quantity'] += r['quantity']
        c['amount'] += float(r['amount'])
        c['commercials'].add(r['commercial'])
        c['distributors'].add(r['distributor'])
        c['last_sale'] = max(c['last_sale'], r['date'])
    out = [{**c, 'commercials': sorted(filter(None, c['commercials'])), 'distributors': sorted(c['distributors'])}
           for c in clients.values()]
    return sorted(out, key=lambda c: c['amount'], reverse=True)


def sale_journal_hook(sale, kind):
    """Journal du marchand acheteur (PDV ou pushcart) à chaque vente terrain."""
    variant = sale.product_variant
    if kind == 'pdv':
        merchant = sale.customer
    else:
        merchant = sale.customer.merchant
    if merchant is None:
        return
    dist = distributor_of(variant)
    log_event(merchant, 'vente',
              f"Achat de {sale.quantity} × {variant.product.name} ({sale.total_amount} FCFA) via {dist.name}",
              {'sale': f"{kind}-{sale.pk}", 'distributor_id': dist.pk, 'vendor_id': sale.vendor_id})



# ─── Ventes des commerciaux : à qui ils peuvent vendre ─────────────────────

def reserved_buyer(activity):
    """
    Stock confié au commercial pour livrer la commande d'un point de vente ou d'un pushcart :
    il ne se vend qu'à ce client. Sinon (dotation libre, commande d'un distributeur) : None, vente libre.
    """
    order = getattr(activity, 'related_order', None) if activity else None
    buyer = order.buyer_pos if order else None
    return buyer if buyer is not None and buyer.nature == 'pdv' else None


def check_field_sale(vendor, activity, pos=None, purchase=None):
    """Contrôle d'une vente terrain (pos : boutique cliente ; purchase : client pushcart de l'app Commerce)."""
    if vendor is not None and vendor.status != 'actif':
        raise ValidationError({'vendor': "Ce commercial est désactivé : il ne peut plus enregistrer de ventes."})
    if activity is not None and vendor is not None and activity.vendor_id != vendor.id:
        raise ValidationError({'vendor_activity': "Ce stock n'est pas confié à ce commercial."})
    reserved = reserved_buyer(activity)
    if reserved is None:
        return
    if pos is not None and pos.pk == reserved.pk:
        return
    if purchase is not None:
        from .pushcarts import find_pushcart
        merchant = purchase.merchant or find_pushcart(purchase.phone)
        if merchant is not None and merchant.pk == reserved.pk:
            return
    raise ValidationError({'customer': (
        f"Ce stock sert à livrer la commande #{activity.related_order_id} de « {reserved.name} » : "
        f"il ne peut être vendu qu'à ce client.")})
