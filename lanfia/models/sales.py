"""
Pilotage commercial : objectifs, tarifs par catégorie de client, promotions, retours, commissions,
inscription des boutiques par code SMS.
"""
from django.contrib.auth.models import User
from django.db import models


# Catégories de clients pour les tarifs et les promotions, déduites du type du point de vente
CUSTOMER_CATEGORIES = [('grossiste', 'Grossiste'), ('demi_grossiste', 'Demi-grossiste'), ('detaillant', 'Détaillant')]


def customer_category(pos):
    """Grossiste, demi-grossiste, ou détaillant (boutique, superette, épicerie, supermarché, pushcart)."""
    kind = getattr(pos, 'type', '') or ''
    return kind if kind in ('grossiste', 'demi_grossiste') else 'detaillant'


class SalesTarget(models.Model):
    """
    Objectif mensuel. Portée : un commercial, un distributeur, ou tout un établissement (un seul des trois).
    Produit facultatif : l'objectif ne compte alors que ce produit (et ses déclinaisons chez les distributeurs).
    """
    METRICS = [
        ('ca', "Chiffre d'affaires (FCFA)"),
        ('volume', 'Volume (unités)'),
        ('nouveaux_pdv', 'Nouveaux points de vente servis'),
        ('couverture', 'Couverture (% des points de vente servis)'),
        ('visites', 'Visites réalisées'),
    ]
    month = models.DateField(help_text="Premier jour du mois visé")
    metric = models.CharField(max_length=20, choices=METRICS)
    value = models.DecimalField(max_digits=14, decimal_places=2)
    establishment = models.ForeignKey('lanfia.Client', null=True, blank=True, on_delete=models.CASCADE, related_name='targets')
    distributor = models.ForeignKey('api.PointOfSale', null=True, blank=True, on_delete=models.CASCADE, related_name='targets')
    vendor = models.ForeignKey('api.MobileVendor', null=True, blank=True, on_delete=models.CASCADE, related_name='targets')
    product = models.ForeignKey('api.Product', null=True, blank=True, on_delete=models.CASCADE, related_name='targets')
    note = models.CharField(max_length=200, blank=True)
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-month', 'metric']

    def __str__(self):
        return f"{self.get_metric_display()} {self.month:%m/%Y} : {self.value}"


class PriceTier(models.Model):
    """Prix d'un produit pour une catégorie de client (sinon : le prix du produit)."""
    variant = models.ForeignKey('api.ProductVariant', on_delete=models.CASCADE, related_name='price_tiers')
    category = models.CharField(max_length=20, choices=CUSTOMER_CATEGORIES)
    price = models.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        unique_together = [('variant', 'category')]


class Promotion(models.Model):
    """
    Promotion d'un distributeur, appliquée automatiquement aux commandes qui la remplissent :
      - remise : X % sur les produits visés ;
      - palier : X % dès N unités d'un même produit ;
      - gratuité : pour N unités achetées, M unités offertes.
    """
    KINDS = [('remise', 'Remise en %'), ('palier', 'Remise dès une quantité'), ('gratuite', 'Unités offertes')]
    distributor = models.ForeignKey('api.PointOfSale', on_delete=models.CASCADE, related_name='promotions')
    name = models.CharField(max_length=120)
    kind = models.CharField(max_length=12, choices=KINDS)
    percent = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    min_quantity = models.PositiveIntegerField(default=0)
    free_quantity = models.PositiveIntegerField(default=0)
    products = models.ManyToManyField('api.Product', blank=True, related_name='promotions',
                                      help_text="Vide : tous les produits du distributeur")
    categories = models.JSONField(default=list, blank=True, help_text="Catégories de clients visées ; vide : toutes")
    LOYALTY = [('', 'Tous les clients'), ('argent', 'Clients Argent et Or'), ('or', 'Clients Or')]
    loyalty_level = models.CharField(max_length=10, choices=LOYALTY, blank=True, default='',
                                     help_text="Réserver la promotion aux clients fidèles")
    start_date = models.DateField()
    end_date = models.DateField()
    active = models.BooleanField(default=True)
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-start_date']

    def __str__(self):
        return self.name


class ReturnRequest(models.Model):
    """Retour d'un produit livré (casse, périmé, défaut, erreur). Accepté : avoir sur la commande et stock corrigé."""
    REASONS = [('casse', 'Casse'), ('perime', 'Périmé / date dépassée'), ('defaut', 'Défaut de qualité'),
               ('erreur', 'Erreur de livraison')]
    STATUSES = [('demande', 'Demandé'), ('accepte', 'Accepté'), ('refuse', 'Refusé')]
    order = models.ForeignKey('api.Order', on_delete=models.CASCADE, related_name='returns')
    item = models.ForeignKey('api.OrderItem', on_delete=models.CASCADE, related_name='returns')
    quantity = models.PositiveIntegerField()
    reason = models.CharField(max_length=10, choices=REASONS)
    expiry_date = models.DateField(null=True, blank=True)
    note = models.CharField(max_length=300, blank=True)
    photo = models.ImageField(upload_to='returns/', null=True, blank=True)
    status = models.CharField(max_length=10, choices=STATUSES, default='demande')
    credit_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    created_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    decided_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ['-created_at']


class CommissionRule(models.Model):
    """Taux de commission des commerciaux sur leurs ventes : par commercial, sinon par établissement."""
    establishment = models.ForeignKey('lanfia.Client', null=True, blank=True, on_delete=models.CASCADE, related_name='commission_rules')
    vendor = models.OneToOneField('api.MobileVendor', null=True, blank=True, on_delete=models.CASCADE, related_name='commission_rule')
    rate = models.DecimalField(max_digits=5, decimal_places=2, help_text="% des ventes")
    updated_at = models.DateTimeField(auto_now=True)


class SignupCode(models.Model):
    """Code envoyé par SMS au téléphone d'une boutique recensée, pour qu'elle crée elle-même son compte."""
    point_of_sale = models.ForeignKey('api.PointOfSale', on_delete=models.CASCADE, related_name='signup_codes')
    phone = models.CharField(max_length=20)
    code_hash = models.CharField(max_length=128)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    used_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']


class OrderPolicy(models.Model):
    """
    Règles de commande d'un distributeur (fournisseur), appliquées à chaque commande qu'il reçoit :
    minimum, frais de livraison, jours de livraison, blocage des clients en impayé, validation au-delà d'un montant.
    """
    distributor = models.OneToOneField('api.PointOfSale', on_delete=models.CASCADE, related_name='order_policy')
    min_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name="Montant minimum")
    delivery_fee = models.DecimalField(max_digits=10, decimal_places=2, default=0, verbose_name="Frais de livraison")
    free_delivery_from = models.DecimalField(max_digits=12, decimal_places=2, default=0,
                                             verbose_name="Livraison offerte à partir de (0 = jamais)")
    delivery_weekdays = models.JSONField(default=list, blank=True, help_text="0 = lundi … 6 = dimanche ; vide = tous")
    block_unpaid_days = models.PositiveIntegerField(default=0, verbose_name="Bloquer si un impayé a plus de N jours (0 = non)")
    approval_threshold = models.DecimalField(max_digits=12, decimal_places=2, default=0,
                                             verbose_name="Validation par un responsable au-delà de (0 = jamais)")
    invoice_secondaries = models.BooleanField(default=True, verbose_name="Facturer les commandes des secondaires")
    updated_at = models.DateTimeField(auto_now=True)


class OrderSchedule(models.Model):
    """Commande programmée : passée automatiquement les jours choisis (boutiques régulières, réassort des secondaires)."""
    buyer = models.ForeignKey('api.PointOfSale', on_delete=models.CASCADE, related_name='order_schedules')
    supplier = models.ForeignKey('api.PointOfSale', on_delete=models.CASCADE, related_name='scheduled_orders')
    lines = models.JSONField(default=list, help_text="[{variant, quantity}]")
    weekdays = models.JSONField(default=list, help_text="0 = lundi … 6 = dimanche")
    active = models.BooleanField(default=True)
    note = models.CharField(max_length=200, blank=True)
    last_run = models.DateField(null=True, blank=True)
    last_order = models.ForeignKey('api.Order', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    last_error = models.CharField(max_length=255, blank=True)
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']


class OrderItemLot(models.Model):
    """Lot d'où sont partis les produits d'une ligne de commande (premier périmé, premier sorti) : traçabilité."""
    order_item = models.ForeignKey('api.OrderItem', on_delete=models.CASCADE, related_name='lots')
    lot = models.ForeignKey('StockLot', on_delete=models.CASCADE, related_name='shipments')
    quantity = models.PositiveIntegerField()


class StockLot(models.Model):
    """
    Lot reçu dans un dépôt, avec sa date limite. Les sorties de stock ne sont pas affectées lot par lot : le stock
    restant d'un produit est réparti sur ses lots en « premier périmé, premier sorti » (les lots qui expirent le plus
    tôt sont considérés comme déjà vendus), ce qui donne la quantité restante et le risque de péremption par lot.
    """
    variant = models.ForeignKey('api.ProductVariant', on_delete=models.CASCADE, related_name='lots')
    lot_number = models.CharField(max_length=60)
    expiry_date = models.DateField()
    quantity = models.PositiveIntegerField(help_text="Quantité reçue")
    received_at = models.DateField()
    note = models.CharField(max_length=200, blank=True)
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['expiry_date']
