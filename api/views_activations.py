
# ═══════════════════════════════════════════════════════════════════════════
# 3. VIEWS  (views.py)
# ═══════════════════════════════════════════════════════════════════════════
from django.db import transaction
from django.db.models import Count, IntegerField, Q, Sum
from django.db.models.functions import Cast
from rest_framework import permissions, status as http, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from .serializers_activations import CampaignSerializer, ProofSerializer, MissionProof,MissionSerializer
from .models import Mission, MissionProof, Campaign, Order, PointOfSale, log_event, MissionEvent, User
from datetime import timedelta
from django.utils import timezone 
from .scoping import can_supervise, establishments_of, is_super_user, points_of_sale_for, team_users
 
def _orders_total(pos_ids, start, end):
    qs = Order.objects.filter(point_of_sale_id__in=pos_ids, date__gte=start, date__lte=end).exclude(status="cancelled")
    return float(qs.aggregate(t=Sum("total"))["t"] or 0)
 
 
def _growth(before, after):
    return round((after - before) / before * 100, 1) if before > 0 else None
 
 
class CampaignViewSet(viewsets.ModelViewSet):
    serializer_class = CampaignSerializer
    permission_classes = [permissions.IsAuthenticated]
 
    def get_queryset(self):
        qs = Campaign.objects.all()
        user = self.request.user
        if not is_super_user(user):
            # Campagnes de son établissement (créées par un collègue), de son réseau, ou où l'on a une mission
            from lanfia.views.common import outlets_for
            colleagues = User.objects.filter(lanfia_clients__in=establishments_of(user))
            outlets = outlets_for(self.request)
            qs = qs.filter(Q(created_by=user) | Q(created_by__in=colleagues) | Q(distributors__in=outlets)
                           | Q(missions__point_of_sale__in=outlets) | Q(missions__agent=user))
            qs = Campaign.objects.filter(pk__in=qs.values("pk"))
        return qs.annotate(
            missions_total=Count("missions"),
            missions_validated=Count("missions", filter=Q(missions__status="validee")),
            missions_submitted=Count("missions", filter=Q(missions__status="soumise")),
            missions_rejected=Count("missions", filter=Q(missions__status="rejetee")),
        )
 
    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)
 
    # ── Ciblage : prévisualiser les PDV éligibles (explicable) ──────────────
    @action(detail=False, methods=["post"], url_path="preview-targeting")
    def preview_targeting(self, request):
        c = request.data
        qs = PointOfSale.objects.filter(nature__iexact="pdv")
        if c.get("communes"):
            qs = qs.filter(commune__in=c["communes"])
        qs = qs.filter(score_global__gte=int(c.get("min_score", 0)))
        if c.get("branding") == "non_brande":
            qs = qs.filter(brander=False)
        elif c.get("branding") == "brande":
            qs = qs.filter(brander=True)
        if c.get("grande_voie"):
            qs = qs.filter(grande_voie=True)
        if c.get("gps_only", True):
            qs = qs.filter(gps_valid=True)  # sans GPS, pas de preuve géofencée possible
        min_op = int(c.get("min_operateurs", 0))
        if min_op:
            qs = qs.annotate(
                nb_op=Cast("moov", IntegerField()) + Cast("orange", IntegerField())
                + Cast("mtn", IntegerField()) + Cast("wave", IntegerField())
            ).filter(nb_op__gte=min_op)
        # Exclure les PDV déjà mobilisés sur une campagne qui chevauche la période
        if c.get("exclude_busy", True) and c.get("start_date") and c.get("end_date"):
            busy = Mission.objects.filter(
                campaign__status__in=["planifiee", "en_cours"],
                campaign__start_date__lte=c["end_date"], campaign__end_date__gte=c["start_date"],
            ).values_list("point_of_sale_id", flat=True)
            qs = qs.exclude(id__in=busy)
 
        total = qs.count()
        top_n = min(int(c.get("top_n", 50)), 500)
        rows = qs.order_by("-score_global")[:top_n]
        return Response({
            "eligible_total": total,
            "results": [{
                "id": p.id, "name": p.name, "commune": p.commune, "quartier": p.quartier,
                "score": p.score_global, "branding": "Brandé" if p.brander else "Non brandé",
                "nb_operateurs": int(p.moov) + int(p.orange) + int(p.mtn) + int(p.wave),
            } for p in rows],
        })
 
    @action(detail=False, methods=["get"])
    def agents(self, request):
        users = team_users(request.user).order_by("first_name", "username")
        return Response([{"id": u.id, "name": u.get_full_name() or u.username} for u in users])
 
    # ── Campagne de distributeurs : choix, points servis, suivi ─────────────
    @action(detail=False, methods=["get"], url_path="distributor-options")
    def distributor_options(self, request):
        """Secondaires du réseau (avec leur principal) et produits des distributeurs, pour le formulaire."""
        from lanfia.views.common import outlets_for
        from .models import Product
        dists = outlets_for(request).filter(nature="distributeur_secondaire", merged_into__isnull=True) \
            .select_related("parent").order_by("parent__name", "name")
        sources = outlets_for(request).filter(nature="distributeur_principal")
        products = Product.objects.filter(point_of_sale__in=sources).select_related("point_of_sale").order_by("name")
        return Response({
            "distributors": [{"id": d.id, "name": d.name, "commune": d.commune,
                              "principal": d.parent.name if d.parent_id else "Sans distributeur principal"} for d in dists],
            "products": [{"id": p.id, "name": p.name, "distributor": p.point_of_sale.name} for p in products],
            "goals": [{"value": k, "label": v} for k, v in Campaign.GOALS],
        })

    @action(detail=False, methods=["post"], url_path="preview-distributors")
    def preview_distributors(self, request):
        """Points de vente servis ces 90 derniers jours par les distributeurs choisis (missions possibles)."""
        from lanfia.services.campaigns import served_points
        from lanfia.views.common import outlets_for
        ids = list(outlets_for(request).filter(id__in=request.data.get("distributors") or [],
                                                nature="distributeur_secondaire").values_list("id", flat=True))
        rows = served_points(ids)
        return Response({"eligible_total": len(rows), "results": rows})

    @action(detail=True, methods=["get"])
    def tracking(self, request, pk=None):
        """Réussite de chaque distributeur ; ?distributor=<id> : ses points de vente pendant la campagne."""
        from lanfia.services import campaigns as service
        campaign = self.get_object()
        if request.query_params.get("distributor"):
            dist = campaign.distributors.filter(pk=request.query_params["distributor"]).first()
            if dist is None:
                raise ValidationError({"distributor": "Ce distributeur ne participe pas à la campagne."})
            return Response(service.points_tracking(campaign, dist))
        return Response(service.tracking(campaign))

    # ── Génération des missions ─────────────────────────────────────────────
    @action(detail=True, methods=["post"], url_path="generate-missions")
    @transaction.atomic
    def generate_missions(self, request, pk=None):
        campaign = self.get_object()
        pos_ids = request.data.get("pos_ids", [])
        owner = {}
        if campaign.distributors.exists():
            # Campagne de distributeurs : uniquement les points qu'ils servent, rattachés à leur distributeur
            from lanfia.services.campaigns import served_points
            served = served_points(list(campaign.distributors.values_list("id", flat=True)))
            owner = {r["id"]: r["distributor_id"] for r in served}
            scores = {r["id"]: r["score"] or 0 for r in served if r["id"] in pos_ids}
        else:
            scores = dict(points_of_sale_for(request.user).filter(id__in=pos_ids).values_list("id", "score_global"))
        existing = set(campaign.missions.values_list("point_of_sale_id", flat=True))
        new = [Mission(campaign=campaign, point_of_sale_id=i, match_score=scores.get(i, 0),
                       scheduled_date=campaign.start_date, distributor_id=owner.get(i))
               for i in pos_ids if i in scores and i not in existing]
        Mission.objects.bulk_create(new)
        for m in Mission.objects.filter(campaign=campaign, point_of_sale_id__in=[n.point_of_sale_id for n in new]):
            log_event(m, "mission_creee", request.user, score=m.match_score)
        if campaign.status == "brouillon":
            campaign.status = "planifiee"
            campaign.save(update_fields=["status"])
        return Response({"created": len(new)}, status=http.HTTP_201_CREATED)
 
    @action(detail=True, methods=["post"])
    def launch(self, request, pk=None):
        campaign = self.get_object()
        if not campaign.missions.exists() and not campaign.distributors.exists():
            return Response({"detail": "Aucune mission : ajoutez des points de vente avant de lancer."},
                            status=http.HTTP_400_BAD_REQUEST)
        campaign.status = "en_cours"
        campaign.save(update_fields=["status"])
        return Response({"status": campaign.status})
 
    @action(detail=True, methods=["post"])
    def close(self, request, pk=None):
        campaign = self.get_object()
        campaign.status = "terminee"
        campaign.save(update_fields=["status"])
        return Response({"status": campaign.status})
 
    # ── Rapport de ROI ──────────────────────────────────────────────────────
    @action(detail=True, methods=["get"])
    def report(self, request, pk=None):
        campaign = self.get_object()
        missions = campaign.missions.all()
        total = missions.count()
        by = {s: missions.filter(status=s).count() for s, _ in Mission.STATUS_CHOICES}
        reviewed = by["validee"] + by["rejetee"]
 
        proofs = MissionProof.objects.filter(mission__campaign=campaign)
        n_proofs = proofs.count()
        in_zone = proofs.filter(within_geofence=True).count()
 
        cost = float(campaign.cost_per_mission) * by["validee"]
        target_ids = list(missions.values_list("point_of_sale_id", flat=True))
 
        # Uplift : période de campagne vs période précédente de même durée,
        # comparé à un groupe témoin (PDV non ciblés des mêmes communes).
        today = timezone.now().date()
        end = min(campaign.end_date, today)
        uplift = None
        if end >= campaign.start_date and target_ids:
            length = (end - campaign.start_date).days + 1
            b_start, b_end = campaign.start_date - timedelta(days=length), campaign.start_date - timedelta(days=1)
            communes = PointOfSale.objects.filter(id__in=target_ids).values_list("commune", flat=True).distinct()
            control_ids = list(PointOfSale.objects.filter(commune__in=communes).exclude(id__in=target_ids)
                               .values_list("id", flat=True))
            t_before, t_after = _orders_total(target_ids, b_start, b_end), _orders_total(target_ids, campaign.start_date, end)
            c_before, c_after = _orders_total(control_ids, b_start, b_end), _orders_total(control_ids, campaign.start_date, end)
            tg, cg = _growth(t_before, t_after), _growth(c_before, c_after)
            uplift = {
                "target_before": t_before, "target_after": t_after, "target_growth_pct": tg,
                "control_size": len(control_ids), "control_growth_pct": cg,
                "net_uplift_pct": round(tg - cg, 1) if tg is not None and cg is not None else None,
                "incremental_orders": round((t_after - t_before) - (t_before * (cg or 0) / 100), 0) if t_before else None,
            }
 
        return Response({
            "missions_total": total,
            "by_status": by,
            "completion_rate": round((by["soumise"] + by["validee"] + by["rejetee"]) / total * 100, 1) if total else 0,
            "conformity_rate": round(by["validee"] / reviewed * 100, 1) if reviewed else None,
            "geofence_rate": round(in_zone / n_proofs * 100, 1) if n_proofs else None,
            "proofs_total": n_proofs,
            "budget": float(campaign.budget),
            "cost_engaged": cost,
            "cost_per_validated": round(cost / by["validee"], 0) if by["validee"] else None,
            "uplift": uplift,
        })
 
 
def missions_for(user):
    """Superviseur : toutes les missions. Agent terrain : uniquement celles qui lui sont assignées."""
    qs = Mission.objects.all()
    return qs if can_supervise(user) else qs.filter(agent=user)


class MissionViewSet(viewsets.ModelViewSet):
    serializer_class = MissionSerializer
    permission_classes = [permissions.IsAuthenticated]
    http_method_names = ["get", "post", "patch", "head", "options"]
    SUPERVISOR_ACTIONS = {"create", "partial_update", "update", "assign", "validate", "reject"}
    AGENT_ACTIONS = {"start", "submit"}
 
    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if self.action in self.SUPERVISOR_ACTIONS and not can_supervise(request.user):
            raise PermissionDenied("Action réservée aux superviseurs.")
 
    def get_object(self):
        m = super().get_object()
        if self.action in self.AGENT_ACTIONS and m.agent_id != self.request.user.id:
            raise PermissionDenied("Seul l'agent assigné peut réaliser cette mission.")
        if self.action in ("validate", "reject") and m.agent_id == self.request.user.id:
            raise PermissionDenied("Vous ne pouvez pas contrôler votre propre mission.")
        return m
 
    def get_queryset(self):
        qs = missions_for(self.request.user).select_related("point_of_sale", "agent").prefetch_related("proofs")
        if self.request.query_params.get("campaign"):
            qs = qs.filter(campaign_id=self.request.query_params["campaign"])
        if self.request.query_params.get("status"):
            qs = qs.filter(status=self.request.query_params["status"])
        return qs
 
    @action(detail=True, methods=["post"])
    def assign(self, request, pk=None):
        m = self.get_object()
        agent = User.objects.filter(id=request.data.get("agent_id")).first()
        m.agent = agent
        m.save(update_fields=["agent"])
        log_event(m, "mission_assignee", request.user, agent=agent.id if agent else None)
        return Response(self.get_serializer(m).data)
 
    @action(detail=True, methods=["post"])
    def validate(self, request, pk=None):
        m = self.get_object()
        if m.status != "soumise":
            return Response({"detail": "Seule une mission soumise peut être validée."}, status=http.HTTP_400_BAD_REQUEST)
        need = m.campaign.min_photos
        if m.proofs.count() < need:
            return Response({"detail": f"{need} photo(s) minimum requise(s)."}, status=http.HTTP_400_BAD_REQUEST)
        m.status, m.reviewed_at, m.reviewed_by, m.rejection_reason = "validee", timezone.now(), request.user, ""
        m.save()
        m.proofs.update(review_status="valide")
        log_event(m, "mission_validee", request.user)
        return Response(self.get_serializer(m).data)
 
    @action(detail=True, methods=["post"])
    def reject(self, request, pk=None):
        m = self.get_object()
        reason = (request.data.get("reason") or "").strip()
        if not reason:
            return Response({"detail": "Indiquez un motif de rejet."}, status=http.HTTP_400_BAD_REQUEST)
        m.status, m.reviewed_at, m.reviewed_by, m.rejection_reason = "rejetee", timezone.now(), request.user, reason
        m.save()
        m.proofs.update(review_status="rejete")
        log_event(m, "mission_rejetee", request.user, reason=reason)
        from lanfia.services.notify import mission_rejected
        mission_rejected(m, reason)
        return Response(self.get_serializer(m).data)
 
    @action(detail=True, methods=["get"])
    def events(self, request, pk=None):
        return Response(list(self.get_object().events.values("type", "payload", "hash", "prev_hash", "created_at")))
 
    # Appelées par l'app mobile terrain
    @action(detail=True, methods=["post"])
    def start(self, request, pk=None):
        m = self.get_object()
        m.status, m.started_at = "en_cours", timezone.now()
        m.save(update_fields=["status", "started_at"])
        log_event(m, "mission_demarree", request.user)
        return Response(self.get_serializer(m).data)
 
    @action(detail=True, methods=["post"])
    def submit(self, request, pk=None):
        m = self.get_object()
        required = [i["id"] for i in m.campaign.checklist if i.get("required")]
        result = request.data.get("checklist_result", {})
        missing = [i for i in required if not result.get(i)]
        if missing:
            return Response({"detail": "Checklist incomplète.", "missing": missing}, status=http.HTTP_400_BAD_REQUEST)
        if m.proofs.count() < m.campaign.min_photos:
            return Response({"detail": f"{m.campaign.min_photos} photo(s) minimum requise(s)."},
                            status=http.HTTP_400_BAD_REQUEST)
        m.status, m.submitted_at, m.checklist_result = "soumise", timezone.now(), result
        m.save()
        log_event(m, "mission_soumise", request.user, proofs=m.proofs.count())
        return Response(self.get_serializer(m).data)
 
 
class ProofViewSet(viewsets.ModelViewSet):
    """Upload multipart depuis l'app mobile : image, mission, type, latitude, longitude."""
    serializer_class = ProofSerializer
    permission_classes = [permissions.IsAuthenticated]
    http_method_names = ["get", "post", "head", "options"]
 
    def get_queryset(self):
        return MissionProof.objects.filter(mission__in=missions_for(self.request.user))
 
    def perform_create(self, serializer):
        mission = serializer.validated_data["mission"]
        if mission.agent_id != self.request.user.id:
            raise PermissionDenied("Seul l'agent assigné peut ajouter des preuves à cette mission.")
        if mission.status != "en_cours":
            raise ValidationError({"detail": "Démarrez la mission avant d’ajouter des photos."})
        proof = serializer.save()
        log_event(proof.mission, "preuve_ajoutee", self.request.user,
                  proof=proof.id, distance_m=proof.distance_m, within_geofence=proof.within_geofence)
