"""Clients, mandats (Proof of Value), marques et produits suivis, contrôles et rapport de disponibilité."""
import os
from datetime import date

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import Q
from django.utils import timezone
from rest_framework import serializers as drf_serializers, status, viewsets
from rest_framework.parsers import MultiPartParser
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView

from api.scoping import is_super_user, own_brands

from ..models import AvailabilityCheck, Brand, Client, Mandate, TrackedProduct, Visit
from ..serializers import (AvailabilityCheckSerializer, BrandSerializer, ClientSerializer, MandateSerializer,
                           TrackedProductSerializer)
from ..services import availability
from .common import ReadAllWriteSuperUser, csv_list, ensure_outlet_in_scope, outlets_for


def clients_for(user):
    return Client.objects.all() if is_super_user(user) else Client.objects.filter(users=user)


def parse_date(value):
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


class ClientViewSet(viewsets.ModelViewSet):
    serializer_class = ClientSerializer
    permission_classes = [ReadAllWriteSuperUser]

    def get_queryset(self):
        return clients_for(self.request.user).prefetch_related('brands')

    @action(detail=True, methods=['post', 'delete'], parser_classes=[MultiPartParser])
    def logo(self, request, pk=None):
        """Logo de la marque blanche : POST (champ « logo », PNG/JPEG/WebP, 2 Mo max) le remplace, DELETE le retire."""
        client = self.get_object()
        if request.method == 'DELETE':
            if client.brand_logo:
                client.brand_logo.delete(save=True)
            return Response(self.get_serializer(client).data)
        upload = request.FILES.get('logo')
        if not upload:
            return Response({'logo': "Choisissez un fichier image."}, status=status.HTTP_400_BAD_REQUEST)
        if upload.size > 2 * 1024 * 1024:
            return Response({'logo': "Image trop lourde (2 Mo maximum)."}, status=status.HTTP_400_BAD_REQUEST)
        field = drf_serializers.ImageField()
        try:
            field.run_validation(upload)
        except (drf_serializers.ValidationError, DjangoValidationError):
            return Response({'logo': "Le fichier n'est pas une image valide."}, status=status.HTTP_400_BAD_REQUEST)
        ext = os.path.splitext(upload.name)[1].lower()
        if ext not in ('.png', '.jpg', '.jpeg', '.webp'):
            return Response({'logo': "Formats acceptés : PNG, JPEG ou WebP."}, status=status.HTTP_400_BAD_REQUEST)
        if client.brand_logo:
            client.brand_logo.delete(save=False)
        client.brand_logo.save(f'logo-{client.pk}{ext}', upload, save=True)
        return Response(self.get_serializer(client).data)


class MandateViewSet(viewsets.ModelViewSet):
    serializer_class = MandateSerializer
    permission_classes = [ReadAllWriteSuperUser]

    def get_queryset(self):
        qs = Mandate.objects.filter(client__in=clients_for(self.request.user)).select_related('client')
        if self.request.query_params.get('client'):
            qs = qs.filter(client_id=self.request.query_params['client'])
        return qs

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)

    @action(detail=True, methods=['get'])
    def progress(self, request, pk=None):
        """Avancement du mandat sur son périmètre : PDV recensés, visités, contrôlés, qualité."""
        mandate = self.get_object()
        outlets = outlets_for(request).filter(merged_into__isnull=True)
        if mandate.communes:
            outlets = outlets.filter(commune__in=mandate.communes)
        start = mandate.start_date
        end = mandate.end_date or timezone.localdate()
        visits = Visit.objects.filter(point_of_sale__in=outlets, visited_at__date__range=[start, end])
        qualified = outlets.filter(fiche_complete=True, gps_valid=True)
        checks = AvailabilityCheck.objects.filter(Q(mandate=mandate) | Q(point_of_sale__in=outlets,
                                                                         checked_at__date__range=[start, end]))
        days_total = max((end - start).days, 1)
        return Response({
            'recensed': outlets.count(),
            'qualified': qualified.count(),
            'target_pos': mandate.target_pos,
            'target_rate': round(100 * qualified.count() / mandate.target_pos, 1) if mandate.target_pos else None,
            'visited': visits.values('point_of_sale').distinct().count(),
            'visits_with_proof': visits.filter(within_geofence=True).count(),
            'visits': visits.count(),
            'availability_checks': checks.count(),
            'gps_valid_rate': round(100 * outlets.filter(gps_valid=True).count() / outlets.count(), 1) if outlets.exists() else None,
            'elapsed_rate': round(100 * min(max((timezone.localdate() - start).days, 0), days_total) / days_total),
            'branding_eligible': outlets.filter(eligibilite_branding=True).count(),
        })


class BrandViewSet(viewsets.ModelViewSet):
    serializer_class = BrandSerializer
    permission_classes = [ReadAllWriteSuperUser]

    def get_queryset(self):
        # Compte établissement : ses marques et les concurrents anonymes, jamais celles d'un autre client
        visible = own_brands(self.request.user)
        qs = Brand.objects.select_related('client')
        return qs if visible is None else qs.filter(pk__in=visible.values('pk'))


class TrackedProductViewSet(viewsets.ModelViewSet):
    serializer_class = TrackedProductSerializer
    permission_classes = [ReadAllWriteSuperUser]

    def get_queryset(self):
        qs = TrackedProduct.objects.select_related('brand')
        visible = own_brands(self.request.user)
        if visible is not None:
            qs = qs.filter(brand__in=visible)
        params = self.request.query_params
        if params.get('brand'):
            qs = qs.filter(brand_id=params['brand'])
        if params.get('active') != 'all':
            qs = qs.filter(active=True)
        return qs


class AvailabilityCheckViewSet(viewsets.ModelViewSet):
    """
    Contrôles de disponibilité. POST accepte un objet ou une liste (un contrôle par produit d'une visite).
    """
    serializer_class = AvailabilityCheckSerializer
    http_method_names = ['get', 'post', 'delete']

    def get_queryset(self):
        qs = AvailabilityCheck.objects.filter(point_of_sale__in=outlets_for(self.request)).select_related(
            'product__brand', 'point_of_sale')
        visible = own_brands(self.request.user)
        if visible is not None:
            qs = qs.filter(product__brand__in=visible)
        params = self.request.query_params
        for key in ('point_of_sale', 'product', 'visit', 'status'):
            if params.get(key):
                qs = qs.filter(**{key: params[key]})
        return qs[:1000] if self.action == 'list' else qs

    def create(self, request, *args, **kwargs):
        many = isinstance(request.data, list)
        serializer = self.get_serializer(data=request.data, many=many)
        serializer.is_valid(raise_exception=True)
        rows = serializer.validated_data if many else [serializer.validated_data]
        for row in rows:
            ensure_outlet_in_scope(request, row['point_of_sale'])
        serializer.save(agent=request.user)
        return Response(serializer.data, status=status.HTTP_201_CREATED)


class AvailabilityReportView(APIView):
    """
    GET /availability/report/?brand=&client=&products=1,2&communes=COCODY,ABOBO&start=&end=&category=
    Taux de présence, ruptures, couverture, concurrence, tendance et liste d'actions priorisées.
    """

    def get(self, request):
        params = request.query_params
        products = TrackedProduct.objects.filter(active=True).select_related('brand')
        visible = own_brands(request.user)
        if visible is not None:
            products = products.filter(brand__in=visible)
        if params.get('products'):
            products = products.filter(id__in=csv_list(params['products']))
        elif params.get('brand'):
            products = products.filter(brand_id=params['brand'])
        elif params.get('client'):
            products = products.filter(brand__client_id=params['client'])
        else:
            products = products.filter(brand__is_competitor=False)

        outlets = outlets_for(request).filter(merged_into__isnull=True).exclude(status='suspendu')
        if params.get('communes'):
            outlets = outlets.filter(commune__in=csv_list(params['communes']))
        start, end = parse_date(params.get('start')), parse_date(params.get('end'))

        data = availability.summary(products, outlets, start, end)
        category = params.get('category') or next((p.brand.category for p in products if p.brand.category), None)
        data['competition'] = availability.competition(category, outlets, start, visible) if category else []
        data['category'] = category
        data['actions'] = availability.action_list(products, outlets)
        data['products'] = TrackedProductSerializer(products, many=True).data
        return Response(data)
