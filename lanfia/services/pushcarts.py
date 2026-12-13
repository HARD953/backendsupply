"""
Pushcarts (commerce ambulant) dans le Merchant Graph.

Un pushcart est un PointOfSale de type 'pushcart', localisé à sa base de stationnement.
Il entre dans le graphe de deux façons :
  - recensé par un agent depuis l'app Terrain (fiche complète, photo, GPS de la base) ;
  - servi par un commercial depuis l'app Commerce (« Clients pushcart ») : chaque achat
    est rattaché à la fiche retrouvée par téléphone, ou en crée une.
"""
from django.db import transaction
from django.utils import timezone

from api.models import PointOfSale, Purchase

from .dedup import normalize_phone
from .events import CONFIDENCE, log_event, mark_verified

# Rayon de preuve de visite d'un pushcart autour de sa base : il se déplace dans la journée.
PUSHCART_GEOFENCE_M = 150


def pushcart_type_of(raw):
    value = (raw or '').strip().lower()
    return value if value in dict(PointOfSale.PUSHCART_TYPE_CHOICES) else ''


def find_pushcart(phone):
    key = normalize_phone(phone)
    if not key:
        return None
    # Les 8 derniers chiffres, quels que soient les séparateurs saisis (espaces, points, +225…)
    pattern = r'\D*'.join(key) + r'\D*$'
    return (PointOfSale.objects.filter(type='pushcart', merged_into__isnull=True, phone__regex=pattern)
            .order_by('created_at').first())


@transaction.atomic
def merchant_for_purchase(purchase: Purchase):
    """Fiche du pushcart servi : retrouvée par téléphone, sinon créée à partir de l'achat."""
    pos = find_pushcart(purchase.phone)
    created = pos is None
    if created:
        home = purchase.vendor.point_of_sale
        full_name = f"{purchase.first_name} {purchase.last_name}".strip()
        commune = (purchase.base or home.commune or '').upper()
        pos = PointOfSale(
            user=purchase.vendor.user or home.user,
            name=f"Pushcart {full_name}", owner=full_name, phone=purchase.phone,
            address=', '.join(filter(None, [purchase.zone, commune])) or commune,
            district=home.district, region=home.region, commune=commune, quartier=purchase.zone or '',
            latitude=purchase.latitude, longitude=purchase.longitude,
            type='pushcart', nature='pdv', status='actif', registration_date=timezone.localdate(),
            pushcart_type=pushcart_type_of(purchase.pushcard_type), pushcart_base=purchase.zone or '',
            etat_branding=purchase.etat_branding or '',
            agent_name=purchase.vendor.full_name, date_collecte=timezone.localdate(),
        )
        if purchase.photo:
            pos.avatar.name = purchase.photo.name
        pos.save()
    Purchase.objects.filter(pk=purchase.pk).update(merchant=pos)
    purchase.merchant = pos
    log_event(pos, 'commande', f"Achat pushcart : {purchase.amount} FCFA (commercial {purchase.vendor.full_name})",
              {'purchase_id': purchase.id, 'amount': str(purchase.amount), 'vendor_id': purchase.vendor_id},
              occurred_at=purchase.purchase_date)
    mark_verified(pos, 'transaction', at=purchase.purchase_date, confidence=CONFIDENCE['transaction'])
    return pos, created


def link_existing_purchases():
    """Rattrapage : rattache au graphe les achats pushcart enregistrés avant l'intégration."""
    created = 0
    for purchase in Purchase.objects.filter(merchant__isnull=True).select_related('vendor__point_of_sale').order_by('purchase_date'):
        created += merchant_for_purchase(purchase)[1]
    return created
