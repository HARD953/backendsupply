"""Service d'audit terrain récurrent : plans (panels), équipements, contrôle qualité, restitution."""
from datetime import date

from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from api.access import menu_flags
from api.scoping import is_super_user, own_brands
from api.product_images import make_thumbnail, url_for
from configuration.services import setting

from ..models import AuditPlan, EquipmentCheck, TrackedProduct, Visit
from ..serializers import AuditPlanSerializer, EquipmentCheckSerializer, RouteSerializer, VisitSerializer
from ..services import audit, targeting
from ..services.events import log_event
from ..services.pushcarts import PUSHCART_GEOFENCE_M
from .common import ensure_outlet_in_scope, outlets_for


def can_review(user):
    """Valider ou rejeter une visite : équipe LanfiaLink ou rôle Disponibilité / Qualité / Commerciaux (superviseur)."""
    return is_super_user(user) or bool(menu_flags(user) & {'disponibilite', 'dashboard_analytique', 'commerciaux'})


def parse_date(value):
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


class AuditPlanViewSet(viewsets.ModelViewSet):
    """
    Plans d'audit (abonnements industriels). Actions :
      POST /audit/plans/<id>/panel/            {point_of_sale_ids[] | criteria{} , mode: replace|add}
      GET  /audit/plans/<id>/progress/?date=   avancement du mois
      POST /audit/plans/<id>/generate-routes/  {date}
      GET  /audit/plans/<id>/report/?start=&end=  restitution exécutive
      GET  /audit/plans/formulas/              grille tarifaire indicative
    """
    serializer_class = AuditPlanSerializer

    def get_queryset(self):
        qs = AuditPlan.objects.select_related('client').prefetch_related('products__brand', 'auditors')
        if is_super_user(self.request.user):
            return qs
        return qs.filter(Q(client__users=self.request.user) | Q(created_by=self.request.user)).distinct()

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)

    @action(detail=False, methods=['get'])
    def formulas(self, request):
        return Response(audit.FORMULA_PRESETS)

    @action(detail=True, methods=['post'])
    def panel(self, request, pk=None):
        plan = self.get_object()
        scope = outlets_for(request)
        if request.data.get('point_of_sale_ids'):
            outlets = scope.filter(id__in=request.data['point_of_sale_ids'])
        else:
            outlets = targeting.apply_criteria(scope, request.data.get('criteria') or {})
        limit = int(request.data.get('limit') or 0)
        if limit:
            outlets = outlets.order_by('-score_global')[:limit]
        ids = list(outlets.values_list('id', flat=True))
        if request.data.get('mode') == 'add':
            plan.panel.add(*ids)
        else:
            plan.panel.set(ids)
        return Response({'panel_size': plan.panel.count(), 'added': len(ids)})

    @action(detail=True, methods=['get'])
    def progress(self, request, pk=None):
        data = audit.plan_progress(self.get_object(), parse_date(request.query_params.get('date')))
        data.pop('remaining')
        return Response(data)

    @action(detail=True, methods=['post'], url_path='generate-routes')
    def generate_routes(self, request, pk=None):
        plan = self.get_object()
        day = parse_date(request.data.get('date')) or timezone.localdate()
        routes = audit.generate_routes(plan, day, request.user, int(request.data.get('max_stops') or 25))
        return Response(RouteSerializer(routes, many=True).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['get'])
    def report(self, request, pk=None):
        params = request.query_params
        return Response(audit.executive_report(self.get_object(), parse_date(params.get('start')), parse_date(params.get('end'))))


class EquipmentCheckViewSet(mixins.CreateModelMixin, mixins.ListModelMixin, viewsets.GenericViewSet):
    """Audit des frigos et de la PLV, rattaché à une visite. POST accepte un objet ou une liste."""
    serializer_class = EquipmentCheckSerializer

    def get_queryset(self):
        qs = EquipmentCheck.objects.filter(point_of_sale__in=outlets_for(self.request)).select_related('brand')
        for key in ('visit', 'point_of_sale', 'state'):
            if self.request.query_params.get(key):
                qs = qs.filter(**{key: self.request.query_params[key]})
        return qs[:500]

    def create(self, request, *args, **kwargs):
        many = isinstance(request.data, list)
        serializer = self.get_serializer(data=request.data, many=many)
        serializer.is_valid(raise_exception=True)
        rows = serializer.validated_data if many else [serializer.validated_data]
        for row in rows:
            ensure_outlet_in_scope(request, row['point_of_sale'])
        items = serializer.save()
        for item in (items if many else [items]):
            if item.kind == 'frigo' and not item.compliant:
                log_event(item.point_of_sale, 'visite', f"Frigo non conforme : {item.get_state_display().lower()}"
                          + (" (produits tiers)" if item.foreign_products else ''), {'equipment_id': item.id},
                          actor=request.user)
        return Response(serializer.data, status=status.HTTP_201_CREATED)


class FieldConfigView(APIView):
    """GET /audit/field-config/ : règles du protocole pour l'app (rayon GPS, SKU à auditer, frigos)."""

    def get(self, request):
        plans = AuditPlan.objects.filter(status='actif', auditors=request.user).prefetch_related('products__brand')
        product_ids = {p.id for plan in plans for p in plan.products.all()}
        products = TrackedProduct.objects.filter(active=True).select_related('brand')
        visible = own_brands(request.user)
        if visible is not None:
            products = products.filter(brand__in=visible)
        if product_ids:
            products = products.filter(id__in=product_ids)
        return Response({
            'geofence_m': setting('visit_geofence_m'),
            'pushcart_geofence_m': max(setting('visit_geofence_m'), PUSHCART_GEOFENCE_M),
            'photo_max_side': 1280, 'photo_max_kb': 200,
            'require_facade_photo': True, 'require_closing_photo': bool(plans),
            'plans': [{'id': p.id, 'name': p.name, 'client': p.client.name,
                       'panel': list(p.panel.values_list('id', flat=True))} for p in plans],
            'products': [{'id': p.id, 'label': str(p), 'name': p.name, 'format': p.format, 'brand': p.brand.name, 'brand_id': p.brand_id, 'is_competitor': p.brand.is_competitor,
                          'reference_price': p.reference_price,
                          # vignette légère (128 px) plutôt que la photo d'origine : l'app la garde hors ligne
                          'image': url_for(make_thumbnail(p.image), request)} for p in products],
        })


class VisitReviewView(APIView):
    """
    GET  /audit/review/?status=a_verifier : file de contrôle qualité (visites signalées).
    POST /audit/review/<id>/ {decision: valide|rejete, note}
    """

    def get(self, request):
        if not can_review(request.user):
            raise PermissionDenied("Réservé aux superviseurs et au contrôle qualité.")
        qs = Visit.objects.filter(point_of_sale__in=outlets_for(request)).select_related('point_of_sale', 'agent')
        review_status = request.query_params.get('status', 'a_verifier')
        if review_status != 'all':
            qs = qs.filter(review_status=review_status)
        return Response(VisitSerializer(qs.order_by('-visited_at')[:200], many=True, context={'request': request}).data)

    def post(self, request, pk):
        if not can_review(request.user):
            raise PermissionDenied("Réservé aux superviseurs et au contrôle qualité.")
        visit = get_object_or_404(Visit.objects.filter(point_of_sale__in=outlets_for(request)), pk=pk)
        decision = request.data.get('decision')
        if decision not in ('valide', 'rejete'):
            return Response({'error': "decision doit valoir 'valide' ou 'rejete'"}, status=status.HTTP_400_BAD_REQUEST)
        visit.review_status = decision
        visit.review_note = (request.data.get('note') or '')[:255]
        visit.reviewed_by = request.user
        visit.reviewed_at = timezone.now()
        Visit.objects.filter(pk=visit.pk).update(review_status=decision, review_note=visit.review_note,
                                                 reviewed_by=request.user, reviewed_at=visit.reviewed_at)
        return Response(VisitSerializer(visit, context={'request': request}).data)
