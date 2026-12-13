from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models


class PlatformSettings(models.Model):
    """Réglages communs à toute la plateforme (une seule ligne, id = 1)."""
    LANGUAGES = [('fr', 'Français'), ('en', 'English')]
    CURRENCIES = [('XOF', 'Franc CFA (XOF)'), ('EUR', 'Euro (EUR)'), ('USD', 'Dollar US (USD)')]

    # Organisation
    organization_name = models.CharField(max_length=160, default='LanfiaLink')
    support_email = models.EmailField(blank=True, default='')
    support_phone = models.CharField(max_length=30, blank=True, default='')
    # International
    default_language = models.CharField(max_length=5, choices=LANGUAGES, default='fr')
    timezone = models.CharField(max_length=60, default='Africa/Abidjan')
    currency = models.CharField(max_length=3, choices=CURRENCIES, default='XOF')
    # Terrain et qualité des données
    visit_geofence_m = models.PositiveIntegerField(
        default=30, validators=[MinValueValidator(10), MaxValueValidator(1000)],
        help_text="Distance maximale (m) entre l'agent et la boutique : au-delà, le questionnaire d'audit est verrouillé")
    max_travel_speed_kmh = models.PositiveIntegerField(
        default=80, validators=[MinValueValidator(10), MaxValueValidator(300)],
        help_text="Vitesse au-delà de laquelle deux visites successives d'un agent sont jugées incohérentes (anti-fraude)")
    freshness_days = models.PositiveIntegerField(
        default=90, validators=[MinValueValidator(7), MaxValueValidator(730)],
        help_text="Au-delà, la fiche d'une boutique est considérée comme à re-vérifier")
    # Paiement et crédit
    payment_provider = models.CharField(max_length=20, default='sandbox',
                                        help_text="Partenaire de paiement utilisé par défaut")
    credit_term_days = models.PositiveIntegerField(
        default=30, validators=[MinValueValidator(7), MaxValueValidator(180)],
        help_text="Délai de remboursement proposé à l'ouverture d'un crédit boutique")
    # Confidentialité
    require_consent_for_sharing = models.BooleanField(
        default=True, help_text="N'exposer aux partenaires que les boutiques ayant donné leur accord")
    data_retention_days = models.PositiveIntegerField(
        default=730, validators=[MinValueValidator(90), MaxValueValidator(3650)],
        help_text="Durée de conservation des journaux et historiques")

    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name='+')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Réglages de la plateforme'
        verbose_name_plural = 'Réglages de la plateforme'

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def load(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class UserPreferences(models.Model):
    """Préférences personnelles (notifications, alertes, affichage)."""
    DATE_FORMATS = [('dd/mm/yyyy', '31/12/2026'), ('yyyy-mm-dd', '2026-12-31'), ('d mmm yyyy', '31 déc. 2026')]

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='preferences')
    notify_email = models.BooleanField(default=True)
    notify_sms = models.BooleanField(default=False)
    notify_push = models.BooleanField(default=True)
    alert_stock_out = models.BooleanField(default=True, help_text="Ruptures constatées en visite")
    alert_low_stock = models.BooleanField(default=True, help_text="Stock faible des commerciaux et distributeurs")
    alert_late_payment = models.BooleanField(default=True, help_text="Retards de remboursement (crédit, financement)")
    language = models.CharField(max_length=5, choices=PlatformSettings.LANGUAGES, default='fr')
    date_format = models.CharField(max_length=12, choices=DATE_FORMATS, default='dd/mm/yyyy')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Préférences utilisateur'
        verbose_name_plural = 'Préférences utilisateur'
