"""
Applications mobiles : prévente par le commercial et inscription des boutiques par code SMS.

Commercial (app Commerce, espace commercial) :
  GET  /mobile-vendor/shops/?search=        boutiques de son secteur
  GET  /mobile-vendor/shops/<id>/           fiche boutique : dernières commandes, impayés, crédit, commande habituelle,
                                            produits à proposer
  GET  /mobile-vendor/performance/          mon mois : objectifs, classement dans l'équipe, commission
  POST /mobile-vendor/orders/<id>/payment/  {amount, method: especes|wave|orange_money|mtn_momo|moov_money} : encaisser chez le client
  GET  /mobile-vendor/catalog/?shop=<id>    produits de son distributeur, au prix de cette boutique
  GET  /mobile-vendor/orders/               commandes qu'il a prises (60 derniers jours)
  GET  /mobile-vendor/orders/<id>/history/  suivi d'une de ses commandes (statuts, tournée, livraison, paiements)
  GET  /mobile-vendor/van/                  mon camion du jour (chargé, vendu, restant) et mes dernières journées
  POST /mobile-vendor/orders/               {shop, items:[{variant, quantity}], notes} : prise de commande (prévente)

Boutique sans compte (app Commerce, écran de connexion) :
  POST /auth/signup/request/  {phone}                         code à 6 chiffres envoyé par SMS au téléphone de la fiche
  POST /auth/signup/verify/   {phone, code, password}         crée le compte et renvoie les jetons de connexion
"""
import secrets
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.models import User
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import permissions, status
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.tokens import RefreshToken

from api.auth_views import record
from api.models import MobileVendor, Order, OrderItem, PointOfSale, ProductVariant, Role, SalePOS, UserProfile
from api.product_images import variant_thumb
from api.scoping import current_vendor, points_of_sale_for

from ..models import AvailabilityCheck, CreditLine, SignupCode
from ..services import credit, messaging, pricing
from ..services import payments as pay
from ..services import orders as orders_service
from .merchant import order_payload


# ─── Prévente ────────────────────────────────────────────────────────────────

def vendor_shops(user):
    return points_of_sale_for(user).filter(nature='pdv', merged_into__isnull=True).exclude(status='suspendu')


class VendorShopsView(APIView):
    def get(self, request):
        current_vendor(request.user)
        qs = vendor_shops(request.user)
        q = (request.query_params.get('search') or '').strip()
        if q:
            qs = qs.filter(Q(name__icontains=q) | Q(owner__icontains=q) | Q(quartier__icontains=q) | Q(phone__icontains=q))
        return Response([{'id': p.id, 'name': p.name, 'owner': p.owner, 'commune': p.commune, 'quartier': p.quartier,
                          'phone': p.phone, 'type': p.get_type_display()} for p in qs.order_by('name')[:200]])


def _name(variant):
    return f"{variant.product.name} {variant.format.name}".strip().lower() if variant.format else variant.product.name.lower()


class VendorShopDetailView(APIView):
    """Ce qu'il faut savoir avant d'entrer dans la boutique."""

    def get(self, request, pk):
        vendor = current_vendor(request.user)
        shop = get_object_or_404(vendor_shops(request.user), pk=pk)
        today = timezone.localdate()
        orders = (Order.objects.filter(buyer_pos=shop).select_related('point_of_sale')
                  .prefetch_related('items', 'payments').order_by('-date', '-id'))
        last = [{'id': o.id, 'date': o.date, 'status': o.status, 'status_label': o.get_status_display(),
                 'supplier': o.point_of_sale.name, 'total': float(o.total),
                 'items': [f"{i.quantity} × {i.name}" for i in o.items.all()][:6]} for o in orders[:5]]
        unpaid = []
        for o in orders.filter(status__in=['confirmed', 'shipped', 'delivered']):
            balance = pay.reconciliation(o)['balance']
            if balance > 0:
                unpaid.append({'id': o.id, 'date': o.date, 'supplier': o.point_of_sale.name, 'balance': float(balance),
                               'can_collect': o.point_of_sale_id in vendor.distributor_ids(),
                               'days': (today - (o.delivery_date or o.date)).days})
        line = CreditLine.objects.filter(point_of_sale=shop).first()
        credit_info = None
        if line:
            c = credit.summary(line, today)
            credit_info = {'status_label': c['status_label'], 'available': float(c['available']),
                           'overdue_amount': float(c['overdue_amount']), 'block_reason': c['block_reason']}

        # Commande habituelle : ce que la boutique achète (90 jours), au catalogue du distributeur du commercial
        catalog = {}
        if vendor.point_of_sale_id:
            for v in (ProductVariant.objects.filter(product__point_of_sale=vendor.point_of_sale)
                      .select_related('product', 'format')):
                catalog[_name(v)] = v
        bought = defaultdict(list)
        since = today - timedelta(days=90)
        for item in OrderItem.objects.filter(order__buyer_pos=shop, order__date__gte=since).exclude(
                order__status='cancelled').exclude(price=0).select_related('product_variant__product', 'product_variant__format'):
            if item.product_variant_id:
                bought[_name(item.product_variant)].append(item.quantity)
        for sale in SalePOS.objects.filter(customer=shop, created_at__date__gte=since).select_related(
                'product_variant__product', 'product_variant__format'):
            bought[_name(sale.product_variant)].append(sale.quantity)
        promos = pricing.active_promotions(vendor.point_of_sale, shop) if vendor.point_of_sale_id else []
        usual = []
        for name, qtys in sorted(bought.items(), key=lambda kv: -len(kv[1])):
            v = catalog.get(name)
            if v is None:
                continue
            qty = max(1, round(sum(qtys) / len(qtys)))
            usual.append({'variant': v.id, 'product': f"{v.product.name} {getattr(v.format, 'name', '')}".strip(),
                          'times': len(qtys), 'quantity': min(qty, v.current_stock), 'in_stock': v.current_stock > 0,
                          **pricing.catalog_extras(v, shop, promos)})

        # À proposer : produits jamais pris, en promotion d'abord, et absents du rayon au dernier contrôle
        missing_shelf = {}
        for check in (AvailabilityCheck.objects.filter(point_of_sale=shop, product__product__isnull=False)
                      .select_related('product__product').order_by('product_id', '-checked_at')):
            missing_shelf.setdefault(check.product.product_id, check)
        to_push = []
        for name, v in catalog.items():
            if name in bought or v.current_stock <= 0:
                continue
            extras = pricing.catalog_extras(v, shop, promos)
            root = ProductVariant.objects.filter(pk=v.pk).values_list('source_variant__product_id', flat=True).first() or v.product_id
            check = missing_shelf.get(root) or missing_shelf.get(v.product_id)
            reasons = []
            if extras['promotions']:
                reasons.append('En promotion : ' + ', '.join(p['label'] for p in extras['promotions']))
            if check is not None and check.status != 'disponible':
                reasons.append(f"{check.get_status_display()} au contrôle du {check.checked_at:%d/%m}")
            to_push.append({'variant': v.id, 'product': f"{v.product.name} {getattr(v.format, 'name', '')}".strip(),
                            'reasons': reasons or ['Jamais commandé par cette boutique'], **extras})
        to_push.sort(key=lambda r: (not r['promotions'], len(r['reasons']) == 1 and r['reasons'][0].startswith('Jamais')))
        return Response({
            'shop': {'id': shop.id, 'name': shop.name, 'owner': shop.owner, 'phone': shop.phone, 'commune': shop.commune,
                     'quartier': shop.quartier, 'type': shop.get_type_display()},
            'last_orders': last, 'unpaid': unpaid, 'unpaid_total': sum(u['balance'] for u in unpaid),
            'credit': credit_info, 'usual': usual[:12], 'to_push': to_push[:8],
        })


class VendorPerformanceView(APIView):
    """Mon mois : objectifs (réalisé, projection), rang dans l'équipe, commission."""

    def get(self, request):
        from ..models import SalesTarget
        from ..services import performance as perf
        from .performance import commission_row
        vendor = current_vendor(request.user)
        today = timezone.localdate()
        month = today.replace(day=1)
        start, end = perf.month_bounds(month)
        targets = [{'metric': t.metric, 'label': t.get_metric_display(), 'product': t.product.name if t.product_id else None,
                    **perf.target_progress(t, today)} for t in SalesTarget.objects.filter(vendor=vendor, month=month)]
        team = MobileVendor.objects.filter(status='actif')
        team = team.filter(point_of_sale__establishment_id=vendor.point_of_sale.establishment_id) \
            if vendor.point_of_sale_id and vendor.point_of_sale.establishment_id else team.filter(point_of_sale_id=vendor.point_of_sale_id)
        board = sorted(((commission_row(v, start, today)['ca'], v.id) for v in team), reverse=True)
        rank = next((i + 1 for i, (_, vid) in enumerate(board) if vid == vendor.id), None)
        mine = commission_row(vendor, start, today)
        return Response({
            'month': month.strftime('%Y-%m'), 'days_left': (end - today).days,
            'targets': targets, 'ca': mine['ca'], 'commission': mine['commission'], 'rate': mine['rate'],
            'rank': rank, 'team_size': len(board), 'leader_ca': board[0][0] if board else 0,
        })


class VendorPaymentView(APIView):
    """Encaisser chez le client : espèces (enregistré tout de suite) ou demande Wave / Orange Money sur son téléphone."""

    def post(self, request, pk):
        vendor = current_vendor(request.user)
        order = get_object_or_404(Order.objects.filter(point_of_sale_id__in=vendor.distributor_ids())
                                  .filter(Q(buyer_pos__in=vendor_shops(request.user)) | Q(customer__user=request.user)), pk=pk)
        if order.status == 'cancelled':
            raise ValidationError({'order': "Cette commande est annulée."})
        method = request.data.get('method')
        if method != 'especes' and method not in pay.MOBILE_METHODS:
            raise ValidationError({'method': 'Espèces, Wave, Orange Money, MTN MoMo ou Moov Money.'})
        balance = pay.reconciliation(order)['balance']
        try:
            amount = Decimal(str(request.data.get('amount') or balance))
        except (InvalidOperation, TypeError):
            raise ValidationError({'amount': 'Montant invalide.'})
        if amount <= 0 or amount > balance:
            raise ValidationError({'amount': f"Montant entre 1 et {balance:.0f} FCFA."})
        payment = pay.create_payment(order, amount, method, request.user,
                                     note=f"Encaissé par {vendor.first_name} {vendor.last_name}".strip())
        return Response({'reference': payment.reference, 'status': payment.status, 'status_label': payment.get_status_display(),
                         'amount': float(payment.amount), 'method_label': payment.get_method_display(),
                         'payment_link': payment.payment_link, 'balance': float(pay.reconciliation(order)['balance'])},
                        status=status.HTTP_201_CREATED)


def vendor_distributor(vendor, distributor_id=None):
    """Distributeur pour lequel le vendeur-livreur agit : son dépôt principal, ou un distributeur auquel il est lié."""
    from api.models import PointOfSale
    if not vendor.point_of_sale_id:
        raise ValidationError({'distributor': "Vous n'êtes rattaché à aucun distributeur."})
    if not distributor_id:
        return vendor.point_of_sale
    if int(distributor_id) not in vendor.distributor_ids():
        raise ValidationError({'distributor': "Vous ne travaillez pas pour ce distributeur."})
    return PointOfSale.objects.get(pk=distributor_id)


def vendor_distributors(vendor):
    from api.models import PointOfSale
    by_id = {p.id: p for p in PointOfSale.objects.filter(pk__in=vendor.distributor_ids())}
    return [{'id': i, 'name': by_id[i].name, 'main': i == vendor.point_of_sale_id} for i in vendor.distributor_ids() if i in by_id]


class VendorCatalogView(APIView):
    def get(self, request):
        vendor = current_vendor(request.user)
        depot = vendor_distributor(vendor, request.query_params.get('distributor'))
        shop = get_object_or_404(vendor_shops(request.user), pk=request.query_params.get('shop'))
        promos = pricing.active_promotions(depot, shop)
        variants = (ProductVariant.objects.filter(product__point_of_sale=depot, current_stock__gt=0)
                    .select_related('product', 'product__category', 'format').order_by('product__name'))
        # Vendeur-livreur lié à plusieurs distributeurs : il choisit pour lequel il prend la commande
        return Response({'distributor': {'id': depot.id, 'name': depot.name}, 'distributors': vendor_distributors(vendor),
                         'products': [{'id': v.id, 'product': v.product.name, 'format': getattr(v.format, 'name', ''),
                                       'category': v.product.category.name if v.product.category else 'Autres',
                                       'stock': v.current_stock, 'thumbnail': variant_thumb(v, request),
                                       **pricing.catalog_extras(v, shop, promos)} for v in variants]})


class VendorVanView(APIView):
    """GET /mobile-vendor/van/ : mon camion du jour (chargé, vendu, restant) et mes dernières journées clôturées."""

    def get(self, request):
        from ..services.vans import van_data
        vendor = current_vendor(request.user)
        loads = (Order.objects.filter(kind='dotation', vendor_activities__vendor=vendor).select_related('point_of_sale')
                 .prefetch_related('items').distinct().order_by('-created_at'))
        current = loads.filter(status='shipped').first()
        # Mon véhicule et son remplissage : camion chargé + commandes confiées, ce qui n'est pas encore vendu
        from ..services import fleet
        vehicle = getattr(vendor, 'fleet_vehicle', None)
        return Response({'current': van_data(current) if current else None,
                         'vehicle': fleet.report(vehicle, fleet.vendor_lines(vendor)) if vehicle else None,
                         'history': [van_data(o) for o in loads.filter(status='delivered')[:7]]})


class VendorOrderHistoryView(APIView):
    """GET /mobile-vendor/orders/<id>/history/ : suivi d'une commande prise par le commercial connecté."""

    def get(self, request, pk):
        current_vendor(request.user)
        order = get_object_or_404(Order.objects.filter(customer__user=request.user).select_related('customer__user'), pk=pk)
        return Response(orders_service.order_history(order))


class VendorOrdersView(APIView):
    def get(self, request):
        current_vendor(request.user)
        since = timezone.localdate() - timedelta(days=60)
        orders = (Order.objects.filter(customer__user=request.user, date__gte=since)
                  .select_related('point_of_sale', 'buyer_pos').prefetch_related('items', 'payments', 'disputes')
                  .order_by('-created_at')[:100])
        return Response([{**order_payload(o, request), 'shop': {'id': o.buyer_pos_id, 'name': o.buyer_pos.name if o.buyer_pos_id else ''}}
                         for o in orders])

    def post(self, request):
        vendor = current_vendor(request.user)
        if vendor.status != 'actif':
            raise ValidationError({'vendor': "Votre compte commercial est désactivé."})
        depot = vendor_distributor(vendor, request.data.get('distributor'))
        shop = get_object_or_404(vendor_shops(request.user), pk=request.data.get('shop'))
        notes = (request.data.get('notes') or '').strip()
        order = orders_service.place_order(shop, depot, request.data.get('items') or [], request.user,
                                           notes=f"Prévente {vendor.first_name} {vendor.last_name}".strip() + (f" — {notes}" if notes else ''),
                                           source='commercial', presale=True, partial=bool(request.data.get('partial')))
        return Response({**order_payload(order, request), 'shop': {'id': shop.id, 'name': shop.name}},
                        status=status.HTTP_201_CREATED)


# ─── Inscription des boutiques ───────────────────────────────────────────────

CODE_TTL = timedelta(minutes=10)
MAX_CODES_PER_HOUR = 3
MAX_ATTEMPTS = 5
GENERIC = "Si ce numéro est celui d'une boutique recensée sans compte, un code vient de lui être envoyé par SMS."


def shop_for_phone(phone):
    """Boutique recensée dont la fiche porte ce numéro, et qui n'a pas encore de compte."""
    digits = messaging.normalize_phone(phone)
    if len(digits) != 10:
        return None
    for pos in PointOfSale.objects.filter(nature='pdv', merged_into__isnull=True).exclude(status='suspendu') \
            .filter(phone__icontains=digits[-8:]):
        if messaging.normalize_phone(pos.phone) == digits and not UserProfile.objects.filter(points_of_sale=pos).exists():
            return pos
    return None


class SignupRequestView(APIView):
    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def post(self, request):
        digits = messaging.normalize_phone(request.data.get('phone'))
        if len(digits) != 10:
            raise ValidationError({'phone': 'Numéro à 10 chiffres attendu (ex. 07 11 22 33 44).'})
        recent = SignupCode.objects.filter(phone=digits, created_at__gte=timezone.now() - timedelta(hours=1)).count()
        if recent >= MAX_CODES_PER_HOUR:
            raise ValidationError({'phone': "Trop de demandes pour ce numéro. Réessayez dans une heure."})
        shop = shop_for_phone(digits)
        if shop is not None:
            code = f"{secrets.randbelow(1_000_000):06d}"
            SignupCode.objects.create(point_of_sale=shop, phone=digits, code_hash=make_password(code),
                                      expires_at=timezone.now() + CODE_TTL)
            messaging.send(digits, f"LanfiaLink : votre code de création de compte est {code}. Il expire dans 10 minutes. "
                                   f"Ne le communiquez à personne.")
        return Response({'detail': GENERIC})


class SignupVerifyView(APIView):
    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    @transaction.atomic
    def post(self, request):
        digits = messaging.normalize_phone(request.data.get('phone'))
        entry = (SignupCode.objects.select_for_update().filter(phone=digits, used_at__isnull=True,
                                                               expires_at__gte=timezone.now()).first())
        if entry is None:
            raise ValidationError({'code': "Code expiré ou inconnu. Demandez un nouveau code."})
        if entry.attempts >= MAX_ATTEMPTS:
            raise ValidationError({'code': "Trop d'essais. Demandez un nouveau code."})
        if not check_password(str(request.data.get('code') or '').strip(), entry.code_hash):
            entry.attempts += 1
            entry.save(update_fields=['attempts'])
            raise ValidationError({'code': f"Code incorrect ({MAX_ATTEMPTS - entry.attempts} essai(s) restant(s))."})
        shop = entry.point_of_sale
        if UserProfile.objects.filter(points_of_sale=shop).exists():
            raise ValidationError({'phone': "Cette boutique a déjà un compte. Utilisez « Se connecter »."})
        password = request.data.get('password') or ''
        username = digits
        if User.objects.filter(username=username).exists():
            raise ValidationError({'phone': "Un compte existe déjà avec ce numéro. Utilisez « Se connecter »."})
        user = User(username=username, first_name=(shop.owner or '')[:150])
        try:
            validate_password(password, user)
        except DjangoValidationError as e:
            raise ValidationError({'password': list(e.messages)})
        user.set_password(password)
        user.save()
        role = Role.objects.filter(name='Commerçant').first()
        profile, _ = UserProfile.objects.get_or_create(user=user)
        profile.role, profile.phone = role, digits
        profile.access_dashboard, profile.access_terrain, profile.access_commerce = False, False, True
        profile.save()
        profile.points_of_sale.add(shop)
        entry.used_at = timezone.now()
        entry.save(update_fields=['used_at'])
        record(request, 'connexion', user=user)  # journal des connexions (Comptes & accès)
        refresh = RefreshToken.for_user(user)
        return Response({'access': str(refresh.access_token), 'refresh': str(refresh), 'username': username,
                         'shop': {'id': shop.id, 'name': shop.name}}, status=status.HTTP_201_CREATED)
