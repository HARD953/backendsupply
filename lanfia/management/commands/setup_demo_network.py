"""
Réseau de démonstration (base LOCALE uniquement) : un établissement en offre Complète, son distributeur principal
avec du stock, le secondaire de démo rattaché, et un compte gestionnaire qui administre ce réseau.

Usage : python manage.py setup_demo_network --password <mot_de_passe>
(le mot de passe n'est utilisé qu'à la création du compte « gestion_demo »)
"""
from datetime import date

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from api.devguard import is_local_database
from api.models import PointOfSale, Product, ProductVariant, Role, UserProfile
from lanfia.models import Client

ROLE_MENUS = ['tableau', 'analytique', 'geolocalisation', 'distributeurs', 'inventaire', 'commerciaux', 'marche',
              'commande', 'prospects', 'utilisateur', 'dashboard_analytique']


class Command(BaseCommand):
    help = "Crée un réseau de distribution de démonstration (établissement, principal, secondaire, gestionnaire)."

    def add_arguments(self, parser):
        parser.add_argument('--password', help="Mot de passe du compte gestion_demo (à la création seulement).")

    @transaction.atomic
    def handle(self, *args, password=None, **options):
        if not is_local_database():
            raise CommandError("setup_demo_network ne s'exécute que sur une base locale (SQLite + DEBUG=True), jamais en production.")
        lanfia = User.objects.filter(is_superuser=True).first()
        establishment, _ = Client.objects.update_or_create(
            name='Distribution Démo CI',
            defaults={'type': 'distributeur', 'status': 'client', 'offer': 'complet', 'address': 'Plateau, Abidjan'})

        principal, _ = PointOfSale.objects.get_or_create(
            name='Dépôt principal Démo Plateau', nature='distributeur_principal',
            defaults={'user': lanfia, 'owner': 'Distribution Démo CI', 'phone': '0707070707', 'email': 'depot@demo.ci',
                      'address': 'Boulevard de la République', 'district': 'ABIDJAN', 'region': 'ABIDJAN',
                      'commune': 'PLATEAU', 'type': 'grossiste', 'status': 'actif', 'registration_date': date.today(),
                      'latitude': 5.3236, 'longitude': -4.0197})
        principal.establishment = establishment
        principal.save()
        for name, sku, price, stock in [('Eau minérale 1,5 L (pack de 6)', 'DEMO-EAU6', 1800, 400),
                                        ('Jus mangue 1 L', 'DEMO-JUS1', 900, 250)]:
            product, _ = Product.objects.get_or_create(sku=sku, defaults={'name': name, 'point_of_sale': principal})
            if not product.variants.exists():
                ProductVariant.objects.create(product=product, price=price, current_stock=stock)

        attached = PointOfSale.objects.filter(nature='distributeur_secondaire', establishment__isnull=True).update(
            establishment=establishment, parent=principal)

        role, _ = Role.objects.get_or_create(name='Gestionnaire réseau', defaults={
            'description': "Pilote son réseau de distribution : distributeurs, transferts, commerciaux, ventes, comptes"})
        for menu in ROLE_MENUS:
            setattr(role, menu, True)
        role.save()

        user, created = User.objects.get_or_create(username='gestion_demo', defaults={
            'first_name': 'Gestionnaire', 'last_name': 'Démo', 'email': 'gestion@demo.ci'})
        if created:
            if not password:
                raise CommandError("--password est obligatoire pour créer le compte gestion_demo.")
            user.set_password(password)
            user.save()
        profile, _ = UserProfile.objects.get_or_create(user=user)
        profile.role = role
        profile.access_dashboard, profile.access_terrain, profile.access_commerce = True, False, False
        profile.save()
        establishment.users.add(user)
        self.stdout.write(self.style.SUCCESS(
            f"Réseau de démo prêt : {establishment.name} (offre Complète), principal « {principal.name} », "
            f"{attached} secondaire(s) rattaché(s), compte gestion_demo {'créé' if created else 'mis à jour'}."))
