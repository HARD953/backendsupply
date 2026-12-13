"""
GET /home/ : le tableau de bord du compte connecté, selon ce qu'il est et selon son offre.

  équipe LanfiaLink  → toute la plateforme
  établissement      → son réseau (distributeurs, stock, commandes, transferts, ventes terrain) + la base que
                       son offre ouvre (points de vente, pushcarts, commandes via l'app)
  distributeur       → son stock, les commandes à traiter et à recevoir, ses transferts
  boutique / pushcart → son stock, ses commandes et livraisons à confirmer
"""
from datetime import timedelta
from decimal import Decimal

from django.db.models import Count, F, Q, Sum
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.views import APIView

from api.models import AccessEvent, Order, PointOfSale, ProductVariant, Sale, SalePOS, StockTransfer, UserProfile
from api.product_images import absolutize, variant_thumb
from api.scoping import can_supervise, establishments_of, is_super_user, offer_rights, points_of_sale_for

from ..models import Client
from ..services.network import DISTRIBUTOR_NATURES, PRINCIPAL, SECONDARY

OPEN = ('pending', 'confirmed', 'shipped')


def card(key, label, value, sub='', tone='blue', fmt='number', tab=None):
    return {'key': key, 'label': label, 'value': value, 'sub': sub, 'tone': tone, 'format': fmt, 'tab': tab}


def money(qs, field='total'):
    return qs.aggregate(v=Sum(field))['v'] or Decimal('0')


def stock_of(points):
    variants = ProductVariant.objects.filter(product__point_of_sale__in=points)
    agg = variants.aggregate(units=Sum('current_stock'), value=Sum(F('current_stock') * F('price')))
    low = (variants.filter(Q(current_stock=0) | Q(current_stock__lte=F('min_stock')))
           .select_related('product', 'product__point_of_sale').order_by('current_stock')[:8])
    return agg['units'] or 0, agg['value'] or Decimal('0'), [
        {'product': v.product.name, 'point': v.product.point_of_sale.name, 'stock': v.current_stock,
         'thumbnail': variant_thumb(v)} for v in low]


def order_rows(qs, limit=8):
    return [{'id': o.id, 'seller': o.point_of_sale.name, 'buyer': o.buyer_pos.name if o.buyer_pos else '—',
             'status': o.status, 'status_label': o.get_status_display(), 'total': o.total, 'date': o.date}
            for o in qs.select_related('point_of_sale', 'buyer_pos').order_by('-created_at')[:limit]]


def field_sales_month(points, since):
    pos = SalePOS.objects.filter(product_variant__product__point_of_sale__in=points, created_at__date__gte=since)
    cart = Sale.objects.filter(product_variant__product__point_of_sale__in=points, created_at__date__gte=since)
    return money(pos, 'total_amount') + money(cart, 'total_amount'), pos.count() + cart.count()


class HomeView(APIView):
    def get(self, request):
        user = request.user
        today = timezone.localdate()
        month = today.replace(day=1)
        establishments = list(establishments_of(user))
        profile = getattr(user, 'profile', None)
        mine = list(profile.points_of_sale.filter(merged_into__isnull=True)) if profile else []
        if is_super_user(user):
            data = self.team(today, month)
        elif establishments:
            data = self.establishment(user, establishments, month)
        elif any(p.nature in DISTRIBUTOR_NATURES for p in mine):
            data = self.distributor([p for p in mine if p.nature in DISTRIBUTOR_NATURES], month)
        elif mine and not can_supervise(user):
            data = self.shop(mine, month)
        else:
            data = self.generic(user, month)
        data['offer'] = offer_rights(user)
        absolutize(data['lists'].get('low_stock', []), request)
        return Response(data)

    # ── Équipe LanfiaLink ───────────────────────────────────────────────
    def team(self, today, month):
        points = PointOfSale.objects.filter(merged_into__isnull=True)
        orders = Order.objects.exclude(status='cancelled')
        sales, n_sales = field_sales_month(points, month)
        return {
            'kind': 'equipe', 'title': "Vue d'ensemble de la plateforme",
            'subtitle': "Tous les établissements, réseaux et bases terrain",
            'cards': [
                card('establishments', "Établissements avec offre réseau", Client.objects.exclude(offer='').count(),
                     f"{Client.objects.count()} établissements au total", 'violet', tab='clients'),
                card('distributors', "Distributeurs", points.filter(nature__in=DISTRIBUTOR_NATURES).count(),
                     f"{points.filter(nature=PRINCIPAL).count()} principaux", 'blue', tab='reseau'),
                card('pdv', "Points de vente", points.filter(nature='pdv').exclude(type='pushcart').count(),
                     "base terrain", 'green', tab='points-vente'),
                card('pushcarts', "Pushcarts", points.filter(type='pushcart').count(), "base terrain", 'amber', tab='pushcarts'),
                card('gmv', "Commandes du mois", money(orders.filter(date__gte=month)),
                     f"{orders.filter(date__gte=month).count()} commande(s)", 'blue', 'money', 'commandes'),
                card('field_sales', "Ventes des commerciaux du mois", sales, f"{n_sales} vente(s)", 'green', 'money', 'ventes-terrain'),
                card('accounts', "Comptes actifs", UserProfile.objects.filter(user__is_active=True).count(),
                     f"{AccessEvent.objects.filter(event='connexion', at__date=today).count()} connexion(s) aujourd'hui",
                     'grey', tab='comptes'),
                card('failed', "Échecs de connexion (7 j)",
                     AccessEvent.objects.filter(event__in=('echec', 'refus'), at__date__gte=today - timedelta(days=7)).count(),
                     "mots de passe erronés ou accès refusés", 'red', tab='comptes'),
            ],
            'lists': {'orders_to_process': order_rows(Order.objects.filter(status__in=OPEN))},
        }

    # ── Établissement ───────────────────────────────────────────────────
    def establishment(self, user, establishments, month):
        network = PointOfSale.objects.filter(establishment__in=establishments, merged_into__isnull=True)
        principals, secondaries = network.filter(nature=PRINCIPAL), network.filter(nature=SECONDARY)
        units, value, low = stock_of(network)
        sold = Order.objects.filter(point_of_sale__in=network).exclude(status='cancelled')
        from_shops = sold.exclude(buyer_pos__in=network)
        supply = Order.objects.filter(point_of_sale__in=principals, buyer_pos__in=secondaries)
        sales, n_sales = field_sales_month(network, month)
        rights = offer_rights(user)
        offers = ", ".join(sorted({e.get_offer_display().split(' — ')[0] for e in establishments if e.offer})) or "aucune"
        cards = [
            card('network', "Distributeurs", network.count(),
                 f"{principals.count()} principal(aux) · {secondaries.count()} secondaire(s)", 'blue', tab='reseau'),
            card('stock', "Valeur du stock réseau", value, f"{units} unités", 'violet', 'money', 'stocks'),
            card('to_process', "Commandes à traiter", sold.filter(status__in=OPEN).count(),
                 "reçues par vos distributeurs", 'amber', tab='commandes'),
            card('supply', "Approvisionnements en cours", supply.filter(status__in=OPEN).count(),
                 "commandes des secondaires au principal", 'blue', tab='commandes'),
            card('transfers', "Transferts à réceptionner",
                 StockTransfer.objects.filter(destination__in=network, status='envoye').count(), "", 'amber', tab='transferts'),
            card('field_sales', "Ventes des commerciaux du mois", sales, f"{n_sales} vente(s) par vos commerciaux",
                 'green', 'money', 'ventes-terrain'),
            card('commercials', "Commerciaux", network.aggregate(n=Count('mobile_vendors', distinct=True))['n'] or 0,
                 "", 'grey', tab='vendeurs-ambulants'),
        ]
        if rights['points_of_sale']:
            cards.append(card('pdv', "Points de vente accessibles",
                              PointOfSale.objects.filter(nature='pdv', merged_into__isnull=True).exclude(type='pushcart').count(),
                              "base terrain LanfiaLink (offre Marché)", 'green', tab='points-vente'))
        if rights['pushcarts']:
            cards.append(card('pushcarts', "Pushcarts accessibles", PointOfSale.objects.filter(type='pushcart').count(),
                              "base terrain LanfiaLink (offre Complète)", 'amber', tab='pushcarts'))
        if rights['app_orders']:
            cards.append(card('app_orders', "Commandes des boutiques et pushcarts (mois)",
                              money(from_shops.filter(date__gte=month)),
                              f"{from_shops.filter(date__gte=month).count()} commande(s) via l'app", 'blue', 'money', 'commandes'))
        return {
            'kind': 'etablissement', 'title': ", ".join(e.name for e in establishments),
            'subtitle': f"Offre : {offers}", 'cards': cards,
            'lists': {'orders_to_process': order_rows(sold.filter(status__in=OPEN)), 'low_stock': low},
        }

    # ── Distributeur ────────────────────────────────────────────────────
    def distributor(self, points, month):
        ids = [p.id for p in points]
        units, value, low = stock_of(ids)
        sold = Order.objects.filter(point_of_sale_id__in=ids).exclude(status='cancelled')
        bought = Order.objects.filter(buyer_pos_id__in=ids).exclude(status='cancelled')
        sales, n_sales = field_sales_month(ids, month)
        secondary = any(p.nature == SECONDARY for p in points)
        cards = [
            card('stock', "Mon stock", value, f"{units} unités", 'violet', 'money', 'stocks'),
            card('to_process', "Commandes à traiter", sold.filter(status__in=OPEN).count(),
                 f"{money(sold.filter(date__gte=month))} FCFA vendus ce mois", 'amber', tab='commandes'),
            card('field_sales', "Ventes des commerciaux du mois", sales, f"{n_sales} vente(s)", 'green', 'money', 'ventes-terrain'),
        ]
        if secondary:
            cards += [
                card('supply', "Mes commandes au principal", bought.filter(status__in=OPEN).count(),
                     "en cours", 'blue', tab='commandes'),
                card('transfers', "Transferts à réceptionner",
                     StockTransfer.objects.filter(destination_id__in=ids, status='envoye').count(), "", 'amber', tab='transferts'),
            ]
        return {
            'kind': 'distributeur', 'title': ", ".join(p.name for p in points),
            'subtitle': "Distributeur secondaire" if secondary else "Distributeur principal", 'cards': cards,
            'lists': {'orders_to_process': order_rows(sold.filter(status__in=OPEN)), 'low_stock': low},
        }

    # ── Boutique / pushcart ─────────────────────────────────────────────
    def shop(self, points, month):
        ids = [p.id for p in points]
        units, value, low = stock_of(ids)
        bought = Order.objects.filter(buyer_pos_id__in=ids).exclude(status='cancelled')
        return {
            'kind': 'pushcart' if all(p.type == 'pushcart' for p in points) else 'boutique',
            'title': ", ".join(p.name for p in points), 'subtitle': "Mes achats et mon stock",
            'cards': [
                card('stock', "Mon stock", units, f"{value} FCFA", 'violet', tab='stocks'),
                card('open', "Commandes en cours", bought.filter(status__in=('pending', 'confirmed')).count(), "", 'blue', tab='commandes'),
                card('to_receive', "Livraisons à confirmer", bought.filter(status='shipped').count(), "", 'amber', tab='commandes'),
                card('month', "Achats du mois", money(bought.filter(date__gte=month)), "", 'green', 'money', 'commandes'),
            ],
            'lists': {'orders_to_process': order_rows(bought.filter(status__in=OPEN)), 'low_stock': low},
        }

    # ── Autre compte (superviseur…) : son périmètre ─────────────────────
    def generic(self, user, month):
        points = points_of_sale_for(user)
        orders = Order.objects.filter(point_of_sale__in=points).exclude(status='cancelled')
        return {
            'kind': 'perimetre', 'title': "Mon périmètre", 'subtitle': "Points de vente de vos communes",
            'cards': [
                card('pdv', "Points de vente", points.filter(nature='pdv').count(), "", 'green', tab='points-vente'),
                card('orders', "Commandes du mois", money(orders.filter(date__gte=month)),
                     f"{orders.filter(date__gte=month).count()} commande(s)", 'blue', 'money', 'commandes'),
            ],
            'lists': {'orders_to_process': order_rows(orders.filter(status__in=OPEN))},
        }
