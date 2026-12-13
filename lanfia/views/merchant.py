"""
API de l'app commerçant (BoutiqueApp) : la boutique voit SA fiche, commande à ses distributeurs,
paie, suit ses livraisons, demande un financement de stock, signale un litige et gère son consentement.

Le commerçant est un utilisateur dont le profil est rattaché à sa (ses) boutique(s) de nature « pdv ».
"""
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from statistics import median

from django.db import transaction
from django.db.models import Count, Q, Sum
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from api.serializers import movement_origin
from api.models import Dispute, Order, OrderItem, PointOfSale, ProductVariant, StockMovement
from api.product_images import variant_thumb

from configuration.services import setting

from ..models import AvailabilityCheck, CreditLine, CreditRepayment, FinancingDossier, FinancingPartner, Payment
from ..services import credit
from ..services import payments as pay
from ..services import scoring
from ..services.availability import latest_checks
from ..services.events import log_event
from ..services import orders as orders_service
from ..services.network import order_suppliers
from ..services import loyalty, pricing
from ..services import returns as returns_service

SCORE_TIPS = {
    'potentiel': "Gardez une fiche complète (photos, horaires, façade) : un agent peut la mettre à jour lors de sa visite.",
    'regularite': "Commandez régulièrement via l'app : chaque mois actif améliore votre score.",
    'paiement': "Payez vos commandes via l'app (Wave, Orange Money, MTN, Moov, PI-SPI) pour prouver votre fiabilité.",
    'qualite': "Acceptez les visites de vérification et résolvez rapidement les litiges.",
    'croissance': "Une hausse de vos volumes d'un mois sur l'autre augmente votre score.",
}


def my_shop(request):
    """La boutique du commerçant connecté (paramètre ?shop=<id> s'il en a plusieurs)."""
    profile = getattr(request.user, 'profile', None)
    if profile is None:
        raise NotFound("Aucun profil commerçant n'est associé à ce compte.")
    shops = profile.points_of_sale.filter(merged_into__isnull=True)
    shop_id = request.query_params.get('shop') or request.data.get('shop')
    shop = shops.filter(pk=shop_id).first() if shop_id else shops.filter(nature='pdv').first() or shops.first()
    if shop is None:
        raise NotFound("Aucune boutique n'est rattachée à ce compte.")
    return shop


def shop_orders(shop):
    return Order.objects.filter(buyer_pos=shop).select_related('point_of_sale').prefetch_related('items', 'payments')


def order_payload(order, request=None):
    reco = pay.reconciliation(order)
    return {
        'id': order.id, 'date': order.date, 'status': order.status, 'status_label': order.get_status_display(),
        'delivery_date': order.delivery_date, 'notes': order.notes or '',
        'supplier': {'id': order.point_of_sale_id, 'name': order.point_of_sale.name, 'phone': order.point_of_sale.phone},
        'total': order.total, 'paid': reco['paid'], 'pending': reco['pending'], 'balance': reco['balance'],
        'payment_status': reco['status'],
        # Annulation, validation par le fournisseur, reliquat encore dû
        'cancel_reason': order.cancel_reason, 'approval_status': order.approval_status,
        'approval_label': order.get_approval_status_display() if order.approval_status else '',
        'backorder_units': sum(i.quantity_backorder for i in order.items.all()), 'backorder_of': order.backorder_of_id,
        'items': [{'id': i.id, 'name': i.name, 'quantity': i.quantity, 'price': i.price, 'total': i.total,
                   'variant': i.product_variant_id, 'thumbnail': variant_thumb(i.product_variant, request),
                   'backorder': i.quantity_backorder}
                  for i in order.items.all()],
        'payments': [{'id': p.id, 'reference': p.reference, 'amount': p.amount, 'method': p.method,
                      'method_label': p.get_method_display(), 'status': p.status, 'status_label': p.get_status_display(),
                      'payment_link': p.payment_link, 'created_at': p.created_at, 'paid_at': p.paid_at,
                      'due_date': p.due_date}
                     for p in order.payments.all()],
        'disputes': [{'id': d.id, 'status': d.status, 'description': d.description} for d in order.disputes.all()],
        'returns': [returns_service.return_data(r) for r in order.returns.select_related('item', 'order__point_of_sale', 'order__buyer_pos')],
        'returnable': {i.id: returns_service.returnable_quantity(i) for i in order.items.all()} if order.status == 'delivered' else {},
    }


class ShopView(APIView):
    """GET /boutique/me/ : ma boutique, mon LanfiaScore expliqué, mes chiffres du mois."""

    def get(self, request):
        shop = my_shop(request)
        score = getattr(shop, 'lanfia_score', None) or scoring.compute(shop)
        now = timezone.now()
        month = shop_orders(shop).filter(date__gte=now.date().replace(day=1)).exclude(status='cancelled')
        open_orders = shop_orders(shop).filter(status__in=['pending', 'confirmed', 'shipped'])
        weakest = sorted(score.breakdown, key=lambda line: line['points'] / line['weight'])[:2]
        profile = request.user.profile
        return Response({
            'shop': {'id': shop.id, 'merchant_id': shop.merchant_id, 'name': shop.name, 'owner': shop.owner,
                     'phone': shop.phone, 'commune': shop.commune, 'quartier': shop.quartier, 'type': shop.get_type_display(),
                     'last_verified_at': shop.last_verified_at, 'consent_data_sharing': shop.consent_data_sharing,
                     'consent_date': shop.consent_date},
            'shops': [{'id': p.id, 'name': p.name} for p in profile.points_of_sale.all()],
            'score': {'score': score.score, 'grade': score.grade, 'breakdown': score.breakdown,
                      'data_sufficiency': score.data_sufficiency,
                      'tips': [SCORE_TIPS[line['key']] for line in weakest]},
            'month': {'orders': month.count(), 'amount': month.aggregate(v=Sum('total'))['v'] or 0},
            'open_orders': open_orders.count(),
            'to_pay': sum(max(pay.reconciliation(o)['balance'], 0) for o in shop_orders(shop).exclude(status='cancelled')),
            'credit': self.credit(shop),
            'loyalty': loyalty.status_of(shop),
        })

    @staticmethod
    def credit(shop):
        line = CreditLine.objects.filter(point_of_sale=shop).first()
        if line is None:
            return None
        data = credit.summary(line)
        return {k: data[k] for k in ('status', 'outstanding', 'available', 'overdue_amount', 'next_due_date')}


class SuppliersView(APIView):
    """GET /boutique/suppliers/ : distributeurs qui ont un catalogue, ceux de ma commune en premier."""

    def get(self, request):
        shop = my_shop(request)
        suppliers = (order_suppliers()
                     .exclude(status='suspendu')
                     .annotate(n_products=Count('products__variants', filter=Q(products__variants__current_stock__gt=0)))
                     .filter(n_products__gt=0))
        suppliers = suppliers.prefetch_related('photos')

        def image(s):
            """Logo du distributeur, sinon sa photo de façade (affichés en grand dans l'appli)."""
            photo = s.avatar or next((p.thumbnail or p.image for p in s.photos.all() if p.type == 'facade'), None) \
                or next((p.thumbnail or p.image for p in s.photos.all()), None)
            return request.build_absolute_uri(photo.url) if photo else None

        rows = [{'id': s.id, 'name': s.name, 'commune': s.commune, 'quartier': s.quartier, 'phone': s.phone,
                 'nature': s.nature, 'products': s.n_products, 'same_commune': s.commune == shop.commune,
                 'image': image(s)}
                for s in suppliers]
        rows.sort(key=lambda r: (not r['same_commune'], r['name']))
        return Response(rows)


class CatalogView(APIView):
    """GET /boutique/catalog/?supplier=<id>&search= : produits disponibles chez un distributeur."""

    def get(self, request):
        supplier = get_object_or_404(order_suppliers(), pk=request.query_params.get('supplier'))
        variants = (ProductVariant.objects.filter(product__point_of_sale=supplier, current_stock__gt=0)
                    .select_related('product', 'product__category', 'format'))
        if request.query_params.get('search'):
            variants = variants.filter(product__name__icontains=request.query_params['search'])
        shop = my_shop(request)
        promos = pricing.active_promotions(supplier, shop)
        return Response([{
            'id': v.id, 'product': v.product.name, 'format': v.format.name if v.format else '',
            'category': v.product.category.name if v.product.category else 'Autres',
            'stock': v.current_stock, 'image': variant_thumb(v, request), 'thumbnail': variant_thumb(v, request),
            **pricing.catalog_extras(v, shop, promos),
        } for v in variants.order_by('product__category__name', 'product__name')])


class ShopOrdersView(APIView):
    """GET : mes commandes. POST {supplier, items:[{variant, quantity}], notes} : passer commande."""

    def get(self, request):
        shop = my_shop(request)
        return Response([order_payload(o, request) for o in shop_orders(shop).prefetch_related('disputes').order_by('-created_at')[:100]])

    def post(self, request):
        shop = my_shop(request)
        supplier = get_object_or_404(order_suppliers(), pk=request.data.get('supplier'))
        # partial : ce qui manque au stock devient un reliquat, livré quand le stock revient
        order = orders_service.place_order(shop, supplier, request.data.get('items') or [], request.user,
                                           notes=request.data.get('notes', ''), partial=bool(request.data.get('partial')))
        return Response(order_payload(order, request), status=status.HTTP_201_CREATED)


def rules_for_app(supplier):
    """Règles de commande d'un fournisseur, telles que l'app les montre avant de commander."""
    policy = orders_service.policy_of(supplier)
    names = ['lundi', 'mardi', 'mercredi', 'jeudi', 'vendredi', 'samedi', 'dimanche']
    days = sorted(policy.delivery_weekdays or []) if policy else []
    return {
        'min_amount': float(policy.min_amount) if policy else 0,
        'delivery_fee': float(policy.delivery_fee) if policy else 0,
        'free_delivery_from': float(policy.free_delivery_from) if policy else 0,
        'delivery_days': [names[d] for d in days],
        'next_delivery': orders_service.next_delivery_day(policy) if days else None,
        'approval_threshold': float(policy.approval_threshold) if policy else 0,
        'block_unpaid_days': policy.block_unpaid_days if policy else 0,
    }


class ShopOrderOptionsView(APIView):
    """GET /boutique/order-options/?supplier= : règles du fournisseur (minimum, frais, jours…) et motifs d'annulation."""

    def get(self, request):
        my_shop(request)
        data = {'cancel_reasons': orders_service.CANCEL_REASONS}
        if request.query_params.get('supplier'):
            data['rules'] = rules_for_app(get_object_or_404(order_suppliers(), pk=request.query_params['supplier']))
        return Response(data)


class ShopOrderHistoryView(APIView):
    """GET /boutique/orders/<id>/history/ : chaque étape de ma commande (statuts, tournée, livraison, paiements, retours)."""

    def get(self, request, order_id):
        from ..services.orders import order_history
        order = get_object_or_404(shop_orders(my_shop(request)).select_related('customer__user'), pk=order_id)
        return Response(order_history(order))


class ShopOrderActionView(APIView):
    """POST /boutique/orders/<id>/<action>/ : confirm-delivery | pay | dispute | cancel | return"""

    def post(self, request, order_id, action):
        shop = my_shop(request)
        order = get_object_or_404(shop_orders(shop), pk=order_id)
        if action == 'confirm-delivery':
            if order.status not in ('confirmed', 'shipped', 'pending'):
                raise ValidationError("Cette commande ne peut pas être réceptionnée.")
            # Le stock de la boutique augmente des quantités reçues (toutes, sauf précision)
            orders_service.set_status(order, 'delivered', request.user, request.data.get('items') or {}, 'buyer')
        elif action == 'cancel':
            if order.status != 'pending':
                raise ValidationError("Seule une commande en attente peut être annulée.")
            with transaction.atomic():
                orders_service.set_status(order, 'cancelled', request.user, actor_side='buyer',
                                          reason=(request.data.get('reason') or '').strip() or "Annulée par la boutique")
                for credit_payment in order.payments.filter(method='credit', status='success'):
                    pay.refund(credit_payment, user=request.user)  # l'achat à crédit est annulé avec la commande
        elif action == 'pay':
            method = request.data.get('method')
            if method not in dict(Payment.METHODS) or method in pay.OFFLINE_METHODS:
                raise ValidationError({'method': 'Choisissez Orange Money ou Crédit boutique.'})
            balance = pay.reconciliation(order)['balance']
            try:
                amount = Decimal(str(request.data.get('amount') or balance))
            except InvalidOperation:
                raise ValidationError({'amount': 'Montant invalide.'})
            if amount <= 0 or amount > balance:
                raise ValidationError({'amount': f"Le montant doit être compris entre 1 et {balance} FCFA."})
            if method == 'credit':
                credit.draw(order, amount, request.user)
            else:
                pay.create_payment(order, amount, method, request.user, note='Paiement depuis l\'app boutique')
        elif action == 'return':
            returns_service.request_return(order, request.data.get('item'), request.data.get('quantity'),
                                           request.data.get('reason'), request.user,
                                           expiry_date=request.data.get('expiry_date') or None, note=request.data.get('note', ''))
        elif action == 'dispute':
            description = (request.data.get('description') or '').strip()
            if not description:
                raise ValidationError({'description': 'Décrivez le problème.'})
            Dispute.objects.create(order=order, complainant=request.user, description=description)
        else:
            raise NotFound("Action inconnue.")
        order = shop_orders(shop).prefetch_related('disputes').get(pk=order.pk)
        return Response(order_payload(order, request))


class ShopRestockView(APIView):
    """GET /boutique/restock/ : suggestions de réassort (habitudes de commande + ruptures constatées)."""

    def get(self, request):
        shop = my_shop(request)
        today = timezone.localdate()
        suggestions = []
        items = (OrderItem.objects.filter(order__buyer_pos=shop).exclude(order__status='cancelled')
                 .select_related('order', 'product_variant__product__point_of_sale'))
        by_variant = {}
        for item in items:
            by_variant.setdefault(item.product_variant_id, []).append(item)
        for variant_id, rows in by_variant.items():
            dates = sorted({r.order.date for r in rows})
            last = rows[-1]
            gaps = [(b - a).days for a, b in zip(dates, dates[1:]) if (b - a).days > 0]
            usual = median(gaps) if gaps else 14
            if (today - dates[-1]).days >= usual:
                variant = last.product_variant
                suggestions.append({
                    'variant': variant_id, 'name': last.name, 'supplier': variant.product.point_of_sale_id,
                    'supplier_name': variant.product.point_of_sale.name, 'price': variant.price,
                    'in_stock': variant.current_stock > 0,
                    'quantity': round(sum(r.quantity for r in rows) / len(rows)),
                    'reason': f"Vous commandez environ tous les {round(usual)} j ; dernière commande il y a {(today - dates[-1]).days} j.",
                })
        for check in latest_checks(AvailabilityCheck.objects.filter(point_of_sale=shop, status='rupture',
                                                                     checked_at__gte=timezone.now() - timedelta(days=30))):
            suggestions.append({'variant': None, 'name': str(check.product), 'supplier': None, 'supplier_name': None,
                                'price': None, 'in_stock': None, 'quantity': None,
                                'reason': f"Rupture constatée lors de la visite du {check.checked_at:%d/%m}."})
        return Response(suggestions)


class ShopFinancingView(APIView):
    """GET : éligibilité et dossiers. POST {order, amount} : demander un financement de stock."""

    def eligibility(self, shop):
        score = getattr(shop, 'lanfia_score', None) or scoring.compute(shop)
        partners = FinancingPartner.objects.filter(active=True, min_score__lte=score.score)
        eligible = score.data_sufficiency >= 60 and partners.exists()
        reason = ("Votre profil est présentable à un partenaire financier." if eligible else
                  "Historique encore insuffisant : continuez à commander et payer via l'app." if score.data_sufficiency < 60 else
                  f"Score actuel {score.score}/100 : aucun partenaire ne finance encore ce niveau.")
        ceiling = max((p.max_amount for p in partners), default=Decimal('0'))
        return {'eligible': eligible, 'score': score.score, 'grade': score.grade, 'reason': reason,
                'ceiling': ceiling, 'partners': [{'id': p.id, 'name': p.name, 'monthly_rate': p.monthly_rate,
                                                  'max_duration_days': p.max_duration_days} for p in partners]}

    def get(self, request):
        shop = my_shop(request)
        dossiers = FinancingDossier.objects.filter(point_of_sale=shop).select_related('partner', 'order')
        return Response({**self.eligibility(shop), 'dossiers': [{
            'id': d.id, 'status': d.status, 'status_label': d.get_status_display(), 'requested_amount': d.requested_amount,
            'approved_amount': d.approved_amount, 'disbursed_amount': d.disbursed_amount, 'disbursed_at': d.disbursed_at,
            'repaid_amount': d.repaid_amount, 'amount_due': d.amount_due, 'days_late': d.days_late,
            'decision_reason': d.decision_reason, 'due_date': d.due_date,
            'partner': d.partner.name if d.partner else None, 'order': d.order_id, 'is_late': d.is_late,
            'updated_at': d.updated_at} for d in dossiers]})

    def post(self, request):
        shop = my_shop(request)
        info = self.eligibility(shop)
        order = get_object_or_404(shop_orders(shop), pk=request.data.get('order')) if request.data.get('order') else None
        try:
            amount = Decimal(str(request.data.get('amount')))
        except (InvalidOperation, TypeError):
            raise ValidationError({'amount': 'Montant invalide.'})
        if amount <= 0:
            raise ValidationError({'amount': 'Indiquez le montant souhaité.'})
        # Éligible : plafond des partenaires. Sinon la demande part quand même, à étudier par le gestionnaire.
        if info['eligible'] and amount > info['ceiling']:
            raise ValidationError({'amount': f"Montant maximum : {info['ceiling']:.0f} FCFA."})
        if FinancingDossier.objects.filter(point_of_sale=shop, status__in=['preparation', 'transmis']).exists():
            raise ValidationError("Une demande est déjà en cours d'étude.")
        note = "Demande depuis l'app boutique"
        if not info['eligible']:
            note += f" · hors critères automatiques, à étudier : {info['reason']}"
        dossier = FinancingDossier.objects.create(
            point_of_sale=shop, order=order, requested_amount=amount, score_at_request=info['score'],
            note=note, created_by=request.user,
            history=[{'status': 'preparation', 'at': timezone.now().isoformat(), 'by': request.user.username}])
        log_event(shop, 'financement', f"Demande de financement de stock : {amount} FCFA", {'dossier_id': dossier.id},
                  actor=request.user, source='mobile')
        return Response({'id': dossier.id, 'status': dossier.status}, status=status.HTTP_201_CREATED)


class ShopConsentView(APIView):
    """POST {granted} : le commerçant accepte ou retire le partage de ses données avec les partenaires."""

    def post(self, request):
        shop = my_shop(request)
        shop.consent_data_sharing = bool(request.data.get('granted'))
        shop.consent_date = timezone.now() if shop.consent_data_sharing else None
        shop.save()
        return Response({'consent_data_sharing': shop.consent_data_sharing, 'consent_date': shop.consent_date})


class ShopPaymentStatusView(APIView):
    """GET /boutique/payments/<reference>/ : statut d'un paiement (rafraîchi par le partenaire ou le webhook)."""

    def get(self, request, reference):
        shop = my_shop(request)
        p = get_object_or_404(Payment, reference=reference, point_of_sale=shop)
        return Response({'reference': p.reference, 'status': p.status, 'status_label': p.get_status_display(),
                         'amount': p.amount, 'payment_link': p.payment_link, 'paid_at': p.paid_at})



class ShopCreditView(APIView):
    """GET /boutique/credit/ : mon crédit (plafond, disponible, échéances, remboursements)."""

    def get(self, request):
        shop = my_shop(request)
        line = CreditLine.objects.filter(point_of_sale=shop).first()
        if line is None:
            suggestion = credit.suggested_limit(shop)
            return Response({'status': 'aucun', 'status_label': 'Pas encore de crédit',
                             'can_request': True, 'suggested_limit': suggestion['limit'],
                             'reason': suggestion['reason'], 'drawdowns': [], 'repayments': []})
        data = credit.summary(line)
        data['repayments'] = [{'reference': r.reference, 'amount': r.amount, 'method_label': r.get_method_display(),
                               'status': r.status, 'status_label': r.get_status_display(),
                               'created_at': r.created_at, 'paid_at': r.paid_at} for r in line.repayments.all()[:30]]
        return Response(data)


class ShopCreditRequestView(APIView):
    """POST /boutique/credit/request/ : demander l'ouverture d'un crédit (étudiée depuis le dashboard)."""

    def post(self, request):
        shop = my_shop(request)
        if CreditLine.objects.filter(point_of_sale=shop).exists():
            raise ValidationError("Une ligne de crédit existe déjà pour votre boutique.")
        suggestion = credit.suggested_limit(shop)
        # Montant souhaité par le commerçant (facultatif) : sinon le plafond proposé. Le gestionnaire décide.
        try:
            wanted = Decimal(str(request.data.get('amount') or 0))
        except (InvalidOperation, TypeError):
            raise ValidationError({'amount': 'Montant invalide.'})
        limit = wanted if wanted > 0 else Decimal(str(suggestion['limit']))
        if limit <= 0:
            raise ValidationError({'amount': 'Indiquez le montant souhaité.'})
        note = "Demande depuis l'app boutique"
        if suggestion['limit'] <= 0 or limit > suggestion['limit']:
            note += f" · plafond proposé par LanfiaLink : {suggestion['limit']} FCFA ({suggestion['reason']})"
        line = credit.update_line(CreditLine(point_of_sale=shop, note=note), request.user,
                                  limit=limit, term_days=setting('credit_term_days'), status='demande')
        return Response(credit.summary(line), status=status.HTTP_201_CREATED)


class ShopCreditRepayView(APIView):
    """POST /boutique/credit/repay/ {amount, method} : rembourser mon crédit par Orange Money (défaut) ou Wave."""

    def post(self, request):
        shop = my_shop(request)
        line = get_object_or_404(CreditLine, point_of_sale=shop)
        try:
            amount = Decimal(str(request.data.get('amount')))
        except (InvalidOperation, TypeError):
            raise ValidationError({'amount': 'Montant invalide.'})
        method = request.data.get('method') or 'orange_money'
        if method not in pay.MOBILE_METHODS:
            raise ValidationError({'method': 'Remboursement par Wave, Orange Money, MTN MoMo ou Moov Money.'})
        repayment = credit.request_repayment(line, amount, request.user, method=method)
        return Response({'reference': repayment.reference, 'amount': repayment.amount, 'status': repayment.status,
                         'method_label': repayment.get_method_display(), 'payment_link': repayment.payment_link},
                        status=status.HTTP_201_CREATED)


class ShopCreditRepaymentStatusView(APIView):
    """GET /boutique/credit/repayments/<reference>/ : statut d'un remboursement."""

    def get(self, request, reference):
        shop = my_shop(request)
        r = get_object_or_404(CreditRepayment, reference=reference, point_of_sale=shop)
        return Response({'reference': r.reference, 'status': r.status, 'status_label': r.get_status_display(),
                         'amount': r.amount, 'paid_at': r.paid_at})


class ShopStockView(APIView):
    """
    GET  /boutique/stock/       mon stock : reçu par mes commandes, vendu, restant, et derniers mouvements
    POST /boutique/stock/sale/  {variant, quantity} : déclarer une vente (le stock baisse)
    """

    def get(self, request):
        shop = my_shop(request)
        return Response(stock_of(shop, request))

    @transaction.atomic
    def post(self, request):
        shop = my_shop(request)
        variant = get_object_or_404(ProductVariant.objects.select_for_update(of=('self',)).select_related('product'),
                                    pk=request.data.get('variant'), product__point_of_sale=shop)
        quantity = int(request.data.get('quantity') or 0)
        if quantity <= 0 or quantity > variant.current_stock:
            raise ValidationError({'quantity': f"Quantité invalide ({variant.current_stock} en stock)."})
        StockMovement.objects.create(product_variant=variant, type='sortie', quantity=quantity, user=request.user,
                                     reason=SALE_REASON)
        log_event(shop, 'vente', f"Vente déclarée : {quantity} × {variant.product.name}",
                  {'variant': variant.id, 'quantity': quantity})
        return Response(stock_of(shop, request), status=status.HTTP_201_CREATED)


SALE_REASON = "Vente déclarée par le point de vente"


def stock_of(pos, request=None):
    """Stock d'un point de vente ou d'un distributeur, avec ce qui est entré et sorti, produit par produit."""
    variants = (ProductVariant.objects.filter(product__point_of_sale=pos).select_related('product', 'format')
                .annotate(received=Sum('movements__quantity', filter=Q(movements__type='entree')),
                          sold=Sum('movements__quantity', filter=Q(movements__type='sortie')))
                .order_by('product__name'))
    movements = (StockMovement.objects.filter(product_variant__product__point_of_sale=pos)
                 .select_related('product_variant__product').order_by('-date')[:30])
    return {
        'point_of_sale': {'id': pos.id, 'name': pos.name, 'type': pos.type},
        'items': [{'variant': v.id, 'product': v.product.name, 'format': getattr(v.format, 'name', ''),
                   'thumbnail': variant_thumb(v, request),
                   'stock': v.current_stock, 'received': v.received or 0, 'sold': v.sold or 0,
                   'price': v.price, 'low': v.current_stock <= v.min_stock} for v in variants],
        'movements': [{'date': m.date, 'type': m.type, 'quantity': m.quantity, 'reason': m.reason or '',
                       'product': m.product_variant.product.name, 'origin': movement_origin(m),
                       'order': m.order_id, 'transfer': m.transfer_id,
                       'thumbnail': variant_thumb(m.product_variant, request)} for m in movements],
        'totals': {'units': sum(v.current_stock for v in variants), 'products': len(variants),
                   'value': sum(v.current_stock * v.price for v in variants)},
    }
