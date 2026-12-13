from rest_framework import serializers
from .models import Mission, MissionProof, Campaign, log_event
 
class ProofSerializer(serializers.ModelSerializer):
    class Meta:
        model = MissionProof
        fields = ["id", "mission", "image", "type", "latitude", "longitude", "captured_at",
                  "distance_m", "within_geofence", "ai_confidence", "review_status"]
        read_only_fields = ["distance_m", "within_geofence", "ai_confidence", "review_status"]
 
 
class MissionSerializer(serializers.ModelSerializer):
    pos_id = serializers.IntegerField(source="point_of_sale_id", read_only=True)
    pos_name = serializers.CharField(source="point_of_sale.name", read_only=True)
    commune = serializers.CharField(source="point_of_sale.commune", read_only=True)
    quartier = serializers.CharField(source="point_of_sale.quartier", read_only=True)
    agent_name = serializers.SerializerMethodField()
    distributor_name = serializers.CharField(source="distributor.name", read_only=True, default=None)
    proofs = ProofSerializer(many=True, read_only=True)
 
    class Meta:
        model = Mission
        fields = ["id", "campaign", "pos_id", "pos_name", "commune", "quartier", "match_score",
                  "agent", "agent_name", "status", "scheduled_date", "submitted_at",
                  "rejection_reason", "checklist_result", "proofs", "distributor", "distributor_name"]
        read_only_fields = ["distributor"]
 
    def get_agent_name(self, obj):
        if not obj.agent:
            return ""
        return obj.agent.get_full_name() or obj.agent.username
 
 
class CampaignSerializer(serializers.ModelSerializer):
    missions_total = serializers.IntegerField(read_only=True)
    missions_validated = serializers.IntegerField(read_only=True)
    missions_submitted = serializers.IntegerField(read_only=True)
    missions_rejected = serializers.IntegerField(read_only=True)
 
    class Meta:
        model = Campaign
        fields = ["id", "client_name", "name", "objective", "status", "budget", "cost_per_mission",
                  "start_date", "end_date", "checklist", "min_photos", "geofence_meters", "targeting",
                  "missions_total", "missions_validated", "missions_submitted", "missions_rejected",
                  "distributors", "products", "goal_kind", "goal_value", "created_at"]
        read_only_fields = ["status"]
        extra_kwargs = {"distributors": {"required": False}, "products": {"required": False}}
 
    def validate(self, data):
        s, e = data.get("start_date"), data.get("end_date")
        if s and e and e < s:
            raise serializers.ValidationError("La date de fin doit suivre la date de début.")
        dists = data.get("distributors")
        if dists:
            if any(d.nature != "distributeur_secondaire" for d in dists):
                raise serializers.ValidationError({"distributors": "Une campagne de distributeurs vise des distributeurs secondaires."})
            request = self.context.get("request")
            if request is not None:
                from lanfia.views.common import outlets_for
                visible = set(outlets_for(request).filter(id__in=[d.id for d in dists]).values_list("id", flat=True))
                if len(visible) != len(set(d.id for d in dists)):
                    raise serializers.ValidationError({"distributors": "Un distributeur n'est pas dans votre réseau."})
            if not data.get("goal_kind", getattr(self.instance, "goal_kind", "")):
                raise serializers.ValidationError({"goal_kind": "Choisissez l'objectif à atteindre par chaque distributeur."})
        if data.get("goal_value") is not None and data["goal_value"] < 0:
            raise serializers.ValidationError({"goal_value": "L'objectif doit être positif."})
        products = data.get("products")
        if products:
            request = self.context.get("request")
            if request is not None:
                from lanfia.views.common import outlets_for
                ok = set(outlets_for(request).values_list("id", flat=True))
                if any(p.point_of_sale_id not in ok for p in products):
                    raise serializers.ValidationError({"products": "Un produit n'est pas au catalogue de votre réseau."})
        return data
