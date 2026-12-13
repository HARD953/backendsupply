from django.db.models import Count, Avg, Q
from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from . import listings
from .models import PointOfSale, PointOfSalePhoto
from .scoping import points_of_sale_for
from .serializers_points_of_sale import (
    PointOfSaleListSerializer,
    PointOfSaleDetailSerializer,
    PointOfSaleWriteSerializer,
    PhotoSerializer,
)


class PointOfSaleViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated]

    # ─────────────────────────────────────────────────────────────────────
    # Queryset de base
    # ─────────────────────────────────────────────────────────────────────
    def get_queryset(self):
        base_qs = points_of_sale_for(self.request.user)

        qs = (
            base_qs
            .prefetch_related('photos')
            .annotate(photos_count_annotated=Count('photos', distinct=True))
        )
        
        # ── Filtres query string ──────────────────────────────────────────────
        params = self.request.query_params

        commune         = params.get('commune')
        district        = params.get('district')
        region          = params.get('region')
        type_pdv        = params.get('type')
        status_         = params.get('status')
        potentiel       = params.get('potentiel')
        branding        = params.get('branding')
        marque          = params.get('marque_brander')
        nb_concurrents  = params.get('nb_concurrents')
        classe_quartier = params.get('classe_quartier')
        search          = params.get('search')

        if commune:
            qs = qs.filter(commune__iexact=commune)
        if district:
            qs = qs.filter(district__iexact=district)
        if region:
            qs = qs.filter(region__iexact=region)
        if type_pdv:
            qs = qs.filter(type=type_pdv)
        if status_:
            qs = qs.filter(status=status_)
        if potentiel:
            qs = qs.filter(potentiel=potentiel)
        if branding is not None:
            qs = qs.filter(brander=(branding.lower() == 'true'))
        if marque:
            qs = qs.filter(marque_brander__icontains=marque)
        if nb_concurrents:
            qs = qs.filter(nb_concurrents=nb_concurrents)
        if classe_quartier:
            qs = qs.filter(classe_quartier=classe_quartier)
        if search:
            qs = qs.filter(
                Q(name__icontains=search)
                | Q(owner__icontains=search)
                | Q(commune__icontains=search)
                | Q(quartier__icontains=search)
                | Q(address__icontains=search)
                | Q(marque_brander__icontains=search)
                | Q(phone__icontains=search)
            )

        # Filtres de l'écran Distributeurs (nature, opérateur, qualité, dates…), sans effet s'ils sont absents.
        return listings.filter_points(qs, params)

    # ─────────────────────────────────────────────────────────────────────
    # list — ?page= : triée (?sort=) et paginée en base ; sinon liste complète
    # ─────────────────────────────────────────────────────────────────────
    def list(self, request, *args, **kwargs):
        if not listings.wants_page(request.query_params):
            return super().list(request, *args, **kwargs)
        qs = listings.order_points(self.get_queryset(), request.query_params.get('sort'))
        return Response(listings.paginate(
            request.query_params, qs,
            lambda rows: PointOfSaleListSerializer(rows, many=True, context={'request': request}).data))

    # ─────────────────────────────────────────────────────────────────────
    # GET /api/points-of-vente/overview/?district=
    # Indicateurs, compteurs par nature / opérateur et listes de filtres (tout le périmètre)
    # ─────────────────────────────────────────────────────────────────────
    @action(detail=False, methods=['get'], url_path='overview')
    def overview(self, request):
        district = (request.query_params.get('district') or '').strip()
        scope = listings.filter_kind(points_of_sale_for(request.user), request.query_params.get('kind'))
        return Response(listings.points_overview(scope, district))

    # ─────────────────────────────────────────────────────────────────────
    # GET /api/points-of-vente/map/?…mêmes filtres que la liste…
    # Points géolocalisés seulement (vue carte), 5 000 au plus
    # ─────────────────────────────────────────────────────────────────────
    MAP_LIMIT = 5000

    @action(detail=False, methods=['get'], url_path='map')
    def map_points(self, request):
        qs = self.get_queryset()
        matching = qs.count()
        points = listings.order_points(listings.geolocated(qs), request.query_params.get('sort'))[:self.MAP_LIMIT]
        data = PointOfSaleListSerializer(points, many=True, context={'request': request}).data
        return Response({'count': matching, 'geolocated': len(data), 'results': data})
    # ─────────────────────────────────────────────────────────────────────
    # Choix du serializer
    # ─────────────────────────────────────────────────────────────────────
    def get_serializer_class(self):
        if self.action in ('create', 'update', 'partial_update'):
            return PointOfSaleWriteSerializer
        if self.action == 'retrieve':
            return PointOfSaleDetailSerializer
        return PointOfSaleListSerializer

    # ─────────────────────────────────────────────────────────────────────
    # retrieve — détail avec photos[]
    # ─────────────────────────────────────────────────────────────────────
    def retrieve(self, request, *args, **kwargs):
        instance   = self.get_object()
        serializer = PointOfSaleDetailSerializer(instance, context={'request': request})
        return Response(serializer.data)

    # ─────────────────────────────────────────────────────────────────────
    # create — retourne le détail complet
    # ─────────────────────────────────────────────────────────────────────
    def create(self, request, *args, **kwargs):
        write_ser = PointOfSaleWriteSerializer(data=request.data, context={'request': request})
        write_ser.is_valid(raise_exception=True)
        instance  = write_ser.save()
        read_ser  = PointOfSaleDetailSerializer(instance, context={'request': request})
        return Response(read_ser.data, status=status.HTTP_201_CREATED)

    # ─────────────────────────────────────────────────────────────────────
    # partial_update — retourne le détail complet
    # ─────────────────────────────────────────────────────────────────────
    def partial_update(self, request, *args, **kwargs):
        instance  = self.get_object()
        write_ser = PointOfSaleWriteSerializer(
            instance, data=request.data, partial=True, context={'request': request}
        )
        write_ser.is_valid(raise_exception=True)
        updated  = write_ser.save()
        read_ser = PointOfSaleDetailSerializer(updated, context={'request': request})
        return Response(read_ser.data)

    # ─────────────────────────────────────────────────────────────────────
    # GET /api/points-vente/filter-options/
    # ─────────────────────────────────────────────────────────────────────
    @action(detail=False, methods=['get'], url_path='filter-options')
    def filter_options(self, request):
        # order_by() vide : sinon le tri par défaut du modèle empêche le dédoublonnage de distinct()
        qs = points_of_sale_for(request.user).order_by()

        communes  = sorted(qs.exclude(commune='').values_list('commune',  flat=True).distinct())
        districts = sorted(qs.exclude(district='').values_list('district', flat=True).distinct())
        regions   = sorted(qs.exclude(region='').values_list('region',   flat=True).distinct())
        marques   = sorted(
            qs.filter(brander=True)
              .exclude(marque_brander='').exclude(marque_brander__isnull=True)
              .values_list('marque_brander', flat=True).distinct()
        )

        type_map     = dict(PointOfSale.TYPE_CHOICES)
        types_in_db  = qs.values_list('type', flat=True).distinct()
        types        = [{'value': t, 'label': type_map.get(t, t)} for t in sorted(types_in_db) if t]

        # Potentiels dans l'ordre logique métier
        potentiel_order  = ['standard', 'developpement', 'fort_potentiel', 'premium']
        potentiel_map    = dict(PointOfSale.POTENTIEL_CHOICES)
        potentiels_in_db = set(qs.values_list('potentiel', flat=True).distinct())
        potentiels       = [
            {'value': p, 'label': potentiel_map.get(p, p)}
            for p in potentiel_order if p in potentiels_in_db
        ]

        # Nouveaux filtres terrain
        conc_map    = dict(PointOfSale.NB_CONCURRENTS_CHOICES)
        conc_in_db  = qs.values_list('nb_concurrents', flat=True).distinct()
        concurrents = [{'value': c, 'label': conc_map.get(c, c)} for c in conc_in_db if c]

        classe_map    = dict(PointOfSale.CLASSE_QUARTIER_CHOICES)
        classe_in_db  = qs.values_list('classe_quartier', flat=True).distinct()
        classes       = [{'value': c, 'label': classe_map.get(c, c)} for c in classe_in_db if c]

        return Response({
            'communes':        list(communes),
            'districts':       list(districts),
            'regions':         list(regions),
            'marques':         list(marques),
            'types':           types,
            'potentiels':      potentiels,
            'nb_concurrents':  concurrents,
            'classes_quartier':classes,
        })

    # ─────────────────────────────────────────────────────────────────────
    # GET /api/points-vente/agents-performance/
    # ─────────────────────────────────────────────────────────────────────
    @action(detail=False, methods=['get'], url_path='agents-performance')
    def agents_performance(self, request):
        qs = (
            PointOfSale.objects
            .filter(user=request.user)
            .exclude(agent_name__isnull=True)
            .exclude(agent_name='')
            .values('agent_name')
            .annotate(
                total=Count('id'),
                gps_ok=Count('id', filter=Q(gps_valid=True)),
                fiche_ok=Count('id', filter=Q(fiche_complete=True)),
                photo_total=Count('photos', distinct=True),
            )
            .order_by('-total')
        )

        result = []
        for row in qs:
            total = row['total']
            result.append({
                'agent':         row['agent_name'],
                'agent_name':    row['agent_name'],
                'total':         total,
                'gps_rate':      round((row['gps_ok']   / total) * 100, 1) if total else 0,
                'complete_rate': round((row['fiche_ok']  / total) * 100, 1) if total else 0,
                'photo_avg':     round(row['photo_total'] / total, 1)       if total else 0,
            })

        return Response(result)

    # ─────────────────────────────────────────────────────────────────────
    # POST /api/points-vente/{id}/photos/
    # ─────────────────────────────────────────────────────────────────────
    @action(detail=True, methods=['post'], url_path='photos')
    def add_photos(self, request, pk=None):
        point = self.get_object()
        files = request.FILES.getlist('images')

        if not files:
            return Response(
                {'detail': 'Aucune image. Utilisez le champ "images".'},
                status=status.HTTP_400_BAD_REQUEST
            )

        photo_type    = request.data.get('type', 'facade')
        caption       = request.data.get('caption', '')
        current_count = point.photos.count()

        created = []
        for i, file in enumerate(files):
            photo = PointOfSalePhoto.objects.create(
                point_of_sale=point,
                image=file,
                type=photo_type,
                caption=caption,
                order=current_count + i,
            )
            created.append(photo)

        serializer = PhotoSerializer(created, many=True, context={'request': request})
        return Response(serializer.data, status=status.HTTP_201_CREATED)

    # ─────────────────────────────────────────────────────────────────────
    # DELETE /api/points-vente/{id}/photos/{photo_id}/
    # ─────────────────────────────────────────────────────────────────────
    @action(detail=True, methods=['delete'], url_path='photos/(?P<photo_id>[0-9]+)')
    def delete_photo(self, request, pk=None, photo_id=None):
        point = self.get_object()
        try:
            photo = point.photos.get(pk=photo_id)
            if photo.image:
                photo.image.delete(save=False)
            if photo.thumbnail:
                photo.thumbnail.delete(save=False)
            photo.delete()
            return Response(status=status.HTTP_204_NO_CONTENT)
        except PointOfSalePhoto.DoesNotExist:
            return Response({'detail': 'Photo introuvable.'}, status=status.HTTP_404_NOT_FOUND)

    # ─────────────────────────────────────────────────────────────────────
    # GET /api/points-vente/stats/
    # KPIs globaux pour la vue Direction du dashboard
    # ─────────────────────────────────────────────────────────────────────
    @action(detail=False, methods=['get'], url_path='stats')
    def stats(self, request):
        qs    = PointOfSale.objects.filter(user=request.user)
        total = qs.count()

        if total == 0:
            return Response({
                'total': 0, 'brandes': 0, 'non_brandes': 0, 'actifs': 0,
                'premium': 0, 'eligibles_branding': 0, 'gps_valides': 0,
                'score_moyen': 0, 'score_a_moyen': 0,
                'score_d_moyen': 0, 'score_e_moyen': 0,
                'par_classe_quartier': {},
                'par_nb_concurrents': {},
            })

        agg = qs.aggregate(
            brandes=Count('id', filter=Q(brander=True)),
            actifs=Count('id', filter=Q(status='actif')),
            premium=Count('id', filter=Q(score_global__gte=80)),
            eligibles_branding=Count('id', filter=Q(eligibilite_branding=True)),
            gps_valides=Count('id', filter=Q(gps_valid=True)),
            score_moyen=Avg('score_global'),
            score_a_moyen=Avg('score_a'),
            score_d_moyen=Avg('score_d'),
            score_e_moyen=Avg('score_e'),
        )

        # Répartition par classe de quartier
        par_classe = {
            row['classe_quartier']: row['count']
            for row in qs.values('classe_quartier').annotate(count=Count('id'))
        }

        # Répartition par pression concurrentielle
        par_conc = {
            row['nb_concurrents']: row['count']
            for row in qs.values('nb_concurrents').annotate(count=Count('id'))
        }

        return Response({
            'total':              total,
            'brandes':            agg['brandes'],
            'non_brandes':        total - agg['brandes'],
            'actifs':             agg['actifs'],
            'premium':            agg['premium'],
            'eligibles_branding': agg['eligibles_branding'],
            'gps_valides':        agg['gps_valides'],
            'score_moyen':        round(agg['score_moyen']   or 0, 1),
            'score_a_moyen':      round(agg['score_a_moyen'] or 0, 1),
            'score_d_moyen':      round(agg['score_d_moyen'] or 0, 1),
            'score_e_moyen':      round(agg['score_e_moyen'] or 0, 1),
            'par_classe_quartier':par_classe,
            'par_nb_concurrents': par_conc,
        })
