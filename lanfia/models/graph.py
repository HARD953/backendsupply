"""
Merchant Graph : journal d'événements des marchands, visites terrain, doublons, traçabilité.
"""
import hashlib
import json

from django.contrib.auth.models import User
from django.db import models
from django.utils import timezone

from api.models import PointOfSale, haversine_m



class MerchantEvent(models.Model):
    """
    Journal append-only de tout ce qui arrive à un marchand, chaîné par hash.
    Ne jamais modifier ni supprimer une ligne : c'est la preuve de l'historique.
    """
    TYPES = [
        ('recensement', 'Recensement'),
        ('mise_a_jour', 'Mise à jour de fiche'),
        ('visite', 'Visite terrain'),
        ('disponibilite', 'Contrôle de disponibilité'),
        ('commande', 'Commande'),
        ('vente', 'Vente terrain'),
        ('transfert', 'Transfert de stock'),
        ('paiement', 'Paiement'),
        ('activation', 'Activation / branding'),
        ('litige', 'Litige'),
        ('financement', 'Financement'),
        ('conformite', 'Conformité'),
        ('doublon', 'Doublon'),
        ('consentement', 'Consentement'),
    ]
    SOURCES = [('mobile', 'App mobile'), ('dashboard', 'Dashboard'), ('import', 'Import'),
               ('systeme', 'Système'), ('partenaire', 'Partenaire')]

    point_of_sale = models.ForeignKey(PointOfSale, on_delete=models.CASCADE, related_name='events')
    type = models.CharField(max_length=20, choices=TYPES)
    summary = models.CharField(max_length=255)
    payload = models.JSONField(default=dict, blank=True)
    source = models.CharField(max_length=12, choices=SOURCES, default='systeme')
    actor = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    occurred_at = models.DateTimeField(default=timezone.now)
    prev_hash = models.CharField(max_length=64, blank=True, default='')
    hash = models.CharField(max_length=64, editable=False)

    class Meta:
        ordering = ['-occurred_at', '-id']
        indexes = [models.Index(fields=['point_of_sale', 'occurred_at']), models.Index(fields=['type', 'occurred_at'])]
        verbose_name = "Événement marchand"
        verbose_name_plural = "Journal des marchands"

    def save(self, *args, **kwargs):
        if self.pk:
            raise RuntimeError("Le journal des marchands est immuable.")
        last = MerchantEvent.objects.filter(point_of_sale=self.point_of_sale_id).order_by('-id').first()
        self.prev_hash = last.hash if last else ''
        body = json.dumps(
            {'m': self.point_of_sale_id, 't': self.type, 's': self.summary, 'p': self.payload,
             'a': self.actor_id, 'at': self.occurred_at.isoformat(), 'h': self.prev_hash},
            sort_keys=True, default=str,
        )
        self.hash = hashlib.sha256(body.encode()).hexdigest()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.point_of_sale.merchant_id} · {self.get_type_display()} · {self.summary}"


class Visit(models.Model):
    """Passage d'un agent dans un point de vente, géolocalisé et horodaté."""
    PURPOSES = [('verification', 'Vérification de fiche'), ('disponibilite', 'Contrôle de disponibilité'),
                ('activation', 'Activation'), ('commande', 'Prise de commande'), ('prospection', 'Prospection')]
    REVIEW_STATUSES = [('a_verifier', 'À vérifier'), ('valide', 'Validée'), ('rejete', 'Rejetée')]
    OUTLET_STATUSES = [('ouvert', 'Ouvert'), ('ferme', 'Fermé ce jour'), ('demenage', 'Déménagé'),
                       ('introuvable', 'Introuvable'), ('refus', 'Refus du commerçant')]

    point_of_sale = models.ForeignKey(PointOfSale, on_delete=models.CASCADE, related_name='visits')
    agent = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name='visits')
    route_stop = models.OneToOneField('lanfia.RouteStop', null=True, blank=True, on_delete=models.SET_NULL,
                                      related_name='visit')
    purpose = models.CharField(max_length=20, choices=PURPOSES, default='verification')
    outlet_status = models.CharField(max_length=20, choices=OUTLET_STATUSES, default='ouvert')
    visited_at = models.DateTimeField(default=timezone.now)
    latitude = models.FloatField(null=True, blank=True)
    longitude = models.FloatField(null=True, blank=True)
    distance_m = models.FloatField(null=True, blank=True, editable=False)
    within_geofence = models.BooleanField(default=False, editable=False)
    photo = models.ImageField(upload_to='visits/', null=True, blank=True, help_text="Photo de façade (preuve d'ouverture)")
    closing_photo = models.ImageField(upload_to='visits/', null=True, blank=True, help_text="Photo de clôture du rayon")
    shelf_share = models.PositiveSmallIntegerField(null=True, blank=True,
                                                   help_text="Part de linéaire estimée des marques du client (%)")
    audit_plan = models.ForeignKey('lanfia.AuditPlan', null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name='visits')
    notes = models.TextField(blank=True, default='')
    # Contrôle qualité (anti-fraude) : drapeaux calculés côté serveur, puis validation en back-office
    flags = models.JSONField(default=list, blank=True)
    review_status = models.CharField(max_length=10, choices=REVIEW_STATUSES, default='valide')
    reviewed_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_note = models.CharField(max_length=255, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-visited_at']
        verbose_name = "Visite terrain"

    def compute_geofence(self):
        pos = self.point_of_sale
        if None in (self.latitude, self.longitude, pos.latitude, pos.longitude):
            self.distance_m, self.within_geofence = None, False
        else:
            self.distance_m = round(haversine_m(self.latitude, self.longitude, pos.latitude, pos.longitude), 1)
            self.within_geofence = self.distance_m <= geofence_radius(pos)

    def save(self, *args, **kwargs):
        self.compute_geofence()
        super().save(*args, **kwargs)

    @property
    def is_proof(self):
        """Une visite ne rafraîchit la fiche que si elle est géolocalisée sur place et le PDV ouvert."""
        return self.within_geofence and self.outlet_status == 'ouvert'


def geofence_radius(pos):
    """Rayon de preuve de visite : celui de la plateforme, élargi pour un pushcart (localisé à sa base)."""
    from configuration.services import setting
    from ..services.pushcarts import PUSHCART_GEOFENCE_M
    radius = setting('visit_geofence_m')
    return max(radius, PUSHCART_GEOFENCE_M) if pos.type == 'pushcart' else radius


class DuplicateCandidate(models.Model):
    """Paire de fiches suspectées d'être le même commerce. La décision reste humaine."""
    STATUSES = [('a_verifier', 'À vérifier'), ('doublon', 'Doublon confirmé'), ('distinct', 'Commerces distincts')]

    pos_a = models.ForeignKey(PointOfSale, on_delete=models.CASCADE, related_name='+')
    pos_b = models.ForeignKey(PointOfSale, on_delete=models.CASCADE, related_name='+')
    score = models.PositiveSmallIntegerField(default=0)
    reasons = models.JSONField(default=list)
    distance_m = models.FloatField(null=True, blank=True)
    status = models.CharField(max_length=12, choices=STATUSES, default='a_verifier')
    resolved_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    resolved_at = models.DateTimeField(null=True, blank=True)
    detected_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ['pos_a', 'pos_b']
        ordering = ['status', '-score']
        verbose_name = "Doublon suspecté"


class AuditLog(models.Model):
    """Qui a modifié quoi, et quand (gouvernance de la donnée)."""
    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    action = models.CharField(max_length=20)  # create / update / delete / view_sensitive / export
    model = models.CharField(max_length=60)
    object_id = models.CharField(max_length=40)
    object_label = models.CharField(max_length=255, blank=True, default='')
    changes = models.JSONField(default=dict, blank=True)
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-at']
        indexes = [models.Index(fields=['model', 'object_id'])]
        verbose_name = "Journal d'audit"
