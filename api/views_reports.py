"""Rapports de ventes, de stock et de performance, limités au périmètre de l'utilisateur."""
from datetime import timedelta
from decimal import Decimal

from django.db.models import Count, DecimalField, F, Q, Sum, Value
from django.db.models.functions import Coalesce, TruncDay
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Category, Order, OrderItem, Product, ProductVariant
from .scoping import points_of_sale_for
from .serializers_reports import (
    CategorySalesSerializer,
    InventoryReportSerializer,
    POSPerformanceSerializer,
    SalesReportSerializer,
)

VALID_ORDER_STATUSES = ['confirmed', 'shipped', 'delivered']
MONEY = DecimalField(max_digits=18, decimal_places=2)
ZERO = Value(Decimal('0'), output_field=MONEY)


def period_from(request, default_days=30):
    """Retourne (nb_jours, date_début, date_fin) à partir du paramètre ?days=."""
    try:
        days = max(1, int(request.query_params.get('days', default_days)))
    except (TypeError, ValueError):
        days = default_days
    end_date = timezone.now().date()
    return days, end_date - timedelta(days=days), end_date


def scoped_orders(user, start_date, end_date):
    outlets = points_of_sale_for(user)
    return Order.objects.filter(
        Q(point_of_sale__in=outlets) | Q(buyer_pos__in=outlets),
        date__range=[start_date, end_date],
        status__in=VALID_ORDER_STATUSES,
    )


class SalesAnalyticsView(APIView):
    def get(self, request):
        days, start_date, end_date = period_from(request)
        orders = scoped_orders(request.user, start_date, end_date)

        total_sales = orders.aggregate(total=Sum('total'))['total'] or Decimal('0')
        total_orders = orders.count()

        best_sellers = (
            OrderItem.objects.filter(order__in=orders)
            .values('product_variant__product__name')
            .annotate(
                total_sold=Sum('quantity'),
                revenue=Sum(F('quantity') * F('price'), output_field=MONEY),
            )
            .order_by('-revenue')[:5]
        )

        data = {
            'period': f"{days} derniers jours",
            'total_sales': total_sales,
            'total_orders': total_orders,
            'average_order_value': total_sales / total_orders if total_orders else 0,
            'best_selling_products': list(best_sellers),
        }
        return Response(SalesReportSerializer(data).data)


class InventoryStatusView(APIView):
    def get(self, request):
        variants = ProductVariant.objects.filter(
            product__point_of_sale__in=points_of_sale_for(request.user)
        )
        data = {
            'total_products': Product.objects.filter(
                point_of_sale__in=points_of_sale_for(request.user)
            ).count(),
            'low_stock_items': variants.filter(
                current_stock__gt=0, current_stock__lte=F('min_stock')
            ).count(),
            'out_of_stock_items': variants.filter(current_stock=0).count(),
            'overstocked_items': variants.filter(current_stock__gt=F('max_stock')).count(),
            'stock_value': variants.aggregate(
                total=Sum(F('current_stock') * F('price'), output_field=MONEY)
            )['total'] or 0,
        }
        return Response(InventoryReportSerializer(data).data)


class POSPerformanceView(APIView):
    def get(self, request):
        _, start_date, end_date = period_from(request)
        in_period = Q(
            orders__date__range=[start_date, end_date],
            orders__status__in=VALID_ORDER_STATUSES,
        )
        pos_list = points_of_sale_for(request.user).annotate(
            total_sales=Coalesce(Sum('orders__total', filter=in_period), ZERO, output_field=MONEY),
            total_orders=Count('orders', filter=in_period),
        ).order_by('-total_sales')
        return Response(POSPerformanceSerializer(pos_list, many=True).data)


class CategorySalesView(APIView):
    def get(self, request):
        _, start_date, end_date = period_from(request)
        orders = scoped_orders(request.user, start_date, end_date)
        total_sales = orders.aggregate(total=Sum('total'))['total'] or Decimal('0')

        categories = Category.objects.annotate(
            total_sales=Coalesce(
                Sum(
                    'products__variants__order_items__total',
                    filter=Q(products__variants__order_items__order__in=orders),
                ),
                ZERO,
                output_field=MONEY,
            )
        ).filter(total_sales__gt=0).order_by('-total_sales')

        result = [
            {
                'id': category.id,
                'name': category.name,
                'total_sales': category.total_sales,
                'percentage': round(category.total_sales / total_sales * 100, 2) if total_sales else 0,
            }
            for category in categories
        ]
        return Response(CategorySalesSerializer(result, many=True).data)


class SalesTrendView(APIView):
    def get(self, request):
        _, start_date, end_date = period_from(request)
        daily_sales = (
            scoped_orders(request.user, start_date, end_date)
            .annotate(day=TruncDay('date'))
            .values('day')
            .annotate(total_sales=Sum('total'), order_count=Count('id'))
            .order_by('day')
        )
        return Response(list(daily_sales))
