"""
Commandes depuis le dashboard (mêmes règles que l'app Commerce, voir services/orders.py).

  GET  /orders/partners/                 points qui peuvent commander pour ce compte, et leurs fournisseurs
  GET  /orders/catalog/?supplier=        produits en stock chez un fournisseur
  POST /orders/place/                    {buyer, supplier, items:[{variant, quantity}], notes, delivery_date}
  POST /orders/<id>/status/              {status, items: {item_id: quantité reçue}} (livraison)
  GET  /orders/<id>/history/             historique : statuts (qui, d'où), livraison, facture, paiements, retours
  POST /orders/<id>/approve/             {accept, note} : validation par un responsable (commande au-delà du seuil)
  POST /orders/<id>/backorder/           {action: deliver|drop, reason} : livrer ou abandonner le reliquat
  GET  /orders/policy/?distributor=      règles de commande d'un fournisseur ; PUT pour les modifier
  GET/POST /orders/schedules/            commandes programmées ; PATCH/DELETE /orders/schedules/<id>/
  GET  /orders/cancel-reasons/           motifs d'annulation proposés
  GET  /network/stock/?point_of_sale=    stock d'un point (reçu, vendu, restant, mouvements)
"""
from datetime import date

from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from api.models import Order, PointOfSale, ProductVariant
from api.product_images import variant_thumb
from api.serializers import OrderSerializer

from ..services import orders as service
from ..services import pricing
from .common import outlets_for
from .merchant import stock_of


def parse_day(value):
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


class OrderPartnersView(APIView):
    def get(self, request):
        buyers = service.buyers_for(request.user).order_by('name')[:500]
        return Response([{
            'id': b.id, 'name': b.name, 'nature': b.nature, 'type': b.type, 'commune': b.commune,
            'suppliers': [{'id': s.id, 'name': s.name, 'nature': s.nature, 'commune': s.commune}
                          for s in service.suppliers_for(b).order_by('name')[:200]],
        } for b in buyers])


class OrderCatalogView(APIView):
    def get(self, request):
        supplier = get_object_or_404(PointOfSale, pk=request.query_params.get('supplier'),
                                     nature__in=('distributeur_principal', 'distributeur_secondaire'))
        variants = (ProductVariant.objects.filter(product__point_of_sale=supplier, current_stock__gt=0)
                    .select_related('product', 'format').order_by('product__name'))
        # Prix du client choisi (tarif de sa catégorie, promotions en cours)
        buyer = PointOfSale.objects.filter(pk=request.query_params.get('buyer')).first() if request.query_params.get('buyer') else None
        promos = pricing.active_promotions(supplier, buyer)
        return Response([{'id': v.id, 'product': v.product.name, 'format': getattr(v.format, 'name', ''),
                          'thumbnail': variant_thumb(v, request), 'stock': v.current_stock,
                          **pricing.catalog_extras(v, buyer, promos)} for v in variants])


class OrderPlaceView(APIView):
    def post(self, request):
        buyer = get_object_or_404(service.buyers_for(request.user), pk=request.data.get('buyer'))
        supplier = get_object_or_404(PointOfSale, pk=request.data.get('supplier'))
        order = service.place_order(buyer, supplier, request.data.get('items') or [], request.user,
                                    notes=request.data.get('notes') or '',
                                    delivery_date=parse_day(request.data.get('delivery_date')),
                                    partial=bool(request.data.get('partial')))
        return Response(OrderSerializer(order, context={'request': request}).data, status=status.HTTP_201_CREATED)


class OrderStatusView(APIView):
    def post(self, request, pk):
        order = get_object_or_404(service.orders_visible_to(request.user), pk=pk)
        side = service.side_of(order, request.user)
        if side is None:
            raise PermissionDenied("Cette commande n'est ni vendue ni achetée par votre réseau.")
        order = service.set_status(order, request.data.get('status'), request.user, request.data.get('items') or {},
                                   None if side == 'admin' else side, reason=request.data.get('reason') or '',
                                   backorder=request.data.get('backorder', True) is not False)
        return Response(OrderSerializer(Order.objects.get(pk=order.pk), context={'request': request}).data)


def seller_order(request, pk):
    """Commande que le compte peut gérer comme fournisseur (ou équipe LanfiaLink)."""
    order = get_object_or_404(service.orders_visible_to(request.user), pk=pk)
    if service.side_of(order, request.user) not in ('seller', 'admin'):
        raise PermissionDenied("Seul le fournisseur peut faire cette action.")
    return order


class OrderApproveView(APIView):
    def post(self, request, pk):
        order = service.approve(seller_order(request, pk), request.user, bool(request.data.get('accept')),
                                request.data.get('note') or '')
        return Response(OrderSerializer(order, context={'request': request}).data)


class OrderBackorderView(APIView):
    def post(self, request, pk):
        order = seller_order(request, pk)
        if request.data.get('action') == 'drop':
            service.drop_backorder(order, request.user, request.data.get('reason') or '')
            return Response(OrderSerializer(Order.objects.get(pk=pk), context={'request': request}).data)
        new = service.deliver_backorder(order, request.user)
        return Response(OrderSerializer(new, context={'request': request}).data, status=status.HTTP_201_CREATED)


class OrderAssignView(APIView):
    """POST /orders/<id>/assign/ {vendor, note} : confie toute la commande à un commercial, qui la livre en la vendant."""

    def post(self, request, pk):
        from ..services.vans import assign_order
        order = seller_order(request, pk)
        # Un vendeur-livreur rattaché ou lié au distributeur de la commande
        from api.models import MobileVendor, vendors_of
        vendor = get_object_or_404(MobileVendor, pk=request.data.get('vendor'))
        if not vendors_of(order.point_of_sale).filter(pk=vendor.pk).exists():
            raise ValidationError({'vendor': f"Ce vendeur-livreur ne travaille pas pour {order.point_of_sale.name} : "
                                             "liez-le à ce distributeur dans sa fiche (Vendeurs-livreurs)."})
        assign_order(order, vendor, request.user, request.data.get('note') or '')
        return Response(OrderSerializer(Order.objects.get(pk=pk), context={'request': request}).data,
                        status=status.HTTP_201_CREATED)


class CancelReasonsView(APIView):
    def get(self, request):
        return Response(service.CANCEL_REASONS)


def policy_data(p, distributor):
    return {'distributor': distributor.id, 'distributor_name': distributor.name, 'nature': distributor.nature,
            'min_amount': float(p.min_amount) if p else 0, 'delivery_fee': float(p.delivery_fee) if p else 0,
            'free_delivery_from': float(p.free_delivery_from) if p else 0,
            'delivery_weekdays': p.delivery_weekdays if p else [], 'block_unpaid_days': p.block_unpaid_days if p else 0,
            'approval_threshold': float(p.approval_threshold) if p else 0,
            'invoice_secondaries': p.invoice_secondaries if p else True}


class OrderPolicyView(APIView):
    """Règles de commande d'un distributeur (minimum, frais, jours de livraison, impayés, validation)."""

    def distributor(self, request):
        from .performance import distributors_for
        raw = request.query_params.get('distributor') or request.data.get('distributor')
        return get_object_or_404(distributors_for(request.user), pk=raw)

    def get(self, request):
        from .performance import distributors_for
        raw = request.query_params.get('distributor')
        pos = distributors_for(request.user).filter(pk=raw).first()
        if pos is None:  # un acheteur lit les règles d'un fournisseur auquel il peut commander
            pos = next((s for b in service.buyers_for(request.user)[:50] for s in service.suppliers_for(b).filter(pk=raw)), None)
        if pos is None:
            from django.http import Http404
            raise Http404
        return Response(policy_data(service.policy_of(pos), pos))

    def put(self, request):
        from decimal import Decimal, InvalidOperation
        from rest_framework.exceptions import ValidationError
        from ..models import OrderPolicy
        pos = self.distributor(request)
        policy, _ = OrderPolicy.objects.get_or_create(distributor=pos)
        try:
            for field in ('min_amount', 'delivery_fee', 'free_delivery_from', 'approval_threshold'):
                if field in request.data:
                    value = Decimal(str(request.data.get(field) or 0))
                    if value < 0:
                        raise ValidationError({field: "Le montant doit être positif."})
                    setattr(policy, field, value)
        except InvalidOperation:
            raise ValidationError({'min_amount': "Montant invalide."})
        if 'delivery_weekdays' in request.data:
            days = request.data.get('delivery_weekdays') or []
            if not isinstance(days, list) or any(not isinstance(d, int) or d < 0 or d > 6 for d in days):
                raise ValidationError({'delivery_weekdays': "Jours invalides (0 = lundi … 6 = dimanche)."})
            policy.delivery_weekdays = sorted(set(days))
        if 'block_unpaid_days' in request.data:
            policy.block_unpaid_days = max(0, int(request.data.get('block_unpaid_days') or 0))
        if 'invoice_secondaries' in request.data:
            policy.invoice_secondaries = bool(request.data.get('invoice_secondaries'))
        policy.save()
        return Response(policy_data(policy, pos))


def schedule_data(s):
    names = ['Lun', 'Mar', 'Mer', 'Jeu', 'Ven', 'Sam', 'Dim']
    variants = {v.id: v for v in ProductVariant.objects.filter(id__in=[l.get('variant') for l in s.lines]).select_related('product', 'format')}
    return {'id': s.id, 'buyer': {'id': s.buyer_id, 'name': s.buyer.name}, 'supplier': {'id': s.supplier_id, 'name': s.supplier.name},
            'weekdays': s.weekdays, 'days_label': ', '.join(names[d] for d in sorted(s.weekdays)), 'active': s.active,
            'note': s.note, 'last_run': s.last_run, 'last_order': s.last_order_id, 'last_error': s.last_error,
            'lines': [{'variant': l.get('variant'), 'quantity': l.get('quantity'),
                       'product': (f"{variants[l['variant']].product.name} {getattr(variants[l['variant']].format, 'name', '') or ''}".strip()
                                   if l.get('variant') in variants else '—')} for l in s.lines]}


def visible_schedules(user):
    from ..models import OrderSchedule
    from api.scoping import is_super_user
    qs = OrderSchedule.objects.select_related('buyer', 'supplier')
    if is_super_user(user):
        return qs
    from django.db.models import Q
    buyers = service.buyers_for(user)
    from .performance import distributors_for
    return qs.filter(Q(buyer__in=buyers) | Q(supplier__in=distributors_for(user))).distinct()


def apply_schedule(request, schedule, data):
    from rest_framework.exceptions import ValidationError
    if 'weekdays' in data:
        days = data.get('weekdays') or []
        if not days or any(not isinstance(d, int) or d < 0 or d > 6 for d in days):
            raise ValidationError({'weekdays': "Choisissez au moins un jour (0 = lundi … 6 = dimanche)."})
        schedule.weekdays = sorted(set(days))
    if 'lines' in data:
        lines = [{'variant': int(l['variant']), 'quantity': int(l['quantity'])} for l in (data.get('lines') or [])
                 if l.get('variant') and int(l.get('quantity') or 0) > 0]
        if not lines:
            raise ValidationError({'lines': "Ajoutez au moins un produit."})
        if ProductVariant.objects.filter(id__in=[l['variant'] for l in lines], product__point_of_sale=schedule.supplier).count() != len({l['variant'] for l in lines}):
            raise ValidationError({'lines': "Un produit n'est pas au catalogue de ce fournisseur."})
        schedule.lines = lines
    if 'active' in data:
        schedule.active = bool(data.get('active'))
    if 'note' in data:
        schedule.note = (data.get('note') or '')[:200]
    schedule.save()
    return schedule


class OrderScheduleListView(APIView):
    def get(self, request):
        return Response([schedule_data(s) for s in visible_schedules(request.user)[:200]])

    def post(self, request):
        """{from_order} : programme une commande existante ; ou {buyer, supplier, lines, weekdays}."""
        from ..models import OrderSchedule
        from rest_framework.exceptions import ValidationError
        data = dict(request.data)
        if request.data.get('from_order'):
            order = get_object_or_404(service.orders_visible_to(request.user), pk=request.data['from_order'])
            if not order.buyer_pos_id:
                raise ValidationError({'from_order': "Cette commande n'a pas de client."})
            buyer, supplier = order.buyer_pos, order.point_of_sale
            data.setdefault('lines', [{'variant': i.product_variant_id, 'quantity': i.quantity}
                                      for i in order.items.all() if i.product_variant_id and i.price])
        else:
            buyer = get_object_or_404(service.buyers_for(request.user), pk=request.data.get('buyer'))
            supplier = get_object_or_404(PointOfSale, pk=request.data.get('supplier'))
        if not service.suppliers_for(buyer).filter(pk=supplier.pk).exists():
            raise ValidationError({'supplier': "Ce client ne peut pas commander à ce fournisseur."})
        schedule = apply_schedule(request, OrderSchedule(buyer=buyer, supplier=supplier, created_by=request.user,
                                                        weekdays=[0]), {**data, 'weekdays': data.get('weekdays') or []})
        return Response(schedule_data(schedule), status=status.HTTP_201_CREATED)


class OrderScheduleDetailView(APIView):
    def patch(self, request, pk):
        return Response(schedule_data(apply_schedule(request, get_object_or_404(visible_schedules(request.user), pk=pk), request.data)))

    def delete(self, request, pk):
        get_object_or_404(visible_schedules(request.user), pk=pk).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class OrderHistoryView(APIView):
    def get(self, request, pk):
        order = get_object_or_404(service.orders_visible_to(request.user).select_related('customer__user'), pk=pk)
        return Response(service.order_history(order))


class PointStockView(APIView):
    def get(self, request):
        pos = get_object_or_404(outlets_for(request), pk=request.query_params.get('point_of_sale'))
        return Response(stock_of(pos, request))
