"""
Opérations du dépôt : tournées de livraison, remise des espèces, inventaire physique, achats au fabricant,
export comptable.

Livraisons
  - Une tournée regroupe des commandes du dépôt (en attente, confirmées, ou expédiées après un échec de livraison).
  - Départ : les commandes passent « expédiées ». À chaque arrêt, le livreur valide (nom de la personne qui reçoit,
    photo, position GPS ; la commande passe « livrée », la facture est émise) ou signale un échec (motif ; la commande
    reste expédiée et pourra repartir dans une autre tournée). La tournée se termine au dernier arrêt traité.

Remise des espèces
  - Espèces à remettre d'un commercial = ses encaissements en espèces réussis qui ne figurent dans aucune remise.
  - Le caissier compte et enregistre : attendu, compté, écart (manquant négatif, excédent positif).

Inventaire physique
  - Ouverture : chaque produit du dépôt avec son stock enregistré à cet instant. Saisie des quantités comptées.
  - Validation : l'écart compté − attendu est appliqué au stock actuel (les ventes faites pendant le comptage
    restent prises en compte), par un mouvement « ajustement ».

Achats au fabricant
  - Bon de commande numéroté (BC-2026-00001) : brouillon → envoyé → reçu en partie / reçu. Chaque réception fait
    entrer le stock et peut enregistrer le lot et sa date limite.

Export comptable (plan SYSCOHADA)
  - Journal des ventes (VT) : client 4111 au débit (TTC) ; ventes 7011 (HT) et TVA facturée 4431 au crédit.
    Les avoirs passent les mêmes écritures en sens inverse.
  - Journal des encaissements (EN) : caisse 571 (espèces) ou banque 521 (autres moyens) au débit ; client 4111 au crédit.
"""
import csv
import io
from decimal import Decimal

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from api.models import Order, ProductVariant, StockMovement

from ..models import (CashHandover, DeliveryRun, DeliveryStop, Invoice, InvoiceSequence, Payment, StockCount,
                      StockCountLine, StockLot, SupplierOrder, SupplierOrderLine)
from . import orders as orders_service
from .events import log_event

ACCOUNTS = {'client': '4111', 'ventes': '7011', 'tva': '4431', 'caisse': '571', 'banque': '521'}


def _num(v):
    return float(v or 0)


# ─── Livraisons ──────────────────────────────────────────────────────────────

def deliverable_orders(distributor):
    """Commandes du dépôt qui peuvent partir en tournée."""
    busy = DeliveryStop.objects.filter(status='a_livrer', run__status__in=('planifiee', 'en_cours'), order__isnull=False) \
        .values('order_id')
    # Pas les chargements de camion, ni les commandes confiées à un commercial (il les livre en les vendant)
    return (Order.objects.filter(point_of_sale=distributor, status__in=('pending', 'confirmed', 'shipped'), kind='commande')
            .exclude(approval_status__in=('a_valider', 'refusee'))
            .exclude(pk__in=busy).exclude(items__quantity_affecte__gt=0).exclude(vendor_activities__isnull=False).distinct()
            .select_related('buyer_pos').order_by('date', 'id'))


def deliverable_transfers(distributor):
    """Transferts envoyés par le principal vers ses secondaires, pas encore en tournée (hors commandes, livrées comme telles)."""
    from api.models import StockTransfer
    busy = DeliveryStop.objects.filter(status='a_livrer', run__status__in=('planifiee', 'en_cours'), transfer__isnull=False) \
        .values('transfer_id')
    return (StockTransfer.objects.filter(source=distributor, status='envoye', order__isnull=True).exclude(pk__in=busy)
            .select_related('destination').prefetch_related('items__variant').order_by('sent_at'))


def deliverable_purchases(distributor):
    """Achats envoyés au fabricant (ou reçus en partie) à faire enlever et livrer au dépôt, pas encore en tournée."""
    busy = DeliveryStop.objects.filter(status='a_livrer', run__status__in=('planifiee', 'en_cours'), purchase__isnull=False) \
        .values('purchase_id')
    return (SupplierOrder.objects.filter(distributor=distributor, status__in=('envoyee', 'partielle')).exclude(pk__in=busy)
            .select_related('supplier').prefetch_related('lines').order_by('expected_date', 'created_at'))


def active_stop(**ref):
    """Arrêt de tournée en cours qui livre ce transfert ou cet achat (None s'il n'est confié à personne)."""
    return (DeliveryStop.objects.filter(status='a_livrer', run__status__in=('planifiee', 'en_cours'), **ref)
            .select_related('run').first())


def drop_pending_stops(reason, **ref):
    """Mouvement annulé : ses arrêts encore à livrer sortent des tournées (en échec, motif tracé)."""
    for stop in DeliveryStop.objects.filter(status='a_livrer', **ref).select_related('run'):
        stop.status, stop.failure_reason, stop.delivered_at = 'echec', reason[:200], timezone.now()
        stop.save(update_fields=['status', 'failure_reason', 'delivered_at'])
        _close_if_done(stop.run)


def drivers_for(distributor):
    """Vendeurs-livreurs actifs à qui confier une tournée de ce dépôt : ceux du dépôt et ceux de son établissement."""
    from django.db.models import Q
    from api.models import MobileVendor
    q = Q(point_of_sale=distributor) | Q(distributors=distributor)
    if distributor.establishment_id:
        q |= Q(point_of_sale__establishment_id=distributor.establishment_id)
    return MobileVendor.objects.filter(q, status='actif').distinct()


@transaction.atomic
def create_run(distributor, day, order_ids, user, driver=None, vehicle='', note='', driver_name='', transfer_ids=(),
               fleet_vehicle=None, purchase_ids=()):
    """
    Tournée d'un dépôt, confiée à un vendeur-livreur : achats à enlever chez le fabricant, transferts vers d'autres
    dépôts, commandes des clients. Tout mouvement de stock entre deux lieux passe par une livraison prouvée.
    """
    order_ids, transfer_ids, purchase_ids = list(order_ids or []), list(transfer_ids or []), list(purchase_ids or [])
    if not order_ids and not transfer_ids and not purchase_ids:
        raise ValidationError({'orders': 'Choisissez au moins une commande, un transfert ou un achat à livrer.'})
    purchases = {p.pk: p for p in deliverable_purchases(distributor).filter(pk__in=purchase_ids)}
    missing = [i for i in purchase_ids if int(i) not in purchases]
    if missing:
        raise ValidationError({'purchases': f"Achat(s) impossible(s) à livrer dans cette tournée : {', '.join(map(str, missing))}."})
    allowed = {o.pk: o for o in deliverable_orders(distributor).filter(pk__in=order_ids)}
    missing = [i for i in order_ids if int(i) not in allowed]
    if missing:
        raise ValidationError({'orders': f"Commande(s) impossible(s) à livrer dans cette tournée : {', '.join(map(str, missing))}."})
    transfers = {t.pk: t for t in deliverable_transfers(distributor).filter(pk__in=transfer_ids)}
    missing = [i for i in transfer_ids if int(i) not in transfers]
    if missing:
        raise ValidationError({'transfers': f"Transfert(s) impossible(s) à livrer dans cette tournée : {', '.join(map(str, missing))}."})
    if driver is not None and not drivers_for(distributor).filter(pk=driver.pk).exists():
        raise ValidationError({'driver': "Ce vendeur-livreur ne livre pas pour ce dépôt."})
    name = driver_name or (f"{driver.first_name} {driver.last_name}".strip() if driver else '')
    # Le véhicule choisi, sinon celui du vendeur-livreur : le chargement doit y tenir
    from . import fleet
    fleet_vehicle = fleet_vehicle or getattr(driver, 'fleet_vehicle', None)
    if fleet_vehicle is not None and fleet_vehicle.depot_id != distributor.pk:
        raise ValidationError({'vehicle': "Ce véhicule n'appartient pas à ce dépôt."})
    fleet.check(fleet_vehicle, fleet.add(fleet.order_lines_of(allowed.values()), fleet.transfer_lines_of(transfers.values()),
                                         fleet.purchase_lines_of(purchases.values())), name)
    run = DeliveryRun.objects.create(distributor=distributor, date=day, driver=driver,
                                     vehicle=(vehicle or (fleet_vehicle.name if fleet_vehicle else ''))[:60], note=note[:300],
                                     driver_name=name[:120], created_by=user, fleet_vehicle=fleet_vehicle)
    seq = 0
    for pid in purchase_ids:  # d'abord l'enlèvement chez le fabricant, livré au dépôt
        seq += 1
        DeliveryStop.objects.create(run=run, purchase=purchases[int(pid)], sequence=seq)
    for tid in transfer_ids:  # les secondaires d'abord : ils réapprovisionnent leurs commerciaux
        seq += 1
        DeliveryStop.objects.create(run=run, transfer=transfers[int(tid)], sequence=seq)
    for oid in order_ids:
        seq += 1
        DeliveryStop.objects.create(run=run, order=allowed[int(oid)], sequence=seq)
    if driver is not None:
        from .notify import run_assigned
        transaction.on_commit(lambda: run_assigned(run))
    return run


@transaction.atomic
def start_run(run, user):
    run = DeliveryRun.objects.select_for_update().get(pk=run.pk)
    if run.status != 'planifiee':
        raise ValidationError({'status': 'Cette tournée est déjà partie.'})
    for stop in run.stops.filter(status='a_livrer', order__isnull=False).select_related('order'):
        if stop.order.status in ('pending', 'confirmed'):
            orders_service.set_status(stop.order, 'shipped', user)
    run.status, run.started_at = 'en_cours', timezone.now()
    run.save(update_fields=['status', 'started_at'])
    return run


def _close_if_done(run):
    if not run.stops.filter(status='a_livrer').exists():
        run.status, run.finished_at = 'terminee', timezone.now()
        run.save(update_fields=['status', 'finished_at'])


@transaction.atomic
def deliver_stop(stop, user, recipient_name='', latitude=None, longitude=None, photo=None, received=None, receipts=None):
    """
    Livraison prouvée et réception confirmée (nom de la personne qui reçoit, photo, GPS, quantités reçues) : la commande
    passe « livrée », le transfert est reçu par le dépôt destinataire, l'achat entre au stock du dépôt. Le stock du
    destinataire monte à ce moment-là. `received` : {ligne: quantité} ; `receipts` (achat) : avec lot et date limite.
    """
    stop = DeliveryStop.objects.select_for_update(of=('self',)).select_related('run', 'order', 'transfer', 'purchase').get(pk=stop.pk)
    if stop.status != 'a_livrer':
        raise ValidationError({'status': 'Cet arrêt est déjà traité.'})
    if stop.run.status == 'planifiee':
        start_run(stop.run, user)
        stop.refresh_from_db()
    if not (recipient_name or '').strip():
        raise ValidationError({'recipient_name': 'Indiquez le nom de la personne qui reçoit.'})
    if stop.purchase_id:
        po = stop.purchase
        if receipts is None:  # sans précision : tout ce qui restait à recevoir
            remaining = {line.pk: line.quantity - line.received for line in po.lines.all()}
            receipts = [{'line': pk, 'quantity': (received or {}).get(str(pk), (received or {}).get(pk, left))}
                        for pk, left in remaining.items()]
        receive_purchase(po, receipts, user, via_delivery=True)
    elif stop.transfer_id:
        from .network import receive_transfer
        if stop.transfer.status == 'envoye':
            receive_transfer(stop.transfer, received or {}, user, note=f"Livré par la tournée #{stop.run_id}",
                             via_delivery=True)
    elif stop.order.status != 'delivered':
        orders_service.set_status(stop.order, 'delivered', user, received=received or {})
    stop.status, stop.delivered_at = 'livree', timezone.now()
    stop.recipient_name, stop.latitude, stop.longitude = recipient_name.strip()[:120], latitude, longitude
    if photo:
        stop.photo = photo
    stop.save()
    _close_if_done(stop.run)
    return stop


@transaction.atomic
def fail_stop(stop, user, reason):
    stop = DeliveryStop.objects.select_for_update().select_related('run').get(pk=stop.pk)
    if stop.status != 'a_livrer':
        raise ValidationError({'status': 'Cet arrêt est déjà traité.'})
    if not (reason or '').strip():
        raise ValidationError({'reason': "Indiquez le motif de l'échec."})
    stop.status, stop.failure_reason, stop.delivered_at = 'echec', reason.strip()[:200], timezone.now()
    stop.save()
    _close_if_done(stop.run)
    return stop


STOP_RELATED = ('order', 'order__buyer_pos', 'transfer', 'transfer__destination', 'transfer__source',
                'purchase', 'purchase__supplier', 'purchase__distributor')


def _stop_value(s):
    if s.order_id:
        return s.order.total or 0
    if s.purchase_id:
        return sum(line.unit_cost * (line.quantity - line.received) for line in s.purchase.lines.all())
    return sum((i.variant.price or 0) * i.quantity_sent for i in s.transfer.items.all())


def run_data(run, detail=False):
    stops = list(run.stops.select_related(*STOP_RELATED).prefetch_related('transfer__items__variant'))
    data = {
        'id': run.id, 'date': run.date, 'status': run.status, 'status_label': run.get_status_display(),
        'distributor': {'id': run.distributor_id, 'name': run.distributor.name},
        'driver': run.driver_id, 'driver_name': run.driver_name, 'vehicle': run.vehicle,
        'note': run.note, 'stops_total': len(stops), 'stops_done': sum(s.status == 'livree' for s in stops),
        'stops_failed': sum(s.status == 'echec' for s in stops),
        'transfers': sum(1 for s in stops if s.transfer_id),
        'purchases': sum(1 for s in stops if s.purchase_id),
        'amount': _num(sum(_stop_value(s) for s in stops)),
        'started_at': run.started_at, 'finished_at': run.finished_at,
    }
    data['fleet_vehicle'] = run.fleet_vehicle_id
    if detail:
        data['stops'] = [stop_data(s) for s in stops]
        if run.fleet_vehicle_id:  # remplissage du véhicule pour ce qui reste à livrer
            from . import fleet
            data['load'] = fleet.report(run.fleet_vehicle, fleet.run_lines(run))
    return data


def stop_data(s, request=None):
    """
    Un arrêt : le lieu où livrer (boutique, dépôt destinataire), où enlever la marchandise (`pickup` : dépôt qui
    envoie, fabricant pour un achat) et ce qu'on apporte. Chaque ligne a son `id`, clé des quantités reçues.
    """
    pickup = None
    if s.purchase_id:
        po = s.purchase
        place = po.distributor
        kind, ref, ref_status = 'achat', po.number, po.status
        sup = po.supplier
        pickup = {'name': sup.name, 'phone': getattr(sup, 'phone', '') or '', 'address': getattr(sup, 'address', '') or ''}
        items = [{'id': line.id, 'name': f"{line.variant.product.name} {getattr(line.variant.format, 'name', '') or ''}".strip(),
                  'quantity': line.quantity - line.received}
                 for line in po.lines.select_related('variant__product', 'variant__format') if line.quantity > line.received]
    elif s.transfer_id:
        t = s.transfer
        place = t.destination
        kind, ref, ref_status = 'transfert', t.id, t.status
        pickup = {'name': t.source.name, 'phone': t.source.phone or '', 'address': t.source.address or ''}
        items = [{'id': i.id, 'name': f"{i.variant.product.name} {getattr(i.variant.format, 'name', '') or ''}".strip(),
                  'quantity': i.quantity_sent} for i in t.items.select_related('variant__product', 'variant__format')]
    else:
        o = s.order
        place = o.buyer_pos
        kind, ref, ref_status = 'commande', o.id, o.status
        items = [{'id': i.id, 'name': i.name, 'quantity': i.quantity} for i in o.items.all()]
    return {
        'id': s.id, 'sequence': s.sequence, 'status': s.status, 'status_label': s.get_status_display(),
        'kind': kind, 'kind_label': {'achat': 'Achat au fabricant', 'transfert': 'Transfert entre dépôts'}.get(kind, 'Commande client'),
        'order': s.order_id, 'transfer': s.transfer_id, 'purchase': s.purchase_id, 'reference': ref, 'pickup': pickup,
        'order_status': ref_status, 'total': _num(_stop_value(s)),
        'shop': {'id': place.id, 'name': place.name, 'owner': place.owner, 'phone': place.phone, 'commune': place.commune,
                 'quartier': place.quartier, 'address': place.address, 'latitude': place.latitude,
                 'longitude': place.longitude} if place else None,
        'items': items,
        'recipient_name': s.recipient_name, 'delivered_at': s.delivered_at, 'failure_reason': s.failure_reason,
        'photo': (request.build_absolute_uri(s.photo.url) if request else s.photo.url) if s.photo else None,
        'latitude': s.latitude, 'longitude': s.longitude,
    }


# ─── Remise des espèces ──────────────────────────────────────────────────────

def pending_cash(vendor):
    if not vendor.user_id:
        return Payment.objects.none()
    return (Payment.objects.filter(method='especes', status='success', created_by_id=vendor.user_id, handovers__isnull=True)
            .select_related('order', 'order__buyer_pos').order_by('created_at'))


@transaction.atomic
def record_handover(vendor, counted, user, note=''):
    payments = list(pending_cash(vendor).select_for_update(of=('self',)))
    if not payments:
        raise ValidationError({'payments': "Ce commercial n'a pas d'espèces à remettre."})
    try:
        counted = Decimal(str(counted))
    except Exception:
        raise ValidationError({'amount_counted': 'Montant compté invalide.'})
    if counted < 0:
        raise ValidationError({'amount_counted': 'Montant compté invalide.'})
    expected = sum((p.amount for p in payments), Decimal('0'))
    h = CashHandover.objects.create(vendor=vendor, amount_expected=expected, amount_counted=counted,
                                    note=(note or '')[:300], received_by=user)
    h.payments.set(payments)
    if vendor.point_of_sale_id:
        gap = counted - expected
        log_event(vendor.point_of_sale, 'paiement',
                  f"Remise d'espèces de {vendor.first_name} {vendor.last_name} : {counted:,.0f} FCFA".replace(',', ' ')
                  + (f" (écart {gap:+,.0f})".replace(',', ' ') if gap else ''), {'handover_id': h.pk})
    return h


def handover_data(h):
    return {'id': h.id, 'vendor': {'id': h.vendor_id, 'name': f"{h.vendor.first_name} {h.vendor.last_name}".strip()},
            'amount_expected': _num(h.amount_expected), 'amount_counted': _num(h.amount_counted), 'gap': _num(h.gap),
            'payments': h.payments.count(), 'note': h.note, 'received_at': h.received_at,
            'received_by': h.received_by.get_full_name() or h.received_by.username if h.received_by_id else None}


# ─── Inventaire physique ─────────────────────────────────────────────────────

def distributor_variants(distributor):
    return (ProductVariant.objects.filter(product__point_of_sale=distributor)
            .select_related('product', 'format').order_by('product__name', 'id'))


@transaction.atomic
def open_count(distributor, user, note=''):
    if StockCount.objects.filter(distributor=distributor, status='en_cours').exists():
        raise ValidationError({'count': 'Un inventaire est déjà en cours pour ce dépôt.'})
    count = StockCount.objects.create(distributor=distributor, note=(note or '')[:300], created_by=user)
    # Attendu = ce qui est physiquement au dépôt : disponible + réservé par des commandes pas encore parties
    StockCountLine.objects.bulk_create([StockCountLine(count=count, variant=v, expected=v.current_stock + v.reserved_stock)
                                        for v in distributor_variants(distributor)])
    return count


def save_counted(count, values):
    """values : {ligne: quantité comptée ou null}."""
    if count.status != 'en_cours':
        raise ValidationError({'count': 'Cet inventaire est clos.'})
    lines = {line.pk: line for line in count.lines.all()}
    for key, value in (values or {}).items():
        line = lines.get(int(key))
        if line is None:
            continue
        if value in (None, ''):
            line.counted = None
        else:
            try:
                line.counted = int(value)
            except (TypeError, ValueError):
                raise ValidationError({'counted': 'Quantité comptée invalide.'})
            if line.counted < 0:
                raise ValidationError({'counted': 'Quantité comptée invalide.'})
        line.save(update_fields=['counted'])
    return count


@transaction.atomic
def validate_count(count, user):
    count = StockCount.objects.select_for_update().get(pk=count.pk)
    if count.status != 'en_cours':
        raise ValidationError({'count': 'Cet inventaire est clos.'})
    lines = list(count.lines.filter(counted__isnull=False).select_related('variant', 'variant__product'))
    if not lines:
        raise ValidationError({'count': 'Aucune quantité comptée.'})
    for line in lines:
        delta = line.counted - line.expected
        line.adjusted = delta
        line.save(update_fields=['adjusted'])
        if delta:
            variant = ProductVariant.objects.select_for_update().get(pk=line.variant_id)
            StockMovement.objects.create(product_variant=variant, type='ajustement',
                                         quantity=max(0, variant.current_stock + delta), user=user, stock_count=count,  # l'écart porte sur le disponible
                                         reason=f"Inventaire #{count.pk} : écart {delta:+d}")
    count.status, count.validated_by, count.validated_at = 'valide', user, timezone.now()
    count.save(update_fields=['status', 'validated_by', 'validated_at'])
    return count


def count_data(count, detail=False):
    lines = list(count.lines.select_related('variant', 'variant__product', 'variant__format'))
    def gap(line):
        return line.adjusted if line.adjusted is not None else (line.counted - line.expected if line.counted is not None else None)
    gaps = [(line, gap(line)) for line in lines if gap(line)]
    data = {
        'id': count.id, 'status': count.status, 'status_label': count.get_status_display(), 'note': count.note,
        'distributor': {'id': count.distributor_id, 'name': count.distributor.name},
        'created_at': count.created_at, 'validated_at': count.validated_at,
        'lines_total': len(lines), 'lines_counted': sum(line.counted is not None for line in lines),
        'lines_with_gap': len(gaps),
        'gap_value': _num(sum(g * (line.variant.price or 0) for line, g in gaps)),
        'shortage_value': _num(sum(-g * (line.variant.price or 0) for line, g in gaps if g < 0)),
    }
    if detail:
        data['lines'] = [{'id': line.id, 'variant': line.variant_id, 'product': line.variant.product.name,
                          'format': getattr(line.variant.format, 'name', ''), 'sku': line.variant.product.sku,
                          'price': _num(line.variant.price), 'expected': line.expected, 'counted': line.counted,
                          'gap': gap(line)} for line in lines]
    return data


# ─── Achats au fabricant ─────────────────────────────────────────────────────

def _purchase_number(distributor, day):
    seq, _ = InvoiceSequence.objects.select_for_update().get_or_create(seller=distributor, year=day.year, kind='achat')
    seq.last += 1
    seq.save(update_fields=['last'])
    return f"BC-{day.year}-{seq.last:05d}"


def _parse_lines(distributor, lines):
    variants = {v.pk: v for v in distributor_variants(distributor)}
    parsed = []
    for line in lines or []:
        try:
            variant, qty = variants.get(int(line.get('variant'))), int(line.get('quantity'))
            cost = Decimal(str(line.get('unit_cost') or 0))
        except (TypeError, ValueError, ArithmeticError):
            raise ValidationError({'lines': 'Ligne invalide.'})
        if variant is None:
            raise ValidationError({'lines': "Produit inconnu dans ce dépôt."})
        if qty <= 0 or cost < 0:
            raise ValidationError({'lines': 'Quantité et prix d’achat positifs.'})
        parsed.append((variant, qty, cost))
    if not parsed:
        raise ValidationError({'lines': 'Ajoutez au moins un produit.'})
    return parsed


@transaction.atomic
def create_purchase(distributor, supplier, lines, user, expected_date=None, note=''):
    parsed = _parse_lines(distributor, lines)
    po = SupplierOrder.objects.create(distributor=distributor, supplier=supplier, expected_date=expected_date,
                                      number=_purchase_number(distributor, timezone.localdate()),
                                      note=(note or '')[:300], created_by=user)
    SupplierOrderLine.objects.bulk_create([SupplierOrderLine(order=po, variant=v, quantity=q, unit_cost=c) for v, q, c in parsed])
    return po


@transaction.atomic
def update_purchase(po, data):
    if po.status != 'brouillon':
        raise ValidationError({'status': 'Seul un brouillon se modifie.'})
    if 'lines' in data:
        parsed = _parse_lines(po.distributor, data['lines'])
        po.lines.all().delete()
        SupplierOrderLine.objects.bulk_create([SupplierOrderLine(order=po, variant=v, quantity=q, unit_cost=c) for v, q, c in parsed])
    if 'note' in data:
        po.note = (data['note'] or '')[:300]
    if 'expected_date' in data:
        po.expected_date = data['expected_date'] or None
    po.save()
    return po


def send_purchase(po):
    if po.status != 'brouillon':
        raise ValidationError({'status': 'Ce bon de commande est déjà envoyé.'})
    po.status, po.sent_at = 'envoyee', timezone.now()
    po.save(update_fields=['status', 'sent_at'])
    return po


def cancel_purchase(po):
    if po.status not in ('brouillon', 'envoyee'):
        raise ValidationError({'status': 'Une commande déjà reçue (même en partie) ne s’annule pas.'})
    po.status = 'annulee'
    po.save(update_fields=['status'])
    drop_pending_stops("Achat annulé", purchase=po)
    return po


@transaction.atomic
def receive_purchase(po, receipts, user, via_delivery=False):
    """
    receipts : [{line, quantity, lot_number?, expiry_date?}]. Un achat entre au stock par sa livraison : appelé depuis
    la livraison d'une tournée (`via_delivery`), ou par le dépôt qui confirme la réception d'un achat déjà confié.
    """
    po = SupplierOrder.objects.select_for_update().get(pk=po.pk)
    if po.status not in ('envoyee', 'partielle'):
        raise ValidationError({'status': "Envoyez le bon de commande avant d'enregistrer une réception."})
    if not via_delivery:
        stop = active_stop(purchase=po)
        if stop is None:
            raise ValidationError({'delivery': "Confiez d'abord cet achat à un livreur ou à un commercial (Livraisons › "
                                               "Nouvelle tournée) : la réception se confirme à sa livraison."})
        deliver_stop(stop, user, recipient_name=user.get_full_name() or user.username, receipts=receipts)
        return SupplierOrder.objects.get(pk=po.pk)
    lines = {line.pk: line for line in po.lines.select_related('variant')}
    done = 0
    for r in receipts or []:
        try:
            line, qty = lines.get(int(r.get('line'))), int(r.get('quantity') or 0)
        except (TypeError, ValueError):
            raise ValidationError({'receipts': 'Réception invalide.'})
        if line is None or qty <= 0:
            continue
        if qty > line.quantity - line.received:
            raise ValidationError({'receipts': f"{line.variant.product.name} : {line.quantity - line.received} au plus restent à recevoir."})
        line.received += qty
        line.save(update_fields=['received'])
        StockMovement.objects.create(product_variant=line.variant, type='entree', quantity=qty, user=user, supplier_order=po,
                                     reason=f"Réception {po.number} ({po.supplier.name})")
        if (r.get('lot_number') or '').strip() and r.get('expiry_date'):
            StockLot.objects.create(variant=line.variant, lot_number=r['lot_number'].strip()[:60], expiry_date=r['expiry_date'],
                                    quantity=qty, received_at=timezone.localdate(), note=po.number, created_by=user)
        done += qty
    if not done:
        raise ValidationError({'receipts': 'Indiquez au moins une quantité reçue.'})
    po.status = 'recue' if all(line.received >= line.quantity for line in lines.values()) else 'partielle'
    po.save(update_fields=['status'])
    return po


def delivery_of(stops):
    """Dernière livraison d'un transfert ou d'un achat : à qui il est confié et où elle en est (None : à confier)."""
    stop = max(stops, key=lambda s: s.id, default=None)
    if stop is None:
        return None
    return {'run': stop.run_id, 'stop': stop.id, 'status': stop.status, 'status_label': stop.get_status_display(),
            'run_status': stop.run.status, 'driver': stop.run.driver_name, 'date': stop.run.date,
            'recipient_name': stop.recipient_name, 'delivered_at': stop.delivered_at}


def purchase_data(po, detail=False):
    lines = list(po.lines.select_related('variant', 'variant__product', 'variant__format'))
    data = {
        'id': po.id, 'number': po.number, 'status': po.status, 'status_label': po.get_status_display(),
        'distributor': {'id': po.distributor_id, 'name': po.distributor.name},
        'supplier': {'id': po.supplier_id, 'name': po.supplier.name},
        'expected_date': po.expected_date, 'note': po.note, 'created_at': po.created_at, 'sent_at': po.sent_at,
        'amount': _num(sum(line.quantity * line.unit_cost for line in lines)),
        'quantity': sum(line.quantity for line in lines), 'received': sum(line.received for line in lines),
        'delivery': delivery_of(list(po.delivery_stops.select_related('run'))),
    }
    # À confier à un livreur : envoyé au fabricant, reste à recevoir, pas de livraison en cours
    data['to_assign'] = po.status in ('envoyee', 'partielle') and not (
        data['delivery'] and data['delivery']['status'] == 'a_livrer' and data['delivery']['run_status'] != 'terminee')
    if detail:
        data['lines'] = [{'id': line.id, 'variant': line.variant_id, 'product': line.variant.product.name,
                          'format': getattr(line.variant.format, 'name', ''), 'quantity': line.quantity,
                          'unit_cost': _num(line.unit_cost), 'received': line.received,
                          'remaining': line.quantity - line.received} for line in lines]
    return data


def suggested_purchase(distributor, cover=21):
    """Quantités à commander pour tenir `cover` jours au rythme des ventes des 30 derniers jours."""
    from .products import stock_cover
    rows = []
    for r in stock_cover([distributor.pk]):
        need = round(r['per_day'] * cover - r['stock'])
        if r['per_day'] > 0 and need > 0:
            rows.append({**r, 'suggested': need})
    return rows


# ─── Export comptable ────────────────────────────────────────────────────────

def accounting_entries(sellers, start, end):
    """Écritures (dict) des journaux ventes et encaissements, dans l'ordre des dates."""
    rows = []
    invoices = (Invoice.objects.filter(seller__in=sellers, issued_at__gte=start, issued_at__lte=end)
                .order_by('issued_at', 'id'))
    for inv in invoices:
        client = inv.buyer_snapshot.get('merchant_id') or f"CLI{inv.buyer_id or ''}"
        label = f"{inv.get_kind_display()} {inv.number} {inv.buyer_snapshot.get('name', '')}".strip()[:60]
        sign = 1 if inv.kind == 'facture' else -1
        entries = [(ACCOUNTS['client'], client, inv.total_ttc * sign), (ACCOUNTS['ventes'], '', -inv.total_ht * sign)]
        if inv.total_vat:
            entries.append((ACCOUNTS['tva'], '', -inv.total_vat * sign))
        for account, aux, amount in entries:
            rows.append({'journal': 'VT', 'date': inv.issued_at, 'piece': inv.number, 'account': account, 'aux': aux,
                         'label': label, 'debit': amount if amount > 0 else Decimal('0'),
                         'credit': -amount if amount < 0 else Decimal('0'), 'due_date': inv.due_date})
    payments = (Payment.objects.filter(order__point_of_sale__in=sellers, status='success', paid_at__date__gte=start,
                                       paid_at__date__lte=end).select_related('order__buyer_pos').order_by('paid_at', 'id'))
    for p in payments:
        shop = p.order.buyer_pos
        client = (shop.merchant_id if shop else '') or f"CLI{shop.pk if shop else ''}"
        label = f"Encaissement {p.get_method_display()} cde #{p.order_id} {shop.name if shop else ''}".strip()[:60]
        day = timezone.localtime(p.paid_at).date()
        bank = ACCOUNTS['caisse'] if p.method == 'especes' else ACCOUNTS['banque']
        rows.append({'journal': 'EN', 'date': day, 'piece': p.reference, 'account': bank, 'aux': '', 'label': label,
                     'debit': p.amount, 'credit': Decimal('0'), 'due_date': None})
        rows.append({'journal': 'EN', 'date': day, 'piece': p.reference, 'account': ACCOUNTS['client'], 'aux': client,
                     'label': label, 'debit': Decimal('0'), 'credit': p.amount, 'due_date': None})
    rows.sort(key=lambda r: (r['journal'] != 'VT', r['date']))
    return rows


def accounting_csv(rows):
    """CSV séparé par des points-virgules (Excel français, Sage, Ciel, Perfecto…)."""
    out = io.StringIO()
    out.write('﻿')
    w = csv.writer(out, delimiter=';')
    w.writerow(['Journal', 'Date', 'N° pièce', 'Compte', 'Compte tiers', 'Libellé', 'Débit', 'Crédit', 'Échéance'])
    for r in rows:
        w.writerow([r['journal'], r['date'].strftime('%d/%m/%Y'), r['piece'], r['account'], r['aux'], r['label'],
                    f"{r['debit']:.2f}".replace('.', ','), f"{r['credit']:.2f}".replace('.', ','),
                    r['due_date'].strftime('%d/%m/%Y') if r['due_date'] else ''])
    return out.getvalue()


def accounting_totals(rows):
    out = {}
    for r in rows:
        t = out.setdefault(r['journal'], {'debit': Decimal('0'), 'credit': Decimal('0'), 'lines': 0})
        t['debit'] += r['debit']
        t['credit'] += r['credit']
        t['lines'] += 1
    return {k: {'debit': _num(v['debit']), 'credit': _num(v['credit']), 'lines': v['lines']} for k, v in out.items()}

