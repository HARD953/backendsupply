from rest_framework import serializers
from .models import PointOfSale, PointOfSalePhoto


# ─────────────────────────────────────────────────────────────────────────────
# Photo
# ─────────────────────────────────────────────────────────────────────────────

class PhotoSerializer(serializers.ModelSerializer):
    image     = serializers.SerializerMethodField()
    thumbnail = serializers.SerializerMethodField()

    class Meta:
        model  = PointOfSalePhoto
        fields = ['id', 'image', 'thumbnail', 'type', 'caption', 'order']

    def _abs(self, request, url):
        if not url:
            return None
        return request.build_absolute_uri(url) if request else url

    def get_image(self, obj):
        return self._abs(self.context.get('request'), obj.image.url if obj.image else None)

    def get_thumbnail(self, obj):
        request = self.context.get('request')
        if obj.thumbnail:
            return self._abs(request, obj.thumbnail.url)
        return self._abs(request, obj.image.url if obj.image else None)


# ─────────────────────────────────────────────────────────────────────────────
# Point de vente – Liste (allégé, sans photos)
# ─────────────────────────────────────────────────────────────────────────────

class PointOfSaleListSerializer(serializers.ModelSerializer):
    """
    Utilisé pour GET /api/points-vente/

    Correspondance front → back :
      p.branding               ← brander
      p.potentiel_label        ← potentiel_label   (lisible)
      p.scoreA/D/E/score       ← score_a/d/e/score_global
      p.caMensuel              ← monthly_turnover
      p.gpsValid               ← gps_valid
      p.ficheComplete          ← fiche_complete
      p.eligibiliteBranding    ← eligibilite_branding
      p.eligibiliteExclusivite ← eligibilite_exclusivite
      p.eligibiliteActivation  ← eligibilite_activation
      p.agent / p.agent_name   ← agent_name
      p.photos_count           ← photos_count_annotated
      p.nbConcurrents          ← nb_concurrents
      p.classeQuartier         ← classe_quartier
      p.ancienneteAnnees       ← anciennete_annees
      p.facadeMetres           ← facade_metres
    """

    potentiel_label  = serializers.SerializerMethodField()
    agent            = serializers.SerializerMethodField()
    photos_count     = serializers.SerializerMethodField()
    avatar           = serializers.SerializerMethodField()

    # Labels lisibles pour les nouveaux champs à choix
    nb_concurrents_label  = serializers.SerializerMethodField()
    classe_quartier_label = serializers.SerializerMethodField()
    etat_branding_label   = serializers.CharField(source='get_etat_branding_display', read_only=True)
    establishment_name    = serializers.CharField(source='establishment.name', read_only=True, default=None)
    parent_name           = serializers.CharField(source='parent.name', read_only=True, default=None)

    class Meta:
        model  = PointOfSale
        fields = [
            # Identification
            'id', 'merchant_id', 'name', 'owner', 'phone', 'email',
            'address', 'commune', 'quartier', 'district', 'region',
            # Catégorisation
            'type', 'nature', 'status', 'potentiel', 'potentiel_label',
            # GPS
            'latitude', 'longitude',
            # Branding
            'brander', 'marque_brander',
            # Pushcart
            'pushcart_type', 'pushcart_base', 'etat_branding', 'etat_branding_label',
            # Réseau de distribution
            'establishment', 'establishment_name', 'parent', 'parent_name',
            # Indicateurs analytiques
            'visibilite', 'accessibilite', 'affluence', 'digitalisation',
            # Nouveaux champs terrain
            'grande_voie',
            'moov','orange','mtn','wave',
            'nb_concurrents', 'nb_concurrents_label',
            'classe_quartier', 'classe_quartier_label',
            'anciennete_annees', 'facade_metres',
            # Scores
            'score_a', 'score_d', 'score_e', 'score_global',
            # Éligibilités
            'eligibilite_branding', 'eligibilite_exclusivite', 'eligibilite_activation',
            # Qualité collecte
            'gps_valid', 'fiche_complete',
            # Agent
            'agent', 'agent_name', 'date_collecte',
            # Commerce
            'turnover', 'monthly_turnover', 'monthly_orders',
            'registration_date',
            # Médias
            'avatar', 'photos_count',
            # Meta
            'created_at', 'updated_at',
        ]

    def get_potentiel_label(self, obj):
        return dict(PointOfSale.POTENTIEL_CHOICES).get(obj.potentiel, 'Standard')

    def get_nb_concurrents_label(self, obj):
        return dict(PointOfSale.NB_CONCURRENTS_CHOICES).get(obj.nb_concurrents, '')

    def get_classe_quartier_label(self, obj):
        return dict(PointOfSale.CLASSE_QUARTIER_CHOICES).get(obj.classe_quartier, '')

    def get_agent(self, obj):
        return obj.agent_name or ''

    def get_photos_count(self, obj):
        if hasattr(obj, 'photos_count_annotated'):
            return obj.photos_count_annotated
        return obj.photos.count()

    def get_avatar(self, obj):
        request = self.context.get('request')
        if obj.avatar:
            url = obj.avatar.url
            return request.build_absolute_uri(url) if request else url
        return None


# ─────────────────────────────────────────────────────────────────────────────
# Point de vente – Détail complet avec photos[]
# Utilisé pour GET /api/points-vente/{id}/
# ─────────────────────────────────────────────────────────────────────────────

class PointOfSaleDetailSerializer(PointOfSaleListSerializer):
    photos         = PhotoSerializer(many=True, read_only=True)
    branding_image = serializers.SerializerMethodField()

    class Meta(PointOfSaleListSerializer.Meta):
        fields = PointOfSaleListSerializer.Meta.fields + ['photos', 'branding_image']

    def get_branding_image(self, obj):
        request = self.context.get('request')
        if obj.branding_image:
            url = obj.branding_image.url
            return request.build_absolute_uri(url) if request else url
        return None


# ─────────────────────────────────────────────────────────────────────────────
# Point de vente – Écriture (création / mise à jour)
# ─────────────────────────────────────────────────────────────────────────────

class PointOfSaleWriteSerializer(serializers.ModelSerializer):
    class Meta:
        model  = PointOfSale
        fields = [
            # Infos de base
            'name', 'owner', 'phone','email', 'address',
            # Localisation
            'commune', 'quartier', 'district', 'region',
            'latitude', 'longitude',
            # Catégorisation
            # potentiel exclu : calculé automatiquement dans compute_scores()
            'type', 'nature', 'status',
            # Branding
            'brander', 'marque_brander', 'branding_image', 'avatar',
            # Pushcart
            'pushcart_type', 'pushcart_base', 'etat_branding',
            # Réseau de distribution
            'establishment', 'parent',

            # Indicateurs analytiques
            'moov','orange','mtn','wave',
            'visibilite', 'accessibilite', 'affluence', 'digitalisation',
            # Nouveaux champs terrain
            'grande_voie',
            'nb_concurrents', 'classe_quartier',
            'anciennete_annees', 'facade_metres',
            # Commerce
            'turnover', 'monthly_turnover', 'monthly_orders',
            'registration_date',
            # Agent
            'agent_name', 'date_collecte',
        ]

    def validate(self, data):
        from lanfia.services.network import validate_hierarchy
        from .scoping import establishments_of, is_super_user
        nature = data.get('nature', getattr(self.instance, 'nature', None))
        establishment = data.get('establishment', getattr(self.instance, 'establishment', None))
        user = self.context['request'].user
        if establishment is None and nature in ('distributeur_principal', 'distributeur_secondaire') \
                and not is_super_user(user):
            # Un établissement crée ses distributeurs : rattachement automatique à son établissement
            establishment = establishments_of(user).first()
            if establishment:
                data['establishment'] = establishment
        if establishment and not is_super_user(user) and not establishments_of(user).filter(pk=establishment.pk).exists():
            raise serializers.ValidationError({'establishment': "Vous ne pouvez rattacher qu'à votre établissement."})
        validate_hierarchy(nature, data.get('parent', getattr(self.instance, 'parent', None)), establishment)
        kind = data.get('type', getattr(self.instance, 'type', None))
        if kind == 'pushcart' and not data.get('pushcart_type', getattr(self.instance, 'pushcart_type', '')):
            raise serializers.ValidationError({'pushcart_type': "Le type de pushcart est obligatoire."})
        if data.get('brander') and not data.get('marque_brander'):
            raise serializers.ValidationError({
                'marque_brander': "La marque est obligatoire si le PDV est brandé."
            })
        return data

    def create(self, validated_data):
        validated_data['user'] = self.context['request'].user
        return super().create(validated_data)


# ─────────────────────────────────────────────────────────────────────────────
# Performance agents
# ─────────────────────────────────────────────────────────────────────────────

class AgentPerformanceSerializer(serializers.Serializer):
    agent         = serializers.CharField()
    agent_name    = serializers.CharField()
    total         = serializers.IntegerField()
    gps_rate      = serializers.FloatField()
    complete_rate = serializers.FloatField()
    photo_avg     = serializers.FloatField()
