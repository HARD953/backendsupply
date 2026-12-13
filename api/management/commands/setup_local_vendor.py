"""
Crée un commercial mobile de test pour l'app VendeurApp (base LOCALE uniquement) :
  - un User (sans droits d'administration)
  - un MobileVendor lié, approuvé, avec des communes (zones)
  - un produit d'exemple et un réapprovisionnement de stock (pour tester les ventes)
  - avec --supervisor-password : un superviseur (rôle « Superviseur », droit « commerciaux »)
    qui voit les PDV des mêmes communes, pour tester le mode superviseur de l'app

Le commercial voit les points de vente de nature 'pdv' de ses communes
et ceux qu'il a collectés (cf. api/scoping.py).

Usage : python manage.py setup_local_vendor --password <mot_de_passe>
        [--username commercial] [--zones COCODY ABOBO]
(le mot de passe n'est utilisé qu'à la création du compte)
À lancer après setup_local. Ne jamais lancer sur la base de production.
"""
import zlib
from datetime import date

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from api.devguard import is_local_database
from api.models import (
    Category, Role, MobileVendor, Order, OrderItem, PointOfSale, Product, ProductVariant, UserProfile,
    VendorActivity,
)

STOCK_NOTE = "Stock de test (setup_local_vendor)"



class Command(BaseCommand):
    help = "Crée un commercial mobile de test pour le développement local de l'app mobile."

    def add_arguments(self, parser):
        parser.add_argument("--username", default="commercial")
        parser.add_argument(
            "--password",
            help="Mot de passe à la création du compte. Un compte existant garde son mot de passe.",
        )
        parser.add_argument("--zones", nargs="+", default=["COCODY"], help="Communes du commercial.")
        parser.add_argument("--supervisor-password",
                            help="Crée aussi le superviseur 'superviseur' (mot de passe à la création).")

    @transaction.atomic
    def handle(self, *args, username, password, zones, supervisor_password=None, **options):
        if not is_local_database():
            raise CommandError("setup_local_vendor ne s'exécute que sur une base locale (SQLite + DEBUG=True), jamais en production.")

        zones = [z.upper() for z in zones]
        home_pos = PointOfSale.objects.filter(commune__in=zones).order_by("id").first()
        if home_pos is None:
            raise CommandError(f"Aucun point de vente dans {zones} : lancer d'abord setup_local.")

        user, created = User.objects.get_or_create(
            username=username, defaults={"email": f"{username}@lanfialink.local"}
        )
        if created:
            if not password:
                raise CommandError("--password est obligatoire pour créer le compte.")
            user.set_password(password)
        user.is_staff = user.is_superuser = False
        user.save()

        vendor, _ = MobileVendor.objects.update_or_create(
            user=user,
            defaults={
                "point_of_sale": home_pos,
                "first_name": "Commercial" if username == "commercial" else username.replace("_", " ").title(),
                "last_name": "Test",
                "phone": "0700000001" if username == "commercial" else f"07{zlib.crc32(username.encode()) % 10**8:08d}",
                "status": "actif",
                "is_approved": True,
                "zones": zones,
            },
        )

        self._assign_stock(vendor, home_pos)
        if supervisor_password or User.objects.filter(username="superviseur").exists():
            self._supervisor(supervisor_password, zones)

        self.stdout.write(self.style.SUCCESS(
            f"Commercial '{username}' {'créé' if created else 'mis à jour'} "
            f"(communes : {', '.join(zones)}, rattaché à « {home_pos.name} »)."
        ))

    @transaction.atomic
    def _assign_stock(self, vendor, pos):
        """Commande d'exemple affectée au commercial (une seule fois)."""
        if VendorActivity.objects.filter(vendor=vendor, notes=STOCK_NOTE).exists():
            return
        customer = UserProfile.objects.filter(role__name="SuperU").first()
        if customer is None:
            raise CommandError("Aucun profil SuperU : lancer d'abord setup_local.")

        category, _ = Category.objects.get_or_create(name="Boissons")
        product, _ = Product.objects.get_or_create(
            sku="LOCAL-EAU-150", defaults={"name": "Eau minérale 1,5 L", "category": category, "point_of_sale": pos},
        )
        variant = product.variants.first() or ProductVariant.objects.create(
            product=product, current_stock=500, min_stock=10, max_stock=1000, price=300,
        )
        order = Order.objects.create(
            customer=customer, point_of_sale=pos, status="delivered", total=0, date=date.today(),
        )
        item = OrderItem.objects.create(
            order=order, product_variant=variant, name=product.name, quantity=50, price=variant.price,
            total=0,
        )
        order.total = item.total
        order.save(update_fields=["total"])
        VendorActivity.objects.create(
            vendor=vendor, activity_type="stock_replenishment", related_order=order, notes=STOCK_NOTE,
            quantity_assignes=50, quantity_restante=50, status="comptabilise",
        )

    def _supervisor(self, password, zones):
        """Superviseur d'équipe : valide les missions et contrôle les visites de ses communes."""
        role, _ = Role.objects.get_or_create(
            name="Superviseur", defaults={"description": "Superviseur terrain (local)"})
        role.commerciaux = role.activations = role.positions = True
        role.save()
        user, created = User.objects.get_or_create(
            username="superviseur", defaults={"email": "superviseur@lanfialink.local", "first_name": "Superviseur"})
        if created:
            if not password:
                raise CommandError("--supervisor-password est obligatoire pour créer le superviseur.")
            user.set_password(password)
            user.save()
        profile, _ = UserProfile.objects.update_or_create(
            user=user, defaults={"role": role, "establishment_name": "Équipe terrain (local)",
                                 "establishment_type": "superviseur"})
        profile.points_of_sale.add(*PointOfSale.objects.filter(commune__in=zones, nature="pdv"))
        self.stdout.write(f"Superviseur 'superviseur' {'créé' if created else 'mis à jour'}.")
