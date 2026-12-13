"""
Opérations du dépôt et du terrain (voir services/operations.py, services/billing.py, services/notify.py).

  Facturation
    GET        /invoices/?kind=&distributor=&start=&end=&search=     factures et avoirs émis ou reçus
    GET        /invoices/<id>/                                        facture complète (impression)
    POST       /invoices/issue/                                       {order} facture d'une commande livrée
    GET/PUT    /billing/profile/?distributor=<id>                     identité de facturation du dépôt
    GET        /accounting/export/?distributor=&start=&end=[&as=csv]  journaux ventes et encaissements
  Livraisons
    GET/POST   /deliveries/runs/                                      tournées ; {distributor, date, orders[], transfers[], purchases[], driver?, vehicle?}
    GET        /deliveries/runs/<id>/                                 tournée et bon de livraison
    POST       /deliveries/runs/<id>/start/
    GET        /deliveries/options/?distributor=<id>                  achats, transferts et commandes à livrer, vendeurs-livreurs
    POST       /deliveries/stops/<id>/deliver|fail/                   {recipient_name, latitude, longitude, photo} | {reason}
    GET        /mobile-vendor/deliveries/                             tournées du vendeur-livreur connecté
    POST       /mobile-vendor/deliveries/stops/<id>/deliver|fail/
  Remise des espèces
    GET        /cash/pending/?distributor=                            espèces à remettre par commercial
    GET        /cash/pending/<vendor>/                                détail des encaissements
    GET/POST   /cash/handovers/                                       remises ; {vendor, amount_counted, note}
    GET        /mobile-vendor/cash/                                   mes espèces à remettre
  Inventaire physique
    GET/POST   /stock-counts/                                         {distributor, note}
    GET/PATCH  /stock-counts/<id>/                                    {values: {ligne: quantité}}
    POST       /stock-counts/<id>/validate|cancel/
  Achats au fabricant
    GET/POST   /supplier-orders/                                      {distributor, supplier, lines[], expected_date, note}
    GET/PATCH  /supplier-orders/<id>/
    POST       /supplier-orders/<id>/send|cancel|receive/             receive : {receipts: [{line, quantity, lot_number, expiry_date}]}
    GET        /supplier-orders/options/?distributor=                 fournisseurs, produits, quantités suggérées
  Notifications et concurrence
    POST/DEL   /push/devices/                                         {token, app}
    GET/POST   /competition/observations/?point_of_sale=
    GET        /competition/summary/?days=
"""
from collections import defaultdict
from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from api.models import MobileVendor, Order, Supplier
from api.scoping import current_vendor, is_super_user, own_brands, points_of_sale_for

from ..models import (AvailabilityCheck, BillingProfile, Brand, CashHandover, CompetitorObservation, DeliveryRun,
                      DeliveryStop, Invoice, PushDevice, StockCount, SupplierOrder)
from ..services import billing
from ..services import operations as ops
from .performance import distributors_for, parse_day


def pick_distributor(request, required=True):
    raw = request.data.get('distributor') if request.method not in ('GET', 'DELETE') else request.query_params.get('distributor')
    qs = distributors_for(request.user)
    if raw:
        return get_object_or_404(qs, pk=raw)
    if required:
        only = list(qs[:2])
        if len(only) == 1:
            return only[0]
        raise ValidationError({'distributor': 'Choisissez le dépôt.'})
    return None


def period(request, default_days=30):
    end = parse_day(request.query_params.get('end'), None) or timezone.localdate()
    start = parse_day(request.query_params.get('start'), None) or end - timedelta(days=default_days - 1)
    return start, end


# ─── Facturation ─────────────────────────────────────────────────────────────

def visible_invoices(user):
    qs = Invoice.objects.select_related('seller', 'buyer', 'related')
    if is_super_user(user):
        return qs
    mine = points_of_sale_for(user).values('id')
    return qs.filter(Q(seller__in=mine) | Q(buyer__in=mine))


def invoice_row(inv):
    return {'id': inv.id, 'kind': inv.kind, 'kind_label': inv.get_kind_display(), 'number': inv.number,
            'issued_at': inv.issued_at, 'due_date': inv.due_date, 'order': inv.order_id,
            'seller': inv.seller_snapshot.get('trade_name') or inv.seller.name,
            'buyer': inv.buyer_snapshot.get('trade_name') or (inv.buyer.name if inv.buyer_id else ''),
            'related': inv.related.number if inv.related_id else None,
            'total_ht': float(inv.total_ht), 'total_vat': float(inv.total_vat), 'total_ttc': float(inv.total_ttc)}


class InvoiceListView(APIView):
    def get(self, request):
        qs = visible_invoices(request.user)
        start, end = period(request, 90)
        qs = qs.filter(issued_at__gte=start, issued_at__lte=end)
        if request.query_params.get('kind') in ('facture', 'avoir'):
            qs = qs.filter(kind=request.query_params['kind'])
        if request.query_params.get('distributor'):
            qs = qs.filter(seller_id=request.query_params['distributor'])
        search = (request.query_params.get('search') or '').strip()
        if search:
            q = Q(number__icontains=search) | Q(buyer__name__icontains=search)
            if search.lstrip('#').isdigit():
                q |= Q(order_id=int(search.lstrip('#')))
            qs = qs.filter(q)
        rows = [invoice_row(i) for i in qs[:500]]
        factures = [r for r in rows if r['kind'] == 'facture']
        avoirs = [r for r in rows if r['kind'] == 'avoir']
        return Response({'rows': rows, 'start': start, 'end': end, 'summary': {
            'factures': len(factures), 'avoirs': len(avoirs),
            'ttc': sum(r['total_ttc'] for r in factures) - sum(r['total_ttc'] for r in avoirs),
            'ht': sum(r['total_ht'] for r in factures) - sum(r['total_ht'] for r in avoirs),
            'vat': sum(r['total_vat'] for r in factures) - sum(r['total_vat'] for r in avoirs)}})


class InvoiceDetailView(APIView):
    def get(self, request, pk):
        return Response(billing.invoice_data(get_object_or_404(visible_invoices(request.user), pk=pk)))


class InvoiceIssueView(APIView):
    def post(self, request):
        order = get_object_or_404(Order.objects.filter(point_of_sale__in=distributors_for(request.user)),
                                  pk=request.data.get('order'))
        if order.status != 'delivered':
            raise ValidationError({'order': 'Une facture s’émet sur une commande livrée.'})
        return Response(billing.invoice_data(billing.issue_for_order(order, request.user)), status=status.HTTP_201_CREATED)


PROFILE_FIELDS = ('legal_name', 'ncc', 'rccm', 'tax_regime', 'address', 'phone', 'email', 'vat_registered', 'vat_rate',
                  'prices_include_vat', 'invoice_prefix', 'credit_prefix', 'payment_terms_days', 'footer')


def profile_data(pos, p):
    data = {f: getattr(p, f) for f in PROFILE_FIELDS} if p else {
        'legal_name': pos.name, 'ncc': '', 'rccm': '', 'tax_regime': '', 'address': pos.address or '',
        'phone': pos.phone or '', 'email': pos.email or '', 'vat_registered': True, 'vat_rate': 18,
        'prices_include_vat': True, 'invoice_prefix': 'FAC', 'credit_prefix': 'AV', 'payment_terms_days': 0, 'footer': ''}
    data['vat_rate'] = float(data['vat_rate'])
    return {**data, 'distributor': {'id': pos.id, 'name': pos.name}, 'configured': p is not None}


class BillingProfileView(APIView):
    def get(self, request):
        pos = pick_distributor(request)
        return Response(profile_data(pos, billing.profile_of(pos)))

    def put(self, request):
        pos = pick_distributor(request)
        p = billing.profile_of(pos) or BillingProfile(point_of_sale=pos)
        for f in PROFILE_FIELDS:
            if f in request.data:
                setattr(p, f, request.data[f] if request.data[f] is not None else '')
        if not (p.legal_name or '').strip():
            raise ValidationError({'legal_name': 'La raison sociale est obligatoire.'})
        for f in ('invoice_prefix', 'credit_prefix'):
            if not str(getattr(p, f) or '').strip():
                raise ValidationError({f: 'Préfixe obligatoire.'})
        try:
            p.full_clean(exclude=['point_of_sale'])
        except Exception as e:
            raise ValidationError(getattr(e, 'message_dict', {'profile': str(e)}))
        p.save()
        return Response(profile_data(pos, p))


class AccountingExportView(APIView):
    def get(self, request):
        sellers = distributors_for(request.user)
        if request.query_params.get('distributor'):
            sellers = sellers.filter(pk=request.query_params['distributor'])
        start, end = period(request)
        rows = ops.accounting_entries(sellers, start, end)
        if request.query_params.get('as') == 'csv':
            resp = HttpResponse(ops.accounting_csv(rows), content_type='text/csv; charset=utf-8')
            resp['Content-Disposition'] = f'attachment; filename="ecritures-{start}-{end}.csv"'
            return resp
        return Response({'start': start, 'end': end, 'totals': ops.accounting_totals(rows), 'accounts': ops.ACCOUNTS,
                         'rows': [{**r, 'debit': float(r['debit']), 'credit': float(r['credit'])} for r in rows[:300]],
                         'count': len(rows)})


# ─── Livraisons ──────────────────────────────────────────────────────────────

def visible_runs(user):
    return DeliveryRun.objects.filter(distributor__in=distributors_for(user)).select_related('distributor')


class DeliveryRunListView(APIView):
    def get(self, request):
        qs = visible_runs(request.user)
        if request.query_params.get('status'):
            qs = qs.filter(status=request.query_params['status'])
        if request.query_params.get('distributor'):
            qs = qs.filter(distributor_id=request.query_params['distributor'])
        return Response([ops.run_data(r) for r in qs[:200]])

    def post(self, request):
        pos = pick_distributor(request)
        driver = None
        if request.data.get('driver'):
            driver = get_object_or_404(ops.drivers_for(pos), pk=request.data['driver'])
        day = parse_day(request.data.get('date'), None) or timezone.localdate()
        run = ops.create_run(pos, day, list(request.data.get('orders') or []), request.user, driver=driver,
                             vehicle=request.data.get('vehicle') or '', note=request.data.get('note') or '',
                             driver_name=request.data.get('driver_name') or '',
                             transfer_ids=list(request.data.get('transfers') or []),
                             purchase_ids=list(request.data.get('purchases') or []),
                             fleet_vehicle=get_object_or_404(pos.vehicles.filter(status='actif'), pk=request.data['fleet_vehicle'])
                             if request.data.get('fleet_vehicle') else None)
        return Response(ops.run_data(run, detail=True), status=status.HTTP_201_CREATED)


class DeliveryRunDetailView(APIView):
    def get(self, request, pk):
        run = get_object_or_404(visible_runs(request.user), pk=pk)
        data = ops.run_data(run, detail=True)
        data['stops'] = [ops.stop_data(s, request) for s in run.stops.select_related(*ops.STOP_RELATED)]
        data['seller'] = billing.party(run.distributor)
        return Response(data)

    def delete(self, request, pk):
        run = get_object_or_404(visible_runs(request.user), pk=pk)
        if run.status != 'planifiee':
            raise ValidationError({'status': 'Une tournée partie ne se supprime pas.'})
        run.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class DeliveryRunStartView(APIView):
    def post(self, request, pk):
        run = ops.start_run(get_object_or_404(visible_runs(request.user), pk=pk), request.user)
        return Response(ops.run_data(run, detail=True))


class DeliveryOptionsView(APIView):
    def get(self, request):
        pos = pick_distributor(request)
        orders = [{'id': o.id, 'date': o.date, 'status': o.status, 'status_label': o.get_status_display(),
                   'total': float(o.total or 0), 'shop': o.buyer_pos.name if o.buyer_pos_id else '',
                   'commune': o.buyer_pos.commune if o.buyer_pos_id else '',
                   'quartier': o.buyer_pos.quartier if o.buyer_pos_id else ''} for o in ops.deliverable_orders(pos)]
        transfers = [{'id': t.id, 'sent_at': t.sent_at, 'origin': t.origin, 'origin_label': t.get_origin_display(),
                      'secondary': t.destination.name, 'commune': t.destination.commune,
                      'units': sum(i.quantity_sent for i in t.items.all()),
                      'value': float(sum((i.variant.price or 0) * i.quantity_sent for i in t.items.all()))}
                     for t in ops.deliverable_transfers(pos)]
        purchases = [{'id': p.id, 'number': p.number, 'supplier': p.supplier.name, 'status': p.status,
                      'status_label': p.get_status_display(), 'expected_date': p.expected_date,
                      'units': sum(line.quantity - line.received for line in p.lines.all()),
                      'value': float(sum(line.unit_cost * (line.quantity - line.received) for line in p.lines.all()))}
                     for p in ops.deliverable_purchases(pos)]
        # Vendeurs-livreurs du dépôt d'abord, puis ceux des autres dépôts de l'établissement
        drivers = sorted(({'id': v.id, 'name': f"{v.first_name} {v.last_name}".strip(), 'phone': v.phone,
                           'vehicle': getattr(getattr(v, 'fleet_vehicle', None), 'name', None) or v.vehicle_id or '',
                           'depot': v.point_of_sale.name, 'same_depot': v.point_of_sale_id == pos.id}
                          for v in ops.drivers_for(pos).select_related('point_of_sale', 'fleet_vehicle')),
                         key=lambda d: (not d['same_depot'], d['name']))
        vehicles = [{'id': v.id, 'name': v.name, 'kind_label': v.get_kind_display(), 'vendor': v.vendor_id}
                    for v in pos.vehicles.filter(status='actif')]
        return Response({'orders': orders, 'transfers': transfers, 'purchases': purchases, 'drivers': drivers,
                         'vehicles': vehicles, 'nature': pos.nature})


def _float(v):
    try:
        return float(v) if v not in (None, '') else None
    except (TypeError, ValueError):
        return None


def stop_action(request, stop, action):
    if action == 'deliver':
        received, receipts = request.data.get('received'), request.data.get('receipts')
        if isinstance(received, str):  # envoi multipart (avec photo) : les quantités arrivent en JSON
            import json
            try:
                received = json.loads(received)
            except ValueError:
                received = None
        stop = ops.deliver_stop(stop, request.user, recipient_name=request.data.get('recipient_name') or '',
                                latitude=_float(request.data.get('latitude')), longitude=_float(request.data.get('longitude')),
                                photo=request.FILES.get('photo'), received=received if isinstance(received, dict) else None,
                                receipts=receipts if isinstance(receipts, list) else None)
    elif action == 'fail':
        stop = ops.fail_stop(stop, request.user, request.data.get('reason') or '')
    else:
        raise ValidationError({'action': 'Action inconnue.'})
    return Response(ops.stop_data(stop, request))


class DeliveryStopActionView(APIView):
    def post(self, request, pk, action):
        stop = get_object_or_404(DeliveryStop.objects.filter(run__in=visible_runs(request.user)), pk=pk)
        return stop_action(request, stop, action)


def my_runs(user):
    """Tournées confiées au vendeur-livreur connecté."""
    return DeliveryRun.objects.filter(driver=current_vendor(user))


class VendorDeliveriesView(APIView):
    """Application Commerce : tournées confiées au vendeur-livreur connecté."""

    def get(self, request):
        since = timezone.localdate() - timedelta(days=7)
        runs = my_runs(request.user).filter(Q(status__in=('planifiee', 'en_cours')) | Q(date__gte=since))
        out = []
        for run in runs.select_related('distributor').order_by('status', 'date')[:30]:
            data = ops.run_data(run)
            data['stops'] = [ops.stop_data(s, request) for s in run.stops.select_related(*ops.STOP_RELATED)]
            out.append(data)
        return Response(out)


class VendorStopActionView(APIView):
    def post(self, request, pk, action):
        stop = get_object_or_404(DeliveryStop.objects.filter(run__in=my_runs(request.user)), pk=pk)
        return stop_action(request, stop, action)


# ─── Remise des espèces ──────────────────────────────────────────────────────

def visible_vendors(user, distributor=None):
    from api.models import vendors_of
    return vendors_of(distributor) if distributor else vendors_of(distributors_for(user))


def payment_row(p):
    return {'id': p.id, 'reference': p.reference, 'amount': float(p.amount), 'created_at': p.created_at,
            'order': p.order_id, 'shop': p.order.buyer_pos.name if p.order.buyer_pos_id else ''}


class CashPendingView(APIView):
    def get(self, request, vendor=None):
        if vendor is not None:
            v = get_object_or_404(visible_vendors(request.user), pk=vendor)
            return Response({'vendor': {'id': v.id, 'name': f"{v.first_name} {v.last_name}".strip()},
                             'payments': [payment_row(p) for p in ops.pending_cash(v)]})
        rows = []
        for v in visible_vendors(request.user, pick_distributor(request, required=False)).select_related('point_of_sale'):
            pending = list(ops.pending_cash(v))
            last = v.cash_handovers.order_by('-received_at').first()
            if not pending and not last:
                continue
            rows.append({'vendor': {'id': v.id, 'name': f"{v.first_name} {v.last_name}".strip(), 'phone': v.phone},
                         'distributor': v.point_of_sale.name if v.point_of_sale_id else '',
                         'amount': float(sum(p.amount for p in pending)), 'payments': len(pending),
                         'oldest': pending[0].created_at if pending else None,
                         'last_handover': ops.handover_data(last) if last else None})
        rows.sort(key=lambda r: -r['amount'])
        return Response({'rows': rows, 'total': sum(r['amount'] for r in rows)})


class CashHandoverView(APIView):
    def get(self, request):
        qs = CashHandover.objects.filter(vendor__in=visible_vendors(request.user)).select_related('vendor', 'received_by')
        if request.query_params.get('vendor'):
            qs = qs.filter(vendor_id=request.query_params['vendor'])
        start, end = period(request)
        qs = qs.filter(received_at__date__gte=start, received_at__date__lte=end)
        rows = [ops.handover_data(h) for h in qs[:300]]
        return Response({'rows': rows, 'counted': sum(r['amount_counted'] for r in rows),
                         'gap': sum(r['gap'] for r in rows)})

    def post(self, request):
        vendor = get_object_or_404(visible_vendors(request.user), pk=request.data.get('vendor'))
        h = ops.record_handover(vendor, request.data.get('amount_counted'), request.user, request.data.get('note') or '')
        return Response(ops.handover_data(h), status=status.HTTP_201_CREATED)


class VendorCashView(APIView):
    def get(self, request):
        vendor = current_vendor(request.user)
        pending = list(ops.pending_cash(vendor))
        return Response({'amount': float(sum(p.amount for p in pending)), 'payments': [payment_row(p) for p in pending],
                         'handovers': [ops.handover_data(h) for h in vendor.cash_handovers.all()[:10]]})


# ─── Inventaire physique ─────────────────────────────────────────────────────

def visible_counts(user):
    return StockCount.objects.filter(distributor__in=distributors_for(user)).select_related('distributor')


class StockCountListView(APIView):
    def get(self, request):
        qs = visible_counts(request.user)
        if request.query_params.get('distributor'):
            qs = qs.filter(distributor_id=request.query_params['distributor'])
        return Response([ops.count_data(c) for c in qs[:100]])

    def post(self, request):
        count = ops.open_count(pick_distributor(request), request.user, request.data.get('note') or '')
        return Response(ops.count_data(count, detail=True), status=status.HTTP_201_CREATED)


class StockCountDetailView(APIView):
    def get(self, request, pk):
        return Response(ops.count_data(get_object_or_404(visible_counts(request.user), pk=pk), detail=True))

    def patch(self, request, pk):
        count = ops.save_counted(get_object_or_404(visible_counts(request.user), pk=pk), request.data.get('values') or {})
        return Response(ops.count_data(count, detail=True))


class StockCountActionView(APIView):
    def post(self, request, pk, action):
        count = get_object_or_404(visible_counts(request.user), pk=pk)
        if action == 'validate':
            count = ops.validate_count(count, request.user)
        elif action == 'cancel':
            if count.status != 'en_cours':
                raise ValidationError({'count': 'Cet inventaire est clos.'})
            count.status = 'annule'
            count.save(update_fields=['status'])
        else:
            raise ValidationError({'action': 'Action inconnue.'})
        return Response(ops.count_data(count, detail=True))


# ─── Achats au fabricant ─────────────────────────────────────────────────────

def visible_purchases(user):
    return SupplierOrder.objects.filter(distributor__in=distributors_for(user)).select_related('distributor', 'supplier')


class SupplierOrderListView(APIView):
    def get(self, request):
        qs = visible_purchases(request.user)
        for f in ('status', 'distributor', 'supplier'):
            if request.query_params.get(f):
                qs = qs.filter(**{f if f == 'status' else f'{f}_id': request.query_params[f]})
        return Response([ops.purchase_data(po) for po in qs[:200]])

    def post(self, request):
        pos = pick_distributor(request)
        if request.data.get('supplier'):
            supplier = get_object_or_404(Supplier, pk=request.data['supplier'])
        elif (request.data.get('supplier_name') or '').strip():
            supplier, _ = Supplier.objects.get_or_create(name=request.data['supplier_name'].strip()[:200],
                                                         defaults={'types': 'Fabricant'})
        else:
            raise ValidationError({'supplier': 'Choisissez le fournisseur.'})
        po = ops.create_purchase(pos, supplier, request.data.get('lines'), request.user,
                                 expected_date=parse_day(request.data.get('expected_date'), None), note=request.data.get('note') or '')
        return Response(ops.purchase_data(po, detail=True), status=status.HTTP_201_CREATED)


class SupplierOrderDetailView(APIView):
    def get(self, request, pk):
        return Response(ops.purchase_data(get_object_or_404(visible_purchases(request.user), pk=pk), detail=True))

    def patch(self, request, pk):
        data = dict(request.data)
        if 'expected_date' in data:
            data['expected_date'] = parse_day(data['expected_date'], None)
        po = ops.update_purchase(get_object_or_404(visible_purchases(request.user), pk=pk), data)
        return Response(ops.purchase_data(po, detail=True))


class SupplierOrderActionView(APIView):
    def post(self, request, pk, action):
        po = get_object_or_404(visible_purchases(request.user), pk=pk)
        if action == 'send':
            po = ops.send_purchase(po)
        elif action == 'cancel':
            po = ops.cancel_purchase(po)
        elif action == 'receive':
            po = ops.receive_purchase(po, request.data.get('receipts'), request.user)
        else:
            raise ValidationError({'action': 'Action inconnue.'})
        return Response(ops.purchase_data(po, detail=True))


class SupplierOrderOptionsView(APIView):
    def get(self, request):
        pos = pick_distributor(request)
        variants = [{'id': v.id, 'product': v.product.name, 'format': getattr(v.format, 'name', ''), 'stock': v.current_stock,
                     'price': float(v.price or 0)} for v in ops.distributor_variants(pos)]
        return Response({'distributor': {'id': pos.id, 'name': pos.name},
                         'suppliers': list(Supplier.objects.order_by('name').values('id', 'name')),
                         'variants': variants, 'suggestions': ops.suggested_purchase(pos)})


# ─── Notifications ───────────────────────────────────────────────────────────

class PushDeviceView(APIView):
    def post(self, request):
        token = (request.data.get('token') or '').strip()
        if not token.startswith(('ExponentPushToken[', 'ExpoPushToken[')):
            raise ValidationError({'token': 'Jeton de notification invalide.'})
        PushDevice.objects.update_or_create(token=token, defaults={'user': request.user,
                                                                   'app': (request.data.get('app') or '')[:20]})
        return Response({'ok': True}, status=status.HTTP_201_CREATED)

    def delete(self, request):
        PushDevice.objects.filter(user=request.user, token=request.data.get('token') or '').delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


# ─── Concurrence ─────────────────────────────────────────────────────────────

def observation_data(o):
    return {'id': o.id, 'point_of_sale': o.point_of_sale_id, 'shop': o.point_of_sale.name, 'brand': o.brand.name,
            'brand_id': o.brand_id, 'product': o.product, 'format': o.format,
            'price': float(o.price) if o.price is not None else None, 'facings': o.facings,
            'on_promotion': o.on_promotion, 'note': o.note, 'observed_at': o.observed_at,
            'agent': (o.agent.get_full_name() or o.agent.username) if o.agent_id else None}


class CompetitorObservationView(APIView):
    def get(self, request):
        qs = (CompetitorObservation.objects.filter(point_of_sale__in=points_of_sale_for(request.user))
              .select_related('point_of_sale', 'brand', 'agent'))
        visible = own_brands(request.user)
        if visible is not None:
            qs = qs.filter(brand__in=visible)
        if request.query_params.get('point_of_sale'):
            qs = qs.filter(point_of_sale_id=request.query_params['point_of_sale'])
        if request.query_params.get('brand'):
            qs = qs.filter(brand_id=request.query_params['brand'])
        return Response([observation_data(o) for o in qs[:300]])

    def post(self, request):
        pos = get_object_or_404(points_of_sale_for(request.user), pk=request.data.get('point_of_sale'))
        items = request.data.get('items') if isinstance(request.data.get('items'), list) else [request.data]
        created = []
        for item in items:
            if item.get('brand'):
                brand = get_object_or_404(Brand, pk=item['brand'])
            elif (item.get('brand_name') or '').strip():
                brand = (Brand.objects.filter(name__iexact=item['brand_name'].strip()).first()
                         or Brand.objects.create(name=item['brand_name'].strip()[:120], is_competitor=True,
                                                 category=(item.get('category') or '')[:120]))
            else:
                raise ValidationError({'brand': 'Indiquez la marque concurrente.'})
            if not (item.get('product') or '').strip():
                raise ValidationError({'product': 'Indiquez le produit concurrent.'})
            try:
                price = item.get('price') if item.get('price') not in (None, '') else None
                facings = int(item['facings']) if item.get('facings') not in (None, '') else None
            except (TypeError, ValueError):
                raise ValidationError({'facings': 'Nombre de faces invalide.'})
            o = CompetitorObservation(point_of_sale=pos, brand=brand, product=item['product'].strip()[:160],
                                      format=(item.get('format') or '')[:60], price=price, facings=facings,
                                      on_promotion=bool(item.get('on_promotion')), note=(item.get('note') or '')[:200],
                                      agent=request.user, visit_id=item.get('visit') or request.data.get('visit') or None)
            try:
                o.full_clean(exclude=['visit', 'agent'])
            except Exception as e:
                raise ValidationError(getattr(e, 'message_dict', {'observation': str(e)}))
            o.save()
            created.append(observation_data(o))
        return Response(created if isinstance(request.data.get('items'), list) else created[0], status=status.HTTP_201_CREATED)


def _latest(rows, key):
    """Garde le relevé le plus récent par clé (rows triés du plus récent au plus ancien)."""
    seen = {}
    for r in rows:
        seen.setdefault(key(r), r)
    return list(seen.values())


class CompetitionSummaryView(APIView):
    """Prix et place en rayon des concurrents face à nos produits suivis, sur les N derniers jours."""

    def get(self, request):
        try:
            days = max(1, min(365, int(request.query_params.get('days') or 30)))
        except ValueError:
            days = 30
        since = timezone.now() - timedelta(days=days)
        points = points_of_sale_for(request.user)
        visible = own_brands(request.user)
        obs = CompetitorObservation.objects.filter(point_of_sale__in=points, observed_at__gte=since)
        checks = AvailabilityCheck.objects.filter(point_of_sale__in=points, checked_at__gte=since,
                                                  product__brand__is_competitor=False)
        if visible is not None:
            obs, checks = obs.filter(brand__in=visible), checks.filter(product__brand__in=visible)
        obs = list(obs.select_related('brand').order_by('-observed_at'))
        checks = list(checks.select_related('product', 'product__brand').order_by('-checked_at'))
        latest_obs = _latest(obs, lambda o: (o.point_of_sale_id, o.brand_id, o.product.lower(), o.format.lower()))
        latest_checks = _latest(checks, lambda c: (c.point_of_sale_id, c.product_id))
        observed_points = {o.point_of_sale_id for o in obs}

        brands = defaultdict(lambda: {'observations': 0, 'points': set(), 'prices': [], 'facings': 0, 'promo': 0})
        products = defaultdict(lambda: {'prices': [], 'points': set(), 'promo': 0})
        for o in obs:
            b = brands[(o.brand_id, o.brand.name)]
            b['observations'] += 1
            b['points'].add(o.point_of_sale_id)
            b['promo'] += o.on_promotion
            if o.price is not None:
                b['prices'].append(float(o.price))
            p = products[(o.brand.name, o.product, o.format)]
            p['points'].add(o.point_of_sale_id)
            p['promo'] += o.on_promotion
            if o.price is not None:
                p['prices'].append(float(o.price))
        for o in latest_obs:
            brands[(o.brand_id, o.brand.name)]['facings'] += o.facings or 0

        ours_facings = sum(c.quantity_visible or 0 for c in latest_checks if c.point_of_sale_id in observed_points)
        theirs_facings = sum(o.facings or 0 for o in latest_obs)
        total = ours_facings + theirs_facings

        def avg(values):
            return round(sum(values) / len(values)) if values else None

        ours = defaultdict(lambda: {'prices': [], 'points': set()})
        for c in checks:
            if c.status == 'disponible':
                row = ours[(c.product.brand.name, c.product.name, c.product.format)]
                row['points'].add(c.point_of_sale_id)
                if c.price_observed is not None:
                    row['prices'].append(float(c.price_observed))
        return Response({
            'days': days, 'points_observed': len(observed_points), 'observations': len(obs),
            'shelf': {'ours': ours_facings, 'competitors': theirs_facings,
                      'share': round(100 * ours_facings / total, 1) if total else None},
            'brands': sorted([{'id': k[0], 'name': k[1], 'observations': v['observations'], 'points': len(v['points']),
                               'avg_price': avg(v['prices']), 'facings': v['facings'],
                               'shelf_share': round(100 * v['facings'] / total, 1) if total else None,
                               'promo_rate': round(100 * v['promo'] / v['observations'], 1)}
                              for k, v in brands.items()], key=lambda r: -r['facings']),
            'competitor_products': sorted([{'brand': k[0], 'product': k[1], 'format': k[2], 'avg_price': avg(v['prices']),
                                            'points': len(v['points']), 'on_promotion': v['promo']}
                                           for k, v in products.items()], key=lambda r: -r['points'])[:50],
            'our_products': sorted([{'brand': k[0], 'product': k[1], 'format': k[2], 'avg_price': avg(v['prices']),
                                     'points': len(v['points'])} for k, v in ours.items()], key=lambda r: -r['points']),
        })
