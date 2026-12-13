"""
Facturation : factures émises à la livraison, avoirs à l'acceptation d'un retour.

  - Numérotation continue par vendeur, année et type : FAC-2026-00001, AV-2026-00001 (préfixes réglables).
  - Une facture est figée à l'émission : parties, lignes et montants sont copiés et ne changent plus.
  - TVA : selon le profil de facturation du vendeur. Prix du catalogue TTC par défaut (ce que le client paie) :
    HT = TTC / (1 + taux). Vendeur non assujetti ou sans profil : « TVA non applicable ».
"""
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.utils import timezone

from ..models import BillingProfile, Invoice, InvoiceSequence

CENT = Decimal('0.01')


def profile_of(pos):
    return BillingProfile.objects.filter(point_of_sale=pos).first()


def party(pos):
    """Identité figée d'une partie (vendeur ou client) au moment de la facture."""
    if pos is None:
        return {}
    p = profile_of(pos)
    return {
        'name': (p.legal_name if p and p.legal_name else pos.name), 'trade_name': pos.name,
        'merchant_id': pos.merchant_id, 'address': (p.address if p and p.address else
                                                    ', '.join(filter(None, [pos.address, pos.quartier, pos.commune]))),
        'phone': (p.phone if p and p.phone else pos.phone) or '', 'email': (p.email if p and p.email else pos.email) or '',
        'ncc': p.ncc if p else '', 'rccm': p.rccm if p else '', 'tax_regime': p.tax_regime if p else '',
    }


def next_number(seller, kind, day):
    p = profile_of(seller)
    prefix = (p.credit_prefix if kind == 'avoir' else p.invoice_prefix) if p else ('AV' if kind == 'avoir' else 'FAC')
    seq, _ = InvoiceSequence.objects.select_for_update().get_or_create(seller=seller, year=day.year, kind=kind)
    seq.last += 1
    seq.save(update_fields=['last'])
    return f"{prefix}-{day.year}-{seq.last:05d}"


def amounts(total, seller):
    """(taux, HT, TVA, TTC) à partir du montant payé par le client."""
    p = profile_of(seller)
    total = Decimal(total or 0)
    if not p or not p.vat_registered or not p.vat_rate:
        return Decimal('0'), total, Decimal('0'), total
    rate = p.vat_rate
    if p.prices_include_vat:
        ht = (total / (1 + rate / 100)).quantize(CENT, ROUND_HALF_UP)
        return rate, ht, total - ht, total
    vat = (total * rate / 100).quantize(CENT, ROUND_HALF_UP)
    return rate, total, vat, total + vat


@transaction.atomic
def issue_for_order(order, user=None):
    """Facture d'une commande livrée (une seule par commande : la renvoie si elle existe déjà)."""
    existing = order.invoices.filter(kind='facture').first()
    if existing:
        return existing
    seller = order.point_of_sale
    day = timezone.localdate()
    lines = [{'name': i.name, 'quantity': i.quantity_received if i.quantity_received is not None else i.quantity,
              'unit_price': str(i.price), 'total': str((i.price or 0) * (i.quantity_received if i.quantity_received is not None else i.quantity))}
             for i in order.items.all()]
    if not lines and order.total:  # commande ancienne saisie sans détail des produits
        lines = [{'name': f"Marchandises — commande n° {order.pk}", 'quantity': 1, 'unit_price': str(order.total),
                  'total': str(order.total)}]
    total = sum(Decimal(line['total']) for line in lines)
    rate, ht, vat, ttc = amounts(total, seller)
    p = profile_of(seller)
    return Invoice.objects.create(
        kind='facture', number=next_number(seller, 'facture', day), seller=seller, buyer=order.buyer_pos, order=order,
        issued_at=day, due_date=day + timedelta(days=p.payment_terms_days) if p else day,
        seller_snapshot=party(seller), buyer_snapshot=party(order.buyer_pos), lines=lines,
        vat_rate=rate, total_ht=ht, total_vat=vat, total_ttc=ttc, created_by=user)


@transaction.atomic
def issue_credit_note(ret, user=None):
    """Avoir d'un retour accepté, rattaché à la facture de la commande (la crée au besoin)."""
    existing = Invoice.objects.filter(return_request=ret).first()
    if existing:
        return existing
    order = ret.order
    invoice = issue_for_order(order, user)
    seller = order.point_of_sale
    day = timezone.localdate()
    amount = Decimal(ret.credit_amount or 0)
    rate, ht, vat, ttc = amounts(amount, seller)
    return Invoice.objects.create(
        kind='avoir', number=next_number(seller, 'avoir', day), seller=seller, buyer=order.buyer_pos, order=order,
        related=invoice, return_request=ret, issued_at=day, due_date=day,
        seller_snapshot=party(seller), buyer_snapshot=party(order.buyer_pos),
        lines=[{'name': f"Retour : {ret.item.name} ({ret.get_reason_display()})", 'quantity': ret.quantity,
                'unit_price': str(ret.item.price), 'total': str(amount)}],
        vat_rate=rate, total_ht=ht, total_vat=vat, total_ttc=ttc, created_by=user)


def invoice_data(inv):
    return {
        'id': inv.id, 'kind': inv.kind, 'kind_label': inv.get_kind_display(), 'number': inv.number,
        'issued_at': inv.issued_at, 'due_date': inv.due_date, 'order': inv.order_id,
        'related': inv.related.number if inv.related_id else None,
        'seller': inv.seller_snapshot, 'buyer': inv.buyer_snapshot, 'lines': inv.lines,
        'vat_rate': float(inv.vat_rate), 'total_ht': float(inv.total_ht), 'total_vat': float(inv.total_vat),
        'total_ttc': float(inv.total_ttc), 'footer': profile_of(inv.seller).footer if profile_of(inv.seller) else '',
        'vat_applicable': inv.vat_rate > 0,
    }
