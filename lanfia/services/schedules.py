"""Commandes programmées : passées automatiquement les jours choisis (voir OrderSchedule)."""
from django.utils import timezone

from ..models import OrderSchedule


def run_due(today=None):
    """Passe les commandes programmées du jour qui ne l'ont pas encore été. Renvoie le nombre de commandes passées."""
    from .orders import place_order
    today = today or timezone.localdate()
    placed = 0
    for s in OrderSchedule.objects.filter(active=True).select_related('buyer', 'supplier', 'created_by'):
        if today.weekday() not in (s.weekdays or []) or s.last_run == today:
            continue
        s.last_run = today
        try:
            order = place_order(s.buyer, s.supplier, s.lines, s.created_by or s.supplier.user, partial=True,
                                notes=f"Commande programmée{f' — {s.note}' if s.note else ''}", source='programmee')
            s.last_order, s.last_error = order, ''
            placed += 1
        except Exception as e:  # stock vide, règle non respectée… : noté, la prochaine échéance réessaie
            detail = getattr(e, 'detail', None) or str(e)
            s.last_error = str(detail)[:255]
        s.save(update_fields=['last_run', 'last_order', 'last_error'])
    return placed
