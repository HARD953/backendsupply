"""
Prépare une base LOCALE de développement :
  - rôle SuperU avec toutes les permissions du dashboard
  - compte administrateur + profil
  - découpage district / villes / quartiers d'Abidjan (insert_data.py)
  - quelques points de vente d'exemple

Usage : python manage.py setup_local [--username admin] [--password <mot_de_passe>]
(le mot de passe n'est utilisé qu'à la création du compte)
Ne jamais lancer sur la base de production.
"""
from datetime import date

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError

from api.devguard import is_local_database
from api.data import abidjan_zones
from api.models import PointOfSale, Role, UserProfile

SAMPLE_POS = [
    # name, owner, commune, quartier, type, lat, lon, moov, orange, mtn, wave
    ("Boutique Chez Awa", "Awa Koné", "COCODY", "Riviera 2", "boutique", 5.3600, -3.9700, False, True, True, True),
    ("Supérette Le Bon Prix", "Yao Kouassi", "COCODY", "Angré", "superette", 5.3900, -3.9850, True, True, False, True),
    ("Épicerie du Marché", "Moussa Traoré", "ABOBO", "Abobo-Baoulé", "epicerie", 5.4200, -4.0200, False, True, False, False),
    ("Demi-gros Abobo Gare", "Ibrahim Diallo", "ABOBO", "Samaké", "demi_grossiste", 5.4300, -4.0150, True, True, True, True),
    ("Boutique Rue 12", "Fatou Bamba", "TREICHVILLE", "Rue 12", "boutique", 5.3050, -4.0100, False, False, True, False),
    ("Grossiste Treichville Port", "Koffi N'Guessan", "TREICHVILLE", "Rue 21", "grossiste", 5.2950, -4.0050, True, True, True, True),
]


class Command(BaseCommand):
    help = "Crée un admin, les rôles et des données d'exemple pour le développement local."

    def add_arguments(self, parser):
        parser.add_argument("--username", default="admin")
        parser.add_argument(
            "--password",
            help="Mot de passe à la création du compte. Un compte existant garde son mot de passe.",
        )

    def handle(self, *args, username, password, **options):
        if not is_local_database():
            raise CommandError("setup_local ne s'exécute que sur une base locale (SQLite + DEBUG=True), jamais en production.")

        perms = {name: True for name in Role.MENU_PERMISSIONS}
        role, _ = Role.objects.update_or_create(
            name="SuperU", defaults={"description": "Accès complet (local)", **perms}
        )

        user, created = User.objects.get_or_create(
            username=username, defaults={"email": f"{username}@lanfialink.local"}
        )
        if created:
            if not password:
                raise CommandError("--password est obligatoire pour créer le compte.")
            user.set_password(password)
        user.is_staff = user.is_superuser = True
        user.save()

        profile, _ = UserProfile.objects.update_or_create(
            user=user,
            defaults={
                "role": role,
                "owner": user,
                "establishment_name": "LanfiaLink (local)",
                "establishment_address": "Abidjan",
                "establishment_type": "admin",
            },
        )

        abidjan_zones.main()

        for name, owner, commune, quartier, type_, lat, lon, moov, orange, mtn, wave in SAMPLE_POS:
            pos, _ = PointOfSale.objects.get_or_create(
                name=name,
                defaults=dict(
                    user=user, owner=owner, phone="0700000000", address=f"{quartier}, {commune}",
                    latitude=lat, longitude=lon, district="DISTRICT D'ABIDJAN", region="ABIDJAN",
                    commune=commune, quartier=quartier, type=type_, nature="pdv", status="actif",
                    registration_date=date.today(), date_collecte=date.today(),
                    visibilite=60, accessibilite=70, affluence=55, facade_metres=4,
                    moov=moov, orange=orange, mtn=mtn, wave=wave, agent_name="Agent local",
                ),
            )
            profile.points_of_sale.add(pos)

        self.stdout.write(self.style.SUCCESS(
            f"Admin '{username}' {'créé' if created else 'mis à jour'}, "
            f"{PointOfSale.objects.count()} points de vente en base."
        ))
