"""
Données de DÉMONSTRATION pour la base locale : tous les noms (marques, clients, partenaires) sont fictifs.
Remplit un échantillon réaliste pour voir chaque module fonctionner :
PDV recensés, visites, contrôles de disponibilité, commandes, paiements, score, mandats,
financement, conformité, segment, tournée, clé API.

Usage : python manage.py setup_demo [--outlets 60]   (à lancer après setup_local)
Ne s'exécute que sur SQLite avec DEBUG=True. Relancer la commande ajoute de nouvelles données.
"""
import random
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from api.devguard import is_local_database
from api.models import Order, PointOfSale, UserProfile

from ...models import (ApiClient, AvailabilityCheck, Brand, Client, ComplianceDossier, FinancingDossier,
                       FinancingPartner, Mandate, Payment, Segment, TrackedProduct, Visit)
from ...services import dedup, payments, scoring

ZONES = {
    'COCODY': [(5.360, -3.975), ['Riviera 2', 'Angré', 'Deux Plateaux', 'Blockhaus']],
    'ABOBO': [(5.425, -4.018), ['Abobo-Baoulé', 'Samaké', 'Avocatier', 'PK 18']],
    'TREICHVILLE': [(5.300, -4.008), ['Rue 12', 'Rue 21', 'Arras', 'Biafra']],
}
NAMES = ['Boutique', 'Supérette', 'Épicerie', 'Dépôt', 'Alimentation', 'Kiosque']
OWNERS = ['Awa Koné', 'Yao Kouassi', 'Moussa Traoré', 'Fatou Bamba', 'Ibrahim Diallo', 'Aminata Coulibaly',
          'Koffi N\'Guessan', 'Mariam Ouattara', 'Seydou Touré', 'Adjoua Konan']


class Command(BaseCommand):
    help = "Remplit la base locale avec des données de démonstration fictives pour tous les modules."

    def add_arguments(self, parser):
        parser.add_argument('--outlets', type=int, default=60)
        parser.add_argument('--seed', type=int, default=42)

    @transaction.atomic
    def handle(self, *args, outlets, seed, **options):
        if not is_local_database():
            raise CommandError("setup_demo ne s'exécute que sur une base locale (SQLite + DEBUG=True), jamais en production.")
        admin = User.objects.filter(username='admin').first()
        if not admin:
            raise CommandError("Lancez d'abord : python manage.py setup_local --password <mot_de_passe>")
        rng = random.Random(seed)
        profile = admin.profile
        now = timezone.now()

        # ── Clients, marques, produits suivis ──────────────────────────────
        water_client, _ = Client.objects.get_or_create(name='Eaux Minérales Démo SA', defaults={
            'type': 'fabricant', 'status': 'pov', 'contact_name': 'Direction commerciale (démo)'})
        milk_client, _ = Client.objects.get_or_create(name='Laiterie Démo CI', defaults={
            'type': 'fabricant', 'status': 'prospect'})
        psp_client, _ = Client.objects.get_or_create(name='PayDémo Fintech', defaults={'type': 'fintech', 'status': 'client'})
        water, _ = Brand.objects.get_or_create(name='Eau Ivoire Démo', defaults={'client': water_client, 'category': 'eau minérale'})
        rival, _ = Brand.objects.get_or_create(name='Source Concurrente', defaults={'category': 'eau minérale', 'is_competitor': True})
        milk, _ = Brand.objects.get_or_create(name='Lait Démo', defaults={'client': milk_client, 'category': 'lait'})
        products = [
            TrackedProduct.objects.get_or_create(brand=water, name='Eau minérale', format='1,5 L', defaults={'reference_price': 500})[0],
            TrackedProduct.objects.get_or_create(brand=water, name='Eau minérale', format='0,5 L', defaults={'reference_price': 250})[0],
            TrackedProduct.objects.get_or_create(brand=rival, name='Eau de source', format='1,5 L', defaults={'reference_price': 450})[0],
            TrackedProduct.objects.get_or_create(brand=milk, name='Lait concentré', format='397 g', defaults={'reference_price': 700})[0],
        ]
        mandate, _ = Mandate.objects.get_or_create(client=water_client, name='Proof of Value Cocody–Abobo', defaults={
            'offer': 'availability', 'kind': 'pov', 'status': 'en_cours', 'communes': ['COCODY', 'ABOBO'],
            'target_pos': 50, 'start_date': date.today() - timedelta(days=20), 'end_date': date.today() + timedelta(days=25),
            'budget': Decimal('3500000'), 'objectives': 'Mesurer la présence du 1,5 L et du 0,5 L, isoler les ruptures et zones blanches.'})
        Mandate.objects.get_or_create(client=psp_client, name='Acquisition marchands Treichville', defaults={
            'offer': 'merchant_intelligence', 'kind': 'contrat', 'status': 'converti', 'communes': ['TREICHVILLE'],
            'recurring_monthly': Decimal('450000'), 'budget': Decimal('5400000')})

        # ── Points de vente ────────────────────────────────────────────────
        created = []
        for i in range(outlets):
            commune = rng.choice(list(ZONES))
            (lat0, lng0), quartiers = ZONES[commune]
            pos = PointOfSale.objects.create(
                user=admin, name=f"{rng.choice(NAMES)} {rng.choice(OWNERS).split()[0]} {i + 1}",
                owner=rng.choice(OWNERS), phone=f"07{rng.randint(10000000, 99999999)}", address=f"{commune}",
                latitude=lat0 + rng.uniform(-0.012, 0.012), longitude=lng0 + rng.uniform(-0.012, 0.012),
                district="DISTRICT D'ABIDJAN", region='ABIDJAN', commune=commune, quartier=rng.choice(quartiers),
                type=rng.choice(['boutique', 'boutique', 'superette', 'epicerie', 'demi_grossiste']), nature='pdv',
                status='actif', registration_date=date.today() - timedelta(days=rng.randint(30, 400)),
                date_collecte=date.today() - timedelta(days=rng.randint(5, 150)),
                visibilite=rng.randint(20, 95), accessibilite=rng.randint(30, 95), affluence=rng.randint(20, 95),
                facade_metres=rng.choice([1.5, 3, 4, 6, 8]), anciennete_annees=rng.randint(0, 12),
                monthly_turnover=Decimal(rng.choice([0, 800000, 2500000, 6000000])),
                monthly_orders=rng.randint(0, 30), grande_voie=rng.random() < 0.4,
                nb_concurrents=rng.choice(['aucun', 'un_deux', 'trois_plus']),
                classe_quartier=rng.choice(['populaire', 'mixte', 'aise']),
                orange=rng.random() < 0.7, mtn=rng.random() < 0.5, moov=rng.random() < 0.3, wave=rng.random() < 0.6,
                brander=rng.random() < 0.2, marque_brander='Lait Démo' if rng.random() < 0.5 else '',
                agent_name='Agent démo',
            )
            if rng.random() < 0.6:
                pos.consent_data_sharing, pos.consent_date = True, now - timedelta(days=rng.randint(1, 90))
                pos.save()
            created.append(pos)
            profile.points_of_sale.add(pos)
            # Fraîcheur variée : une partie des fiches n'a pas été revue depuis longtemps
            age = rng.choice([3, 10, 25, 60, 120, 200])
            PointOfSale.objects.filter(pk=pos.pk).update(last_verified_at=now - timedelta(days=age))
        # Un doublon volontaire pour la démonstration de la déduplication
        twin = created[0]
        dup = PointOfSale.objects.create(
            user=admin, name=twin.name.replace('Boutique', 'Bqe'), owner=twin.owner, phone=twin.phone, address=twin.address,
            latitude=twin.latitude + 0.00008, longitude=twin.longitude + 0.00005, district=twin.district,
            region=twin.region, commune=twin.commune, quartier=twin.quartier, type=twin.type, nature='pdv',
            registration_date=date.today(), agent_name='Agent démo')
        profile.points_of_sale.add(dup)

        # ── Visites et contrôles de disponibilité (périmètre du mandat) ────
        for pos in created:
            if pos.commune not in mandate.communes or rng.random() < 0.25:
                continue
            visit = Visit.objects.create(
                point_of_sale=pos, agent=admin, purpose='disponibilite', visited_at=now - timedelta(days=rng.randint(0, 18)),
                latitude=pos.latitude + rng.uniform(-0.0002, 0.0002), longitude=pos.longitude + rng.uniform(-0.0002, 0.0002))
            for product in products[:3]:
                status = rng.choices(['disponible', 'rupture', 'non_reference'], weights=[6, 2, 2])[0]
                AvailabilityCheck.objects.create(
                    point_of_sale=pos, product=product, visit=visit, mandate=mandate, agent=admin, status=status,
                    checked_at=visit.visited_at,
                    price_observed=(product.reference_price + rng.choice([-50, 0, 0, 50, 100])) if status == 'disponible' else None,
                    visibility=rng.choice(['etagere', 'refrigerateur', 'presentoir', 'reserve']) if status == 'disponible' else '',
                    reason=rng.choice(['livraison', 'rupture_fournisseur', 'tresorerie']) if status == 'rupture' else (
                        'non_propose' if status == 'non_reference' else ''))

        # ── Commandes et paiements ─────────────────────────────────────────
        for pos in rng.sample(created, k=min(25, len(created))):
            for k in range(rng.randint(1, 5)):
                order = Order.objects.create(
                    customer=profile, point_of_sale=pos, total=Decimal(rng.choice([45000, 80000, 120000, 250000])),
                    date=date.today() - timedelta(days=rng.randint(0, 85)), status=rng.choice(['confirmed', 'delivered', 'delivered']))
                outcome = rng.random()
                if outcome < 0.55:
                    p = payments.create_payment(order, order.total, rng.choice(['wave', 'orange_money', 'pispi']), admin)
                    payments.confirm(p, user=admin)
                elif outcome < 0.7:
                    payments.create_payment(order, order.total / 2, 'especes', admin)
                elif outcome < 0.8:
                    p = payments.create_payment(order, order.total, 'mtn_momo', admin)
                    payments.fail(p, admin, 'Solde insuffisant')

        scoring.recompute_all(PointOfSale.objects.filter(id__in=[p.id for p in created]))
        dedup.detect_duplicates()

        # ── Financement, conformité, ciblage, API ──────────────────────────
        partner, _ = FinancingPartner.objects.get_or_create(name='MicroFinance Démo', defaults={
            'type': 'mfi', 'min_score': 55, 'max_amount': Decimal('750000'), 'monthly_rate': Decimal('2.5')})
        best = sorted(created, key=lambda p: -getattr(getattr(p, 'lanfia_score', None), 'score', 0))
        for pos, status in zip(best[:4], ['preparation', 'transmis', 'approuve', 'decaisse']):
            FinancingDossier.objects.create(
                point_of_sale=pos, partner=partner, status=status, requested_amount=Decimal('150000'),
                approved_amount=Decimal('150000') if status in ('approuve', 'decaisse') else 0,
                due_date=date.today() - timedelta(days=3) if status == 'decaisse' else None,
                history=[{'status': status, 'at': now.isoformat(), 'by': 'admin'}], created_by=admin)
        for pos in [p for p in created if p.brander][:5]:
            status = rng.choice(['accorde', 'depose', 'paye'])
            ComplianceDossier.objects.create(
                point_of_sale=pos, client=milk_client, type='taxe_publicite', authority=f"Mairie de {pos.commune.title()}",
                status=status, amount_due=Decimal('25000'), amount_paid=Decimal('25000') if status == 'paye' else 0,
                submitted_at=date.today() - timedelta(days=30), expires_at=date.today() + timedelta(days=rng.choice([12, 45, 200])))
        Segment.objects.get_or_create(name='PDV brandables à fort potentiel (Cocody)', defaults={
            'criteria': {'communes': ['COCODY'], 'eligibilite': 'branding'}, 'created_by': admin, 'client': milk_client})
        if not ApiClient.objects.filter(name='PayDémo Fintech — sandbox').exists():
            ApiClient.issue(name='PayDémo Fintech — sandbox', client=psp_client,
                            scopes=['merchants:read', 'scores:read'], communes=['TREICHVILLE'], created_by=admin)

        self.stdout.write(self.style.SUCCESS(
            f"Démo prête : {len(created) + 1} PDV, {Visit.objects.count()} visites, "
            f"{AvailabilityCheck.objects.count()} contrôles, {Order.objects.count()} commandes, "
            f"{Payment.objects.count()} paiements."))
