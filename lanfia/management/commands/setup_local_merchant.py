"""
Crée un COMMERÇANT de test pour l'app BoutiqueApp (base LOCALE uniquement) :
  - un rôle « Commerçant » sans accès au dashboard
  - un utilisateur rattaché à une boutique (nature « pdv ») de sa commune
  - un distributeur de démonstration avec un catalogue en stock
  - un petit historique de commandes de la boutique (pour le score et le réassort)
  - une ligne de crédit boutique active (plafond suggéré, 50 000 FCFA au minimum)

Usage : python manage.py setup_local_merchant [--username boutique] [--password <mdp>] [--commune COCODY]
(le mot de passe n'est utilisé qu'à la création du compte). À lancer après setup_local.
"""
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from api.devguard import is_local_database
from api.models import (Category, Order, OrderItem, PointOfSale, Product, ProductFormat, ProductVariant, Role,
                        UserProfile)

CATALOG = [
    # catégorie, produit, format, prix, stock
    ('Boissons', 'Eau Ivoire Démo', '1,5 L', 450, 400),
    ('Boissons', 'Eau Ivoire Démo', '0,5 L', 220, 600),
    ('Boissons', 'Jus Mangue Démo', '1 L', 900, 120),
    ('Épicerie', 'Lait concentré Démo', '397 g', 650, 300),
    ('Épicerie', 'Riz parfumé Démo', '5 kg', 4200, 80),
    ('Épicerie', 'Huile Démo', '1 L', 1500, 150),
    ('Hygiène', 'Savon Démo', '200 g', 350, 500),
]


class Command(BaseCommand):
    help = "Crée un commerçant de test, un distributeur avec catalogue et un historique de commandes."

    def add_arguments(self, parser):
        parser.add_argument('--username', default='boutique')
        parser.add_argument('--password', help="Mot de passe à la création du compte.")
        parser.add_argument('--commune', default='COCODY')

    @transaction.atomic
    def handle(self, *args, username, password, commune, **options):
        if not is_local_database():
            raise CommandError("setup_local_merchant ne s'exécute que sur une base locale (SQLite + DEBUG=True), jamais en production.")
        admin = User.objects.filter(username='admin').first()
        if not admin:
            raise CommandError("Lancez d'abord setup_local.")

        role, _ = Role.objects.get_or_create(name='Commerçant', defaults={'description': 'Accès app boutique uniquement'})

        shop = PointOfSale.objects.filter(nature='pdv', commune=commune, merged_into__isnull=True).exclude(
            status='suspendu').order_by('-score_global').first()
        if shop is None:
            raise CommandError(f"Aucune boutique en {commune} : lancez setup_demo d'abord.")

        user, created = User.objects.get_or_create(username=username, defaults={'first_name': shop.owner.split()[0]})
        if created:
            if not password:
                raise CommandError("--password est obligatoire pour créer le compte.")
            user.set_password(password)
            user.save()
        profile, _ = UserProfile.objects.update_or_create(user=user, defaults={
            'role': role, 'owner': admin, 'establishment_name': shop.name, 'establishment_address': shop.address,
            'establishment_type': shop.type, 'phone': shop.phone})
        profile.points_of_sale.set([shop])

        supplier, _ = PointOfSale.objects.get_or_create(name=f'Distributeur Démo {commune.title()}', defaults=dict(
            user=admin, owner='Grossiste démo', phone='0700000001', address=f'Zone commerciale, {commune}',
            latitude=shop.latitude, longitude=shop.longitude, district=shop.district, region=shop.region,
            commune=commune, quartier=shop.quartier, type='grossiste', nature='distributeur_secondaire',
            status='actif', registration_date=date.today()))
        admin.profile.points_of_sale.add(supplier)

        variants = []
        for category_name, name, fmt, price, stock in CATALOG:
            category, _ = Category.objects.get_or_create(name=category_name)
            fmt_obj, _ = ProductFormat.objects.get_or_create(name=fmt)
            product, _ = Product.objects.get_or_create(
                sku=f"DEMO-{supplier.id}-{name}-{fmt}".replace(' ', '').upper()[:50],
                defaults={'name': name, 'category': category, 'point_of_sale': supplier})
            variant, _ = ProductVariant.objects.get_or_create(
                product=product, format=fmt_obj,
                defaults={'price': Decimal(price), 'current_stock': stock, 'min_stock': 20, 'max_stock': stock * 2})
            variants.append(variant)

        if not Order.objects.filter(buyer_pos=shop, point_of_sale=supplier, status='delivered').exists():
            for weeks_ago in (8, 6, 4, 2):
                order = Order.objects.create(customer=profile, point_of_sale=supplier, buyer_pos=shop,
                                             total=0, date=date.today() - timedelta(weeks=weeks_ago), status='delivered')
                total = Decimal('0')
                for variant, qty in ((variants[0], 24), (variants[3], 12), (variants[6], 20)):
                    OrderItem.objects.create(order=order, product_variant=variant, name=str(variant), quantity=qty,
                                             price=variant.price, total=variant.price * qty)
                    total += variant.price * qty
                Order.objects.filter(pk=order.pk).update(total=total)

        from lanfia.models import CreditLine
        from lanfia.services import credit

        if not CreditLine.objects.filter(point_of_sale=shop).exists():
            limit = max(credit.suggested_limit(shop)['limit'], Decimal('50000'))
            credit.update_line(CreditLine(point_of_sale=shop, note='Démo locale'), admin, limit=limit,
                               term_days=30, status='active')

        self.stdout.write(self.style.SUCCESS(
            f"Commerçant '{username}' {'créé' if created else 'mis à jour'} : boutique {shop.name} ({shop.merchant_id}), "
            f"fournisseur {supplier.name} avec {len(variants)} références."))
