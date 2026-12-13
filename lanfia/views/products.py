"""
Performance des produits, jours de stock, effet des promotions, lots et dates limites.

  GET        /performance/products/?start=&end=&search=   une ligne par produit (ventes, rayon, prix, stock)
  GET        /performance/products/<id>/?start=&end=      fiche : par commune, par distributeur, tendance, stock, lancement
  GET        /performance/stock-cover/?distributor=       jours de stock par dépôt et produit
  GET        /pricing/promotions/<id>/effect/             effet d'une promotion (volumes, coût, retour)
  GET/POST   /stock-lots/?distributor=&status=            lots et dates limites (premier périmé, premier sorti)
  DELETE     /stock-lots/<id>/
"""
from datetime import date

from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from api.models import PointOfSale, Product, ProductVariant
from api.scoping import is_super_user, points_of_sale_for

from ..models import StockLot
from ..services import pricing
from ..services import products as svc
from ..services.network import DISTRIBUTOR_NATURES
from .performance import distributors_for, parse_day


def scope(user):
    """Dépôts visibles, produits suivis (catalogues des principaux de ces dépôts) et points de vente."""
    dists = (PointOfSale.objects.filter(nature__in=DISTRIBUTOR_NATURES, merged_into__isnull=True)
             if is_super_user(user) else distributors_for(user))
    dist_ids = list(dists.values_list('id', flat=True))
    principals = set(dists.filter(nature='distributeur_principal').values_list('id', flat=True))
    principals |= set(dists.exclude(parent__isnull=True).values_list('parent_id', flat=True))
    # Produits d'origine : catalogue des principaux, et produits créés directement dans un dépôt (pas reçus d'un autre)
    products = (Product.objects.filter(point_of_sale_id__in=principals | set(dist_ids))
                .exclude(variants__source_variant__isnull=False).distinct().select_related('point_of_sale').order_by('name'))
    universe = None if is_super_user(user) else list(points_of_sale_for(user).filter(nature='pdv').values_list('id', flat=True))
    return (None if is_super_user(user) else dist_ids), dist_ids, products, universe


def period(request):
    today = timezone.localdate()
    start = parse_day(request.query_params.get('start'), today.replace(day=1))
    end = parse_day(request.query_params.get('end'), today)
    if end < start:
        raise ValidationError({'date': 'La fin précède le début.'})
    return start, end


class ProductListView(APIView):
    def get(self, request):
        start, end = period(request)
        dist_filter, _, products, universe = scope(request.user)
        q = (request.query_params.get('search') or '').strip()
        if q:
            products = products.filter(name__icontains=q)
        rows = [svc.summary(p, start, end, dist_filter, universe) for p in products[:200]]
        return Response({'start': start, 'end': end, 'rows': sorted(rows, key=lambda r: -r['ca'])})


class ProductDetailView(APIView):
    def get(self, request, pk):
        start, end = period(request)
        dist_filter, _, products, universe = scope(request.user)
        product = get_object_or_404(products, pk=pk)
        return Response(svc.detail(product, start, end, dist_filter, universe))


class StockCoverView(APIView):
    def get(self, request):
        _, dist_ids, _, _ = scope(request.user)
        if request.query_params.get('distributor'):
            dist_ids = [d for d in dist_ids if str(d) == request.query_params['distributor']]
        return Response(svc.stock_cover(dist_ids))


class PromotionEffectView(APIView):
    def get(self, request, pk):
        promo = get_object_or_404(pricing.visible_promotions(request.user), pk=pk)
        return Response(svc.promotion_effect(promo))


class StockLotListView(APIView):
    def get(self, request):
        _, dist_ids, _, _ = scope(request.user)
        if request.query_params.get('distributor'):
            dist_ids = [d for d in dist_ids if str(d) == request.query_params['distributor']]
        variants = (ProductVariant.objects.filter(product__point_of_sale_id__in=dist_ids, lots__isnull=False).distinct()
                    .select_related('product', 'product__point_of_sale', 'format'))
        rows = svc.lots_status(variants)
        if request.query_params.get('status'):
            rows = [r for r in rows if r['status'] == request.query_params['status']]
        return Response({'rows': rows, 'summary': {
            'perime': sum(r['remaining'] for r in rows if r['status'] == 'perime'),
            'critique': sum(r['remaining'] for r in rows if r['status'] == 'critique'),
            'attention': sum(r['remaining'] for r in rows if r['status'] == 'attention'),
            'value_at_risk': sum(r['value_at_risk'] for r in rows),
        }})

    def post(self, request):
        _, dist_ids, _, _ = scope(request.user)
        variant = get_object_or_404(ProductVariant, pk=request.data.get('variant'), product__point_of_sale_id__in=dist_ids)
        try:
            expiry = date.fromisoformat(request.data.get('expiry_date'))
            received = date.fromisoformat(request.data.get('received_at') or timezone.localdate().isoformat())
            quantity = int(request.data.get('quantity'))
        except (TypeError, ValueError):
            raise ValidationError({'lot': 'Date limite, date de réception ou quantité invalide.'})
        number = (request.data.get('lot_number') or '').strip()
        if not number:
            raise ValidationError({'lot_number': 'Numéro de lot obligatoire (il figure sur le carton).'})
        if quantity <= 0:
            raise ValidationError({'quantity': 'Quantité positive attendue.'})
        lot = StockLot.objects.create(variant=variant, lot_number=number[:60], expiry_date=expiry, quantity=quantity,
                                      received_at=received, note=(request.data.get('note') or '')[:200], created_by=request.user)
        return Response({'id': lot.id}, status=status.HTTP_201_CREATED)


class StockLotTraceView(APIView):
    """GET /stock-lots/<id>/trace/ : commandes et clients qui ont reçu ce lot (rappel de produits)."""

    def get(self, request, pk):
        from ..services.products import lot_trace
        _, dist_ids, _, _ = scope(request.user)
        return Response(lot_trace(get_object_or_404(StockLot.objects.select_related('variant__product'), pk=pk,
                                                    variant__product__point_of_sale_id__in=dist_ids)))


class StockLotDetailView(APIView):
    def delete(self, request, pk):
        _, dist_ids, _, _ = scope(request.user)
        get_object_or_404(StockLot, pk=pk, variant__product__point_of_sale_id__in=dist_ids).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
