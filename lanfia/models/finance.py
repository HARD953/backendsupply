"""
Paiements orchestrés (via des partenaires agréés), financement de stock par partenaires,
conformité branding / taxes, et accès API des partenaires.
"""
import hashlib
import secrets

from django.contrib.auth.models import User
from django.db import models
from django.utils import timezone

from api.models import Order, PointOfSale


class Payment(models.Model):
    """
    Règlement d'une commande. LanfiaLink orchestre : le partenaire (PSP, banque, PI-SPI)
    exécute le paiement et porte les obligations réglementaires.
    """
    METHODS = [('wave', 'Wave'), ('orange_money', 'Orange Money'), ('mtn_momo', 'MTN MoMo'),
               ('moov_money', 'Moov Money'), ('pispi', 'PI-SPI (instantané)'),
               ('virement', 'Virement bancaire'), ('especes', 'Espèces'), ('credit', 'Crédit boutique')]
    STATUSES = [('pending', 'En attente'), ('success', 'Réussi'), ('failed', 'Échoué'), ('refunded', 'Remboursé')]

    reference = models.CharField(max_length=40, unique=True)
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='payments')
    point_of_sale = models.ForeignKey(PointOfSale, on_delete=models.CASCADE, related_name='payments')
    amount = models.DecimalField(max_digits=15, decimal_places=2)
    method = models.CharField(max_length=15, choices=METHODS)
    provider = models.CharField(max_length=20, default='sandbox', help_text="Partenaire qui exécute le paiement")
    status = models.CharField(max_length=10, choices=STATUSES, default='pending')
    provider_reference = models.CharField(max_length=80, blank=True, default='')
    payment_link = models.CharField(max_length=500, blank=True, default='', help_text="Lien / QR de paiement")
    provider_payload = models.JSONField(default=dict, blank=True)
    note = models.CharField(max_length=255, blank=True, default='')
    created_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    due_date = models.DateField(null=True, blank=True, help_text="Échéance de remboursement (paiement à crédit)")

    class Meta:
        ordering = ['-created_at']


class CreditLine(models.Model):
    """
    Crédit boutique : la commande est réglée au distributeur et la boutique rembourse plus tard
    (Orange Money). L'encours se calcule à partir des paiements « credit » moins les remboursements
    (services/credit.py) ; un nouveau tirage est bloqué si le plafond ou une échéance est dépassé.
    """
    STATUSES = [('demande', "Demande d'ouverture"), ('active', 'Active'), ('suspendu', 'Suspendue'),
                ('cloture', 'Clôturée')]

    point_of_sale = models.OneToOneField(PointOfSale, on_delete=models.CASCADE, related_name='credit_line')
    limit = models.DecimalField(max_digits=15, decimal_places=2, default=0, help_text="Plafond (FCFA)")
    term_days = models.PositiveSmallIntegerField(default=30, help_text="Délai de remboursement d'un achat (jours)")
    status = models.CharField(max_length=10, choices=STATUSES, default='demande')
    score_at_review = models.PositiveSmallIntegerField(null=True, blank=True)
    note = models.CharField(max_length=255, blank=True, default='')
    history = models.JSONField(default=list, blank=True)
    updated_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at']

    def __str__(self):
        return f"Crédit {self.point_of_sale} ({self.limit} FCFA)"


class CreditRepayment(models.Model):
    """Remboursement du crédit boutique, exécuté par le partenaire de paiement (Orange Money)."""
    STATUSES = Payment.STATUSES

    reference = models.CharField(max_length=40, unique=True)
    credit_line = models.ForeignKey(CreditLine, on_delete=models.CASCADE, related_name='repayments')
    point_of_sale = models.ForeignKey(PointOfSale, on_delete=models.CASCADE, related_name='credit_repayments')
    amount = models.DecimalField(max_digits=15, decimal_places=2)
    method = models.CharField(max_length=15, choices=Payment.METHODS, default='orange_money')
    provider = models.CharField(max_length=20, default='sandbox')
    status = models.CharField(max_length=10, choices=STATUSES, default='pending')
    provider_reference = models.CharField(max_length=80, blank=True, default='')
    payment_link = models.CharField(max_length=500, blank=True, default='')
    provider_payload = models.JSONField(default=dict, blank=True)
    note = models.CharField(max_length=255, blank=True, default='')
    created_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    paid_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']


class FinancingPartner(models.Model):
    TYPES = [('banque', 'Banque'), ('mfi', 'Microfinance'), ('fintech', 'Fintech'), ('assureur', 'Assureur')]

    name = models.CharField(max_length=160, unique=True)
    type = models.CharField(max_length=10, choices=TYPES, default='mfi')
    contact = models.CharField(max_length=200, blank=True, default='')
    min_score = models.PositiveSmallIntegerField(default=60, help_text="LanfiaScore minimum pour être présenté")
    max_amount = models.DecimalField(max_digits=15, decimal_places=2, default=500000)
    monthly_rate = models.DecimalField(max_digits=5, decimal_places=2, default=2.0, help_text="Taux mensuel indicatif (%)")
    max_duration_days = models.PositiveIntegerField(default=30)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class FinancingDossier(models.Model):
    """Demande de financement de stock pour un PDV, transmise à un partenaire."""
    STATUSES = [('preparation', 'Dossier en préparation'), ('transmis', 'Transmis au partenaire'),
                ('approuve', 'Approuvé'), ('decaisse', 'Décaissé'), ('rembourse', 'Remboursé'),
                ('refuse', 'Refusé'), ('suspendu', 'Suspendu')]

    point_of_sale = models.ForeignKey(PointOfSale, on_delete=models.CASCADE, related_name='financing_dossiers')
    partner = models.ForeignKey(FinancingPartner, null=True, blank=True, on_delete=models.SET_NULL,
                                related_name='dossiers')
    order = models.ForeignKey(Order, null=True, blank=True, on_delete=models.SET_NULL, related_name='+',
                              help_text="Commande débloquée par le financement")
    status = models.CharField(max_length=12, choices=STATUSES, default='preparation')
    requested_amount = models.DecimalField(max_digits=15, decimal_places=2, default=0)
    approved_amount = models.DecimalField(max_digits=15, decimal_places=2, default=0)
    repaid_amount = models.DecimalField(max_digits=15, decimal_places=2, default=0)
    disbursed_amount = models.DecimalField(max_digits=15, decimal_places=2, default=0)
    disbursed_at = models.DateField(null=True, blank=True)
    partner_reference = models.CharField(max_length=80, blank=True, default='',
                                         help_text="Référence du dossier chez le partenaire")
    decision_reason = models.CharField(max_length=255, blank=True, default='', help_text="Motif du refus ou des conditions")
    due_date = models.DateField(null=True, blank=True)
    score_at_request = models.PositiveSmallIntegerField(null=True, blank=True)
    note = models.TextField(blank=True, default='')
    history = models.JSONField(default=list, blank=True)
    created_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at']

    @property
    def amount_due(self):
        """Reste à rembourser au partenaire (sur le montant décaissé)."""
        return max(self.disbursed_amount - self.repaid_amount, 0)

    @property
    def is_late(self):
        return (self.status in ('decaisse', 'suspendu') and self.due_date is not None
                and self.due_date < timezone.localdate() and self.amount_due > 0)

    @property
    def days_late(self):
        return (timezone.localdate() - self.due_date).days if self.is_late else 0


class FinancingEvent(models.Model):
    """Étape d'un dossier (transmission, décision du partenaire, décaissement, remboursement…), avec sa source."""
    KINDS = [('transmission', 'Transmis au partenaire'), ('approbation', 'Approuvé par le partenaire'),
             ('refus', 'Refusé'), ('decaissement', 'Décaissement'), ('remboursement', 'Remboursement'),
             ('incident', 'Incident / suspension'), ('reprise', 'Reprise du suivi'), ('note', 'Note')]
    SOURCES = [('lanfialink', 'Équipe LanfiaLink'), ('partenaire', 'Partenaire (API)'), ('boutique', 'Boutique')]

    dossier = models.ForeignKey(FinancingDossier, on_delete=models.CASCADE, related_name='events')
    kind = models.CharField(max_length=15, choices=KINDS)
    source = models.CharField(max_length=12, choices=SOURCES, default='lanfialink')
    amount = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    reference = models.CharField(max_length=80, blank=True, default='', help_text="Référence du partenaire (virement…)")
    occurred_on = models.DateField(default=timezone.localdate)
    comment = models.CharField(max_length=255, blank=True, default='')
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at', 'id']
        constraints = [models.UniqueConstraint(fields=['dossier', 'kind', 'reference'], condition=~models.Q(reference=''),
                                               name='financing_event_unique_reference')]


class ComplianceDossier(models.Model):
    """Autorisation ou taxe liée au branding / à une activation dans un PDV (Lanfia Compliance)."""
    TYPES = [('autorisation_affichage', "Autorisation d'affichage"), ('taxe_publicite', 'Taxe de publicité'),
             ('occupation_domaine', 'Occupation du domaine public'), ('accord_commercant', 'Accord du commerçant'),
             ('autre', 'Autre')]
    STATUSES = [('a_preparer', 'À préparer'), ('depose', 'Déposé'), ('en_instruction', 'En instruction'),
                ('accorde', 'Accordé'), ('paye', 'Payé / réglé'), ('refuse', 'Refusé'), ('expire', 'Expiré')]

    point_of_sale = models.ForeignKey(PointOfSale, on_delete=models.CASCADE, related_name='compliance_dossiers')
    campaign = models.ForeignKey('api.Campaign', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    client = models.ForeignKey('lanfia.Client', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    type = models.CharField(max_length=25, choices=TYPES)
    authority = models.CharField(max_length=160, blank=True, default='', help_text="Ex. Mairie de Cocody")
    reference = models.CharField(max_length=80, blank=True, default='')
    status = models.CharField(max_length=15, choices=STATUSES, default='a_preparer')
    amount_due = models.DecimalField(max_digits=15, decimal_places=2, default=0)
    amount_paid = models.DecimalField(max_digits=15, decimal_places=2, default=0)
    submitted_at = models.DateField(null=True, blank=True)
    decided_at = models.DateField(null=True, blank=True)
    expires_at = models.DateField(null=True, blank=True)
    document = models.FileField(upload_to='compliance/', null=True, blank=True)
    notes = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['expires_at', '-updated_at']


class ApiClient(models.Model):
    """Système d'un partenaire autorisé à lire le Merchant Graph via l'API (clé secrète)."""
    SCOPES = ['merchants:read', 'availability:read', 'scores:read', 'events:read', 'financing:write']

    name = models.CharField(max_length=160)
    client = models.ForeignKey('lanfia.Client', null=True, blank=True, on_delete=models.SET_NULL, related_name='api_clients')
    financing_partner = models.ForeignKey(FinancingPartner, null=True, blank=True, on_delete=models.SET_NULL,
                                          related_name='api_clients',
                                          help_text="Partenaire financier représenté (accès à ses dossiers, scope financing:write)")
    key_prefix = models.CharField(max_length=12, unique=True, editable=False)
    key_hash = models.CharField(max_length=64, editable=False)
    scopes = models.JSONField(default=list)
    communes = models.JSONField(default=list, blank=True, help_text="Limiter l'accès à ces communes (vide = toutes)")
    active = models.BooleanField(default=True)
    created_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']

    @staticmethod
    def hash_key(raw_key):
        return hashlib.sha256(raw_key.encode()).hexdigest()

    @classmethod
    def issue(cls, **fields):
        """Crée un accès et renvoie (client, clé en clair). La clé n'est jamais stockée en clair."""
        prefix = secrets.token_hex(4)
        raw = f"lfk_{prefix}_{secrets.token_urlsafe(32)}"
        api_client = cls.objects.create(key_prefix=prefix, key_hash=cls.hash_key(raw), **fields)
        return api_client, raw


class ApiUsage(models.Model):
    api_client = models.ForeignKey(ApiClient, on_delete=models.CASCADE, related_name='usage')
    endpoint = models.CharField(max_length=200)
    status_code = models.PositiveSmallIntegerField()
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-at']
