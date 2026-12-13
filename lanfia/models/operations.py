"""
Opérations du distributeur et du terrain : facturation, livraisons, remise des espèces, inventaires physiques,
achats au fabricant, appareils pour les notifications, relevés de la concurrence.
"""
from decimal import Decimal

from django.contrib.auth.models import User
from django.db import models


# ─── Facturation ─────────────────────────────────────────────────────────────

class BillingProfile(models.Model):
    """Identité de facturation d'un distributeur (mentions obligatoires des factures)."""
    point_of_sale = models.OneToOneField('api.PointOfSale', on_delete=models.CASCADE, related_name='billing')
    legal_name = models.CharField(max_length=200, help_text="Raison sociale")
    ncc = models.CharField(max_length=40, blank=True, help_text="Numéro de compte contribuable (NCC)")
    rccm = models.CharField(max_length=60, blank=True, help_text="Registre du commerce (RCCM)")
    tax_regime = models.CharField(max_length=60, blank=True, help_text="Régime d'imposition (réel normal, réel simplifié…)")
    address = models.TextField(blank=True)
    phone = models.CharField(max_length=30, blank=True)
    email = models.EmailField(blank=True)
    vat_registered = models.BooleanField(default=True, help_text="Assujetti à la TVA")
    vat_rate = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('18.00'))
    prices_include_vat = models.BooleanField(default=True, help_text="Les prix du catalogue sont TTC")
    invoice_prefix = models.CharField(max_length=10, default='FAC')
    credit_prefix = models.CharField(max_length=10, default='AV')
    payment_terms_days = models.PositiveIntegerField(default=0, help_text="Échéance de paiement (jours après la facture)")
    footer = models.TextField(blank=True, help_text="Mentions en pied de facture (banque, pénalités de retard…)")
    updated_at = models.DateTimeField(auto_now=True)


class InvoiceSequence(models.Model):
    """Compteur de numérotation continue par vendeur, année et type (facture / avoir)."""
    seller = models.ForeignKey('api.PointOfSale', on_delete=models.CASCADE, related_name='+')
    year = models.PositiveIntegerField()
    kind = models.CharField(max_length=10)
    last = models.PositiveIntegerField(default=0)

    class Meta:
        unique_together = [('seller', 'year', 'kind')]


class Invoice(models.Model):
    """Facture ou avoir émis : figé à l'émission (lignes, parties et montants copiés), jamais modifié ensuite."""
    KINDS = [('facture', 'Facture'), ('avoir', 'Avoir')]
    kind = models.CharField(max_length=10, choices=KINDS, default='facture')
    number = models.CharField(max_length=40)
    seller = models.ForeignKey('api.PointOfSale', on_delete=models.PROTECT, related_name='invoices_issued')
    buyer = models.ForeignKey('api.PointOfSale', null=True, blank=True, on_delete=models.PROTECT, related_name='invoices_received')
    order = models.ForeignKey('api.Order', null=True, blank=True, on_delete=models.PROTECT, related_name='invoices')
    related = models.ForeignKey('self', null=True, blank=True, on_delete=models.PROTECT, related_name='credit_notes',
                                help_text="Facture d'origine d'un avoir")
    return_request = models.OneToOneField('lanfia.ReturnRequest', null=True, blank=True, on_delete=models.PROTECT,
                                          related_name='credit_note')
    issued_at = models.DateField()
    due_date = models.DateField(null=True, blank=True)
    seller_snapshot = models.JSONField(default=dict)
    buyer_snapshot = models.JSONField(default=dict)
    lines = models.JSONField(default=list)
    vat_rate = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    total_ht = models.DecimalField(max_digits=14, decimal_places=2)
    total_vat = models.DecimalField(max_digits=14, decimal_places=2)
    total_ttc = models.DecimalField(max_digits=14, decimal_places=2)
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-issued_at', '-id']
        unique_together = [('seller', 'number')]  # numérotation continue propre à chaque vendeur


# ─── Livraisons ──────────────────────────────────────────────────────────────

class Vehicle(models.Model):
    """
    Véhicule d'un dépôt et ce qu'il peut porter. Confié à un vendeur-livreur (ventes et tournées) ;
    chaque chargement est comparé à sa capacité (lanfia.services.fleet).
    """
    KINDS = [('moto', 'Moto'), ('tricycle', 'Tricycle'), ('camionnette', 'Camionnette'), ('camion', 'Camion'),
             ('velo', 'Vélo'), ('autre', 'Autre')]
    STATUSES = [('actif', 'Actif'), ('inactif', 'Inactif')]
    depot = models.ForeignKey('api.PointOfSale', on_delete=models.CASCADE, related_name='vehicles')
    name = models.CharField(max_length=80)
    plate = models.CharField(max_length=20, blank=True, verbose_name="Immatriculation")
    kind = models.CharField(max_length=15, choices=KINDS, default='tricycle')
    # Une capacité vide n'est pas contrôlée
    max_weight_kg = models.DecimalField(max_digits=8, decimal_places=1, null=True, blank=True, verbose_name="Charge utile (kg)")
    max_volume_l = models.DecimalField(max_digits=9, decimal_places=1, null=True, blank=True, verbose_name="Volume utile (litres)")
    max_units = models.PositiveIntegerField(null=True, blank=True, verbose_name="Unités au plus")
    vendor = models.OneToOneField('api.MobileVendor', null=True, blank=True, on_delete=models.SET_NULL, related_name='fleet_vehicle')
    status = models.CharField(max_length=10, choices=STATUSES, default='actif')
    note = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']
        verbose_name = "Véhicule"

    def __str__(self):
        return self.name


class DeliveryRun(models.Model):
    """Tournée de livraison d'un dépôt : un véhicule, un vendeur-livreur, des arrêts dans l'ordre :
    commandes des clients, transferts entre dépôts, achats à enlever chez le fabricant."""
    STATUSES = [('planifiee', 'Planifiée'), ('en_cours', 'En cours'), ('terminee', 'Terminée')]
    distributor = models.ForeignKey('api.PointOfSale', on_delete=models.CASCADE, related_name='delivery_runs')
    date = models.DateField()
    # Vendeur-livreur à qui la tournée est confiée (il la voit dans l'app Commerce)
    driver = models.ForeignKey('api.MobileVendor', null=True, blank=True, on_delete=models.SET_NULL, related_name='delivery_runs')
    driver_name = models.CharField(max_length=120, blank=True)
    vehicle = models.CharField(max_length=60, blank=True)
    fleet_vehicle = models.ForeignKey(Vehicle, null=True, blank=True, on_delete=models.SET_NULL, related_name='runs')
    status = models.CharField(max_length=10, choices=STATUSES, default='planifiee')
    note = models.CharField(max_length=300, blank=True)
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-date', '-id']


class DeliveryStop(models.Model):
    STATUSES = [('a_livrer', 'À livrer'), ('livree', 'Livrée'), ('echec', 'Échec')]
    run = models.ForeignKey(DeliveryRun, on_delete=models.CASCADE, related_name='stops')
    # Un arrêt livre une commande, un transfert de stock entre dépôts ou un achat au fabricant
    order = models.ForeignKey('api.Order', null=True, blank=True, on_delete=models.CASCADE, related_name='delivery_stops')
    transfer = models.ForeignKey('api.StockTransfer', null=True, blank=True, on_delete=models.CASCADE, related_name='delivery_stops')
    # … ou un achat au fabricant : le livreur l'enlève chez le fabricant et le livre au dépôt qui l'a commandé
    purchase = models.ForeignKey('lanfia.SupplierOrder', null=True, blank=True, on_delete=models.CASCADE,
                                 related_name='delivery_stops')
    sequence = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=10, choices=STATUSES, default='a_livrer')
    recipient_name = models.CharField(max_length=120, blank=True)
    photo = models.ImageField(upload_to='deliveries/', null=True, blank=True)
    latitude = models.FloatField(null=True, blank=True)
    longitude = models.FloatField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    failure_reason = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ['sequence', 'id']


# ─── Remise des espèces ──────────────────────────────────────────────────────

class CashHandover(models.Model):
    """Espèces encaissées par un commercial et remises au dépôt : montant attendu, compté, écart."""
    vendor = models.ForeignKey('api.MobileVendor', on_delete=models.CASCADE, related_name='cash_handovers')
    payments = models.ManyToManyField('lanfia.Payment', related_name='handovers')
    amount_expected = models.DecimalField(max_digits=14, decimal_places=2)
    amount_counted = models.DecimalField(max_digits=14, decimal_places=2)
    note = models.CharField(max_length=300, blank=True)
    received_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name='+')
    received_at = models.DateTimeField(auto_now_add=True)

    @property
    def gap(self):
        return self.amount_counted - self.amount_expected

    class Meta:
        ordering = ['-received_at']


# ─── Inventaire physique ─────────────────────────────────────────────────────

class StockCount(models.Model):
    STATUSES = [('en_cours', 'En cours'), ('valide', 'Validé'), ('annule', 'Annulé')]
    distributor = models.ForeignKey('api.PointOfSale', on_delete=models.CASCADE, related_name='stock_counts')
    status = models.CharField(max_length=10, choices=STATUSES, default='en_cours')
    note = models.CharField(max_length=300, blank=True)
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    validated_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    validated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']


class StockCountLine(models.Model):
    count = models.ForeignKey(StockCount, on_delete=models.CASCADE, related_name='lines')
    variant = models.ForeignKey('api.ProductVariant', on_delete=models.CASCADE, related_name='+')
    expected = models.IntegerField(help_text="Stock enregistré au début du comptage")
    counted = models.IntegerField(null=True, blank=True)
    adjusted = models.IntegerField(null=True, blank=True, help_text="Écart appliqué à la validation")


# ─── Achats au fabricant ─────────────────────────────────────────────────────

class SupplierOrder(models.Model):
    STATUSES = [('brouillon', 'Brouillon'), ('envoyee', 'Envoyée'), ('partielle', 'Reçue en partie'),
                ('recue', 'Reçue'), ('annulee', 'Annulée')]
    distributor = models.ForeignKey('api.PointOfSale', on_delete=models.CASCADE, related_name='supplier_orders')
    supplier = models.ForeignKey('api.Supplier', on_delete=models.PROTECT, related_name='purchase_orders')
    number = models.CharField(max_length=40)
    status = models.CharField(max_length=10, choices=STATUSES, default='brouillon')
    expected_date = models.DateField(null=True, blank=True)
    note = models.CharField(max_length=300, blank=True)
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        unique_together = [('distributor', 'number')]


class SupplierOrderLine(models.Model):
    order = models.ForeignKey(SupplierOrder, on_delete=models.CASCADE, related_name='lines')
    variant = models.ForeignKey('api.ProductVariant', on_delete=models.PROTECT, related_name='+')
    quantity = models.PositiveIntegerField()
    unit_cost = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    received = models.PositiveIntegerField(default=0)


# ─── Notifications et concurrence ────────────────────────────────────────────

class PushDevice(models.Model):
    """Téléphone qui reçoit les notifications d'un compte (jeton Expo)."""
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='push_devices')
    token = models.CharField(max_length=200, unique=True)
    app = models.CharField(max_length=20, blank=True)
    updated_at = models.DateTimeField(auto_now=True)


class CompetitorObservation(models.Model):
    """Produit concurrent relevé en rayon : marque, prix, nombre de faces, promotion en cours."""
    point_of_sale = models.ForeignKey('api.PointOfSale', on_delete=models.CASCADE, related_name='competitor_observations')
    visit = models.ForeignKey('lanfia.Visit', null=True, blank=True, on_delete=models.SET_NULL, related_name='competitor_observations')
    brand = models.ForeignKey('lanfia.Brand', on_delete=models.CASCADE, related_name='observations')
    product = models.CharField(max_length=160)
    format = models.CharField(max_length=60, blank=True)
    price = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    facings = models.PositiveIntegerField(null=True, blank=True, help_text="Nombre de faces en rayon")
    on_promotion = models.BooleanField(default=False)
    note = models.CharField(max_length=200, blank=True)
    agent = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    observed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-observed_at']
