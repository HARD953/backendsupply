"""
Pilotage commercial (dashboard › Pilotage › Objectifs, Vue d'ensemble, Commerciaux, Campagnes).

  GET        /performance/kpis/?start=&end=          indicateurs du périmètre, évolution, classement des commerciaux
  GET        /performance/reports/?start=&end=&grain=&distributor=&vendor=&product=&communes=&types=&canal=
                                                     rapport : indicateurs, courbe, ventilations par axe, période précédente
  GET/POST   /performance/targets/?month=YYYY-MM     objectifs du mois avec réalisé, % atteint et projection
  PATCH/DEL  /performance/targets/<id>/
  GET        /performance/options/                   commerciaux, distributeurs, établissements, produits du périmètre
  GET/PUT    /performance/commissions/?month=        taux et commissions du mois par commercial
  GET        /performance/campaigns/<id>/roi/        effet d'une campagne sur les ventes (activés vs témoins)
"""
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from django.db.models import Q, Sum
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from api.access import menu_flags
from api.models import Campaign, Mission, MobileVendor, Order, PointOfSale, Product, SalePOS
from api.scoping import establishments_of, is_super_user, points_of_sale_for

from ..models import Client, CommissionRule, SalesTarget
from ..services import performance as perf
from ..services.network import DISTRIBUTOR_NATURES
from .commercials import commercials_for


def parse_month(value):
    try:
        return date.fromisoformat(f"{value}-01") if value else timezone.localdate().replace(day=1)
    except ValueError:
        raise ValidationError({'month': 'Mois invalide (AAAA-MM).'})


def parse_day(value, default):
    try:
        return date.fromisoformat(value) if value else default
    except ValueError:
        raise ValidationError({'date': 'Date invalide (AAAA-MM-JJ).'})


def distributors_for(user):
    return points_of_sale_for(user).filter(nature__in=DISTRIBUTOR_NATURES, merged_into__isnull=True)


def scope_for_user(user):
    """Périmètre des indicateurs : tout (équipe LanfiaLink), son réseau, ou ses propres ventes (commercial)."""
    universe = points_of_sale_for(user).filter(nature='pdv')
    if is_super_user(user):
        return perf.Scope(universe=PointOfSale.objects.filter(nature='pdv'))
    vendor = getattr(user, 'mobile_vendor', None)
    if vendor is not None and not menu_flags(user):
        return perf.Scope(vendor_ids=[vendor.id], placer_user_ids=[user.id], universe=universe)
    return perf.Scope(distributor_ids=distributors_for(user).values_list('id', flat=True),
                      vendor_ids=commercials_for(user).values_list('id', flat=True), universe=universe)


def jsonable(values):
    return {k: (float(v) if isinstance(v, Decimal) else v) for k, v in values.items()}


class KpiView(APIView):
    def get(self, request):
        today = timezone.localdate()
        start = parse_day(request.query_params.get('start'), today.replace(day=1))
        end = parse_day(request.query_params.get('end'), today)
        if end < start:
            raise ValidationError({'date': 'La fin précède le début.'})
        data = perf.with_trend(scope_for_user(request.user), start, end)
        board = []
        vendors = commercials_for(request.user) if (is_super_user(request.user) or menu_flags(request.user)) else MobileVendor.objects.none()
        for v in vendors.filter(status='actif'):
            s = perf.Scope(vendor_ids=[v.id], placer_user_ids=[v.user_id] if v.user_id else [],
                           universe=PointOfSale.objects.filter(nature='pdv', commune__in=v.zones or []))
            k = perf.compute(s, start, end)
            board.append({'id': v.id, 'name': f"{v.first_name} {v.last_name}".strip(),
                          'distributor': v.point_of_sale.name if v.point_of_sale_id else None,
                          'ca': float(k['ca']), 'transactions': k['transactions'], 'points_actifs': k['points_actifs'],
                          'visites': k['visites'], 'transformation': k['transformation'], 'couverture': k['couverture']})
        board.sort(key=lambda r: -r['ca'])
        return Response({'start': start, 'end': end, 'current': jsonable(data['current']),
                         'previous': jsonable(data['previous']), 'trend': data['trend'], 'commercials': board})


class PerformanceReportView(APIView):
    """Rapport de performance du périmètre du compte, filtrable par distributeur, commercial, produit, zone, canal."""

    def get(self, request):
        from ..services import reports
        q = request.query_params
        today = timezone.localdate()
        start = parse_day(q.get('start'), today.replace(day=1))
        end = parse_day(q.get('end'), today)
        if end < start:
            raise ValidationError({'date': 'La fin précède le début.'})
        if (end - start).days > 731:
            raise ValidationError({'date': 'Choisissez une période de deux ans au plus.'})
        scope = scope_for_user(request.user)
        if q.get('distributor'):
            dist = get_object_or_404(distributors_for(request.user) if not is_super_user(request.user)
                                     else PointOfSale.objects.filter(nature__in=DISTRIBUTOR_NATURES), pk=q['distributor'])
            scope.distributor_ids = [dist.id]
        if q.get('vendor'):
            vendor = get_object_or_404(commercials_for(request.user), pk=q['vendor'])
            scope.vendor_ids, scope.placer_user_ids = [vendor.id], [vendor.user_id] if vendor.user_id else []
        if q.get('product'):
            scope.variant_ids = perf.product_variant_ids(get_object_or_404(Product, pk=q['product']))
        split = lambda key: [v for v in (q.get(key) or '').split(',') if v]  # noqa: E731
        data = reports.build(scope, start, end, q.get('grain'),
                             {'communes': split('communes'), 'types': split('types'), 'canal': q.get('canal')})
        return Response(data)


# ─── Objectifs ──────────────────────────────────────────────────────────────

def visible_targets(user):
    qs = SalesTarget.objects.select_related('establishment', 'distributor', 'vendor', 'product')
    if is_super_user(user):
        return qs
    return qs.filter(Q(establishment__in=establishments_of(user)) | Q(distributor__in=distributors_for(user))
                     | Q(vendor__in=commercials_for(user))).distinct()


def target_data(t):
    scope_label = (f"{t.vendor.first_name} {t.vendor.last_name}".strip() if t.vendor_id else
                   t.distributor.name if t.distributor_id else t.establishment.name if t.establishment_id else '—')
    return {
        'id': t.id, 'month': t.month.strftime('%Y-%m'), 'metric': t.metric, 'metric_label': t.get_metric_display(),
        'value': float(t.value), 'note': t.note,
        'scope': 'commercial' if t.vendor_id else 'distributeur' if t.distributor_id else 'etablissement',
        'scope_id': t.vendor_id or t.distributor_id or t.establishment_id, 'scope_label': scope_label,
        'product': {'id': t.product_id, 'name': t.product.name} if t.product_id else None,
        **perf.target_progress(t),
    }


def apply_target(request, target, data):
    scope, scope_id = data.get('scope', target and ('commercial' if target.vendor_id else 'distributeur' if target.distributor_id else 'etablissement')), data.get('scope_id')
    t = target or SalesTarget(created_by=request.user)
    if 'month' in data or not target:
        t.month = parse_month(data.get('month'))
    if 'metric' in data or not target:
        if data.get('metric') not in dict(SalesTarget.METRICS):
            raise ValidationError({'metric': 'Indicateur inconnu.'})
        t.metric = data['metric']
    if 'value' in data or not target:
        try:
            t.value = Decimal(str(data.get('value')))
        except (InvalidOperation, TypeError):
            raise ValidationError({'value': 'Valeur invalide.'})
        if t.value <= 0:
            raise ValidationError({'value': "L'objectif doit être positif."})
        if t.metric == 'couverture' and t.value > 100:
            raise ValidationError({'value': 'Une couverture se fixe en % (100 au plus).'})
    if scope_id is not None or not target:
        t.vendor = t.distributor = t.establishment = None
        if scope == 'commercial':
            t.vendor = get_object_or_404(commercials_for(request.user), pk=scope_id)
        elif scope == 'distributeur':
            t.distributor = get_object_or_404(distributors_for(request.user) if not is_super_user(request.user)
                                              else PointOfSale.objects.filter(nature__in=DISTRIBUTOR_NATURES), pk=scope_id)
        elif scope == 'etablissement':
            t.establishment = get_object_or_404(Client.objects.all() if is_super_user(request.user)
                                                else establishments_of(request.user), pk=scope_id)
        else:
            raise ValidationError({'scope': 'Portée : commercial, distributeur ou établissement.'})
    if 'product' in data:
        t.product = get_object_or_404(Product, pk=data['product']) if data.get('product') else None
    t.note = data.get('note', t.note or '')[:200]
    t.save()
    return t


class TargetListView(APIView):
    def get(self, request):
        month = parse_month(request.query_params.get('month'))
        rows = [target_data(t) for t in visible_targets(request.user).filter(month=month)]
        return Response({'month': month.strftime('%Y-%m'), 'rows': rows})

    def post(self, request):
        return Response(target_data(apply_target(request, None, request.data)), status=status.HTTP_201_CREATED)


class TargetDetailView(APIView):
    def patch(self, request, pk):
        t = get_object_or_404(visible_targets(request.user), pk=pk)
        return Response(target_data(apply_target(request, t, request.data)))

    def delete(self, request, pk):
        get_object_or_404(visible_targets(request.user), pk=pk).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class OptionsView(APIView):
    def get(self, request):
        user = request.user
        dists = (PointOfSale.objects.filter(nature__in=DISTRIBUTOR_NATURES, merged_into__isnull=True)
                 if is_super_user(user) else distributors_for(user))
        ests = Client.objects.filter(distributors__in=dists).distinct() if is_super_user(user) else establishments_of(user)
        products = Product.objects.filter(point_of_sale__in=dists.filter(nature='distributeur_principal')).order_by('name')
        return Response({
            'metrics': [{'value': k, 'label': v} for k, v in SalesTarget.METRICS],
            'commercials': [{'id': v.id, 'name': f"{v.first_name} {v.last_name}".strip()}
                            for v in commercials_for(user).order_by('first_name')],
            'distributors': [{'id': d.id, 'name': d.name, 'nature': d.nature} for d in dists.order_by('name')],
            'establishments': [{'id': e.id, 'name': e.name} for e in ests.order_by('name')],
            'products': [{'id': p.id, 'name': p.name} for p in products],
        })


# ─── Commissions ────────────────────────────────────────────────────────────

def rate_of(vendor):
    rule = CommissionRule.objects.filter(vendor=vendor).first()
    if rule is None and vendor.point_of_sale_id and vendor.point_of_sale.establishment_id:
        rule = CommissionRule.objects.filter(establishment_id=vendor.point_of_sale.establishment_id, vendor__isnull=True).first()
    return rule.rate if rule else Decimal('0')


def commission_row(vendor, start, end):
    s = perf.Scope(vendor_ids=[vendor.id], placer_user_ids=[vendor.user_id] if vendor.user_id else [],
                   universe=PointOfSale.objects.none())
    ca = perf.compute(s, start, end)['ca']
    rate = rate_of(vendor)
    return {'id': vendor.id, 'name': f"{vendor.first_name} {vendor.last_name}".strip(), 'ca': float(ca),
            'rate': float(rate), 'commission': float((ca * rate / 100).quantize(Decimal('1'))),
            'own_rate': CommissionRule.objects.filter(vendor=vendor).exists()}


class CommissionView(APIView):
    def get(self, request):
        start, end = perf.month_bounds(parse_month(request.query_params.get('month')))
        vendor = getattr(request.user, 'mobile_vendor', None)
        vendors = (commercials_for(request.user) if (is_super_user(request.user) or menu_flags(request.user))
                   else MobileVendor.objects.filter(pk=vendor.pk) if vendor else MobileVendor.objects.none())
        rows = [commission_row(v, start, end) for v in vendors.order_by('first_name')]
        return Response({'month': start.strftime('%Y-%m'), 'rows': rows,
                         'total': sum(r['commission'] for r in rows)})

    def put(self, request):
        """{vendor: id, rate} : taux d'un commercial ; {establishment: id, rate} : taux par défaut de l'établissement."""
        try:
            rate = Decimal(str(request.data.get('rate')))
        except (InvalidOperation, TypeError):
            raise ValidationError({'rate': 'Taux invalide.'})
        if not (0 <= rate <= 50):
            raise ValidationError({'rate': 'Le taux doit être compris entre 0 et 50 %.'})
        if request.data.get('vendor'):
            vendor = get_object_or_404(commercials_for(request.user), pk=request.data['vendor'])
            CommissionRule.objects.update_or_create(vendor=vendor, defaults={'rate': rate})
        elif request.data.get('establishment'):
            est = get_object_or_404(Client.objects.all() if is_super_user(request.user) else establishments_of(request.user),
                                    pk=request.data['establishment'])
            rule = CommissionRule.objects.filter(establishment=est, vendor__isnull=True).first() or CommissionRule(establishment=est)
            rule.rate = rate
            rule.save()
        else:
            raise ValidationError({'vendor': 'Indiquez un commercial ou un établissement.'})
        return Response({'rate': float(rate)})


# ─── Retour sur investissement d'une campagne ───────────────────────────────

def sales_by_point(point_ids, start, end):
    totals = {p: Decimal('0') for p in point_ids}
    for pid, total in Order.objects.filter(perf.ACTIVE_ORDER, buyer_pos_id__in=point_ids, date__gte=start,
                                           date__lte=end).values_list('buyer_pos_id', 'total'):
        totals[pid] += total or 0
    for pid, total in SalePOS.objects.filter(customer_id__in=point_ids, created_at__date__gte=start,
                                             created_at__date__lte=end,
                                             vendor_activity__related_order__isnull=True).values_list('customer_id', 'total_amount'):
        totals[pid] += total or 0
    return totals


class CampaignRoiView(APIView):
    """
    Effet d'une campagne : ventes des points activés (missions validées) avant / après l'activation, comparées à
    celles des points témoins (mêmes communes, non activés) sur les mêmes fenêtres. Gain = écart de croissance
    appliqué aux ventes « avant » des points activés ; ROI = gain / coût de la campagne.
    """

    def get(self, request, pk):
        campaign = get_object_or_404(Campaign, pk=pk)
        missions = Mission.objects.filter(campaign=campaign)
        done = missions.filter(status='validee')
        activated = set(done.values_list('point_of_sale_id', flat=True))
        if not is_super_user(request.user):
            visible = set(points_of_sale_for(request.user).values_list('id', flat=True))
            if missions.exists() and not set(missions.values_list('point_of_sale_id', flat=True)) & visible:
                raise PermissionDenied("Cette campagne n'est pas dans votre périmètre.")
        if not activated:
            return Response({'ready': False, 'reason': "Aucune mission validée pour l'instant : l'effet se mesure après les premières activations."})
        t0_dt = done.exclude(reviewed_at__isnull=True).order_by('reviewed_at').values_list('reviewed_at', flat=True).first()
        t0 = timezone.localdate(t0_dt) if t0_dt else (campaign.start_date or timezone.localdate())
        today = timezone.localdate()
        window = max(1, min(30, (today - t0).days))
        before = (t0 - timedelta(days=window), t0 - timedelta(days=1))
        after = (t0, t0 + timedelta(days=window - 1))
        communes = set(PointOfSale.objects.filter(id__in=activated).values_list('commune', flat=True))
        all_targeted = set(missions.values_list('point_of_sale_id', flat=True))
        control = set(PointOfSale.objects.filter(nature='pdv', commune__in=communes).exclude(id__in=all_targeted)
                      .values_list('id', flat=True))

        def totals(ids):
            b, a = sales_by_point(ids, *before), sales_by_point(ids, *after)
            return sum(b.values()), sum(a.values()), sum(1 for p in ids if b[p] or a[p])

        act_b, act_a, act_n = totals(activated)
        ctl_b, ctl_a, ctl_n = totals(control)
        growth = lambda b, a: float((a - b) / b * 100) if b else None
        g_act, g_ctl = growth(act_b, act_a), growth(ctl_b, ctl_a)
        uplift = round(g_act - g_ctl, 1) if g_act is not None and g_ctl is not None else None
        gain = act_b * Decimal(str(uplift)) / 100 if uplift is not None else None
        cost = campaign.budget or (campaign.cost_per_mission or 0) * done.count()
        return Response({
            'ready': True, 'activation_date': t0, 'window_days': window,
            'before': {'start': before[0], 'end': before[1]}, 'after': {'start': after[0], 'end': after[1]},
            'activated': {'points': len(activated), 'with_sales': act_n, 'sales_before': float(act_b),
                          'sales_after': float(act_a), 'growth': None if g_act is None else round(g_act, 1)},
            'control': {'points': len(control), 'with_sales': ctl_n, 'sales_before': float(ctl_b),
                        'sales_after': float(ctl_a), 'growth': None if g_ctl is None else round(g_ctl, 1)},
            'uplift_points': uplift, 'incremental_sales': None if gain is None else float(gain.quantize(Decimal('1'))),
            'cost': float(cost or 0),
            'roi': round(float(gain) / float(cost), 2) if gain is not None and cost else None,
            'reliable': act_n >= 5 and ctl_n >= 5 and window >= 14,
        })


# ─── Rapport de la semaine et alertes ────────────────────────────────────────

def network_ids(user):
    dists = (PointOfSale.objects.filter(nature__in=DISTRIBUTOR_NATURES) if is_super_user(user) else distributors_for(user))
    return list(dists.values_list('id', flat=True)), list(commercials_for(user).values_list('id', flat=True))


class ReportView(APIView):
    """GET /performance/report/ : rapport de la semaine écoulée et alertes du périmètre (aperçu du message du lundi)."""

    def get(self, request):
        from ..services import reporting
        dist_ids, vendor_ids = network_ids(request.user)
        month = timezone.localdate().replace(day=1)
        report = reporting.weekly(scope_for_user(request.user), dist_ids, vendor_ids, "Rapport de la semaine",
                                  targets=visible_targets(request.user).filter(month=month, vendor__isnull=True))
        return Response({
            'start': report['start'], 'end': report['end'], 'alerts': report['alerts'],
            'kpis': jsonable(report['kpis']['current']), 'trend': report['kpis']['trend'],
            'top': [{'name': n, 'ca': float(v)} for n, v in report['top']],
            'bottom': [{'name': n, 'ca': float(v)} for n, v in report['bottom']],
            'targets': report['targets'], 'message': reporting.as_text(report),
        })
