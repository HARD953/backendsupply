"""
Prix, promotions et retours (dashboard › Ventes & encaissements › Prix & promotions, Retours & avoirs).

  GET/POST   /pricing/promotions/                 promotions des distributeurs du périmètre
  PATCH/DEL  /pricing/promotions/<id>/
  GET        /pricing/tiers/?distributor=<id>     produits du distributeur et leurs tarifs par catégorie de client
  PUT        /pricing/tiers/                      {variant, category, price|null} (null : revenir au prix du produit)
  GET        /returns/?status=                    retours des commandes vendues ou achetées par le réseau
  POST       /returns/<id>/accept|refuse/          {note}
"""
from datetime import date
from decimal import Decimal, InvalidOperation

from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from api.models import PointOfSale, Product, ProductVariant
from api.product_images import variant_thumb
from api.scoping import is_super_user, points_of_sale_for

from ..models import CUSTOMER_CATEGORIES, PriceTier, Promotion, ReturnRequest
from ..services import orders as orders_service
from ..services import pricing
from ..services import returns as returns_service
from ..services.network import DISTRIBUTOR_NATURES


def my_distributors(user):
    qs = PointOfSale.objects.filter(nature__in=DISTRIBUTOR_NATURES, merged_into__isnull=True)
    return qs if is_super_user(user) else qs.filter(pk__in=points_of_sale_for(user).values('id'))


def promotion_data(p):
    return {
        'id': p.id, 'name': p.name, 'kind': p.kind, 'kind_label': p.get_kind_display(), 'label': pricing.describe(p),
        'percent': float(p.percent), 'min_quantity': p.min_quantity, 'free_quantity': p.free_quantity,
        'distributor': {'id': p.distributor_id, 'name': p.distributor.name},
        'products': [{'id': x.id, 'name': x.name} for x in p.products.all()],
        'categories': p.categories, 'loyalty_level': p.loyalty_level, 'start_date': p.start_date, 'end_date': p.end_date, 'active': p.active,
        'running': p.active and p.start_date <= date.today() <= p.end_date,
    }


def apply_promotion(request, promo, data):
    p = promo or Promotion(created_by=request.user)
    if 'distributor' in data or not promo:
        p.distributor = get_object_or_404(my_distributors(request.user), pk=data.get('distributor'))
    for field in ('name',):
        if field in data or not promo:
            if not (data.get(field) or '').strip():
                raise ValidationError({field: 'Champ obligatoire.'})
            setattr(p, field, data[field].strip()[:120])
    if 'kind' in data or not promo:
        if data.get('kind') not in dict(Promotion.KINDS):
            raise ValidationError({'kind': 'Type de promotion inconnu.'})
        p.kind = data['kind']
    try:
        for field, cast in (('percent', Decimal), ('min_quantity', int), ('free_quantity', int)):
            if field in data:
                setattr(p, field, cast(str(data[field] or 0)))
        for field in ('start_date', 'end_date'):
            if field in data or not promo:
                setattr(p, field, date.fromisoformat(data[field]))
    except (InvalidOperation, ValueError, TypeError, KeyError):
        raise ValidationError({'promotion': 'Valeurs invalides (taux, quantités ou dates).'})
    if p.end_date < p.start_date:
        raise ValidationError({'end_date': 'La fin précède le début.'})
    if p.kind in ('remise', 'palier') and not (0 < p.percent <= 90):
        raise ValidationError({'percent': 'Remise entre 0 et 90 %.'})
    if p.kind == 'palier' and p.min_quantity < 2:
        raise ValidationError({'min_quantity': 'Un palier commence à 2 unités au moins.'})
    if p.kind == 'gratuite' and (p.min_quantity < 1 or p.free_quantity < 1):
        raise ValidationError({'free_quantity': 'Indiquez la quantité achetée et la quantité offerte.'})
    if 'categories' in data:
        cats = [c for c in (data.get('categories') or []) if c in dict(CUSTOMER_CATEGORIES)]
        p.categories = cats
    if 'loyalty_level' in data:
        if (data.get('loyalty_level') or '') not in dict(Promotion.LOYALTY):
            raise ValidationError({'loyalty_level': 'Niveau de fidélité inconnu.'})
        p.loyalty_level = data.get('loyalty_level') or ''
    if 'active' in data:
        p.active = bool(data['active'])
    p.save()
    if 'products' in data:
        p.products.set(Product.objects.filter(pk__in=data.get('products') or [], point_of_sale=p.distributor))
    return p


class PromotionListView(APIView):
    def get(self, request):
        return Response([promotion_data(p) for p in pricing.visible_promotions(request.user)])

    def post(self, request):
        return Response(promotion_data(apply_promotion(request, None, request.data)), status=status.HTTP_201_CREATED)


class PromotionDetailView(APIView):
    def patch(self, request, pk):
        promo = get_object_or_404(pricing.visible_promotions(request.user), pk=pk)
        return Response(promotion_data(apply_promotion(request, promo, request.data)))

    def delete(self, request, pk):
        get_object_or_404(pricing.visible_promotions(request.user), pk=pk).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class PriceTierView(APIView):
    def get(self, request):
        dist = get_object_or_404(my_distributors(request.user), pk=request.query_params.get('distributor'))
        variants = ProductVariant.objects.filter(product__point_of_sale=dist).select_related('product', 'format').order_by('product__name')
        tiers = {}
        for t in PriceTier.objects.filter(variant__in=variants):
            tiers.setdefault(t.variant_id, {})[t.category] = float(t.price)
        return Response({
            'categories': [{'value': k, 'label': v} for k, v in CUSTOMER_CATEGORIES],
            'rows': [{'id': v.id, 'product_id': v.product_id, 'product': v.product.name, 'format': getattr(v.format, 'name', ''), 'price': float(v.price),
                      'thumbnail': variant_thumb(v, request), 'tiers': tiers.get(v.id, {})} for v in variants],
        })

    def put(self, request):
        variant = get_object_or_404(ProductVariant, pk=request.data.get('variant'),
                                    product__point_of_sale__in=my_distributors(request.user))
        category = request.data.get('category')
        if category not in dict(CUSTOMER_CATEGORIES):
            raise ValidationError({'category': 'Catégorie inconnue.'})
        if request.data.get('price') in (None, ''):
            PriceTier.objects.filter(variant=variant, category=category).delete()
            return Response({'variant': variant.id, 'category': category, 'price': None})
        try:
            price = Decimal(str(request.data['price']))
        except (InvalidOperation, TypeError):
            raise ValidationError({'price': 'Prix invalide.'})
        if price <= 0:
            raise ValidationError({'price': 'Le prix doit être positif.'})
        PriceTier.objects.update_or_create(variant=variant, category=category, defaults={'price': price})
        return Response({'variant': variant.id, 'category': category, 'price': float(price)})


# ─── Retours ────────────────────────────────────────────────────────────────

class ReturnListView(APIView):
    def get(self, request):
        orders = orders_service.orders_visible_to(request.user)
        qs = ReturnRequest.objects.filter(order__in=orders).select_related('item', 'order__point_of_sale', 'order__buyer_pos')
        if request.query_params.get('status'):
            qs = qs.filter(status=request.query_params['status'])
        rows = [returns_service.return_data(r) for r in qs[:500]]
        pending = [r for r in rows if r['status'] == 'demande']
        return Response({'rows': rows, 'summary': {
            'pending': len(pending), 'accepted_amount': sum(r['credit_amount'] for r in rows if r['status'] == 'accepte'),
            'by_reason': {label: sum(r['quantity'] for r in rows if r['reason'] == key and r['status'] != 'refuse')
                          for key, label in ReturnRequest.REASONS},
        }})


class ReturnDecisionView(APIView):
    def post(self, request, pk, action):
        ret = get_object_or_404(ReturnRequest.objects.filter(order__in=orders_service.orders_visible_to(request.user)), pk=pk)
        if orders_service.side_of(ret.order, request.user) not in ('seller', 'admin'):
            raise PermissionDenied("C'est le vendeur qui accepte ou refuse un retour.")
        if action not in ('accept', 'refuse'):
            raise ValidationError({'action': 'Action inconnue.'})
        ret = returns_service.decide(ret, action == 'accept', request.user, request.data.get('note', ''))
        return Response(returns_service.return_data(ret))
