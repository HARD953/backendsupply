"""Rattache au Merchant Graph les clients pushcart (app Commerce) enregistrés avant l'intégration."""
from django.core.management.base import BaseCommand

from lanfia.services.pushcarts import link_existing_purchases


class Command(BaseCommand):
    help = "Crée ou retrouve la fiche marchand de chaque client pushcart non rattaché."

    def handle(self, *args, **options):
        created = link_existing_purchases()
        self.stdout.write(self.style.SUCCESS(f"Clients pushcart rattachés ({created} fiche(s) créée(s))."))
