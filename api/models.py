import hashlib
import json
import math
import uuid
from datetime import timedelta

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models, transaction
from django.utils import timezone

class Category(models.Model):
    """
    Modèle pour les catégories de produits (ex. Céréales, Huiles, Épicerie).
    """
    name = models.CharField(max_length=100, unique=True)
    description = models.TextField(blank=True, null=True)
    image = models.ImageField(upload_to='categories/', blank=True, null=True)

    def __str__(self):
        return self.name

    class Meta:
        verbose_name = "Catégorie"
        verbose_name_plural = "Catégories"

class Supplier(models.Model):
    """
    Modèle pour les fournisseurs (ex. Importateur Adjamé, Huilerie Locale).
    """
    name = models.CharField(max_length=200)
    types = models.CharField(max_length=200)
    contact = models.CharField(max_length=100, blank=True, null=True)
    address = models.TextField(blank=True, null=True)
    email = models.EmailField(blank=True, null=True)
    logo = models.ImageField(upload_to='suppliers/', blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name

    class Meta:
        verbose_name = "Fournisseur"
        verbose_name_plural = "Fournisseurs"

class EtatBranding(models.TextChoices):
    """
    Qualificatifs disponibles pour l'état du branding d'un pushcard.
    La valeur (à gauche) est stockée en base, le libellé (à droite)
    est ce qui s'affiche côté humain / admin Django.
    """
    BON = 'bon', 'Bon'
    MOYEN = 'moyen', 'Moyen'
    MAUVAIS = 'mauvais', 'Mauvais'


def compute_terrain_scores(p):
    """
    Score A  – Branding & visibilité média        (max 25)
    Score D  – Potentiel commercial terrain        (max 40)
    Score E  – Environnement stratégique           (max 35)
    Score global = A + D + E                       (max 100)

    Le potentiel est déduit du score global (OUTPUT, jamais input).

    Références scientifiques intégrées :
      - Huff (1964)       → flux / chalandise → affluence, facade_metres
      - Hotelling (1929)  → pression concurrentielle → nb_concurrents
      - Applebaum (1966)  → profil socio-éco → classe_quartier
      - Reichheld (1990)  → récurrence / stabilité → anciennete_annees
      - Rossiter (1997)   → OTS / visibilité façade → facade_metres, visibilite
    """
    nb_operateurs = sum([p.moov, p.orange, p.mtn, p.wave])
    p.digitalisation = nb_operateurs * 25
    # ── Score A : Branding & OTS (max 25) ────────────────────────────────
    # Rossiter & Percy (1997) : OTS = exposition potentielle au message.
    # Traduit ici par la façade visible + le statut de branding.
    a = 0
    if p.brander:
        a += 12                          # PDV déjà activé = preuve de valeur média
    if p.facade_metres >= 6:
        a += 8                           # grande façade = fort OTS
    elif p.facade_metres >= 3:
        a += 4
    if p.visibilite >= 70:
        a += 5                           # note terrain confirme la visibilité
    elif p.visibilite >= 40:
        a += 2
    p.score_a = min(a, 25)

    # ── Score D : Potentiel commercial (max 40) ───────────────────────────
    # Uniquement ce que l'agent constate sur place. Le CA et les commandes par mois déclarés ne comptent
    # plus : ils ne sont pas fiables (déclaratifs, rarement vérifiables).
    # Huff (1964) : l'emplacement fait l'attractivité.
    # Hotelling (1929) : moins de concurrents = meilleure position relative.
    # Reichheld (1990) : ancienneté = stabilité et fidélisation.
    d = 0

    # Position voie (Huff)
    if p.grande_voie:
        d += 12

    # Pression concurrentielle (Hotelling)
    concurrents_bonus = {'aucun': 14, 'un_deux': 7, 'trois_plus': 0}
    d += concurrents_bonus.get(p.nb_concurrents, 0)

    # Ancienneté (Reichheld)
    if p.anciennete_annees >= 5:
        d += 14
    elif p.anciennete_annees >= 2:
        d += 7

    p.score_d = min(d, 40)

    # ── Score E : Environnement stratégique (max 35) ──────────────────────
    # Huff (1964) : attractivité liée à l'accessibilité et au flux.
    # Applebaum (1966) : profil socio-éco détermine le potentiel de vente.
    e = 0

    # Accessibilité et affluence terrain (Huff)
    e += round(p.accessibilite  * 0.10)   # max 10
    e += round(p.affluence      * 0.08)   # max 8

    # Classe socio-économique du quartier (Applebaum)
    classe_bonus = {'aise': 10, 'mixte': 5, 'populaire': 2}
    e += classe_bonus.get(p.classe_quartier, 0)

    # Digitalisation (activation rapide = valeur opérationnelle)
    e += round(p.digitalisation * 0.07)   # max 7

    p.score_e = min(e, 35)

    # ── Score global ──────────────────────────────────────────────────────
    p.score_global = p.score_a + p.score_d + p.score_e

    # ── Potentiel déduit du score global (OUTPUT) ─────────────────────────
    if p.score_global >= 80:
        p.potentiel = 'premium'
    elif p.score_global >= 65:
        p.potentiel = 'fort_potentiel'
    elif p.score_global >= 45:
        p.potentiel = 'developpement'
    else:
        p.potentiel = 'standard'

    # ── Éligibilités ──────────────────────────────────────────────────────
    p.eligibilite_branding    = (p.score_global >= 50) and (not p.brander)
    p.eligibilite_exclusivite = p.score_global >= 70
    p.eligibilite_activation  = p.score_global >= 60

    # ── GPS valide (coordonnées Côte d'Ivoire) ────────────────────────────
    p.gps_valid = (
        p.latitude  is not None and
        p.longitude is not None and
        4.0  <= p.latitude  <= 10.5 and
        -8.5 <= p.longitude <= -3.0
    )

    # ── Fiche complète ────────────────────────────────────────────────────
    p.fiche_complete = bool(
        p.name and p.owner and p.address and
        p.commune and p.district and p.region and
        p.phone and p.gps_valid
    )


class PointOfSale(models.Model):

    TYPE_CHOICES = [
        ('boutique',      'Boutique'),
        ('supermarche',   'Supermarché'),
        ('superette',     'Supérette'),
        ('epicerie',      'Épicerie'),
        ('demi_grossiste','Demi-Grossiste'),
        ('grossiste',     'Grossiste'),
        ('pushcart',      'Pushcart (ambulant)'),
    ]

    # Pushcarts : mêmes libellés que la collecte « Clients pushcart » de l'app Commerce
    PUSHCART_TYPE_CHOICES = [
        ('pushcart', 'Pushcart'),
        ('toptop',   'TopTop'),
        ('owner',    'Owner'),
    ]

    STATUS_CHOICES = [
        ('actif',      'Actif'),
        ('suspendu',   'Suspendu'),
        ('en_attente', 'En attente'),
    ]

    POTENTIEL_CHOICES = [
        ('standard',      'Standard'),
        ('developpement', 'Développement'),
        ('fort_potentiel','Fort potentiel'),
        ('premium',       'Premium'),
    ]

    CLASSE_QUARTIER_CHOICES = [
        ('populaire', 'Populaire'),
        ('mixte',     'Mixte'),
        ('aise',      'Aisé'),
    ]

    NB_CONCURRENTS_CHOICES = [
        ('aucun',     'Aucun'),
        ('un_deux',   '1 à 2'),
        ('trois_plus','3 et plus'),
    ]

    # ── Relation utilisateur ──────────────────────────────────────────────────
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='points_of_sale')

    # ── Infos de base ─────────────────────────────────────────────────────────
    avatar  = models.ImageField(upload_to='avatars/', blank=True, null=True)
    name    = models.CharField(max_length=200)
    owner   = models.CharField(max_length=200)
    phone   = models.CharField(max_length=20, blank=True, null=True)
    email   = models.EmailField(blank=True, null=True)
    address = models.TextField()

    # ── Localisation ──────────────────────────────────────────────────────────
    latitude  = models.FloatField(blank=True, null=True)
    longitude = models.FloatField(blank=True, null=True)
    district  = models.CharField(max_length=100)
    region    = models.CharField(max_length=100)
    commune   = models.CharField(max_length=100)
    quartier  = models.CharField(max_length=100, blank=True, default='')

    # ── Catégorisation ────────────────────────────────────────────────────────
    type   = models.CharField(max_length=50, choices=TYPE_CHOICES)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='en_attente')
    nature = models.CharField(max_length=200, verbose_name="Nature Etablissement")
    # Calculé automatiquement — jamais saisi manuellement
    potentiel = models.CharField(
        max_length=30, choices=POTENTIEL_CHOICES, default='standard', editable=False
    )

    # ── Commerce ──────────────────────────────────────────────────────────────
    registration_date = models.DateField()
    turnover          = models.DecimalField(max_digits=15, decimal_places=2, default=0.00,
                                            verbose_name="CA annuel")
    monthly_turnover  = models.DecimalField(max_digits=15, decimal_places=2, default=0.00,
                                            verbose_name="CA mensuel")
    monthly_orders    = models.PositiveIntegerField(default=0)

    # ── Branding ──────────────────────────────────────────────────────────────
    brander        = models.BooleanField(default=False, verbose_name="Est brandé")
    branding_image = models.ImageField(upload_to='branding/', blank=True, null=True)
    marque_brander = models.CharField(max_length=200, blank=True, null=True)

    # ── Réseau de distribution ────────────────────────────────────────────────
    # Distributeurs (nature distributeur_principal / distributeur_secondaire) : établissement propriétaire.
    establishment = models.ForeignKey('lanfia.Client', null=True, blank=True, on_delete=models.SET_NULL,
                                      related_name='distributors', verbose_name="Établissement")
    # Distributeur secondaire : le principal qui l'approvisionne
    parent = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL,
                               related_name='secondaries', verbose_name="Distributeur principal")

    # ── Pushcart (commerce ambulant) : localisé à sa base de stationnement ───
    pushcart_type = models.CharField(max_length=20, choices=PUSHCART_TYPE_CHOICES, blank=True, default='')
    pushcart_base = models.CharField(max_length=200, blank=True, default='',
                                     verbose_name="Base / lieu de stationnement habituel")
    etat_branding = models.CharField(max_length=10, choices=EtatBranding.choices, blank=True, default='',
                                     verbose_name="État du branding")

    # ── Indicateurs analytiques (0-100) ──────────────────────────────────────
    visibilite     = models.PositiveIntegerField(
        default=0, validators=[MinValueValidator(0), MaxValueValidator(100)])
    accessibilite  = models.PositiveIntegerField(
        default=0, validators=[MinValueValidator(0), MaxValueValidator(100)])
    affluence      = models.PositiveIntegerField(
        default=0, validators=[MinValueValidator(0), MaxValueValidator(100)])
    
    moov    = models.BooleanField(default=False)
    orange = models.BooleanField(default=False)
    mtn  = models.BooleanField(default=False)
    wave  = models.BooleanField(default=False)

    digitalisation = models.PositiveIntegerField(
        default=0, validators=[MinValueValidator(0), MaxValueValidator(100)])

    # ── Nouveaux champs terrain (Huff / Hotelling / Applebaum) ───────────────
    nb_concurrents   = models.CharField(
        max_length=20, choices=NB_CONCURRENTS_CHOICES,
        default='aucun', verbose_name="Concurrents à 300m"
    )
    classe_quartier  = models.CharField(
        max_length=20, choices=CLASSE_QUARTIER_CHOICES,
        default='populaire', verbose_name="Classe socio-éco du quartier"
    )
    anciennete_annees = models.PositiveIntegerField(
        default=0, verbose_name="Ancienneté du PDV (années)"
    )
    facade_metres    = models.FloatField(
        default=0.0, verbose_name="Façade visible (mètres linéaires)"
    )

    # ── Scores calculés A / D / E ────────────────────────────────────────────
    score_a      = models.PositiveIntegerField(default=0, verbose_name="Score A – Branding & média (max 25)")
    score_d      = models.PositiveIntegerField(default=0, verbose_name="Score D – Potentiel commercial (max 40)")
    score_e      = models.PositiveIntegerField(default=0, verbose_name="Score E – Environnement (max 35)")
    score_global = models.PositiveIntegerField(default=0, verbose_name="Score global (max 100)")

    # ── Éligibilités commerciales ─────────────────────────────────────────────
    eligibilite_branding    = models.BooleanField(default=False)
    eligibilite_exclusivite = models.BooleanField(default=False)
    eligibilite_activation  = models.BooleanField(default=False)


    # ── Qualité de collecte ───────────────────────────────────────────────────
    gps_valid      = models.BooleanField(default=False)
    fiche_complete = models.BooleanField(default=False)
    grande_voie    = models.BooleanField(default=False)

    # ── Agent collecteur ──────────────────────────────────────────────────────
    agent_name    = models.CharField(max_length=200, blank=True, null=True)
    date_collecte = models.DateField(blank=True, null=True)

    # ── Merchant Graph : identité persistante, fraîcheur, consentement ───────
    # Identifiant marchand durable, indépendant de l'agent, du téléphone ou de la campagne.
    merchant_id = models.CharField(max_length=20, unique=True, null=True, blank=True, editable=False)
    last_verified_at = models.DateTimeField(null=True, blank=True, verbose_name="Dernière vérification terrain")
    verification_source = models.CharField(
        max_length=20, blank=True, default='',
        choices=[('recensement', 'Recensement'), ('visite', 'Visite terrain'),
                 ('transaction', 'Transaction'), ('declaration', 'Déclaration')],
    )
    confidence = models.PositiveSmallIntegerField(
        default=0, validators=[MaxValueValidator(100)], verbose_name="Niveau de confiance (0-100)"
    )
    consent_data_sharing = models.BooleanField(
        default=False, verbose_name="Consentement au partage avec les partenaires"
    )
    consent_date = models.DateTimeField(null=True, blank=True)
    merged_into = models.ForeignKey(
        'self', null=True, blank=True, on_delete=models.SET_NULL, related_name='merged_duplicates',
        verbose_name="Fusionné dans (doublon)",
    )

    # ── Timestamps ────────────────────────────────────────────────────────────
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name        = "Point de vente"
        verbose_name_plural = "Points de vente"
        ordering            = ['-created_at']

    def __str__(self):
        return f"{self.name} ({self.commune})"

    def compute_scores(self):
        """Scores A/D/E, potentiel et éligibilités : voir compute_terrain_scores (aussi utilisée par les migrations)."""
        compute_terrain_scores(self)

    @staticmethod
    def build_merchant_id(pk):
        return f"LL-CI-{pk:07d}"

    def save(self, *args, **kwargs):
        self.compute_scores()
        super().save(*args, **kwargs)
        if not self.merchant_id:
            self.merchant_id = self.build_merchant_id(self.pk)
            type(self).objects.filter(pk=self.pk).update(merchant_id=self.merchant_id)


class PointOfSalePhoto(models.Model):

    PHOTO_TYPE_CHOICES = [
        ('facade',        'Façade'),
        ('interieur',     'Intérieur'),
        ('axe_principal', 'Axe principal'),
        ('environnement', 'Environnement'),
        ('autre',         'Autre'),
    ]

    point_of_sale = models.ForeignKey(PointOfSale, on_delete=models.CASCADE, related_name='photos')
    image         = models.ImageField(upload_to='pos_photos/')
    thumbnail     = models.ImageField(upload_to='pos_thumbnails/', blank=True, null=True)
    type          = models.CharField(max_length=30, choices=PHOTO_TYPE_CHOICES, default='facade')
    caption       = models.CharField(max_length=200, blank=True)
    order         = models.PositiveIntegerField(default=0)
    created_at    = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering            = ['order', 'created_at']
        verbose_name        = "Photo PDV"
        verbose_name_plural = "Photos PDV"

    def __str__(self):
        return f"Photo {self.type} – {self.point_of_sale.name}"


class Permission(models.Model):
    """
    Modèle pour les permissions (ex. gestion des stocks, consultation des rapports).
    """
    # id = models.CharField(max_length=50, primary_key=True)
    name = models.CharField(max_length=100)
    category = models.CharField(max_length=50)
    description = models.TextField(blank=True, null=True)

    def __str__(self):
        return f"{self.name} ({self.category})"

    class Meta:
        verbose_name = "Permission"
        verbose_name_plural = "Permissions"

class Role(models.Model):
    """
    Modèle pour les rôles des utilisateurs (ex. Super Admin, Gestionnaire Stock).
    """
    # id = models.CharField(max_length=50, primary_key=True)
    name = models.CharField(max_length=100)
    description = models.TextField(blank=True, null=True)
    color = models.CharField(max_length=100, blank=True, null=True)
    tableau = models.BooleanField(default=False, verbose_name="Tableau de bord")
    distributeurs = models.BooleanField(default=False, verbose_name="Distributeurs")
    commerciaux = models.BooleanField(default=False, verbose_name="Commerciaux")
    prospects = models.BooleanField(default=False, verbose_name="Ventes terrain")
    positions = models.BooleanField(default=False, verbose_name="Positions")
    createcommande = models.BooleanField(default=False, verbose_name="Createcommande")
    vuecommande = models.BooleanField(default=False, verbose_name="Vuecommande")
    inventaire = models.BooleanField(default=False, verbose_name="Inventaire")
    commande = models.BooleanField(default=False, verbose_name="Commandes")
    utilisateur = models.BooleanField(default=False, verbose_name="Comptes & accès")
    analytique = models.BooleanField(default=False, verbose_name="Analytiques")
    geolocalisation = models.BooleanField(default=False, verbose_name="Geolocalisations")
    configuration = models.BooleanField(default=False, verbose_name="Configurations")
    dashboard_analytique = models.BooleanField(default=False, verbose_name="Analyse des points de vente")
    intelligence = models.BooleanField(default=False, verbose_name="Intelligence IA")
    activations = models.BooleanField(default=False, verbose_name="Activations")
    paiements = models.BooleanField(default=False, verbose_name="Paiements")
    financement = models.BooleanField(default=False, verbose_name="Financement")
    conformite = models.BooleanField(default=False, verbose_name="Conformité & Branding")
    api = models.BooleanField(default=False, verbose_name="API & Intégrations")
    disponibilite = models.BooleanField(default=False, verbose_name="Disponibilité produits")
    ciblage = models.BooleanField(default=False, verbose_name="Ciblage & tournées")
    qualite = models.BooleanField(default=False, verbose_name="Qualité des données")
    clients = models.BooleanField(default=False, verbose_name="Établissements")
    marche = models.BooleanField(default=False, verbose_name="Points de vente & pushcarts")
    permissions = models.ManyToManyField(Permission, related_name='roles')
    # Actions permises par module, en plus de la consultation (le droit de menu ci-dessus) :
    # {"inventaire": {"create": true, "update": true, "delete": false, "export": true}, ...}
    rights = models.JSONField(default=dict, blank=True, verbose_name="Droits d'action par module")

    ACTIONS = ('create', 'update', 'delete', 'export')

    def can(self, module, action):
        """
        Consultation = droit de menu ; actions = droit de menu ET action cochée.
        Module dont les actions n'ont jamais été réglées : tout est permis (comportement historique).
        """
        if not getattr(self, module, False):
            return False
        actions = (self.rights or {}).get(module)
        return action == 'view' or actions is None or bool(actions.get(action))

    # Droits d'accès aux onglets du dashboard (même noms côté front)
    # (createcommande, vuecommande, geolocalisation et qualite : anciens droits sans écran, voir migration 0016)
    MENU_PERMISSIONS = [
        'tableau', 'distributeurs', 'commerciaux', 'prospects', 'positions',
        'inventaire', 'commande', 'utilisateur',
        'analytique', 'configuration', 'dashboard_analytique',
        'intelligence', 'activations', 'paiements', 'financement', 'conformite', 'api',
        'disponibilite', 'ciblage', 'clients', 'marche',
    ]

    def __str__(self):
        return self.name

    class Meta:
        verbose_name = "Rôle"
        verbose_name_plural = "Rôles"


def today_date():
    return timezone.now().date()


class PortefeuillePOS(models.Model):
    """
    Portefeuille regroupant plusieurs Points de Vente.
    Un utilisateur est ensuite lié à un portefeuille.
    """
    name = models.CharField(max_length=200, verbose_name="Nom du portefeuille")
    description = models.TextField(blank=True, null=True, verbose_name="Description")
    points_of_sale = models.ManyToManyField(
        PointOfSale,
        related_name='portefeuilles',
        blank=True,
        verbose_name="Points de vente"
    )
    owner = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='portefeuilles',
        verbose_name="Créateur"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Portefeuille POS"
        verbose_name_plural = "Portefeuilles POS"
        ordering = ['-created_at']

    def __str__(self):
        return self.name

    @property
    def pos_count(self):
        return self.points_of_sale.count()

class UserProfile(models.Model):
    """
    Modèle pour étendre le modèle User de Django avec des informations supplémentaires.
    """
    STATUS_CHOICES = [
        ('active', 'Actif'),
        ('inactive', 'Inactif'),
        ('suspended', 'Suspendu'),
    ]
    owner = models.ForeignKey(
        User, 
        on_delete=models.SET_NULL, 
        null=True, 
        related_name='managed_profiles',
        verbose_name="Propriétaire/Créateur"
    )
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='profile')
    
    phone = models.CharField(max_length=20, blank=True, null=True)
    location = models.CharField(max_length=200, blank=True, null=True)
    role = models.ForeignKey(Role, on_delete=models.SET_NULL, null=True, related_name='users')
    join_date = models.DateField(auto_now_add=True)
    last_login = models.DateTimeField(blank=True, null=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='active')
    avatar = models.ImageField(upload_to='avatars/', blank=True, null=True)
    points_of_sale = models.ManyToManyField(PointOfSale, related_name='users', blank=True)

        # ← NOUVEAU : lien vers le portefeuille
    # Applications ouvertes à ce compte (vérifié à la connexion, voir api/auth_views.py)
    access_dashboard = models.BooleanField(default=True, verbose_name="Accès dashboard")
    access_terrain = models.BooleanField(default=True, verbose_name="Accès app Terrain")
    access_commerce = models.BooleanField(default=True, verbose_name="Accès app Commerce")

    portefeuille = models.ForeignKey(
        PortefeuillePOS,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='utilisateurs',
        verbose_name="Portefeuille POS"
    )

    # Informations directes de l'établissement
    establishment_name = models.CharField(
        max_length=200, blank=True, default='', 
        verbose_name="Nom de l'établissement"
    )
    establishment_phone = models.CharField(
        max_length=20, 
        blank=True, 
        null=True, 
        verbose_name="Téléphone établissement"
    )
    establishment_email = models.EmailField(
        blank=True, 
        null=True, 
        verbose_name="Email établissement"
    )
    establishment_address = models.TextField(
        blank=True, default='', verbose_name="Adresse établissement"
    )
    establishment_type = models.CharField(
        max_length=50, blank=True, default='', 
        verbose_name="Type d'établissement"
    )
    establishment_registration_date = models.DateField(
        verbose_name="Date d'enregistrement",
        default=today_date
    )

        
    def __str__(self):
        return f"{self.user.username} ({self.role.name if self.role else 'No Role'})"
    
    class Meta:
        verbose_name = "Profil utilisateur"
        verbose_name_plural = "Profils utilisateurs"


class ProductFormat(models.Model):
    """
    Modèle pour les différents formats d'un produit (ex. 1kg, 500g, 250ml)
    """
    name = models.CharField(max_length=100)  # Ex: "1kg", "500g", "Pack de 6"
    description = models.TextField(blank=True, null=True)

    def __str__(self):
        return self.name

    class Meta:
        verbose_name = "Format de produit"
        verbose_name_plural = "Formats de produit"

class Product(models.Model):
    """
    Modèle pour les produits, correspondant à l'interface Product du frontend.
    """
    STATUS_CHOICES = [
        ('en_stock', 'En stock'),
        ('stock_faible', 'Stock faible'),
        ('rupture', 'Rupture'),
        ('surstockage', 'Surstockage'),
    ]

    # id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=200)
    category = models.ForeignKey(Category, on_delete=models.SET_NULL, null=True, related_name='products')
    sku = models.CharField(max_length=50, unique=True)
    description = models.TextField(blank=True, null=True)
    main_image = models.ImageField(upload_to='products/', blank=True, null=True)
    supplier = models.ForeignKey(Supplier, on_delete=models.SET_NULL, null=True, related_name='products')
    point_of_sale = models.ForeignKey(PointOfSale, on_delete=models.CASCADE, related_name='products')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='en_stock')
    last_updated = models.DateTimeField(auto_now=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.name} ({self.sku})"

    class Meta:
        verbose_name = "Produit"
        verbose_name_plural = "Produits"

class ProductVariant(models.Model):
    """
    Modèle pour les variantes de produits (différents formats avec leurs propres stocks et prix)
    """
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='variants')
    # Variante reçue par transfert : celle du distributeur principal dont elle provient
    source_variant = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL,
                                       related_name='transferred_copies')
    format = models.ForeignKey(ProductFormat, on_delete=models.SET_NULL, null=True, blank=True)
    # Stock disponible (vendable). Le stock réservé par les commandes pas encore parties reste physiquement au
    # dépôt : en dépôt = disponible + réservé (c'est ce que compte un inventaire).
    current_stock = models.PositiveIntegerField(default=0)
    reserved_stock = models.PositiveIntegerField(default=0, verbose_name="Réservé par des commandes")
    min_stock = models.PositiveIntegerField(default=0)
    max_stock = models.PositiveIntegerField(default=0)
    price = models.DecimalField(max_digits=10, decimal_places=2)
    barcode = models.CharField(max_length=50, blank=True, null=True, unique=True)
    image = models.ImageField(upload_to='product_variants/', blank=True, null=True)
    # Encombrement d'une unité vendue : sert à vérifier qu'un chargement tient dans le véhicule (lanfia.services.fleet)
    unit_weight_kg = models.DecimalField(max_digits=8, decimal_places=3, null=True, blank=True, verbose_name="Poids unitaire (kg)")
    unit_volume_l = models.DecimalField(max_digits=8, decimal_places=3, null=True, blank=True, verbose_name="Volume unitaire (litres)")

    def save(self, *args, **kwargs):
        # Mise à jour automatique du statut du produit parent
        product = self.product
        if self.current_stock == 0:
            product.status = 'rupture'
        elif self.current_stock <= self.min_stock:
            product.status = 'stock_faible'
        elif self.current_stock > self.max_stock:
            product.status = 'surstockage'
        else:
            product.status = 'en_stock'
        product.save()
        super().save(*args, **kwargs)

    @property
    def on_hand(self):
        """Stock physiquement au dépôt : disponible + réservé par des commandes pas encore parties."""
        return self.current_stock + self.reserved_stock

    def __str__(self):
        return f"{self.product.name} - {self.format.name if self.format else 'Sans format'}"

    class Meta:
        verbose_name = "Variante de produit"
        verbose_name_plural = "Variantes de produit"

class ProductImage(models.Model):
    """
    Modèle pour les images supplémentaires des produits
    """
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='images')
    image = models.ImageField(upload_to='product_images/')
    caption = models.CharField(max_length=200, blank=True, null=True)
    is_featured = models.BooleanField(default=False)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['order']
        verbose_name = "Image de produit"
        verbose_name_plural = "Images de produit"

    def __str__(self):
        return f"Image pour {self.product.name}"

class StockMovement(models.Model):
    """
    Modèle pour les mouvements de stock, correspondant à l'interface StockMovement du frontend.
    """
    MOVEMENT_TYPES = [
        ('entree', 'Entrée'),
        ('sortie', 'Sortie'),
        ('ajustement', 'Ajustement'),
    ]

    # id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    product_variant = models.ForeignKey(ProductVariant, on_delete=models.CASCADE, related_name='movements')
    type = models.CharField(max_length=20, choices=MOVEMENT_TYPES)
    quantity = models.PositiveIntegerField()
    date = models.DateTimeField(default=timezone.now)
    reason = models.TextField(blank=True, null=True)
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='stock_movements')
    # Opération qui a fait bouger le stock (une seule, sauf commande d'un secondaire livrée par transfert : les deux)
    order = models.ForeignKey('Order', null=True, blank=True, on_delete=models.SET_NULL, related_name='stock_movements')
    transfer = models.ForeignKey('StockTransfer', null=True, blank=True, on_delete=models.SET_NULL, related_name='movements')
    supplier_order = models.ForeignKey('lanfia.SupplierOrder', null=True, blank=True, on_delete=models.SET_NULL,
                                       related_name='stock_movements')
    stock_count = models.ForeignKey('lanfia.StockCount', null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name='stock_movements')
    created_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        variant = self.product_variant
        if self.type == 'entree':
            variant.current_stock += self.quantity
        elif self.type == 'sortie':
            variant.current_stock = max(0, variant.current_stock - self.quantity)
        elif self.type == 'ajustement':
            variant.current_stock = self.quantity
        variant.save()

    def __str__(self):
        return f"{self.type} - {self.product_variant.product.name} ({self.quantity})"

    class Meta:
        verbose_name = "Mouvement de stock"
        verbose_name_plural = "Mouvements de stock"

class Order(models.Model):
    """
    Modèle pour les commandes, correspondant aux données du frontend.
    """
    STATUS_CHOICES = [
        ('pending', 'En attente'),
        ('confirmed', 'Confirmée'),
        ('shipped', 'Expédiée'),
        ('delivered', 'Livrée'),
        ('cancelled', 'Annulée'),
    ]

    PRIORITY_CHOICES = [
        ('low', 'Basse'),
        ('medium', 'Moyenne'),
        ('high', 'Haute'),
    ]

    customer = models.ForeignKey(
        UserProfile,
        on_delete=models.CASCADE,
        related_name='orders',
        verbose_name="Client"
    )
    # Vendeur : le distributeur (ou le PDV) qui livre la commande
    point_of_sale = models.ForeignKey(PointOfSale, on_delete=models.CASCADE, related_name='orders')
    # Acheteur : la boutique qui passe commande (app commerçant, réassort, financement de stock)
    buyer_pos = models.ForeignKey(PointOfSale, on_delete=models.SET_NULL, null=True, blank=True,
                                  related_name='purchase_orders', verbose_name="Boutique acheteuse")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    # « dotation » : stock chargé dans le camion d'un commercial (pas une vente à un client)
    KINDS = [('commande', 'Commande'), ('dotation', 'Chargement camion')]
    kind = models.CharField(max_length=10, choices=KINDS, default='commande')
    # Reliquat : commande créée pour livrer ce qui manquait à une autre
    backorder_of = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='backorders')
    # Validation par un responsable au-delà d'un montant (règles de commande du fournisseur)
    APPROVALS = [('', 'Sans validation'), ('a_valider', 'À valider'), ('validee', 'Validée'), ('refusee', 'Refusée')]
    approval_status = models.CharField(max_length=10, choices=APPROVALS, blank=True, default='')
    approved_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    approved_at = models.DateTimeField(null=True, blank=True)
    approval_note = models.CharField(max_length=255, blank=True, default='')
    cancel_reason = models.CharField(max_length=255, blank=True, default='', verbose_name="Motif d'annulation")
    cancelled_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    # Le stock réservé a quitté le dépôt (départ en tournée ou livraison)
    stock_released_at = models.DateTimeField(null=True, blank=True)
    total = models.DecimalField(max_digits=15, decimal_places=2)
    date = models.DateField()
    delivery_date = models.DateField(blank=True, null=True)
    priority = models.CharField(max_length=20, choices=PRIORITY_CHOICES, default='medium')
    notes = models.TextField(blank=True, null=True)
    # Effets sur le stock (voir lanfia/services/orders.py) : sortie chez le vendeur, entrée chez l'acheteur
    stock_out_at = models.DateTimeField(null=True, blank=True, verbose_name="Stock sorti chez le vendeur le")
    stock_in_at = models.DateTimeField(null=True, blank=True, verbose_name="Stock entré chez l'acheteur le")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Commande {self.id} - {self.customer.user}"

    class Meta:
        verbose_name = "Commande"
        verbose_name_plural = "Commandes"

class OrderItem(models.Model):
    """
    Modèle pour les articles d'une commande.
    """
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='items')
    product_variant = models.ForeignKey(ProductVariant, on_delete=models.SET_NULL, null=True, related_name='order_items')
    name = models.CharField(max_length=200)
    quantity = models.PositiveIntegerField()
    price = models.DecimalField(max_digits=10, decimal_places=2)
    total = models.DecimalField(max_digits=10, decimal_places=2)
    quantity_affecte = models.PositiveIntegerField(default=0)
    # Quantité reçue par l'acheteur (écart éventuel à la livraison)
    quantity_received = models.PositiveIntegerField(null=True, blank=True)
    # Reliquat : quantité encore due au client (manquait au stock à la commande, ou pas reçue à la livraison)
    quantity_backorder = models.PositiveIntegerField(default=0)
    
    def save(self, *args, **kwargs):
        # Calcul du total
        self.total = self.quantity * self.price
        
        # Vérifier que quantity_affecte ne dépasse jamais quantity
        if self.quantity_affecte > self.quantity:
            raise ValidationError("La quantité affectée ne peut pas dépasser la quantité commandée")
        
        # Réservation chez le vendeur : un mouvement de stock rattaché à la commande (traçable)
        if self.pk is None:
            if self.product_variant and self.quantity:
                self._move('sortie', self.quantity, f"Commande #{self.order_id} : réservation")
        else:
            old_item = OrderItem.objects.get(pk=self.pk)
            if old_item.quantity != self.quantity and self.product_variant:
                diff = self.quantity - old_item.quantity
                self._move('sortie' if diff > 0 else 'entree', abs(diff), f"Commande #{self.order_id} : quantité modifiée")

        super().save(*args, **kwargs)

    def _move(self, kind, quantity, reason):
        """Réserver (sortie du disponible, + réservé) ou rendre (entrée au disponible, − réservé)."""
        from django.db.models import F
        from django.db.models.functions import Greatest
        from lanfia.services.events import current_user
        StockMovement.objects.create(product_variant=self.product_variant, type=kind, quantity=quantity,
                                     order_id=self.order_id, user=current_user(), reason=reason)
        delta = quantity if kind == 'sortie' else -quantity
        ProductVariant.objects.filter(pk=self.product_variant_id).update(reserved_stock=Greatest(F('reserved_stock') + delta, 0))
        self.product_variant.refresh_from_db(fields=['current_stock', 'reserved_stock'])

    def delete(self, *args, **kwargs):
        # Article retiré : la quantité réservée revient au vendeur
        if self.product_variant and self.quantity:
            self._move('entree', self.quantity, f"Commande #{self.order_id} : article retiré")
        super().delete(*args, **kwargs)

    def affecter_quantite(self, quantite):
        """
        Méthode pour affecter une quantité à cet article
        """
        if self.quantity_affecte + quantite > self.quantity:
            raise ValidationError(
                f"Impossible d'affecter {quantite} unités. "
                f"Quantité restante: {self.quantity - self.quantity_affecte}"
            )
        
        self.quantity_affecte += quantite
        self.save()
        
    def quantite_restante(self):
        """
        Retourne la quantité restante à affecter
        """
        return self.quantity - self.quantity_affecte
    
    def est_completement_affecte(self):
        """
        Vérifie si toute la quantité a été affectée
        """
        return self.quantity_affecte == self.quantity

    def __str__(self):
        return f"{self.name} (x{self.quantity})"

    class Meta:
        verbose_name = "Article de commande"
        verbose_name_plural = "Articles de commande"

class Dispute(models.Model):
    """
    Modèle pour les contentieux/litiges entre acteurs (entreprises, distributeurs, particuliers).
    """
    STATUS_CHOICES = [
        ('en_cours', 'En cours'),
        ('resolu', 'Résolu'),
        ('en_attente', 'En attente'),
    ]

    # id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='disputes', null=True, blank=True)
    complainant = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='disputes_filed')
    description = models.TextField()
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='en_attente')
    resolution_details = models.TextField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Contentieux {self.id} - {self.order.id if self.order else 'Sans commande'}"

    class Meta:
        verbose_name = "Contentieux"
        verbose_name_plural = "Contentieux"

class Token(models.Model):
    """
    Modèle pour les jetons utilisés dans les transactions.
    """
    # id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='tokens')
    balance = models.DecimalField(max_digits=15, decimal_places=2, default=0.00)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Portefeuille {self.user.username} - {self.balance}"

    class Meta:
        verbose_name = "Jeton"
        verbose_name_plural = "Jetons"

class TokenTransaction(models.Model):
    """
    Modèle pour les transactions de jetons (recharge, paiement, etc.).
    """
    TYPE_CHOICES = [
        ('recharge', 'Recharge'),
        ('payment', 'Paiement'),
        ('refund', 'Remboursement'),
    ]

    # id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    token = models.ForeignKey(Token, on_delete=models.CASCADE, related_name='transactions')
    type = models.CharField(max_length=20, choices=TYPE_CHOICES)
    amount = models.DecimalField(max_digits=15, decimal_places=2)
    order = models.ForeignKey(Order, on_delete=models.SET_NULL, null=True, blank=True, related_name='token_transactions')
    description = models.TextField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        token = self.token
        if self.type == 'recharge':
            token.balance += self.amount
        elif self.type in ['payment', 'refund']:
            token.balance = max(0, token.balance - self.amount)
        token.save()

    def __str__(self):
        return f"{self.type} - {self.amount} pour {self.token.user.username}"

    class Meta:
        verbose_name = "Transaction de jeton"
        verbose_name_plural = "Transactions de jetons"

class Notification(models.Model):
    """
    Modèle pour les notifications automatiques (commandes, stocks, promotions).
    """
    TYPE_CHOICES = [
        ('stock_alert', 'Alerte de stock'),
        ('order_update', 'Mise à jour commande'),
        ('promotion', 'Promotion'),
        ('dispute', 'Contentieux'),
        ('general', 'Général'),
    ]

    # id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='notifications')
    type = models.CharField(max_length=20, choices=TYPE_CHOICES)
    message = models.TextField()
    is_read = models.BooleanField(default=False)
    related_order = models.ForeignKey(Order, on_delete=models.SET_NULL, null=True, blank=True, related_name='notifications')
    related_product = models.ForeignKey(Product, on_delete=models.SET_NULL, null=True, blank=True, related_name='notifications')
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.type} - {self.user.username}"

    class Meta:
        verbose_name = "Notification"
        verbose_name_plural = "Notifications"


def vendors_of(distributors):
    """Vendeurs-livreurs qui travaillent pour ces distributeurs : rattachés (dépôt principal) ou liés."""
    from django.db.models import Q
    if isinstance(distributors, (int, str)) or hasattr(distributors, 'pk'):
        distributors = [distributors]
    return MobileVendor.objects.filter(Q(point_of_sale__in=distributors) | Q(distributors__in=distributors)).distinct()


class MobileVendor(models.Model):
    """
    Modèle pour les vendeurs ambulants liés aux points de vente
    """
    STATUS_CHOICES = [
        ('actif', 'Actif'),
        ('inactif', 'Inactif'),
        ('en_conge', 'En congé'),
        ('suspendu', 'Suspendu'),
    ]
    
    VEHICLE_CHOICES = [
        ('moto', 'Moto'),
        ('tricycle', 'Tricycle'),
        ('velo', 'Vélo'),
        ('pied', 'À pied'),
        ('autre', 'Autre'),
    ]

    # # id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    # owner = models.ForeignKey(
    #     User, 
    #     on_delete=models.SET_NULL, 
    #     null=True, 
    #     related_name='managed_profiles',
    #     verbose_name="Propriétaire/Créateur"
    # )
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='mobile_vendor', null=True, blank=True)
    point_of_sale = models.ForeignKey(
        'PointOfSale', 
        on_delete=models.CASCADE, 
        related_name='mobile_vendors',
        verbose_name="Point de vente associé"
    )
    # Vendeur-livreur partagé : autres distributeurs pour lesquels il vend et livre (son dépôt principal reste point_of_sale)
    distributors = models.ManyToManyField('PointOfSale', blank=True, related_name='linked_vendors',
                                          verbose_name="Autres distributeurs")
    first_name = models.CharField(max_length=100)
    last_name = models.CharField(max_length=100)
    phone = models.CharField(max_length=20, unique=True)
    email = models.EmailField(blank=True, null=True)
    photo = models.ImageField(upload_to='mobile_vendors/', blank=True, null=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='actif')
    vehicle_type = models.CharField(max_length=20, choices=VEHICLE_CHOICES, default='moto')
    vehicle_id = models.CharField(max_length=50, blank=True, null=True)
    zones = models.JSONField(default=list)  # Zones de vente sous forme de liste
    performance = models.FloatField(default=0.0)  # Performance en pourcentage
    average_daily_sales = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)
    # date_joined = models.DateField(default=timezone.now)
    date_joined = models.DateTimeField(default=timezone.now)  # Changed from DateField
    last_activity = models.DateTimeField(blank=True, null=True)
    is_approved = models.BooleanField(default=False)
    notes = models.TextField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    class Meta:
        verbose_name = "Vendeur ambulant"
        verbose_name_plural = "Vendeurs ambulants"
        ordering = ['-created_at']
        unique_together = ['first_name', 'last_name', 'point_of_sale']

    def __str__(self):
        return f"{self.first_name} {self.last_name} ({self.point_of_sale.name})"

    @property
    def full_name(self):
        return f"{self.first_name} {self.last_name}"

    def distributor_ids(self):
        """Dépôt principal d'abord, puis les autres distributeurs auxquels il est lié."""
        ids = [self.point_of_sale_id] if self.point_of_sale_id else []
        return ids + [i for i in self.distributors.values_list('id', flat=True) if i not in ids]

    def update_performance(self):
        """Méthode pour calculer et mettre à jour la performance du vendeur"""
        # Implémentez votre logique de calcul de performance ici
        # Par exemple, basée sur les ventes récentes, l'assiduité, etc.
        pass

    def calculate_performance(self, start_date=None, end_date=None):
        """
        Calcule la performance du vendeur : 
        (ventes du vendeur / ventes totales de tous les vendeurs) * 100
        """
        # Filtrer par période si spécifiée
        vendor_filters = {'vendor': self}
        total_filters = {}
        
        if start_date:
            vendor_filters['created_at__gte'] = start_date
            total_filters['created_at__gte'] = start_date
        if end_date:
            vendor_filters['created_at__lte'] = end_date
            total_filters['created_at__lte'] = end_date
        
        # Ventes du vendeur spécifique
        vendor_sales = Sale.objects.filter(**vendor_filters).aggregate(
            total=models.Sum('total_amount')
        )['total'] or 0
        
        # Ventes totales de TOUS les vendeurs
        total_sales = Sale.objects.filter(**total_filters).aggregate(
            total=models.Sum('total_amount')
        )['total'] or 0
        
        # Éviter la division par zéro
        if total_sales == 0:
            return 0.0
        
        # Calcul du pourcentage
        performance = (vendor_sales / total_sales) * 100
        return round(performance, 2)
    
    def update_performance(self, start_date=None, end_date=None):
        """
        Met à jour la performance du vendeur
        """
        self.performance = self.calculate_performance(start_date, end_date)
        self.save(update_fields=['performance'])
    
    def get_recent_performance(self, days=30):
        """
        Performance sur les derniers jours
        """
        end_date = timezone.now()
        start_date = end_date - timezone.timedelta(days=days)
        return self.calculate_performance(start_date, end_date)

# models.py

class VendorActivity(models.Model):
    """
    Modèle pour suivre les activités quotidiennes des vendeurs ambulants
    """
    ACTIVITY_TYPES = [
        ('check_in', 'Check-in'),
        ('check_out', 'Check-out'),
        ('sale', 'Vente'),
        ('stock_replenishment', 'Réapprovisionnement'),
        ('incident', 'Incident'),
        ('other', 'Autre'),
    ]

    STATUS_CHOICES = [
        ('comptabilise', 'Comptabilise'),
        ('en_attente', 'En attente'),
    ]

    vendor = models.ForeignKey(
        'MobileVendor', 
        on_delete=models.CASCADE, 
        related_name='activities'
    )
    activity_type = models.CharField(max_length=50, choices=ACTIVITY_TYPES)
    timestamp = models.DateTimeField(default=timezone.now)
    location = models.JSONField(blank=True, null=True)
    notes = models.TextField(blank=True, null=True)
    related_order = models.ForeignKey(
        'Order', 
        on_delete=models.SET_NULL, 
        null=True, 
        blank=True,
        related_name='vendor_activities'
    )
    created_at = models.DateTimeField(auto_now_add=True)
    quantity_assignes = models.PositiveIntegerField(default=0)
    quantity_restante = models.PositiveIntegerField(default=0)
    quantity_sales = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='en_attente')
    class Meta:
        verbose_name = "Activité de vendeur"
        verbose_name_plural = "Activités des vendeurs"
        ordering = ['-timestamp']

    def clean(self):
        """Validation des données avant sauvegarde"""
        super().clean()
        
        # CORRECTION : Initialiser quantity_restante SI nécessaire
        if self.quantity_assignes > 0 and self.quantity_restante == 0 and self.quantity_sales == 0:
            self.quantity_restante = self.quantity_assignes
        
        # Si c'est un réapprovisionnement, s'assurer que quantity_restante est initialisée
        if (self.activity_type == 'stock_replenishment' and 
            self.quantity_assignes > 0 and 
            self.quantity_restante == 0):
            self.quantity_restante = self.quantity_assignes
        
        # Validation : quantity_restante ne peut pas être > quantity_assignes
        if self.quantity_restante > self.quantity_assignes:
            raise ValidationError("La quantité restante ne peut pas dépasser la quantité assignée")
        
        # CORRECTION : Validation plus intelligente
        total = self.quantity_sales + self.quantity_restante
        
        # Permettre une petite tolérance pour les arrondis/calculs
        if abs(total - self.quantity_assignes) > 1:  # Tolérance de 1 unité
            raise ValidationError(
                f"Incohérence : ventes ({self.quantity_sales}) + "
                f"restantes ({self.quantity_restante}) = {total}, mais "
                f"assignées = {self.quantity_assignes}"
            )
        
        # Validation que les quantités ne sont pas négatives
        if self.quantity_restante < 0:
            raise ValidationError("La quantité restante ne peut pas être négative")
        
        if self.quantity_sales < 0:
            raise ValidationError("La quantité vendue ne peut pas être négative")

    def save(self, *args, **kwargs):
        """
        Surcharge de la méthode save pour gérer l'affectation automatique
        """
        # CORRECTION: Initialiser quantity_restante de manière plus robuste
        if self.quantity_assignes > 0:
            if self.quantity_restante == 0 and self.quantity_sales == 0:
                # Cas : nouvelle activité, pas encore de ventes
                self.quantity_restante = self.quantity_assignes
            elif self.quantity_restante > self.quantity_assignes:
                # Cas : incohérence détectée
                self.quantity_restante = max(0, self.quantity_assignes - self.quantity_sales)
        
        # Validation avant sauvegarde
        try:
            self.clean()
        except ValidationError as e:
            # Essayons de corriger automatiquement
            if "Incohérence" in str(e):
                self.quantity_restante = max(0, self.quantity_assignes - self.quantity_sales)
            else:
                raise e
        
        # Le reste de votre code save() existant...
        # Si c'est une NOUVELLE activité de réapprovisionnement avec commande
        if (self._state.adding and 
            self.activity_type == 'stock_replenishment' and 
            self.quantity_assignes > 0 and
            self.related_order):
            
            
            # VÉRIFICATION PRÉALABLE : Est-ce qu'il y a au moins un article qui peut être affecté ?
            peut_etre_affecte = any(item.quantite_restante() > 0 for item in self.related_order.items.all())
            if not peut_etre_affecte:
                error_msg = "ABANDON : Aucun article dans la commande ne nécessite une affectation (tous sont déjà complètement affectés)"
                raise ValidationError(error_msg)
            
            # Sauvegarder d'abord pour avoir un ID
            super().save(*args, **kwargs)
            
            # Ensuite affecter la quantité aux articles
            try:
                self.affecter_quantite_commande()
                
            except ValidationError as e:
                # En cas d'erreur, supprimer l'instance créée
                self.delete()
                raise ValidationError(f"Échec de la création de l'activité : {e}")
                
        else:
            # Pour les autres cas (mise à jour ou autres types)
            super().save(*args, **kwargs)

    def affecter_quantite_commande(self):
        """
        Affecte la quantité assignée aux articles de la commande
        """
        if not self.related_order:
            raise ValidationError("Aucune commande liée pour l'affectation")
            
        
        order_items = self.related_order.items.all()
        if not order_items.exists():
            raise ValidationError("La commande liée ne contient aucun article")
            
        quantite_restante_apres_affectation = self.quantity_assignes
        total_affecte = 0
        
        
        for item in order_items:
            if quantite_restante_apres_affectation <= 0:
                break
                
            # Vérifier si l'article a besoin d'être affecté
            quantite_restante_item = item.quantite_restante()
            
            if quantite_restante_item > 0:
                quantite_a_affecter = min(quantite_restante_apres_affectation, quantite_restante_item)
                
                
                try:
                    # Affecter la quantité à l'article
                    item.affecter_quantite(quantite_a_affecter)
                    quantite_restante_apres_affectation -= quantite_a_affecter
                    total_affecte += quantite_a_affecter
                except ValidationError as e:
                    continue
            else:
                pass
        
        # CORRECTION CRITIQUE : Si AUCUNE unité n'a pu être affectée, on lève une exception
        if total_affecte == 0:
            error_msg = (
                f"IMPOSSIBLE de créer l'activité : Aucune unité n'a pu être affectée sur {self.quantity_assignes} demandées. "
                f"Raisons possibles : "
                f"- Tous les articles de la commande sont déjà complètement affectés "
                f"- La commande ne contient pas d'articles nécessitant une affectation "
                f"- Les quantités restantes des articles sont nulles"
            )
            raise ValidationError(error_msg)
        
        # Mettre à jour la quantité restante
        self.quantity_restante = quantite_restante_apres_affectation
        
        # Sauvegarder la quantité restante mise à jour
        super().save(update_fields=['quantity_restante'])
        
        if quantite_restante_apres_affectation > 0:
            warning_msg = f"{quantite_restante_apres_affectation} unités n'ont pas pu être affectées (stock insuffisant dans les articles)"
            # Dans ce cas, on ne lève pas d'exception car au moins une partie a été affectée

    def peut_vendre(self, quantite_demandee):
        """Vérifie si la quantité demandée peut être vendue"""
        return quantite_demandee <= self.quantity_restante
    
    @transaction.atomic
    def vendre_avec_verrouillage(self, quantite):
        """
        Effectue une vente avec verrouillage atomique
        Cette méthode garantit la cohérence des données lors des ventes simultanées
        """
        if quantite <= 0:
            raise ValidationError("La quantité de vente doit être positive")
        
        # Verrouiller l'instance en base pour éviter les conditions de concurrence
        locked_activity = VendorActivity.objects.select_for_update().get(id=self.id)
        
        
        # CORRECTION CRITIQUE : Vérification et correction systématique
        quantite_calculee_restante = locked_activity.quantity_assignes - locked_activity.quantity_sales
        
        # Si incohérence détectée, corriger IMMÉDIATEMENT et SAUVEGARDER
        if quantite_calculee_restante != locked_activity.quantity_restante:
            
            # Appliquer la correction
            ancienne_valeur = locked_activity.quantity_restante
            locked_activity.quantity_restante = max(0, quantite_calculee_restante)
            
            
            # CORRECTION : SAUVEGARDER LA CORRECTION avant de continuer
            locked_activity.save(update_fields=['quantity_restante'])
            
            # Vérification de sécurité après correction
            if locked_activity.quantity_restante < 0:
                raise ValidationError(f"Quantité restante devenue négative après correction: {locked_activity.quantity_restante}")
        
        # VÉRIFICATION FINALE AVANT VENTE
        if quantite > locked_activity.quantity_restante:
            raise ValidationError(
                f"Stock insuffisant. Demande: {quantite}, Disponible: {locked_activity.quantity_restante}"
            )
        
        if locked_activity.quantity_restante == 0:
            raise ValidationError("Stock épuisé, impossible de vendre")
        
        # Mise à jour atomique
        locked_activity.quantity_sales += quantite
        locked_activity.quantity_restante -= quantite
        
        # Validation rigoureuse des nouvelles valeurs
        if locked_activity.quantity_restante < 0:
            raise ValidationError(f"Quantité restante négative après vente: {locked_activity.quantity_restante}")
        
        if locked_activity.quantity_sales > locked_activity.quantity_assignes:
            raise ValidationError(
                f"Ventes ({locked_activity.quantity_sales}) > assignées ({locked_activity.quantity_assignes})"
            )
        
        # Vérification de cohérence finale
        if locked_activity.quantity_sales + locked_activity.quantity_restante != locked_activity.quantity_assignes:
            raise ValidationError(
                f"Incohérence après vente: {locked_activity.quantity_sales} + {locked_activity.quantity_restante} != {locked_activity.quantity_assignes}"
            )
        
        # CORRECTION: Sauvegarde avec validation complète
        locked_activity.save()
        
        
        # Mettre à jour l'instance actuelle avec les nouvelles valeurs
        self.quantity_sales = locked_activity.quantity_sales
        self.quantity_restante = locked_activity.quantity_restante
        
        return locked_activity
    
    def incrementer_ventes(self, quantite):
        """
        ANCIENNE MÉTHODE - DÉPRÉCIÉE
        Cette méthode n'est plus utilisée car elle ne gère pas les conditions de concurrence
        """
        
        if quantite <= 0:
            return
            
        # Vérification de sécurité
        if quantite > self.quantity_restante:
            raise ValidationError(
                f"Impossible d'incrémenter les ventes de {quantite}. "
                f"Quantité restante: {self.quantity_restante}"
            )
        
        self.quantity_sales += quantite
        self.quantity_restante -= quantite
        
        # Sauvegarder avec validation
        self.save(update_fields=['quantity_sales', 'quantity_restante'])
    
    def quantite_restante_calculee(self):
        """Retourne la quantité restante calculée (pour vérification)"""
        return max(0, self.quantity_assignes - self.quantity_sales)
    
    def est_completement_vendu(self):
        """Vérifie si tout le stock a été vendu"""
        return self.quantity_restante <= 0
    
    def verifier_coherence(self):
        """Vérifie la cohérence des quantités"""
        calculee = self.quantite_restante_calculee()
        if calculee != self.quantity_restante:
            return False
        return True
    
    def corriger_quantite_restante(self):
        """Corrige la quantité restante en cas d'incohérence"""
        ancienne_valeur = self.quantity_restante
        
        # Si quantity_restante est 0 mais qu'il devrait y avoir du stock
        if (self.quantity_restante == 0 and 
            self.quantity_assignes > 0 and 
            self.quantity_sales == 0):
            # Cas spécial : initialisation manquée
            self.quantity_restante = self.quantity_assignes
        else:
            # Cas normal : recalcul basé sur les ventes
            self.quantity_restante = self.quantite_restante_calculee()
        
        if ancienne_valeur != self.quantity_restante:
            self.save(update_fields=['quantity_restante'])
        
        return self.quantity_restante

    def __str__(self):
        order_id = self.related_order.id if self.related_order else "Aucune commande"
        return f"{self.vendor.full_name} - {order_id} - {self.get_activity_type_display()} - {self.created_at.date()}"


# class Sale(models.Model):
#     """
#     Modèle pour enregistrer les ventes
#     """
#     vendor_activity = models.ForeignKey(
#         'VendorActivity', 
#         on_delete=models.CASCADE,
#         related_name='sales'
#     )
#     quantity = models.PositiveIntegerField()
#     price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
#     customer_name = models.CharField(max_length=100, blank=True, null=True)
#     timestamp = models.DateTimeField(auto_now_add=True)
#     notes = models.TextField(blank=True, null=True)
#     latitude = models.FloatField(blank=True, null=True, verbose_name="Latitude")
#     longitude = models.FloatField(blank=True, null=True, verbose_name="Longitude")
    
#     class Meta:
#         verbose_name = "Vente"
#         verbose_name_plural = "Ventes"
#         ordering = ['-timestamp']
    
#     def clean(self):
#         """Validation avant sauvegarde"""
#         super().clean()
        
#         if self.quantity <= 0:
#             raise ValidationError("La quantité doit être positive")
        
#         if not self.vendor_activity:
#             raise ValidationError("Une activité de vendeur est requise")
    
#     def save(self, *args, **kwargs):
#         """
#         Surcharge de save() pour gérer automatiquement les ventes
#         """
#         # Validation
#         self.clean()
        
#         # Si c'est une nouvelle vente
#         if self._state.adding:
#             print(f"💰 Création nouvelle vente: {self.quantity} unités")
            
#             # Utiliser la méthode atomique pour effectuer la vente
#             try:
#                 self.vendor_activity.vendre_avec_verrouillage(self.quantity)
#                 print(f"✅ Stock mis à jour avec succès")
#             except ValidationError as e:
#                 print(f"❌ Erreur lors de la vente: {e}")
#                 raise e
        
#         # Sauvegarder la vente
#         super().save(*args, **kwargs)
#         print(f"💾 Vente sauvegardée: ID={self.id}")
    
#     def __str__(self):
#         return f"Vente {self.quantity} unités - {self.vendor_activity.vendor.full_name} - {self.created_at.date()}"
    
class VendorPerformance(models.Model):
    """
    Modèle pour enregistrer les performances mensuelles des vendeurs
    """
    vendor = models.ForeignKey(
        MobileVendor, 
        on_delete=models.CASCADE, 
        related_name='performances'
    )
    month = models.DateField()  # Premier jour du mois
    total_sales = models.DecimalField(max_digits=15, decimal_places=2, default=0.00)
    orders_completed = models.PositiveIntegerField(default=0)
    days_worked = models.PositiveIntegerField(default=0)
    distance_covered = models.FloatField(default=0.0)  # En kilomètres
    performance_score = models.FloatField(default=0.0)
    bonus_earned = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)
    notes = models.TextField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Performance de vendeur"
        verbose_name_plural = "Performances des vendeurs"
        unique_together = ['vendor', 'month']
        ordering = ['-month']

    def __str__(self):
        return f"{self.vendor.full_name} - {self.month.strftime('%B %Y')}"

    def calculate_performance(self):
        """Méthode pour calculer le score de performance"""
        # Implémentez votre logique de calcul ici
        pass

class Purchase(models.Model):
    """
    Modèle pour représenter les achats effectués par les vendeurs ambulants
    """
    vendor = models.ForeignKey(
        'MobileVendor',
        on_delete=models.CASCADE,
        related_name='purchases',
        verbose_name="Vendeur ambulant"
    )
    # Fiche du pushcart dans le Merchant Graph (créée ou retrouvée par téléphone à l'enregistrement)
    merchant = models.ForeignKey(
        'PointOfSale', null=True, blank=True, on_delete=models.SET_NULL,
        related_name='pushcart_purchases', verbose_name="Fiche marchand (pushcart)",
    )
    first_name = models.CharField(max_length=100, verbose_name="Prénom")
    last_name = models.CharField(max_length=100, verbose_name="Nom")
    zone = models.CharField(max_length=100, verbose_name="Zone de vente")
    amount = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="Montant vendu")
    photo = models.ImageField(upload_to='purchases/', blank=True, null=True, verbose_name="Photo")
    purchase_date = models.DateTimeField(default=timezone.now, verbose_name="Date de l'achat")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Créé le")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="Mis à jour le")

    # ✅ Nouveaux attributs
    base = models.CharField(max_length=100, blank=True, verbose_name="Base")
    pushcard_type = models.CharField(max_length=100, blank=True, verbose_name="Type de pushcard")
    latitude = models.FloatField(blank=True, null=True, verbose_name="Latitude")
    longitude = models.FloatField(blank=True, null=True, verbose_name="Longitude")
    phone = models.CharField(max_length=100, blank=True, verbose_name="Type de pushcard",unique=True)

    etat_branding = models.CharField(
        max_length=10,
        choices=EtatBranding.choices,
        default=EtatBranding.MOYEN,
        verbose_name="Etat du branding",
        help_text="Evaluation visuelle du branding du pushcard (Bon / Moyen / Mauvais)",
    )
    class Meta:
        verbose_name = "Achat"
        verbose_name_plural = "Achats"
        ordering = ['-purchase_date']

    def __str__(self):
        return f"Achat de {self.first_name} {self.last_name} - {self.amount} ({self.zone})"

    @property
    def full_name(self):
        return f"{self.first_name} {self.last_name}"

    def update_performance(self):
        """Méthode pour calculer et mettre à jour la performance du vendeur"""
        purchases = self.purchases.all()
        total_sales = sum(purchase.amount for purchase in purchases)
        purchase_count = purchases.count()

        # Exemple de calcul : performance basée sur le montant total vendu
        if purchase_count > 0:
            self.performance = (total_sales / purchase_count) * 100
        else:
            self.performance = 0.0

        days_active = (timezone.now().date() - self.date_joined).days or 1
        self.average_daily_sales = total_sales / days_active

        self.save()

class Sale(models.Model):
    """
    Modèle pour enregistrer les ventes
    """
    product_variant = models.ForeignKey(
        'ProductVariant',
        on_delete=models.CASCADE,
        related_name='sales'
    )
    customer = models.ForeignKey(
        'Purchase',
        on_delete=models.CASCADE,
        related_name='purchases'
    )
    quantity = models.PositiveIntegerField()
    total_amount = models.DecimalField(max_digits=10, decimal_places=2)
    latitude = models.FloatField(blank=True, null=True, verbose_name="Latitude")
    longitude = models.FloatField(blank=True, null=True, verbose_name="Longitude")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    vendor = models.ForeignKey(
        'MobileVendor',
        on_delete=models.CASCADE,
        related_name='sales_vendors'
    )
    vendor_activity = models.ForeignKey(
        'VendorActivity', 
        on_delete=models.CASCADE,
        related_name='sales'
    )
    
    class Meta:
        db_table = 'sales'
        ordering = ['-created_at']
    
    def clean(self):
        """Validation avant sauvegarde"""
        super().clean()
        
        if self.quantity <= 0:
            raise ValidationError("La quantité doit être positive")
        
        if not self.vendor_activity:
            raise ValidationError("Une activité de vendeur est requise")
    
    def save(self, *args, **kwargs):
        """
        Surcharge de save() pour gérer automatiquement les ventes
        """
        # Validation
        self.clean()
        
        # Si c'est une nouvelle vente
        if self._state.adding:
            
            # Utiliser la méthode atomique pour effectuer la vente
            try:
                self.vendor_activity.vendre_avec_verrouillage(self.quantity)
            except ValidationError as e:
                raise e
        
        # Sauvegarder la vente
        super().save(*args, **kwargs)
    
    def __str__(self):
        return f"Vente {self.quantity} unités - {self.vendor_activity.vendor.full_name}"
    
class SalePOS(models.Model):
    """
    Modèle pour enregistrer les ventes
    """
    product_variant = models.ForeignKey(
        'ProductVariant',
        on_delete=models.CASCADE,
        related_name='salespos'
    )
    customer = models.ForeignKey(
        'PointOfSale',
        on_delete=models.CASCADE,
        related_name='purchasespos'
    )
    quantity = models.PositiveIntegerField()
    total_amount = models.DecimalField(max_digits=10, decimal_places=2)
    latitude = models.FloatField(blank=True, null=True, verbose_name="Latitude")
    longitude = models.FloatField(blank=True, null=True, verbose_name="Longitude")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    vendor = models.ForeignKey(
        'MobileVendor',
        on_delete=models.CASCADE,
        related_name='sales_vendorspos'
    )
    vendor_activity = models.ForeignKey(
        'VendorActivity', 
        on_delete=models.CASCADE,
        related_name='salespos'
    )
    
    class Meta:
        db_table = 'salespos'
        ordering = ['-created_at']
    
    def clean(self):
        """Validation avant sauvegarde"""
        super().clean()
        
        if self.quantity <= 0:
            raise ValidationError("La quantité doit être positive")
        
        if not self.vendor_activity:
            raise ValidationError("Une activité de vendeur est requise")
    
    def save(self, *args, **kwargs):
        """
        Surcharge de save() pour gérer automatiquement les ventes
        """
        # Validation
        self.clean()
        
        # Si c'est une nouvelle vente
        if self._state.adding:
            
            # Utiliser la méthode atomique pour effectuer la vente
            try:
                self.vendor_activity.vendre_avec_verrouillage(self.quantity)
            except ValidationError as e:
                raise e
        
        # Sauvegarder la vente
        super().save(*args, **kwargs)
    
    def __str__(self):
        return f"Vente {self.quantity} unités - {self.vendor_activity.vendor.full_name}"
    

# models.py - Ajoutez cette classe
class Report(models.Model):
    """
    Modèle pour stocker les rapports générés
    """
    REPORT_TYPES = [
        ('ventes', 'Rapport des Ventes'),
        ('stocks', 'Rapport des Stocks'),
        ('commandes', 'Rapport des Commandes'),
        ('clients', 'Rapport des Clients'),
        ('fournisseurs', 'Rapport des Fournisseurs'),
        ('vendeurs', 'Rapport des Vendeurs Ambulants'),
        ('points_vente', 'Rapport des Points de Vente'),
        ('performance', 'Rapport de Performance'),
    ]

    FORMAT_CHOICES = [
        ('pdf', 'PDF'),
        ('excel', 'Excel'),
        ('json', 'JSON'),
    ]

    title = models.CharField(max_length=255)
    report_type = models.CharField(max_length=50, choices=REPORT_TYPES)
    format = models.CharField(max_length=10, choices=FORMAT_CHOICES, default='pdf')
    generated_by = models.ForeignKey(User, on_delete=models.CASCADE)
    point_of_sale = models.ForeignKey(PointOfSale, on_delete=models.SET_NULL, null=True, blank=True)
    start_date = models.DateField()
    end_date = models.DateField()
    filters = models.JSONField(default=dict)  # Pour stocker les filtres appliqués
    data = models.JSONField()  # Données du rapport
    file = models.FileField(upload_to='reports/', null=True, blank=True)
    size = models.CharField(max_length=50, default='0 KB')
    is_generated = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Rapport"
        verbose_name_plural = "Rapports"
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.title} - {self.get_report_type_display()}"

    def save(self, *args, **kwargs):
        if not self.title:
            self.title = f"Rapport {self.get_report_type_display()} {self.start_date} - {self.end_date}"
        super().save(*args, **kwargs)

    def get_file_size(self):
        if self.file and hasattr(self.file, 'size'):
            size = self.file.size
            if size < 1024:
                return f"{size} B"
            elif size < 1024 * 1024:
                return f"{size / 1024:.1f} KB"
            else:
                return f"{size / (1024 * 1024):.1f} MB"
        return "0 KB"
    

class District(models.Model):
    nom = models.CharField(max_length=100, unique=True)
    date_creation = models.DateTimeField(auto_now_add=True)
    
    class Meta:
        ordering = ['nom']
    
    def __str__(self):
        return self.nom

class Ville(models.Model):
    nom = models.CharField(max_length=100)
    district = models.ForeignKey(District, on_delete=models.CASCADE, related_name='villes')
    date_creation = models.DateTimeField(auto_now_add=True)
    
    class Meta:
        ordering = ['nom']
        unique_together = ['nom', 'district']
    
    def __str__(self):
        return f"{self.nom} - {self.district.nom}"

class Quartier(models.Model):
    nom = models.CharField(max_length=100)
    ville = models.ForeignKey(Ville, on_delete=models.CASCADE, related_name='quartiers')
    date_creation = models.DateTimeField(auto_now_add=True)
    
    class Meta:
        ordering = ['nom']
        unique_together = ['nom', 'ville']
    
    def __str__(self):
        return f"{self.nom} - {self.ville.nom}"


 
 
 
def haversine_m(lat1, lon1, lat2, lon2):
    """Distance en mètres entre deux points GPS."""
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))
 
 
def default_checklist():
    return [
        {"id": "branding", "label": "Branding / affiche posé conforme", "required": True},
        {"id": "produit_visible", "label": "Produit visible et bien placé", "required": True},
        {"id": "avant_apres", "label": "Photos avant et après réalisées", "required": True},
        {"id": "accord", "label": "Accord du commerçant obtenu", "required": False},
    ]
 
 
class Campaign(models.Model):
    STATUS_CHOICES = [
        ("brouillon", "Brouillon"),
        ("planifiee", "Planifiée"),
        ("en_cours", "En cours"),
        ("terminee", "Terminée"),
        ("annulee", "Annulée"),
    ]
 
    client_name = models.CharField(max_length=200)
    name = models.CharField(max_length=200)
    objective = models.TextField(blank=True, default="")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="brouillon")
    budget = models.DecimalField(max_digits=15, decimal_places=2, default=0)
    cost_per_mission = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    start_date = models.DateField()
    end_date = models.DateField()
    checklist = models.JSONField(default=default_checklist)
    min_photos = models.PositiveIntegerField(default=2)
    geofence_meters = models.PositiveIntegerField(default=50)
    # Photo des critères de ciblage utilisés (explicabilité, doc §9)
    targeting = models.JSONField(default=dict, blank=True)
    # Campagne menée par des distributeurs secondaires : chacun a le même objectif sur la période, sur les produits
    # poussés (tous si aucun) ; la réussite se lit par distributeur, puis par point de vente qu'il sert.
    GOALS = [("ca", "Ventes aux points de vente (FCFA)"), ("pdv", "Points de vente servis"),
             ("volume", "Unités vendues"), ("nouveaux_pdv", "Nouveaux points de vente")]
    distributors = models.ManyToManyField("PointOfSale", blank=True, related_name="distributor_campaigns")
    products = models.ManyToManyField("Product", blank=True, related_name="campaigns")
    goal_kind = models.CharField(max_length=15, choices=GOALS, blank=True, default="")
    goal_value = models.DecimalField(max_digits=15, decimal_places=2, default=0)
    created_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="campaigns")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
 
    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Campagne d'activation"
        verbose_name_plural = "Campagnes d'activation"
 
    def __str__(self):
        return f"{self.name} — {self.client_name}"
 
 
class Mission(models.Model):
    STATUS_CHOICES = [
        ("a_faire", "À faire"),
        ("en_cours", "En cours"),
        ("soumise", "Soumise"),
        ("validee", "Validée"),
        ("rejetee", "Rejetée"),
    ]
 
    campaign = models.ForeignKey(Campaign, on_delete=models.CASCADE, related_name="missions")
    point_of_sale = models.ForeignKey("PointOfSale", on_delete=models.CASCADE, related_name="missions")
    agent = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="activation_missions")
    # Campagne de distributeurs : le distributeur qui sert ce point de vente
    distributor = models.ForeignKey("PointOfSale", null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name="campaign_missions")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="a_faire")
    match_score = models.PositiveIntegerField(default=0)
    scheduled_date = models.DateField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="reviewed_missions")
    checklist_result = models.JSONField(default=dict, blank=True)
    rejection_reason = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
 
    class Meta:
        unique_together = ["campaign", "point_of_sale"]
        ordering = ["-match_score", "id"]
 
    def __str__(self):
        return f"{self.campaign.name} / {self.point_of_sale.name}"
 
 
class MissionProof(models.Model):
    TYPE_CHOICES = [("avant", "Avant"), ("apres", "Après"), ("autre", "Autre")]
    REVIEW_CHOICES = [("en_attente", "En attente"), ("valide", "Validée"), ("rejete", "Rejetée")]
 
    mission = models.ForeignKey(Mission, on_delete=models.CASCADE, related_name="proofs")
    image = models.ImageField(upload_to="activation_proofs/")
    type = models.CharField(max_length=10, choices=TYPE_CHOICES, default="apres")
    latitude = models.FloatField(null=True, blank=True)
    longitude = models.FloatField(null=True, blank=True)
    captured_at = models.DateTimeField(default=timezone.now)
    distance_m = models.FloatField(null=True, blank=True, editable=False)
    within_geofence = models.BooleanField(default=False, editable=False)
    # Réservé au Scout/Trade Agent (vision) — rempli plus tard, jamais décisionnel seul
    ai_confidence = models.FloatField(null=True, blank=True)
    review_status = models.CharField(max_length=12, choices=REVIEW_CHOICES, default="en_attente")
    created_at = models.DateTimeField(auto_now_add=True)
 
    class Meta:
        ordering = ["captured_at"]
 
    def save(self, *args, **kwargs):
        pos = self.mission.point_of_sale
        if None not in (self.latitude, self.longitude, pos.latitude, pos.longitude):
            self.distance_m = round(haversine_m(self.latitude, self.longitude, pos.latitude, pos.longitude), 1)
            self.within_geofence = self.distance_m <= self.mission.campaign.geofence_meters
        else:
            self.distance_m, self.within_geofence = None, False
        super().save(*args, **kwargs)
 
 
class MissionEvent(models.Model):
    """
    Journal d'événements append-only chaîné par hash (« Proof-of-Execution Ledger »,
    doc §14 — sans blockchain). Ne jamais modifier ni supprimer une ligne.
    """
    mission = models.ForeignKey(Mission, on_delete=models.CASCADE, related_name="events")
    type = models.CharField(max_length=40)
    actor = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL)
    payload = models.JSONField(default=dict)
    prev_hash = models.CharField(max_length=64, blank=True, default="")
    hash = models.CharField(max_length=64, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
 
    class Meta:
        ordering = ["id"]
 
    def save(self, *args, **kwargs):
        if self.pk:
            raise RuntimeError("MissionEvent est immuable.")
        last = MissionEvent.objects.filter(mission=self.mission).order_by("-id").first()
        self.prev_hash = last.hash if last else ""
        body = json.dumps(
            {"m": self.mission_id, "t": self.type, "a": self.actor_id, "p": self.payload, "h": self.prev_hash},
            sort_keys=True, default=str,
        )
        self.hash = hashlib.sha256(body.encode()).hexdigest()
        super().save(*args, **kwargs)
 
 
def log_event(mission, type_, actor=None, **payload):
    return MissionEvent.objects.create(mission=mission, type=type_, actor=actor, payload=payload)


class StockTransfer(models.Model):
    """
    Transfert de stock d'un distributeur principal vers un de ses secondaires.
    Envoi : le stock du principal baisse. Réception : le secondaire confirme les quantités reçues,
    son stock monte d'autant ; un écart éventuel reste tracé.
    """
    STATUSES = [('propose', 'Proposé (à confirmer)'), ('envoye', 'Envoyé'), ('recu', 'Reçu'), ('recu_ecart', 'Reçu avec écart'),
                ('annule', 'Annulé')]
    ORIGINS = [('manuel', 'Envoi du principal'), ('commande', 'Commande du secondaire'),
               ('stock_faible', 'Stock faible détecté')]

    source = models.ForeignKey(PointOfSale, on_delete=models.PROTECT, related_name='transfers_out')
    origin = models.CharField(max_length=15, choices=ORIGINS, default='manuel')
    # Commande du secondaire à son principal : le transfert est sa livraison (mêmes mouvements de stock)
    order = models.OneToOneField('Order', null=True, blank=True, on_delete=models.SET_NULL, related_name='transfer')
    destination = models.ForeignKey(PointOfSale, on_delete=models.PROTECT, related_name='transfers_in')
    status = models.CharField(max_length=12, choices=STATUSES, default='envoye')
    note = models.CharField(max_length=255, blank=True, default='')
    sent_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name='+')
    sent_at = models.DateTimeField(default=timezone.now)
    received_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    received_at = models.DateTimeField(null=True, blank=True)
    reception_note = models.CharField(max_length=255, blank=True, default='')

    class Meta:
        ordering = ['-sent_at']
        verbose_name = "Transfert de stock"

    def __str__(self):
        return f"Transfert #{self.pk} {self.source} → {self.destination}"


class StockTransferItem(models.Model):
    transfer = models.ForeignKey(StockTransfer, on_delete=models.CASCADE, related_name='items')
    variant = models.ForeignKey(ProductVariant, on_delete=models.PROTECT, related_name='transfer_items')
    quantity_sent = models.PositiveIntegerField()
    quantity_received = models.PositiveIntegerField(null=True, blank=True)
    received_variant = models.ForeignKey(ProductVariant, null=True, blank=True, on_delete=models.SET_NULL,
                                         related_name='+')
    order_item = models.ForeignKey('OrderItem', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')


class AccessEvent(models.Model):
    """Journal des connexions et déconnexions (dashboard, app Terrain, app Commerce)."""
    APPS = [('dashboard', 'Dashboard'), ('terrain', 'App Terrain'), ('commerce', 'App Commerce'), ('autre', 'Autre')]
    EVENTS = [('connexion', 'Connexion'), ('deconnexion', 'Déconnexion'), ('echec', 'Échec de connexion'),
              ('refus', 'Accès refusé à l\'application')]

    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='access_events')
    username = models.CharField(max_length=150)
    app = models.CharField(max_length=12, choices=APPS, default='autre')
    event = models.CharField(max_length=12, choices=EVENTS)
    ip = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=255, blank=True, default='')
    at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ['-at']
        verbose_name = "Événement de connexion"
