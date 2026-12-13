from rest_framework import serializers

from api.models import PointOfSale

from .models import (AuditPlan, EquipmentCheck, ApiClient, AuditLog, AvailabilityCheck, Brand, Client, ComplianceDossier, DuplicateCandidate,
                     FinancingDossier, FinancingEvent, FinancingPartner, LanfiaScore, Mandate, MerchantEvent, Payment, Route, RouteStop,
                     Segment, TrackedProduct, Visit)


class PosMiniSerializer(serializers.ModelSerializer):
    class Meta:
        model = PointOfSale
        fields = ['id', 'merchant_id', 'name', 'owner', 'phone', 'commune', 'quartier', 'type', 'nature', 'status',
                  'latitude', 'longitude', 'score_global', 'potentiel', 'last_verified_at', 'confidence']


class MerchantEventSerializer(serializers.ModelSerializer):
    type_label = serializers.CharField(source='get_type_display', read_only=True)
    actor_name = serializers.SerializerMethodField()

    class Meta:
        model = MerchantEvent
        fields = ['id', 'type', 'type_label', 'summary', 'payload', 'source', 'actor_name', 'occurred_at', 'hash', 'prev_hash']

    def get_actor_name(self, obj):
        return (obj.actor.get_full_name() or obj.actor.username) if obj.actor else None


class LanfiaScoreSerializer(serializers.ModelSerializer):
    point_of_sale = PosMiniSerializer(read_only=True)

    class Meta:
        model = LanfiaScore
        fields = ['point_of_sale', 'score', 'grade', 'breakdown', 'data_sufficiency', 'computed_at']


class VisitSerializer(serializers.ModelSerializer):
    point_of_sale_detail = PosMiniSerializer(source='point_of_sale', read_only=True)
    agent_name = serializers.SerializerMethodField()
    purpose_label = serializers.CharField(source='get_purpose_display', read_only=True)
    outlet_status_label = serializers.CharField(source='get_outlet_status_display', read_only=True)
    flag_labels = serializers.SerializerMethodField()

    class Meta:
        model = Visit
        fields = ['id', 'point_of_sale', 'point_of_sale_detail', 'agent', 'agent_name', 'route_stop', 'purpose',
                  'purpose_label', 'outlet_status', 'outlet_status_label', 'visited_at', 'latitude', 'longitude',
                  'distance_m', 'within_geofence', 'photo', 'closing_photo', 'shelf_share', 'audit_plan', 'notes',
                  'flags', 'flag_labels', 'review_status', 'review_note', 'reviewed_at', 'created_at']
        read_only_fields = ['agent', 'distance_m', 'within_geofence', 'flags', 'review_status', 'review_note',
                            'reviewed_at', 'created_at']

    def get_flag_labels(self, obj):
        from .services.audit import FLAG_LABELS
        return [FLAG_LABELS.get(f, f) for f in obj.flags or []]

    def get_agent_name(self, obj):
        return (obj.agent.get_full_name() or obj.agent.username) if obj.agent else None


class DuplicateSerializer(serializers.ModelSerializer):
    pos_a = PosMiniSerializer(read_only=True)
    pos_b = PosMiniSerializer(read_only=True)

    class Meta:
        model = DuplicateCandidate
        fields = ['id', 'pos_a', 'pos_b', 'score', 'reasons', 'distance_m', 'status', 'resolved_at', 'detected_at']


class AuditLogSerializer(serializers.ModelSerializer):
    user_name = serializers.SerializerMethodField()

    class Meta:
        model = AuditLog
        fields = ['id', 'user_name', 'action', 'model', 'object_id', 'object_label', 'changes', 'at']

    def get_user_name(self, obj):
        return obj.user.username if obj.user else 'système'


class ClientSerializer(serializers.ModelSerializer):
    type_label = serializers.CharField(source='get_type_display', read_only=True)
    status_label = serializers.CharField(source='get_status_display', read_only=True)
    brands = serializers.SlugRelatedField(many=True, read_only=True, slug_field='name')
    mandates_count = serializers.IntegerField(source='mandates.count', read_only=True)
    offer_label = serializers.CharField(source='get_offer_display', read_only=True)
    principals_count = serializers.SerializerMethodField()
    secondaries_count = serializers.SerializerMethodField()
    accounts_count = serializers.IntegerField(source='users.count', read_only=True)
    # Logo de la marque blanche (affiché dans le dashboard des comptes de l'établissement) ; envoi via /clients/<id>/logo/
    brand_logo = serializers.ImageField(read_only=True)

    class Meta:
        model = Client
        fields = ['id', 'name', 'type', 'type_label', 'status', 'status_label', 'contact_name', 'contact_role',
                  'contact_phone', 'contact_email', 'notes', 'sector', 'brands_text', 'headquarters', 'pitch_angle',
                  'priority', 'brands', 'mandates_count', 'offer', 'offer_label', 'address', 'principals_count',
                  'secondaries_count', 'accounts_count', 'brand_logo', 'created_at']

    def get_principals_count(self, obj):
        return obj.distributors.filter(nature='distributeur_principal').count()

    def get_secondaries_count(self, obj):
        return obj.distributors.filter(nature='distributeur_secondaire').count()


class MandateSerializer(serializers.ModelSerializer):
    client_name = serializers.CharField(source='client.name', read_only=True)
    offer_label = serializers.CharField(source='get_offer_display', read_only=True)
    status_label = serializers.CharField(source='get_status_display', read_only=True)
    kind_label = serializers.CharField(source='get_kind_display', read_only=True)

    class Meta:
        model = Mandate
        fields = ['id', 'client', 'client_name', 'name', 'offer', 'offer_label', 'kind', 'kind_label', 'status',
                  'status_label', 'communes', 'target_pos', 'start_date', 'end_date', 'budget', 'recurring_monthly',
                  'objectives', 'cobranding', 'mission_letter', 'created_at']


class BrandSerializer(serializers.ModelSerializer):
    client_name = serializers.CharField(source='client.name', read_only=True, default=None)

    class Meta:
        model = Brand
        fields = ['id', 'name', 'client', 'client_name', 'category', 'is_competitor']


class TrackedProductSerializer(serializers.ModelSerializer):
    brand_name = serializers.CharField(source='brand.name', read_only=True)
    label = serializers.CharField(source='__str__', read_only=True)
    is_competitor = serializers.BooleanField(source='brand.is_competitor', read_only=True)
    product_name = serializers.CharField(source='product.name', read_only=True, default=None)
    thumbnail = serializers.SerializerMethodField()

    def get_thumbnail(self, obj):
        from api.product_images import make_thumbnail, url_for
        return url_for(make_thumbnail(obj.image), self.context.get('request'))

    class Meta:
        model = TrackedProduct
        fields = ['id', 'brand', 'brand_name', 'is_competitor', 'name', 'format', 'label', 'reference_price', 'image',
                  'thumbnail', 'active', 'product', 'product_name']


class AvailabilityCheckSerializer(serializers.ModelSerializer):
    product_label = serializers.CharField(source='product.__str__', read_only=True)
    point_of_sale_detail = PosMiniSerializer(source='point_of_sale', read_only=True)
    status_label = serializers.CharField(source='get_status_display', read_only=True)

    class Meta:
        model = AvailabilityCheck
        fields = ['id', 'point_of_sale', 'point_of_sale_detail', 'product', 'product_label', 'visit', 'mandate',
                  'status', 'status_label', 'price_observed', 'quantity_visible', 'visibility', 'reason', 'evidence',
                  'photo', 'checked_at', 'agent', 'shelf_share', 'competitors_present']
        read_only_fields = ['agent']

    def validate(self, data):
        if data.get('status') == 'disponible' and data.get('reason'):
            data['reason'] = ''
        return data


class SegmentSerializer(serializers.ModelSerializer):
    class Meta:
        model = Segment
        fields = ['id', 'name', 'client', 'description', 'criteria', 'created_at']


class RouteStopSerializer(serializers.ModelSerializer):
    point_of_sale = PosMiniSerializer(read_only=True)
    visited = serializers.SerializerMethodField()

    class Meta:
        model = RouteStop
        fields = ['id', 'order', 'leg_km', 'point_of_sale', 'visited']

    def get_visited(self, obj):
        visit = getattr(obj, 'visit', None)
        return {'id': visit.id, 'at': visit.visited_at, 'proof': visit.within_geofence} if visit else None


class RouteSerializer(serializers.ModelSerializer):
    stops = RouteStopSerializer(many=True, read_only=True)
    agent_name = serializers.SerializerMethodField()
    progress = serializers.SerializerMethodField()

    class Meta:
        model = Route
        fields = ['id', 'name', 'agent', 'agent_name', 'date', 'purpose', 'status', 'segment', 'mandate',
                  'start_latitude', 'start_longitude', 'distance_km', 'stops', 'progress', 'created_at']
        read_only_fields = ['distance_km']

    def get_agent_name(self, obj):
        return (obj.agent.get_full_name() or obj.agent.username) if obj.agent else None

    def get_progress(self, obj):
        stops = list(obj.stops.all())
        done = sum(1 for s in stops if getattr(s, 'visit', None))
        return {'done': done, 'total': len(stops)}


class PaymentSerializer(serializers.ModelSerializer):
    method_label = serializers.CharField(source='get_method_display', read_only=True)
    status_label = serializers.CharField(source='get_status_display', read_only=True)
    point_of_sale_name = serializers.CharField(source='point_of_sale.name', read_only=True)
    merchant_id = serializers.CharField(source='point_of_sale.merchant_id', read_only=True)

    class Meta:
        model = Payment
        fields = ['id', 'reference', 'order', 'point_of_sale', 'point_of_sale_name', 'merchant_id', 'amount', 'method',
                  'method_label', 'provider', 'status', 'status_label', 'provider_reference', 'payment_link', 'note',
                  'created_at', 'paid_at']
        read_only_fields = ['reference', 'point_of_sale', 'provider', 'status', 'provider_reference', 'payment_link',
                            'created_at', 'paid_at']


class FinancingPartnerSerializer(serializers.ModelSerializer):
    class Meta:
        model = FinancingPartner
        fields = ['id', 'name', 'type', 'contact', 'min_score', 'max_amount', 'monthly_rate', 'max_duration_days', 'active']


class FinancingEventSerializer(serializers.ModelSerializer):
    kind_label = serializers.CharField(source='get_kind_display', read_only=True)
    source_label = serializers.CharField(source='get_source_display', read_only=True)
    by = serializers.CharField(source='created_by.username', read_only=True, default=None)

    class Meta:
        model = FinancingEvent
        fields = ['id', 'kind', 'kind_label', 'source', 'source_label', 'amount', 'reference', 'occurred_on',
                  'comment', 'by', 'created_at']


class FinancingDossierSerializer(serializers.ModelSerializer):
    point_of_sale_detail = PosMiniSerializer(source='point_of_sale', read_only=True)
    partner_name = serializers.CharField(source='partner.name', read_only=True, default=None)
    status_label = serializers.CharField(source='get_status_display', read_only=True)
    is_late = serializers.BooleanField(read_only=True)
    days_late = serializers.IntegerField(read_only=True)
    amount_due = serializers.DecimalField(max_digits=15, decimal_places=2, read_only=True)
    next_actions = serializers.SerializerMethodField()
    events = FinancingEventSerializer(many=True, read_only=True)

    class Meta:
        model = FinancingDossier
        fields = ['id', 'point_of_sale', 'point_of_sale_detail', 'partner', 'partner_name', 'order', 'status',
                  'status_label', 'requested_amount', 'approved_amount', 'disbursed_amount', 'disbursed_at',
                  'repaid_amount', 'amount_due', 'due_date', 'is_late', 'days_late', 'partner_reference',
                  'decision_reason', 'score_at_request', 'note', 'history', 'events', 'next_actions',
                  'created_at', 'updated_at']
        # Montants et statut ne changent que par les étapes du parcours (services/financing.py).
        read_only_fields = ['score_at_request', 'history', 'status', 'approved_amount', 'disbursed_amount',
                            'disbursed_at', 'repaid_amount', 'due_date', 'partner_reference', 'decision_reason']

    def get_next_actions(self, obj):
        from .services.financing import next_actions
        return next_actions(obj)


class ComplianceDossierSerializer(serializers.ModelSerializer):
    point_of_sale_detail = PosMiniSerializer(source='point_of_sale', read_only=True)
    type_label = serializers.CharField(source='get_type_display', read_only=True)
    status_label = serializers.CharField(source='get_status_display', read_only=True)
    campaign_name = serializers.CharField(source='campaign.name', read_only=True, default=None)
    client_name = serializers.CharField(source='client.name', read_only=True, default=None)

    class Meta:
        model = ComplianceDossier
        fields = ['id', 'point_of_sale', 'point_of_sale_detail', 'campaign', 'campaign_name', 'client', 'client_name',
                  'type', 'type_label', 'authority', 'reference', 'status', 'status_label', 'amount_due', 'amount_paid',
                  'submitted_at', 'decided_at', 'expires_at', 'document', 'notes', 'created_at', 'updated_at']


class ApiClientSerializer(serializers.ModelSerializer):
    client_name = serializers.CharField(source='client.name', read_only=True, default=None)
    calls_30d = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = ApiClient
        fields = ['id', 'name', 'client', 'client_name', 'financing_partner', 'key_prefix', 'scopes', 'communes',
                  'active', 'created_at', 'last_used_at', 'calls_30d']
        read_only_fields = ['key_prefix', 'created_at', 'last_used_at']

    def validate_scopes(self, scopes):
        unknown = set(scopes) - set(ApiClient.SCOPES)
        if unknown:
            raise serializers.ValidationError(f"Portées inconnues : {', '.join(sorted(unknown))}")
        return scopes


class EquipmentCheckSerializer(serializers.ModelSerializer):
    kind_label = serializers.CharField(source='get_kind_display', read_only=True)
    state_label = serializers.CharField(source='get_state_display', read_only=True)
    brand_name = serializers.CharField(source='brand.name', read_only=True, default=None)
    compliant = serializers.BooleanField(read_only=True)

    class Meta:
        model = EquipmentCheck
        fields = ['id', 'visit', 'point_of_sale', 'kind', 'kind_label', 'brand', 'brand_name', 'state', 'state_label',
                  'temperature_c', 'foreign_products', 'photo', 'notes', 'checked_at', 'compliant']


class AuditPlanSerializer(serializers.ModelSerializer):
    client_name = serializers.CharField(source='client.name', read_only=True)
    formula_label = serializers.CharField(source='get_formula_display', read_only=True)
    status_label = serializers.CharField(source='get_status_display', read_only=True)
    panel_size = serializers.IntegerField(source='panel.count', read_only=True)
    monthly_budget = serializers.DecimalField(max_digits=15, decimal_places=2, read_only=True)
    products_detail = TrackedProductSerializer(source='products', many=True, read_only=True)
    auditors_detail = serializers.SerializerMethodField()

    class Meta:
        model = AuditPlan
        fields = ['id', 'client', 'client_name', 'mandate', 'name', 'formula', 'formula_label', 'status', 'status_label',
                  'visits_per_month', 'cost_per_visit', 'flat_fee', 'start_date', 'end_date', 'products',
                  'products_detail', 'auditors', 'auditors_detail', 'price_alert_pct', 'panel_size', 'monthly_budget',
                  'created_at']
        extra_kwargs = {'products': {'required': False}, 'auditors': {'required': False}}

    def get_auditors_detail(self, obj):
        return [{'id': u.id, 'name': u.get_full_name() or u.username} for u in obj.auditors.all()]

