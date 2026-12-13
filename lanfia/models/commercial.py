"""
Clients de LanfiaLink (marques, distributeurs, fintechs…), leurs marques et produits suivis,
les mandats / Proof of Value, et les contrôles de disponibilité en point de vente.
"""
from django.contrib.auth.models import User
from django.db import models
from django.utils import timezone

from api.models import PointOfSale


class Client(models.Model):
    """
    Établissement : entreprise cliente de LanfiaLink. Elle peut gérer son réseau de distribution
    (distributeurs principaux et secondaires, commerciaux) selon son offre, et/ou confier des mandats
    (audit, données, activation). Les comptes de connexion se créent dans « Comptes & accès ».
    """
    # Offre réseau : ce que l'établissement peut faire de la base terrain LanfiaLink
    OFFERS = [('', 'Aucune (mandats uniquement)'),
              ('reseau', 'Réseau — distributeurs, stock, commerciaux'),
              ('reseau_marche', 'Réseau + Marché — accès à la base des points de vente'),
              ('complet', 'Complet — + base des pushcarts et commandes via l\'app')]
    TYPES = [('fabricant', 'Fabricant / marque'), ('distributeur', 'Distributeur'), ('importateur', 'Importateur'),
             ('fintech', 'Fintech / PSP'), ('banque', 'Banque / microfinance'), ('agence', 'Agence trade marketing'),
             ('autre', 'Autre')]
    STATUSES = [('prospect', 'Prospect'), ('pov', 'Proof of Value'), ('client', 'Client actif'), ('perdu', 'Perdu')]

    name = models.CharField(max_length=200, unique=True)
    type = models.CharField(max_length=20, choices=TYPES, default='fabricant')
    status = models.CharField(max_length=12, choices=STATUSES, default='prospect')
    contact_name = models.CharField(max_length=200, blank=True, default='')
    contact_role = models.CharField(max_length=120, blank=True, default='')
    contact_phone = models.CharField(max_length=40, blank=True, default='')
    contact_email = models.EmailField(blank=True, default='')
    notes = models.TextField(blank=True, default='')
    sector = models.CharField(max_length=120, blank=True, default='', help_text="Ex. Boissons & brasseries")
    brands_text = models.CharField(max_length=255, blank=True, default='', help_text="Marques phares")
    headquarters = models.CharField(max_length=200, blank=True, default='')
    pitch_angle = models.TextField(blank=True, default='', help_text="Angle d'accroche spécifique")
    priority = models.CharField(max_length=10, blank=True, default='', choices=[('haute', 'Haute'), ('moyenne', 'Moyenne'), ('basse', 'Basse')])
    users = models.ManyToManyField(User, blank=True, related_name='lanfia_clients',
                                   help_text="Comptes du client autorisés à voir ses données")
    offer = models.CharField(max_length=20, choices=OFFERS, blank=True, default='')
    # Charte du dashboard pour les comptes de l'établissement (marque blanche) : logo + couleurs
    # {"primary", "dark", "light", "ink", "banner", "pale", "tint", "surface", "line", "line_light"} en hexadécimal
    brand_logo = models.ImageField(upload_to='clients/', null=True, blank=True)
    brand_colors = models.JSONField(default=dict, blank=True)
    address = models.CharField(max_length=255, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']
        verbose_name = "Établissement"

    def __str__(self):
        return self.name

    @property
    def has_network(self):
        return bool(self.offer)

    @property
    def sees_points_of_sale(self):
        return self.offer in ('reseau_marche', 'complet')

    @property
    def sees_pushcarts(self):
        return self.offer == 'complet'

    @property
    def receives_app_orders(self):
        return self.offer == 'complet'


class Mandate(models.Model):
    """Mission confiée par un client (Proof of Value, contrat Data/Target/Activate/Route…)."""
    OFFERS = [('white_space', 'Lanfia White Space'), ('target', 'Lanfia Target'), ('activate', 'Lanfia Activate'),
              ('route', 'Lanfia Route'), ('market_entry', 'Lanfia Market Entry'), ('availability', 'Lanfia Disponibilité'),
              ('merchant_intelligence', 'Lanfia Merchant Intelligence'), ('proof', 'Lanfia Proof'),
              ('compliance', 'Lanfia Compliance'), ('data', 'Lanfia Data')]
    STATUSES = [('cadrage', 'Cadrage'), ('en_cours', 'En cours'), ('livre', 'Livré'),
                ('converti', 'Converti en contrat'), ('perdu', 'Non converti')]
    KINDS = [('pov', 'Proof of Value'), ('contrat', 'Contrat récurrent'), ('projet', 'Projet ponctuel')]

    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name='mandates')
    name = models.CharField(max_length=200)
    offer = models.CharField(max_length=30, choices=OFFERS)
    kind = models.CharField(max_length=10, choices=KINDS, default='pov')
    status = models.CharField(max_length=12, choices=STATUSES, default='cadrage')
    communes = models.JSONField(default=list, blank=True, help_text="Périmètre géographique")
    target_pos = models.PositiveIntegerField(default=500, help_text="Nombre de PDV qualifiés visés")
    start_date = models.DateField(default=timezone.localdate)
    end_date = models.DateField(null=True, blank=True)
    budget = models.DecimalField(max_digits=15, decimal_places=2, default=0)
    recurring_monthly = models.DecimalField(max_digits=15, decimal_places=2, default=0,
                                            help_text="Revenu mensuel récurrent si converti (MRR)")
    objectives = models.TextField(blank=True, default='', help_text="Enjeux et KPI convenus avant collecte")
    cobranding = models.BooleanField(default=True, help_text="Mission sous identité MARQUE × LANFIALINK")
    mission_letter = models.FileField(upload_to='mandates/', null=True, blank=True)
    created_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-start_date']

    def __str__(self):
        return f"{self.client} — {self.name}"


class Brand(models.Model):
    """Marque observée en point de vente (celle d'un client ou d'un concurrent)."""
    name = models.CharField(max_length=120, unique=True)
    client = models.ForeignKey(Client, null=True, blank=True, on_delete=models.SET_NULL, related_name='brands')
    category = models.CharField(max_length=120, blank=True, default='', help_text="Ex. eau minérale, lait")
    is_competitor = models.BooleanField(default=False)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class TrackedProduct(models.Model):
    """Référence (marque + format) dont on contrôle la présence en boutique."""
    brand = models.ForeignKey(Brand, on_delete=models.CASCADE, related_name='products')
    name = models.CharField(max_length=160)
    format = models.CharField(max_length=60, blank=True, default='', help_text="Ex. 1,5 L")
    reference_price = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True,
                                          help_text="Prix de vente conseillé au consommateur, PVC (FCFA)")
    image = models.ImageField(upload_to='tracked_products/', null=True, blank=True,
                              help_text="Miniature de l'emballage (sélecteur visuel de l'app)")
    active = models.BooleanField(default=True)
    # Produit vendu correspondant (catalogue du distributeur principal) : relie la présence en rayon aux ventes
    product = models.ForeignKey('api.Product', null=True, blank=True, on_delete=models.SET_NULL, related_name='tracked',
                                help_text="Produit vendu correspondant, pour croiser présence en rayon et ventes")

    class Meta:
        ordering = ['brand__name', 'name']
        unique_together = ['brand', 'name', 'format']

    def __str__(self):
        return f"{self.brand.name} {self.name} {self.format}".strip()


class AvailabilityCheck(models.Model):
    """
    Constat de disponibilité d'un produit dans un PDV lors d'une visite.
    On distingue la rupture (vendu d'habitude mais absent ce jour) du produit jamais distribué.
    """
    STATUSES = [('disponible', 'Disponible'), ('rupture', 'Rupture constatée'),
                ('non_reference', 'Jamais distribué ici')]
    VISIBILITY = [('etagere', 'Étagère'), ('refrigerateur', 'Réfrigérateur'), ('presentoir', 'Présentoir'),
                  ('affiche', 'Affiche / PLV'), ('reserve', 'En réserve seulement'), ('aucune', 'Non visible')]
    REASONS = [('', '—'), ('rupture_fournisseur', 'Rupture fournisseur'), ('livraison', 'Livraison non effectuée'),
               ('tresorerie', 'Manque de trésorerie'), ('demande_faible', 'Demande faible'),
               ('non_propose', 'Jamais proposé au commerçant'), ('autre', 'Autre')]
    EVIDENCE = [('observe', 'Observé (preuve)'), ('declare', 'Déclaré par le commerçant')]

    point_of_sale = models.ForeignKey(PointOfSale, on_delete=models.CASCADE, related_name='availability_checks')
    product = models.ForeignKey(TrackedProduct, on_delete=models.CASCADE, related_name='checks')
    visit = models.ForeignKey('lanfia.Visit', null=True, blank=True, on_delete=models.SET_NULL, related_name='checks')
    mandate = models.ForeignKey(Mandate, null=True, blank=True, on_delete=models.SET_NULL, related_name='checks')
    agent = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name='+')
    status = models.CharField(max_length=15, choices=STATUSES)
    price_observed = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    quantity_visible = models.PositiveIntegerField(null=True, blank=True)
    visibility = models.CharField(max_length=15, choices=VISIBILITY, blank=True, default='')
    reason = models.CharField(max_length=25, choices=REASONS, blank=True, default='')
    evidence = models.CharField(max_length=10, choices=EVIDENCE, default='observe')
    shelf_share = models.PositiveSmallIntegerField(null=True, blank=True,
                                                   help_text="Part de linéaire estimée de cette référence (%)")
    competitors_present = models.BooleanField(null=True, blank=True,
                                              help_text="Marques concurrentes directes présentes en rayon")
    photo = models.ImageField(upload_to='availability/', null=True, blank=True)
    checked_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-checked_at']
        indexes = [models.Index(fields=['product', 'checked_at']), models.Index(fields=['point_of_sale', 'product'])]
        verbose_name = "Contrôle de disponibilité"
