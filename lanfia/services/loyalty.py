"""
Fidélité des boutiques : 1 point par tranche de 1 000 FCFA de commandes livrées sur les 90 derniers jours.
Niveaux : Bronze, Argent (dès 100 points), Or (dès 500 points). Les promotions peuvent être réservées
aux clients Argent ou Or (Promotion.loyalty_level) : la fidélité donne accès à de meilleurs prix.
"""
from datetime import timedelta

from django.db.models import Sum
from django.utils import timezone

from api.models import Order

LEVELS = [('or', 'Or', 500), ('argent', 'Argent', 100), ('bronze', 'Bronze', 0)]
RANK = {'': 0, 'bronze': 0, 'argent': 1, 'or': 2}


def status_of(pos):
    if pos is None:
        return {'points': 0, 'level': 'bronze', 'label': 'Bronze', 'next': {'level': 'Argent', 'missing': 100}}
    since = timezone.localdate() - timedelta(days=90)
    amount = (Order.objects.filter(buyer_pos=pos, status='delivered', date__gte=since)
              .aggregate(v=Sum('total'))['v'] or 0)
    points = int(amount // 1000)
    code, label, _ = next(lvl for lvl in LEVELS if points >= lvl[2])
    higher = [lvl for lvl in reversed(LEVELS) if lvl[2] > points]
    nxt = {'level': higher[0][1], 'missing': higher[0][2] - points} if higher else None
    return {'points': points, 'level': code, 'label': label, 'next': nxt}


def qualifies(pos, required_level):
    return RANK.get(status_of(pos)['level'], 0) >= RANK.get(required_level or '', 0)
