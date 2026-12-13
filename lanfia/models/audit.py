"""
Service « Audit & Visibilité Terrain Continue » (dossier stratégique FMCG, oct. 2026) :
plans d'audit récurrents sur un panel de boutiques, et audit des équipements (frigos, PLV).
"""
from decimal import Decimal

from django.contrib.auth.models import User
from django.db import models
from django.utils import timezone

from api.models import PointOfSale


class AuditPlan(models.Model):
    """
    Abonnement d'un industriel : un panel fixe de boutiques visité N fois par mois,
    sur les SKU sous contrat (et les références concurrentes à comparer).
    """
    FORMULAS = [
        ('barometre', 'Baromètre mensuel'),        # 1 passage / mois, panel ~500 boutiques
        ('suivi_rapproche', 'Suivi rapproché'),    # 2 passages / mois, panel ~300 boutiques à forte rotation
        ('commando', 'Mission commando'),          # audit ponctuel ~1 000 boutiques en 10 jours ouvrés
        ('pilote', 'Pilote (Proof of Concept)'),   # 150 boutiques en 3 semaines
    ]
    STATUSES = [('brouillon', 'Brouillon'), ('actif', 'Actif'), ('suspendu', 'Suspendu'), ('termine', 'Terminé')]

    client = models.ForeignKey('lanfia.Client', on_delete=models.CASCADE, related_name='audit_plans')
    mandate = models.ForeignKey('lanfia.Mandate', null=True, blank=True, on_delete=models.SET_NULL,
                                related_name='audit_plans')
    name = models.CharField(max_length=200)
    formula = models.CharField(max_length=20, choices=FORMULAS, default='barometre')
    status = models.CharField(max_length=12, choices=STATUSES, default='brouillon')
    visits_per_month = models.PositiveSmallIntegerField(default=1, help_text="Passages par boutique et par mois")
    cost_per_visit = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('2000'),
                                         help_text="Prix facturé par visite (FCFA)")
    flat_fee = models.DecimalField(max_digits=15, decimal_places=2, default=0,
                                   help_text="Forfait (mission commando, pilote) ; remplace le prix par visite si > 0")
    start_date = models.DateField(default=timezone.localdate)
    end_date = models.DateField(null=True, blank=True)
    panel = models.ManyToManyField(PointOfSale, blank=True, related_name='audit_plans')
    products = models.ManyToManyField('lanfia.TrackedProduct', blank=True, related_name='audit_plans',
                                      help_text="SKU sous contrat et références concurrentes")
    auditors = models.ManyToManyField(User, blank=True, related_name='audit_plans')
    price_alert_pct = models.PositiveSmallIntegerField(default=15,
                                                       help_text="Écart au prix conseillé (%) qui déclenche une alerte")
    created_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.client} — {self.name}"

    @property
    def monthly_budget(self):
        if self.flat_fee:
            return self.flat_fee
        return self.cost_per_visit * self.visits_per_month * self.panel.count()


class EquipmentCheck(models.Model):
    """Audit d'un équipement de marque (frigo, présentoir, PLV) lors d'une visite."""
    KINDS = [('frigo', 'Réfrigérateur de marque'), ('presentoir', 'Présentoir'), ('plv', 'PLV / affiche'),
             ('autre', 'Autre')]
    STATES = [('fonctionnel', 'Fonctionnel / allumé'), ('eteint', 'Éteint'), ('en_panne', 'En panne'),
              ('absent', 'Absent'), ('degrade', 'Dégradé')]

    visit = models.ForeignKey('lanfia.Visit', on_delete=models.CASCADE, related_name='equipment_checks')
    point_of_sale = models.ForeignKey(PointOfSale, on_delete=models.CASCADE, related_name='equipment_checks')
    kind = models.CharField(max_length=12, choices=KINDS, default='frigo')
    brand = models.ForeignKey('lanfia.Brand', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    state = models.CharField(max_length=12, choices=STATES, default='fonctionnel')
    temperature_c = models.DecimalField(max_digits=4, decimal_places=1, null=True, blank=True)
    foreign_products = models.BooleanField(default=False,
                                           help_text="Produits d'autres marques dans l'équipement (« frigo détourné »)")
    photo = models.ImageField(upload_to='equipment/', null=True, blank=True)
    notes = models.CharField(max_length=255, blank=True, default='')
    checked_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-checked_at']

    @property
    def compliant(self):
        """Conforme : présent, allumé, à moins de 8 °C (si relevé) et réservé à la marque."""
        cold = self.temperature_c is None or self.kind != 'frigo' or self.temperature_c <= 8
        return self.state == 'fonctionnel' and cold and not self.foreign_products
