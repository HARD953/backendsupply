"""
Tâches quotidiennes des commandes (à lancer par cron, par exemple toutes les heures) :
  - annule les commandes restées « en attente » au-delà du délai (ORDER_PENDING_TTL_HOURS, 72 h par défaut) ;
  - passe les commandes programmées du jour ;
  - fait entrer dans le stock du client les ventes d'une commande confiée qui n'y sont pas encore (rattrapage).
Le dashboard les lance aussi au plus toutes les 10 minutes quand on ouvre les commandes.
"""
from django.core.management.base import BaseCommand

from lanfia.services.orders import expire_pending
from lanfia.services.schedules import run_due


class Command(BaseCommand):
    help = "Expire les commandes non confirmées et passe les commandes programmées du jour."

    def handle(self, *args, **options):
        from lanfia.services.vans import sync_entrusted_orders
        expired = expire_pending()
        placed = run_due()
        synced = sync_entrusted_orders()  # ventes d'une commande confiée pas encore dans le stock du client
        self.stdout.write(f"{expired} commande(s) expirée(s), {placed} commande(s) programmée(s) passée(s), "
                          f"{synced} commande(s) confiée(s) en cours vérifiée(s).")
