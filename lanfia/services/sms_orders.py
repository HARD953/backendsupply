"""
Commande par SMS / WhatsApp : une boutique sans smartphone (ou sans data) commande en écrivant un message
au numéro LanfiaLink. Le numéro de l'expéditeur identifie la boutique (téléphone de sa fiche).

Format (majuscules ou minuscules, un message à la fois) :

    AIDE                    → rappel du format
    CATALOGUE               → distributeurs disponibles et leur code
    CATALOGUE 7             → produits du distributeur 7 avec leur code et leur prix
    CMD 12x4 15x2           → commande : 4 × produit 12, 2 × produit 15
    CMD                     → même chose, un produit par ligne :
    12 x 4                      « code x quantité » (ou « code quantité »)
    15 x 2
    NOTE livrer avant 10h   → (facultatif, dernière ligne) note pour le distributeur
    STATUT                  → état de ma dernière commande

Tous les produits d'une même commande viennent du même distributeur (déduit des codes produits).
La réponse (confirmation avec numéro et total, ou erreur expliquée) part par le même canal.
"""
import re
from decimal import Decimal

from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone

from api.models import Order, OrderItem, PointOfSale, ProductVariant

from . import messaging

DISTRIBUTOR_NATURES = ('distributeur_principal', 'distributeur_secondaire')
MAX_LINES = 12  # un SMS reste court : on tronque les listes
INTERNAL_ACCOUNT_TYPES = ('admin', 'superviseur', 'commercial')

HELP = (
    "LanfiaLink - commander par message :\n"
    "CATALOGUE : liste des distributeurs\n"
    "CATALOGUE 7 : produits du distributeur 7\n"
    "CMD 12x4 15x2 : commander 4 du produit 12 et 2 du produit 15\n"
    "NOTE ... (en fin de message) : précision pour la livraison\n"
    "STATUT : ma dernière commande"
)

LINE = re.compile(r'(\d+)\s*(?:[xX*:=]|\s)\s*(\d+)')


class OrderError(Exception):
    pass


def fcfa(value):
    return f"{int(round(Decimal(value or 0))):,}".replace(',', ' ') + ' F'


def find_shop(sender):
    """Boutique (nature pdv) dont le téléphone correspond à l'expéditeur et rattachée à un compte."""
    number = messaging.normalize_phone(sender)
    if len(number) < 8:
        return None
    candidates = (PointOfSale.objects.filter(nature='pdv', merged_into__isnull=True, users__isnull=False)
                  .exclude(phone__isnull=True).distinct().order_by('id'))
    # Téléphones saisis librement (espaces, +225…) : comparaison sur la forme normalisée.
    # Seules les boutiques ayant un compte sont parcourues, ce qui reste un petit ensemble.
    for shop in candidates.filter(phone__endswith=number[-1]):
        if messaging.normalize_phone(shop.phone) == number:
            return shop
    return None


def parse_order(text):
    """« CMD 12x4 15x2\\nNOTE matin » → ([(12, 4), (15, 2)], 'matin')."""
    body = re.sub(r'^\s*(CMD|COMMANDE)\b', '', text, flags=re.IGNORECASE)
    note = ''
    match = re.search(r'\bNOTE\b\s*:?(.*)$', body, flags=re.IGNORECASE | re.DOTALL)
    if match:
        note = match.group(1).strip()
        body = body[:match.start()]
    lines = [(int(code), int(qty)) for code, qty in LINE.findall(body)]
    leftover = LINE.sub('', body).strip(' \n,;-')
    if not lines or leftover:
        raise OrderError("Format non reconnu. Exemple : CMD 12x4 15x2 (code produit x quantité). Envoyez AIDE.")
    merged = {}
    for code, qty in lines:
        merged[code] = merged.get(code, 0) + qty
    return list(merged.items()), note


def merchant_account(shop, sender=None):
    """Compte du commerçant. Agents, superviseurs et admins peuvent aussi être rattachés à la boutique :
    on préfère le compte qui a le numéro de l'expéditeur, puis un compte qui n'est pas interne à LanfiaLink."""
    accounts = list(shop.users.select_related('user').order_by('id'))
    number = messaging.normalize_phone(sender)
    for account in accounts:
        if number and messaging.normalize_phone(account.phone) == number:
            return account
    merchants = [a for a in accounts if not (a.user.is_staff or a.user.is_superuser)
                 and a.establishment_type not in INTERNAL_ACCOUNT_TYPES]
    return (merchants or accounts)[0]


@transaction.atomic
def place_order(shop, lines, notes='', sender=None):
    variants = {v.id: v for v in ProductVariant.objects.select_for_update(of=('self',))
                .select_related('product__point_of_sale', 'format').filter(id__in=[c for c, _ in lines])}
    unknown = [str(code) for code, _ in lines if code not in variants]
    if unknown:
        raise OrderError(f"Produit(s) inconnu(s) : {', '.join(unknown)}. Envoyez CATALOGUE pour voir les codes.")
    suppliers = {v.product.point_of_sale for v in variants.values()}
    supplier = suppliers.pop()
    if suppliers or supplier.nature not in DISTRIBUTOR_NATURES:
        raise OrderError("Une commande = un seul distributeur. Envoyez une commande par distributeur.")
    total = Decimal('0')
    for code, qty in lines:
        variant = variants[code]
        if qty <= 0:
            raise OrderError(f"Quantité invalide pour le produit {code}.")
        if qty > variant.current_stock:
            raise OrderError(f"Stock insuffisant pour {variant} : {variant.current_stock} disponible(s).")
        total += variant.price * qty
    order = Order.objects.create(customer=merchant_account(shop, sender), point_of_sale=supplier, buyer_pos=shop,
                                 total=total, date=timezone.localdate(), status='pending',
                                 notes=('[Commande par message] ' + notes).strip())
    for code, qty in lines:
        variant = variants[code]
        OrderItem.objects.create(order=order, product_variant=variant, name=str(variant), quantity=qty,
                                 price=variant.price, total=variant.price * qty)
    return order


def order_summary(order):
    items = '\n'.join(f"- {i.name} x{i.quantity} : {fcfa(i.total)}" for i in order.items.all()[:MAX_LINES])
    return (f"Commande n°{order.id} reçue par {order.point_of_sale.name}.\n{items}\n"
            f"Total : {fcfa(order.total)}\nStatut : {order.get_status_display()}. Merci !")


def catalogue(shop, supplier_code=None):
    if supplier_code is None:
        suppliers = (PointOfSale.objects.filter(nature__in=DISTRIBUTOR_NATURES, merged_into__isnull=True)
                     .exclude(status='suspendu')
                     .annotate(n=Count('products__variants', filter=Q(products__variants__current_stock__gt=0)))
                     .filter(n__gt=0))
        rows = sorted(suppliers, key=lambda s: (s.commune != shop.commune, s.name))[:MAX_LINES]
        if not rows:
            return "Aucun distributeur n'a de catalogue en ligne pour le moment."
        return "Distributeurs (code - nom) :\n" + '\n'.join(f"{s.id} - {s.name} ({s.commune})" for s in rows) + \
            "\nEnvoyez CATALOGUE <code> pour voir ses produits."
    variants = (ProductVariant.objects.filter(product__point_of_sale_id=supplier_code, current_stock__gt=0,
                                              product__point_of_sale__nature__in=DISTRIBUTOR_NATURES)
                .select_related('product', 'format').order_by('product__name')[:MAX_LINES])
    if not variants:
        return f"Aucun produit disponible pour le distributeur {supplier_code}."
    return "Produits (code - nom - prix) :\n" + '\n'.join(f"{v.id} - {v} - {fcfa(v.price)}" for v in variants) + \
        "\nCommander : CMD <code>x<quantité>"


def last_status(shop):
    order = Order.objects.filter(buyer_pos=shop).order_by('-created_at').first()
    if order is None:
        return "Vous n'avez encore passé aucune commande."
    return f"Commande n°{order.id} du {order.date:%d/%m} chez {order.point_of_sale.name} : " \
           f"{order.get_status_display()}, {fcfa(order.total)}."


def handle(inbound):
    """Traite un message entrant et retourne (texte de réponse, commande créée ou None)."""
    shop = find_shop(inbound.sender)
    if shop is None:
        return ("Numéro non reconnu par LanfiaLink. Demandez à votre agent d'enregistrer ce numéro "
                "sur la fiche de votre boutique."), None
    text = (inbound.text or '').strip()
    keyword = text.split(maxsplit=1)[0].upper() if text else ''
    if keyword in ('CMD', 'COMMANDE'):
        try:
            lines, note = parse_order(text)
            order = place_order(shop, lines, note, sender=inbound.sender)
        except OrderError as exc:
            return str(exc), None
        return order_summary(order), order
    if keyword in ('CATALOGUE', 'CAT'):
        arg = text.split()[1] if len(text.split()) > 1 else None
        return catalogue(shop, int(arg) if arg and arg.isdigit() else None), None
    if keyword == 'STATUT':
        return last_status(shop), None
    return HELP, None
