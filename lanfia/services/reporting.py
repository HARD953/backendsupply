"""
Rapport de la semaine et alertes commerciales.

Alertes (ce qui demande une action) :
  - rupture chez un client clé : rupture constatée ces 7 derniers jours dans un des 20 % de points de vente
    qui pèsent le plus (CA des 90 derniers jours) ;
  - commercial inactif : aucune vente, commande prise ni visite depuis 3 jours ;
  - impayé ancien : commande livrée il y a plus de 30 jours avec un reste à payer ;
  - stock bas : produit d'un distributeur sous son stock minimum ;
  - rupture prévue : moins de 7 jours de stock au rythme de vente actuel ;
  - péremption : lot périmé ou à moins de 15 jours de sa date limite, encore en stock.

Rapport de la semaine (lundi) : indicateurs de la semaine écoulée et évolution, objectifs du mois, meilleurs
et derniers commerciaux, alertes. Envoyé par WhatsApp (ou SMS) et e-mail aux comptes de l'établissement.
"""
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from django.db.models import F, Sum
from django.utils import timezone

from api.models import MobileVendor, Order, PointOfSale, ProductVariant, Sale, SalePOS

from . import performance as perf
from .payments import reconciliation

INACTIVE_DAYS = 3
UNPAID_DAYS = 30
KEY_SHARE = 0.2


def money(v):
    return f"{Decimal(v or 0):,.0f} FCFA".replace(',', ' ')


def key_accounts(universe_ids, today):
    """Les 20 % de points de vente qui pèsent le plus (CA des 90 derniers jours)."""
    since = today - timedelta(days=90)
    weight = defaultdict(Decimal)
    for pid, total in Order.objects.filter(perf.ACTIVE_ORDER, buyer_pos_id__in=universe_ids, date__gte=since) \
            .values_list('buyer_pos_id', 'total'):
        weight[pid] += total or 0
    for pid, total in SalePOS.objects.filter(customer_id__in=universe_ids, created_at__date__gte=since) \
            .values_list('customer_id', 'total_amount'):
        weight[pid] += total or 0
    ranked = sorted((p for p in weight if weight[p] > 0), key=lambda p: -weight[p])
    return set(ranked[:max(1, int(len(ranked) * KEY_SHARE))]) if ranked else set()


def alerts(distributor_ids, vendor_ids, universe_ids, today=None):
    from ..models import AvailabilityCheck, Visit
    today = today or timezone.localdate()
    out = []
    keys = key_accounts(universe_ids, today)
    if keys:
        seen = set()
        for c in (AvailabilityCheck.objects.filter(point_of_sale_id__in=keys, status='rupture',
                                                   checked_at__date__gte=today - timedelta(days=7))
                  .select_related('point_of_sale', 'product').order_by('-checked_at')):
            if (c.point_of_sale_id, c.product_id) in seen:
                continue
            seen.add((c.point_of_sale_id, c.product_id))
            out.append({'kind': 'rupture_client_cle', 'level': 'high', 'tab': 'disponibilite',
                        'title': f"Rupture chez un client clé : {c.point_of_sale.name}",
                        'detail': f"{c.product.name} absent le {c.checked_at:%d/%m} ({c.point_of_sale.commune})"})
    since = timezone.now() - timedelta(days=INACTIVE_DAYS)
    for v in MobileVendor.objects.filter(id__in=vendor_ids, status='actif'):
        active = (SalePOS.objects.filter(vendor=v, created_at__gte=since).exists()
                  or Sale.objects.filter(vendor=v, created_at__gte=since).exists()
                  or (v.user_id and (Order.objects.filter(customer__user_id=v.user_id, created_at__gte=since).exists()
                                     or Visit.objects.filter(agent_id=v.user_id, visited_at__gte=since).exists())))
        if not active:
            out.append({'kind': 'commercial_inactif', 'level': 'medium', 'tab': 'vendeurs-ambulants',
                        'title': f"Commercial inactif : {v.first_name} {v.last_name}".strip(),
                        'detail': f"Aucune vente, commande ni visite depuis {INACTIVE_DAYS} jours"})
    old = Order.objects.filter(status='delivered', point_of_sale_id__in=distributor_ids,
                               delivery_date__lte=today - timedelta(days=UNPAID_DAYS)).select_related('buyer_pos')
    for o in old:
        balance = reconciliation(o)['balance']
        if balance > 0:
            days = (today - o.delivery_date).days
            out.append({'kind': 'impaye', 'level': 'high' if days > 60 else 'medium', 'tab': 'paiements',
                        'title': f"Impayé de {days} jours : {o.buyer_pos.name if o.buyer_pos_id else 'client'}",
                        'detail': f"Commande #{o.pk} : reste {money(balance)}", 'amount': float(balance)})
    low = (ProductVariant.objects.filter(product__point_of_sale_id__in=distributor_ids, min_stock__gt=0,
                                         current_stock__lte=F('min_stock'))
           .select_related('product', 'product__point_of_sale', 'format'))
    for v in low[:30]:
        out.append({'kind': 'stock_bas', 'level': 'high' if v.current_stock == 0 else 'low', 'tab': 'stocks',
                    'title': f"{'Rupture' if v.current_stock == 0 else 'Stock bas'} : {v.product.name}",
                    'detail': f"{v.product.point_of_sale.name} : {v.current_stock} en stock (minimum {v.min_stock})"})
    # Rupture prévue : moins de 7 jours de stock au rythme de vente des 30 derniers jours
    from .products import lots_status, stock_cover
    for r in stock_cover(distributor_ids, today=today):
        if r['status'] == 'critique':
            out.append({'kind': 'rupture_prevue', 'level': 'high', 'tab': 'produits',
                        'title': f"Rupture prévue dans {r['days']:.0f} jour(s) : {r['product']}",
                        'detail': f"{r['distributor']['name']} : {r['stock']} en stock, {r['per_day']:g} vendus par jour"})
    # Lots périmés ou à moins de 15 jours de leur date limite
    lot_variants = ProductVariant.objects.filter(product__point_of_sale_id__in=distributor_ids, lots__isnull=False).distinct() \
        .select_related('product', 'product__point_of_sale', 'format')
    for lot in lots_status(lot_variants, today=today):
        if lot['status'] in ('perime', 'critique') and lot['remaining']:
            out.append({'kind': 'peremption', 'level': 'high' if lot['status'] == 'perime' else 'medium', 'tab': 'lots',
                        'title': f"{'Lot périmé' if lot['status'] == 'perime' else 'Date limite proche'} : {lot['product']} (lot {lot['lot_number']})",
                        'detail': f"{lot['distributor']['name']} : {lot['remaining']} unité(s), date limite {lot['expiry_date']:%d/%m/%Y}"})
    order = {'high': 0, 'medium': 1, 'low': 2}
    return sorted(out, key=lambda a: order[a['level']])


def weekly(scope, distributor_ids, vendor_ids, title, today=None, targets=()):
    """Rapport de la semaine écoulée (lundi → dimanche)."""
    today = today or timezone.localdate()
    end = today - timedelta(days=today.weekday() + 1)
    start = end - timedelta(days=6)
    data = perf.with_trend(scope, start, end)
    board = []
    for v in MobileVendor.objects.filter(id__in=vendor_ids, status='actif'):
        s = perf.Scope(vendor_ids=[v.id], placer_user_ids=[v.user_id] if v.user_id else [],
                       universe=PointOfSale.objects.filter(nature='pdv', commune__in=v.zones or []))
        board.append((f"{v.first_name} {v.last_name}".strip(), perf.compute(s, start, end)['ca']))
    board.sort(key=lambda r: -r[1])
    universe_ids = list(scope.universe.values_list('id', flat=True))
    return {
        'title': title, 'start': start, 'end': end, 'kpis': data,
        'top': board[:3], 'bottom': [b for b in board[-3:] if b not in board[:3]],
        'targets': [{'label': f"{t.get_metric_display()}{' · ' + t.product.name if t.product_id else ''}",
                     **perf.target_progress(t, today)} for t in targets],
        'alerts': alerts(distributor_ids, vendor_ids, universe_ids, today),
    }


def as_text(report):
    """Version message (WhatsApp / SMS / e-mail)."""
    k, t = report['kpis']['current'], report['kpis']['trend']

    def evo(key):
        return f" ({t[key]:+.0f} %)" if key in t else ''
    lines = [f"LanfiaLink · {report['title']}", f"Semaine du {report['start']:%d/%m} au {report['end']:%d/%m}", '',
             f"Ventes aux points de vente : {money(k['ca'])}{evo('ca')}",
             f"Points de vente servis : {k['points_actifs']}" + (f" ({k['couverture']} % de couverture)" if k['couverture'] is not None else ''),
             f"Nouveaux points de vente : {k['nouveaux_pdv']}",
             f"Panier moyen : {money(k['panier_moyen'])}" if k['panier_moyen'] else "Panier moyen : —",
             f"Visites : {k['visites']}" + (f", transformation {k['transformation']} %" if k['transformation'] is not None else '')]
    if report['targets']:
        lines += ['', 'Objectifs du mois :']
        lines += [f"- {x['label']} : {x['percent'] or 0:.0f} % atteint" + (f", projection {x['projection_percent']:.0f} %" if x['projection_percent'] else '')
                  for x in report['targets']]
    if report['top']:
        lines += ['', 'Meilleurs commerciaux : ' + ', '.join(f"{n} ({money(v)})" for n, v in report['top'])]
    if report['alerts']:
        lines += ['', f"À traiter ({len(report['alerts'])}) :"] + [f"- {a['title']}" for a in report['alerts'][:8]]
    return '\n'.join(lines)
