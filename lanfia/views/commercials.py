"""
Commerciaux du réseau (dashboard › Équipes terrain › Commerciaux).

  GET  /network/commercials/                 liste : distributeur, stock confié, livraisons réservées, ventes 30 j, statut
  GET  /network/commercials/<id>/            fiche : tout ce qui lui est confié (stock à vendre, livraisons), ventes, visites
  POST /network/commercials/<id>/distributors/ {distributors: [id]} : autres distributeurs pour lesquels il travaille
  POST /network/commercials/<id>/deactivate/ plus de connexion ni de vente
  POST /network/commercials/<id>/activate/
"""
from datetime import timedelta
from decimal import Decimal

from django.db.models import F, Q, Sum
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from api.models import MobileVendor, Sale, SalePOS, VendorActivity
from api.product_images import absolutize
from api.scoping import can_supervise, establishments_of, is_super_user, points_of_sale_for

from ..models import Visit
from ..services.events import log_event
from ..services.network import field_sales, reserved_buyer


def commercials_for(user):
    """Équipe LanfiaLink : tous ; établissement : ceux de ses distributeurs ; superviseur : ceux de son périmètre."""
    qs = MobileVendor.objects.select_related('point_of_sale', 'point_of_sale__establishment', 'user')
    if is_super_user(user):
        return qs
    establishments = establishments_of(user)
    # Rattachés à un de ses distributeurs, ou liés à l'un d'eux (vendeur-livreur partagé)
    scope = Q(point_of_sale__establishment__in=establishments) | Q(distributors__establishment__in=establishments)
    if can_supervise(user):
        mine = points_of_sale_for(user)
        scope |= Q(point_of_sale__in=mine) | Q(distributors__in=mine)
    return qs.filter(scope).distinct()


def is_active(vendor):
    return vendor.status == 'actif' and (vendor.user is None or vendor.user.is_active)


def summary(vendor, since):
    acts = VendorActivity.objects.filter(vendor=vendor)
    # Reste réel = confié − vendu (le champ quantity_restante n'est recalculé qu'à la vente)
    open_acts = acts.filter(quantity_assignes__gt=F('quantity_sales')).select_related('related_order__buyer_pos')
    reserved = [a for a in open_acts if reserved_buyer(a)]
    pos_sales = SalePOS.objects.filter(vendor=vendor, created_at__date__gte=since)
    cart_sales = Sale.objects.filter(vendor=vendor, created_at__date__gte=since)
    amount = (pos_sales.aggregate(v=Sum('total_amount'))['v'] or Decimal('0')) + \
             (cart_sales.aggregate(v=Sum('total_amount'))['v'] or Decimal('0'))
    last_sale = max(filter(None, [
        SalePOS.objects.filter(vendor=vendor).order_by('-created_at').values_list('created_at', flat=True).first(),
        Sale.objects.filter(vendor=vendor).order_by('-created_at').values_list('created_at', flat=True).first(),
    ]), default=None)
    dist = vendor.point_of_sale
    others = list(vendor.distributors.exclude(pk=vendor.point_of_sale_id).order_by('name'))
    from ..models import DeliveryStop
    deliveries = DeliveryStop.objects.filter(run__driver=vendor, status='a_livrer', run__status__in=('planifiee', 'en_cours')).count()
    return {
        'id': vendor.id, 'name': f"{vendor.first_name} {vendor.last_name}".strip(), 'phone': vendor.phone,
        'email': vendor.email or (vendor.user.email if vendor.user else ''),
        'username': vendor.user.username if vendor.user else None, 'has_account': vendor.user is not None,
        'status': vendor.status, 'status_label': vendor.get_status_display(), 'active': is_active(vendor),
        'is_approved': vendor.is_approved, 'vehicle': vendor.get_vehicle_type_display(), 'zones': vendor.zones or [],
        'distributor': {'id': dist.id, 'name': dist.name, 'nature': dist.nature,
                        'establishment': dist.establishment.name if dist.establishment else None} if dist else None,
        'other_distributors': [{'id': d.id, 'name': d.name, 'nature': d.nature} for d in others],
        'deliveries_open': deliveries,
        'stock_in_hand': max(0, (acts.aggregate(n=Sum('quantity_assignes'))['n'] or 0) - (acts.aggregate(n=Sum('quantity_sales'))['n'] or 0)),
        'dotations_open': open_acts.count(),
        'reserved_deliveries': len(reserved),
        'sales_count': pos_sales.count() + cart_sales.count(), 'sales_amount': amount,
        'clients': len(set(pos_sales.values_list('customer_id', flat=True))) + cart_sales.values('customer_id').distinct().count(),
        'last_sale': last_sale, 'last_login': vendor.user.last_login if vendor.user else None,
        'joined': vendor.date_joined,
    }


class CommercialListView(APIView):
    def get(self, request):
        days = max(1, min(365, int(request.query_params.get('days') or 30)))
        since = timezone.localdate() - timedelta(days=days)
        rows = [summary(v, since) for v in commercials_for(request.user).order_by('first_name', 'last_name')]
        params = request.query_params
        if params.get('status') == 'active':
            rows = [r for r in rows if r['active']]
        elif params.get('status') == 'inactive':
            rows = [r for r in rows if not r['active']]
        if params.get('distributor'):
            rows = [r for r in rows if r['distributor'] and str(r['distributor']['id']) == params['distributor']]
        if params.get('search'):
            term = params['search'].lower()
            rows = [r for r in rows if term in f"{r['name']} {r['phone']} {r['username'] or ''} {' '.join(r['zones'])}".lower()]
        return Response({'days': days, 'rows': rows, 'totals': {
            'commercials': len(rows), 'active': sum(r['active'] for r in rows),
            'stock_in_hand': sum(r['stock_in_hand'] for r in rows),
            'reserved_deliveries': sum(r['reserved_deliveries'] for r in rows),
            'sales_amount': sum(r['sales_amount'] for r in rows), 'sales_count': sum(r['sales_count'] for r in rows),
        }})


class CommercialDetailView(APIView):
    def get(self, request, pk):
        vendor = get_object_or_404(commercials_for(request.user), pk=pk)
        since = timezone.localdate() - timedelta(days=30)
        data = summary(vendor, since)
        acts = (VendorActivity.objects.filter(vendor=vendor)
                .select_related('related_order__buyer_pos', 'related_order__point_of_sale').order_by('-timestamp')[:50])
        data['entrusted'] = entrusted(vendor, acts)
        data['recent_sales'] = absolutize(field_sales(vendor_ids=[vendor.id])[:30], request)
        data['visits_30d'] = Visit.objects.filter(agent=vendor.user, visited_at__date__gte=since).count() if vendor.user else 0
        return Response(data)


def entrusted(vendor, acts):
    """
    Tout ce qui est confié au vendeur-livreur, en une liste :
      - stock à vendre (dotations) : chargement du camion, commande d'un client à livrer en la vendant, dotation libre ;
      - livraisons de ses tournées : commande d'un client, transfert entre dépôts, achat à enlever chez le fabricant.
    """
    from ..models import DeliveryStop
    from ..services.operations import STOP_RELATED, stop_data
    rows = []
    for a in acts:
        o, buyer = a.related_order, reserved_buyer(a)
        if o is not None and o.kind == 'dotation':
            origin, label = 'camion', f"Chargement du camion · {o.point_of_sale.name}"
        elif o is not None and (o.buyer_pos_id or buyer):
            origin, label = 'commande', f"Commande #{o.id} de {(buyer or o.buyer_pos).name} · {o.point_of_sale.name}"
        elif o is not None:  # stock confié sans client désigné : il se vend à tout le monde
            origin, label = 'libre', f"Dotation · {o.point_of_sale.name}"
        else:
            origin, label = 'libre', "Dotation libre"
        remaining = max(0, a.quantity_assignes - a.quantity_sales)
        rows.append({
            'key': f"d{a.id}", 'mission': 'vendre', 'origin': origin, 'label': label, 'date': a.timestamp,
            'from': o.point_of_sale.name if o is not None else (vendor.point_of_sale.name if vendor.point_of_sale_id else ''),
            'to': ({'name': buyer.name, 'kind': 'pushcart' if buyer.type == 'pushcart' else 'pdv'} if buyer else None),
            'quantity': a.quantity_assignes, 'done': a.quantity_sales, 'remaining': remaining,
            'state': 'en_main' if remaining else 'termine', 'state_label': 'En main' if remaining else 'Tout vendu',
            'notes': a.notes or '',
        })
    stops = (DeliveryStop.objects.filter(run__driver=vendor).select_related('run', *STOP_RELATED)
             .prefetch_related('transfer__items__variant').order_by('-run__date', '-id')[:50])
    for s in stops:
        d = stop_data(s)
        qty = sum(i['quantity'] for i in d['items'])
        origin = {'achat': 'achat', 'transfert': 'transfert'}.get(d['kind'], 'livraison')
        label = {'achat': f"Achat {d['reference']}", 'transfert': f"Transfert #{d['reference']}"}.get(d['kind'], f"Commande #{d['reference']}")
        rows.append({
            'key': f"s{s.id}", 'mission': 'livrer', 'origin': origin, 'label': f"{label} · {d['kind_label']}",
            'date': s.run.date, 'from': (d['pickup'] or {}).get('name') or s.run.distributor.name,
            'to': {'name': d['shop']['name'] if d['shop'] else '', 'kind': 'depot' if d['kind'] in ('achat', 'transfert') else 'pdv'},
            'quantity': qty, 'done': qty if s.status == 'livree' else 0, 'remaining': qty if s.status == 'a_livrer' else 0,
            'state': s.status, 'state_label': s.get_status_display(), 'notes': s.failure_reason or '',
            'run': s.run_id,
        })
    # Ce qui reste à faire d'abord, puis le plus récent
    rows.sort(key=lambda r: (r['remaining'] == 0, -(r['date'].toordinal() if hasattr(r['date'], 'toordinal') else 0)))
    return rows


class CommercialDistributorsView(APIView):
    """POST {distributors: [id]} : les autres distributeurs pour lesquels le vendeur-livreur vend et livre."""

    def post(self, request, pk):
        from .performance import distributors_for
        if not (is_super_user(request.user) or can_supervise(request.user) or establishments_of(request.user).exists()):
            raise PermissionDenied("Réservé aux gestionnaires des vendeurs-livreurs.")
        vendor = get_object_or_404(commercials_for(request.user), pk=pk)
        ids = [int(i) for i in (request.data.get('distributors') or []) if str(i).isdigit()]
        allowed = distributors_for(request.user).filter(pk__in=ids, nature__startswith='distributeur').exclude(pk=vendor.point_of_sale_id)
        if len(set(ids) - {vendor.point_of_sale_id}) != allowed.count():
            raise ValidationError({'distributors': "Un des distributeurs choisis n'est pas dans votre périmètre."})
        vendor.distributors.set(allowed)
        if vendor.point_of_sale_id:
            log_event(vendor.point_of_sale, 'mise_a_jour',
                      f"Vendeur-livreur {vendor.first_name} {vendor.last_name} : distributeurs liés mis à jour",
                      {'vendor_id': vendor.id, 'distributors': list(allowed.values_list('id', flat=True))})
        return Response(summary(vendor, timezone.localdate() - timedelta(days=30)))


class CommercialToggleView(APIView):
    def post(self, request, pk, action):
        if not (is_super_user(request.user) or can_supervise(request.user) or establishments_of(request.user).exists()):
            raise PermissionDenied("Réservé aux gestionnaires des commerciaux.")
        vendor = get_object_or_404(commercials_for(request.user), pk=pk)
        if action not in ('activate', 'deactivate'):
            raise ValidationError({'action': "Action inconnue."})
        activate = action == 'activate'
        vendor.status = 'actif' if activate else 'inactif'
        vendor.save(update_fields=['status'])
        if vendor.user and vendor.user != request.user:
            # Désactivé : plus de connexion aux applications (les sessions ouvertes sont coupées par le serveur)
            vendor.user.is_active = activate
            vendor.user.save(update_fields=['is_active'])
        if vendor.point_of_sale_id:
            log_event(vendor.point_of_sale, 'mise_a_jour',
                      f"Commercial {vendor.first_name} {vendor.last_name} {'réactivé' if activate else 'désactivé'}",
                      {'vendor_id': vendor.id})
        return Response(summary(vendor, timezone.localdate() - timedelta(days=30)))


# ─── Stock camion (vente en van) ────────────────────────────────────────────

class VanListView(APIView):
    """GET /network/commercials/vans/?status=en_cours|clos : chargements des commerciaux visibles (stock camion)."""

    def get(self, request):
        from api.models import Order
        from ..services.vans import van_data
        vendors = commercials_for(request.user)
        qs = (Order.objects.filter(kind='dotation', vendor_activities__vendor__in=vendors)
              .select_related('point_of_sale').prefetch_related('items').distinct().order_by('-created_at'))
        if request.query_params.get('status') == 'clos':
            qs = qs.filter(status='delivered')
        elif request.query_params.get('status') != 'tous':
            qs = qs.filter(status='shipped')
        return Response([van_data(o) for o in qs[:100]])


class VanLoadView(APIView):
    """POST /network/commercials/vans/load/ {vendor, lines: [{variant, quantity}], note} : charger le camion."""

    def post(self, request):
        from ..services.vans import load_van, van_data
        vendor = get_object_or_404(commercials_for(request.user), pk=request.data.get('vendor'))
        distributor = None
        if request.data.get('distributor'):
            from api.models import PointOfSale
            distributor = get_object_or_404(PointOfSale, pk=request.data['distributor'])
        order = load_van(vendor, request.data.get('lines') or [], request.user, request.data.get('note') or '', distributor)
        from rest_framework import status
        return Response(van_data(order), status=status.HTTP_201_CREATED)


class VanCloseView(APIView):
    """POST /network/commercials/vans/<commande>/close/ {returned: {variante: quantité}, note} : retour et écart."""

    def post(self, request, pk):
        from api.models import Order
        from ..services.vans import close_van, van_data
        order = get_object_or_404(Order.objects.filter(kind='dotation', vendor_activities__vendor__in=commercials_for(request.user)).distinct(), pk=pk)
        returned = request.data.get('returned') if isinstance(request.data.get('returned'), dict) else {}
        order, gaps, value = close_van(order, returned, request.user, request.data.get('note') or '')
        return Response({**van_data(order), 'gaps': gaps, 'gap_value': float(value)})
