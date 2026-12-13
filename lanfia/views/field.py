"""Ciblage (segments), white space, tournées terrain et LanfiaScore."""
import csv

from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView

from api.scoping import is_super_user, team_users

from ..models import AuditLog, LanfiaScore, Route, RouteStop, Segment, TrackedProduct
from ..serializers import LanfiaScoreSerializer, PosMiniSerializer, RouteSerializer, SegmentSerializer
from ..services import scoring, targeting
from .common import csv_list, outlets_for

EXPORT_FIELDS = ['merchant_id', 'name', 'owner', 'phone', 'commune', 'quartier', 'type', 'latitude', 'longitude',
                 'score_global', 'potentiel', 'last_verified_at']


def export_csv(request, queryset, filename):
    AuditLog.objects.create(user=request.user, action='export', model='PointOfSale', object_id='*',
                            object_label=filename, changes={'rows': queryset.count()})
    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    response.write('﻿')
    writer = csv.writer(response, delimiter=';')
    writer.writerow(EXPORT_FIELDS + ['lanfia_score'])
    for pos in queryset.select_related('lanfia_score'):
        score = getattr(getattr(pos, 'lanfia_score', None), 'score', '')
        writer.writerow([getattr(pos, f) if getattr(pos, f) is not None else '' for f in EXPORT_FIELDS] + [score])
    return response


class SegmentViewSet(viewsets.ModelViewSet):
    serializer_class = SegmentSerializer

    def get_queryset(self):
        qs = Segment.objects.all()
        return qs if is_super_user(self.request.user) else qs.filter(created_by=self.request.user)

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)

    @action(detail=False, methods=['post'])
    def preview(self, request):
        """Prévisualise une sélection sans l'enregistrer : nombre, répartition et 50 premiers PDV."""
        qs = targeting.apply_criteria(outlets_for(request), request.data.get('criteria') or {})
        qs = qs.select_related('lanfia_score').order_by('-score_global')
        by_commune = {}
        for commune in qs.values_list('commune', flat=True):
            by_commune[commune] = by_commune.get(commune, 0) + 1
        return Response({'count': qs.count(), 'by_commune': by_commune,
                         'sample': PosMiniSerializer(qs[:50], many=True).data})

    @action(detail=True, methods=['get'])
    def members(self, request, pk=None):
        qs = targeting.apply_criteria(outlets_for(request), self.get_object().criteria).order_by('-score_global')
        return Response({'count': qs.count(), 'results': PosMiniSerializer(qs[:500], many=True).data})

    @action(detail=True, methods=['get'])
    def export(self, request, pk=None):
        segment = self.get_object()
        qs = targeting.apply_criteria(outlets_for(request), segment.criteria).order_by('commune', 'name')
        return export_csv(request, qs, f"segment_{segment.id}.csv")


class WhiteSpaceView(APIView):
    """GET /white-space/?communes=&brand=&products= : zones à potentiel insuffisamment couvertes."""

    def get(self, request):
        params = request.query_params
        outlets = outlets_for(request).filter(merged_into__isnull=True).exclude(status='suspendu')
        if params.get('communes'):
            outlets = outlets.filter(commune__in=csv_list(params['communes']))
        products = None
        if params.get('products'):
            products = TrackedProduct.objects.filter(id__in=csv_list(params['products']))
        elif params.get('brand'):
            products = TrackedProduct.objects.filter(brand_id=params['brand'])
        return Response(targeting.white_space(outlets, products))


class RouteViewSet(viewsets.ModelViewSet):
    """
    Tournées. Création : {name, agent, date, purpose, point_of_sale_ids[] | segment, start_latitude?, start_longitude?}
    L'ordre de visite est optimisé automatiquement (plus proche voisin + 2-opt).
    """
    serializer_class = RouteSerializer

    def get_queryset(self):
        qs = Route.objects.select_related('agent').prefetch_related('stops__point_of_sale', 'stops__visit')
        if not is_super_user(self.request.user):
            qs = qs.filter(Q(stops__point_of_sale__in=outlets_for(self.request)) | Q(agent=self.request.user))
        params = self.request.query_params
        if params.get('mine') == 'true':
            qs = qs.filter(agent=self.request.user)
        if params.get('date'):
            qs = qs.filter(date=params['date'])
        return qs.distinct()

    @transaction.atomic
    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        scope = outlets_for(request)
        ids = request.data.get('point_of_sale_ids') or []
        segment = serializer.validated_data.get('segment')
        outlets = scope.filter(id__in=ids) if ids else (
            targeting.apply_criteria(scope, segment.criteria) if segment else scope.none())
        outlets = list(outlets[:150])
        if not outlets:
            return Response({'error': 'Aucun point de vente à visiter dans cette tournée.'},
                            status=status.HTTP_400_BAD_REQUEST)
        route = serializer.save(created_by=request.user)
        self._plan(route, outlets)
        return Response(self.get_serializer(route).data, status=status.HTTP_201_CREATED)

    def _plan(self, route, outlets):
        start = None
        if route.start_latitude is not None and route.start_longitude is not None:
            start = ('start', route.start_latitude, route.start_longitude)
        order, legs, total = targeting.optimize_order([(p.id, p.latitude, p.longitude) for p in outlets], start)
        route.stops.all().delete()
        RouteStop.objects.bulk_create([
            RouteStop(route=route, point_of_sale_id=pos_id, order=i + 1, leg_km=legs[i])
            for i, pos_id in enumerate(order)
        ])
        route.distance_km = total
        route.save(update_fields=['distance_km'])

    @action(detail=True, methods=['post'])
    def reoptimize(self, request, pk=None):
        route = self.get_object()
        self._plan(route, [s.point_of_sale for s in route.stops.select_related('point_of_sale')])
        return Response(self.get_serializer(route).data)

    @action(detail=True, methods=['post'])
    def set_status(self, request, pk=None):
        route = self.get_object()
        new_status = request.data.get('status')
        if new_status not in dict(Route.STATUSES):
            return Response({'error': 'Statut inconnu'}, status=status.HTTP_400_BAD_REQUEST)
        route.status = new_status
        route.save(update_fields=['status'])
        return Response(self.get_serializer(route).data)

    @action(detail=False, methods=['get'])
    def agents(self, request):
        users = team_users(request.user).filter(
            Q(mobile_vendor__isnull=False) | Q(activation_missions__isnull=False) | Q(routes__isnull=False)).distinct()
        return Response([{'id': u.id, 'name': u.get_full_name() or u.username} for u in users])


class ScoreViewSet(viewsets.ReadOnlyModelViewSet):
    """LanfiaScore des PDV du périmètre ; POST /scores/recompute/ pour recalculer."""
    serializer_class = LanfiaScoreSerializer

    def get_queryset(self):
        qs = LanfiaScore.objects.filter(point_of_sale__in=outlets_for(self.request)).select_related('point_of_sale')
        if self.request.query_params.get('grade'):
            qs = qs.filter(grade=self.request.query_params['grade'])
        return qs

    @action(detail=False, methods=['post'])
    def recompute(self, request):
        results = scoring.recompute_all(outlets_for(request).filter(merged_into__isnull=True))
        grades = {}
        for r in results:
            grades[r.grade] = grades.get(r.grade, 0) + 1
        return Response({'computed': len(results), 'grades': grades})

    @action(detail=False, methods=['get'], url_path='by-pos/(?P<pos_id>[0-9]+)')
    def by_pos(self, request, pos_id=None):
        pos = get_object_or_404(outlets_for(request), pk=pos_id)
        return Response(LanfiaScoreSerializer(scoring.compute(pos)).data)
