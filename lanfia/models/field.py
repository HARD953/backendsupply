"""Ciblage (segments), tournées terrain et LanfiaScore."""
from django.contrib.auth.models import User
from django.db import models
from django.utils import timezone

from api.models import PointOfSale


class Segment(models.Model):
    """Sélection de PDV enregistrée à partir de critères (Lanfia Target)."""
    name = models.CharField(max_length=160)
    client = models.ForeignKey('lanfia.Client', null=True, blank=True, on_delete=models.SET_NULL,
                               related_name='segments')
    description = models.TextField(blank=True, default='')
    criteria = models.JSONField(default=dict, blank=True)
    created_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return self.name


class Route(models.Model):
    """Tournée d'un agent : liste ordonnée de PDV à visiter (Lanfia Route)."""
    STATUSES = [('planifiee', 'Planifiée'), ('en_cours', 'En cours'), ('terminee', 'Terminée'), ('annulee', 'Annulée')]
    PURPOSES = [('verification', 'Vérification de fiches'), ('disponibilite', 'Contrôle de disponibilité'),
                ('prospection', 'Prospection'), ('activation', 'Activation'), ('commande', 'Prise de commande')]

    name = models.CharField(max_length=160)
    agent = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='routes')
    date = models.DateField(default=timezone.localdate)
    purpose = models.CharField(max_length=20, choices=PURPOSES, default='verification')
    status = models.CharField(max_length=12, choices=STATUSES, default='planifiee')
    segment = models.ForeignKey(Segment, null=True, blank=True, on_delete=models.SET_NULL, related_name='routes')
    mandate = models.ForeignKey('lanfia.Mandate', null=True, blank=True, on_delete=models.SET_NULL,
                                related_name='routes')
    start_latitude = models.FloatField(null=True, blank=True)
    start_longitude = models.FloatField(null=True, blank=True)
    distance_km = models.FloatField(default=0)
    created_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-date', 'name']

    def __str__(self):
        return self.name


class RouteStop(models.Model):
    route = models.ForeignKey(Route, on_delete=models.CASCADE, related_name='stops')
    point_of_sale = models.ForeignKey(PointOfSale, on_delete=models.CASCADE, related_name='route_stops')
    order = models.PositiveIntegerField()
    leg_km = models.FloatField(default=0, help_text="Distance depuis l'arrêt précédent")

    class Meta:
        ordering = ['route', 'order']
        unique_together = ['route', 'point_of_sale']


class LanfiaScore(models.Model):
    """
    Score de capacité commerciale d'un PDV (0-100), recalculé périodiquement.
    Ce n'est PAS un score de crédit tant qu'il n'est pas validé statistiquement avec un partenaire.
    """
    point_of_sale = models.OneToOneField(PointOfSale, on_delete=models.CASCADE, related_name='lanfia_score')
    score = models.PositiveSmallIntegerField(default=0)
    grade = models.CharField(max_length=2, default='D')
    breakdown = models.JSONField(default=list)
    data_sufficiency = models.PositiveSmallIntegerField(default=0, help_text="% des dimensions alimentées par des données réelles")
    computed_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-score']
