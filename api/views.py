from rest_framework import generics, permissions
from rest_framework.views import APIView
from rest_framework.response import Response
from .models import (
    Category, Supplier, PointOfSale, Permission, Role, UserProfile,
    Product, ProductVariant, StockMovement, Order, OrderItem, Dispute, 
    Token, TokenTransaction, Notification,ProductFormat, SalePOS, PortefeuillePOS
)
from .serializers import (
    CategorySerializer, SupplierSerializer, PointOfSaleSerializer,
    PermissionSerializer, RoleSerializer, UserProfileSerializer,
    ProductSerializer, ProductVariantSerializer, StockMovementSerializer, 
    OrderSerializer, OrderItemSerializer, DisputeSerializer, 
    TokenSerializer, TokenTransactionSerializer,
    NotificationSerializer, DashboardSerializer, StockOverviewSerializer,
    ProductFormatSerializer,PointOfSaleSerializerCreate,SaleSerializerPOS,PortefeuillePOS,PortefeuillePOSSerializer
)
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework.filters import SearchFilter, OrderingFilter
from django.db.models import Count, Sum, Q, F
from django.db.models.functions import Coalesce
from datetime import datetime, timedelta
from django.utils import timezone
from decimal import Decimal
from rest_framework import serializers

from rest_framework.exceptions import PermissionDenied

from . import listings
from .scoping import can_supervise, current_vendor, establishments_of, is_super_user, points_of_sale_for, stock_points_of_sale_for



#SaleViewSet

# Views existantes (inchangées sauf indication)
class CategoryListCreateView(generics.ListCreateAPIView):
    queryset = Category.objects.all()
    serializer_class = CategorySerializer
    permission_classes = [permissions.IsAuthenticated]
    filter_backends = [SearchFilter]
    search_fields = ['name']

class CategoryDetailView(generics.RetrieveUpdateDestroyAPIView):
    queryset = Category.objects.all()
    serializer_class = CategorySerializer
    permission_classes = [permissions.IsAuthenticated]


# Views existantes (inchangées sauf indication)
class OrderItemListCreateView(generics.ListCreateAPIView):
    queryset = OrderItem.objects.all()
    serializer_class = OrderItemSerializer
    permission_classes = [permissions.IsAuthenticated]

class OrderItemDetailView(generics.RetrieveUpdateDestroyAPIView):
    queryset = OrderItem.objects.all()
    serializer_class = OrderItemSerializer
    permission_classes = [permissions.IsAuthenticated]


# Views existantes (inchangées sauf indication)
class ProductFormatListCreateView(generics.ListCreateAPIView):
    queryset = ProductFormat.objects.all()
    serializer_class = ProductFormatSerializer
    permission_classes = [permissions.IsAuthenticated]
    filter_backends = [SearchFilter]
    search_fields = ['name']

class ProductFormatDetailView(generics.RetrieveUpdateDestroyAPIView):
    queryset = ProductFormat.objects.all()
    serializer_class = ProductFormatSerializer
    permission_classes = [permissions.IsAuthenticated]

class SupplierListCreateView(generics.ListCreateAPIView):
    queryset = Supplier.objects.all()
    serializer_class = SupplierSerializer
    permission_classes = [permissions.IsAuthenticated]
    filter_backends = [SearchFilter]
    search_fields = ['name', 'email']

class SupplierDetailView(generics.RetrieveUpdateDestroyAPIView):
    queryset = Supplier.objects.all() 
    serializer_class = SupplierSerializer
    permission_classes = [permissions.IsAuthenticated]

class PointOfSaleListCreateView(generics.ListCreateAPIView):
    serializer_class = PointOfSaleSerializerCreate
    permission_classes = [permissions.IsAuthenticated]
    filter_backends = [DjangoFilterBackend, SearchFilter]
    filterset_fields = ['type', 'status', 'district', 'region', 'commune']
    search_fields = ['name', 'owner', 'email']

    def get_queryset(self):
        return points_of_sale_for(self.request.user)


class PointOfSaleDetailView(generics.RetrieveUpdateDestroyAPIView):
    serializer_class = PointOfSaleSerializerCreate
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return points_of_sale_for(self.request.user)

class PermissionListView(generics.ListAPIView):
    queryset = Permission.objects.all()
    serializer_class = PermissionSerializer
    permission_classes = [permissions.IsAuthenticated]

class PermissionDetailView(generics.RetrieveAPIView):
    queryset = Permission.objects.all()
    serializer_class = PermissionSerializer
    permission_classes = [permissions.IsAuthenticated]

class RoleListCreateView(generics.ListCreateAPIView):
    queryset = Role.objects.all()
    serializer_class = RoleSerializer
    permission_classes = [permissions.IsAuthenticated]
    filter_backends = [SearchFilter]
    search_fields = ['name']

class RoleDetailView(generics.RetrieveUpdateDestroyAPIView):
    queryset = Role.objects.all()
    serializer_class = RoleSerializer
    permission_classes = [permissions.IsAuthenticated]

from rest_framework import viewsets, status, permissions
from rest_framework.decorators import action
from rest_framework.response import Response
from django.contrib.auth.models import User
from .models import UserProfile
from .serializers import UserProfileSerializer

# class UserProfileViewSet(viewsets.ModelViewSet):
#     queryset = UserProfile.objects.all().select_related('user', 'role', 'owner')
#     serializer_class = UserProfileSerializer
#     permission_classes = [permissions.IsAuthenticated]

#     def get_queryset(self):
#         user = self.request.user
#         if user.is_superuser:
#             return self.queryset.all()
#         return self.queryset.filter(owner=user)

#     def create(self, request, *args, **kwargs):
#         """
#         Surcharge pour mieux capturer les erreurs
#         """
#         print("=== DEBUG DONNÉES RECUES ===")
#         print("Content-Type:", request.content_type)
#         print("Data:", request.data)
#         print("POST:", request.POST)
#         print("FILES:", request.FILES)
#         print("============================")
        
#         # NE PAS accéder à request.body après avoir lu request.data
#         # print("Body:", request.body)  # ← SUPPRIMER CETTE LIGNE
        
#         serializer = self.get_serializer(data=request.data)
        
#         try:
#             serializer.is_valid(raise_exception=True)
#             self.perform_create(serializer)
#             return Response(serializer.data, status=status.HTTP_201_CREATED)
            
#         except Exception as e:
#             print("Erreur détaillée:", str(e))
#             print("Erreurs de validation:", serializer.errors)
#             return Response(
#                 {"detail": str(e), "errors": serializer.errors},
#                 status=status.HTTP_400_BAD_REQUEST
#             )

#     def get_serializer_context(self):
#         context = super().get_serializer_context()
#         context['request'] = self.request
#         return context
        
# class UserProfileDetailView(generics.RetrieveUpdateDestroyAPIView):
#     serializer_class = UserProfileSerializer
#     permission_classes = [permissions.IsAuthenticated]

#     def get_queryset(self):
#         user_profile = self.request.user.profile
#         return UserProfile.objects.filter(
#             points_of_sale__in=user_profile.points_of_sale.all(),
#             establishment_name=user_profile.establishment_name
#         ).select_related(
#             'user', 'role'
#         ).prefetch_related(
#             'points_of_sale'
#         )

#     def perform_update(self, serializer):
#         # On empêche la modification de l'établissement
#         if 'establishment_name' in serializer.validated_data:
#             serializer.validated_data.pop('establishment_name')
            
#         instance = serializer.save()
        
#         # Mise à jour automatique du POS principal si nécessaire
#         if (instance.points_of_sale.count() == 1 and 
#             instance.establishment_name and 
#             instance.establishment_name != instance.points_of_sale.first().name):
#             pos = instance.points_of_sale.first()
#             pos.name = instance.establishment_name
#             pos.phone = instance.establishment_phone
#             pos.email = instance.establishment_email
#             pos.address = instance.establishment_address
#             pos.type = instance.establishment_type
#             pos.save()


class UserProfileViewSet(viewsets.ModelViewSet):
    queryset = UserProfile.objects.all().select_related('user', 'role', 'owner')
    serializer_class = UserProfileSerializer
    permission_classes = [permissions.IsAuthenticated]
 
    def get_queryset(self):
        user = self.request.user
        if user.is_superuser:
            return self.queryset.all()
        # ⚠️ FIX : filtrer par owner seulement (pas par points_of_sale qui peut être vide)
        return self.queryset.filter(owner=user)
 
    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        try:
            serializer.is_valid(raise_exception=True)
            self.perform_create(serializer)
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        except serializers.ValidationError as e:
            return Response(
                {"detail": "Données invalides.", "errors": e.detail},
                status=status.HTTP_400_BAD_REQUEST
            )
        except Exception as e:
            return Response(
                {"detail": str(e)},
                status=status.HTTP_400_BAD_REQUEST
            )
 
    def update(self, request, *args, **kwargs):
        """
        ⚠️ FIX : partial=True par défaut pour les PUT aussi,
        pour éviter que des champs manquants causent des erreurs.
        """
        kwargs['partial'] = True
        return super().update(request, *args, **kwargs)
 
    def get_serializer_context(self):
        context = super().get_serializer_context()
        context['request'] = self.request
        return context
 
 
class UserProfileDetailView(generics.RetrieveUpdateDestroyAPIView):
    serializer_class = UserProfileSerializer
    permission_classes = [permissions.IsAuthenticated]
 
    def get_queryset(self):
        user = self.request.user
        if user.is_superuser:
            return UserProfile.objects.all().select_related('user', 'role').prefetch_related('points_of_sale')
 
        # ⚠️ FIX : filtre simplifié, plus fiable
        return UserProfile.objects.filter(
            owner=user
        ).select_related('user', 'role').prefetch_related('points_of_sale')
 
    def update(self, request, *args, **kwargs):
        # ⚠️ FIX : toujours partial pour éviter les erreurs de champs requis manquants
        kwargs['partial'] = True
        return super().update(request, *args, **kwargs)
 
    def perform_update(self, serializer):
        # Empêcher la modification du nom d'établissement via ce endpoint
        validated = serializer.validated_data
        validated.pop('establishment_name', None)
 
        instance = serializer.save()
 
        # Mise à jour du POS principal si l'utilisateur n'en a qu'un
        if (
            instance.points_of_sale.count() == 1
            and instance.establishment_name
        ):
            pos = instance.points_of_sale.first()
            if pos.name != instance.establishment_name:
                pos.name = instance.establishment_name
                pos.phone = instance.establishment_phone or pos.phone
                pos.email = instance.establishment_email or pos.email
                pos.address = instance.establishment_address or pos.address
                pos.type = instance.establishment_type or pos.type
                pos.save()

class ProductListCreateView(generics.ListCreateAPIView):
    serializer_class = ProductSerializer
    permission_classes = [permissions.IsAuthenticated]
    filter_backends = [DjangoFilterBackend, SearchFilter]
    filterset_fields = ['category', 'status']
    search_fields = ['name', 'sku']

    def get_queryset(self):
        user_pos = stock_points_of_sale_for(self.request.user)
        return Product.objects.filter(
            point_of_sale__in=user_pos
        ).select_related('category', 'supplier', 'point_of_sale')

    def perform_create(self, serializer):
        # Get the PointOfSale instance directly from validated_data
        point_of_sale = serializer.validated_data.get('point_of_sale')
        # Les produits se créent chez le distributeur principal ; secondaires, boutiques et pushcarts
        # les reçoivent par transfert ou commande.
        if point_of_sale is not None and point_of_sale.nature != 'distributeur_principal':
            raise serializers.ValidationError(
                {"point_of_sale": "Les produits se créent uniquement chez un distributeur principal."})
        if point_of_sale:
            user_pos_ids = list(stock_points_of_sale_for(self.request.user).values_list('id', flat=True))
            if point_of_sale.id not in user_pos_ids:
                raise serializers.ValidationError(
                    {"point_of_sale": "Vous n'avez pas accès à ce point de vente"}
                )
        serializer.save()

class ProductDetailView(generics.RetrieveUpdateDestroyAPIView):
    serializer_class = ProductSerializer
    permission_classes = [permissions.IsAuthenticated]
    lookup_field = 'id'

    def get_queryset(self):
        # Récupérer les POS de l'utilisateur connecté
        user_pos = stock_points_of_sale_for(self.request.user)
        return Product.objects.filter(
            point_of_sale__in=user_pos
        ).select_related('category', 'supplier', 'point_of_sale')

    def perform_update(self, serializer):
        # Vérifier que le nouveau POS fait partie de ceux de l'utilisateur
        point_of_sale_id = serializer.validated_data.get('point_of_sale', {}).get('id')
        if point_of_sale_id:
            user_pos_ids = [str(i) for i in stock_points_of_sale_for(self.request.user).values_list('id', flat=True)]
            if str(point_of_sale_id) not in user_pos_ids:
                raise serializers.ValidationError(
                    {"point_of_sale": "Vous n'avez pas accès à ce point de vente"}
                )
        serializer.save()

# Views
from rest_framework import generics, permissions
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework.filters import SearchFilter, OrderingFilter


class StockMovementListCreateView(generics.ListCreateAPIView):
    serializer_class = StockMovementSerializer
    permission_classes = [permissions.IsAuthenticated]
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = {
        'product_variant': ['exact'],
        'type': ['exact'],
        'date': ['gte', 'lte', 'exact'],
    }
    search_fields = ['reason', 'product_variant__product__name']
    ordering_fields = ['date', 'created_at']
    ordering = ['-date']

    def get_queryset(self):
        # Récupérer les POS de l'utilisateur connecté
        user_pos = stock_points_of_sale_for(self.request.user)
        return StockMovement.objects.filter(
            product_variant__product__point_of_sale__in=user_pos
        ).select_related('product_variant__product', 'user').order_by('-date')

    def list(self, request, *args, **kwargs):
        # ?page= : historique paginé (écran Stock) ; sinon liste complète.
        if not listings.wants_page(request.query_params):
            return super().list(request, *args, **kwargs)
        qs = self.filter_queryset(self.get_queryset()).order_by('-date', '-id')
        return Response(listings.paginate(request.query_params, qs, lambda rows: self.get_serializer(rows, many=True).data))

    def get_serializer(self, *args, **kwargs):
        # Filtrer les ProductVariant disponibles pour l'utilisateur
        serializer = super().get_serializer(*args, **kwargs)
        if hasattr(serializer, 'fields') and 'product_variant_id' in serializer.fields:
            user_pos = stock_points_of_sale_for(self.request.user)
            serializer.fields['product_variant_id'].queryset = ProductVariant.objects.filter(
                product__point_of_sale__in=user_pos
            )
        return serializer

    def perform_create(self, serializer):
        # Vérifier que le produit fait partie d'un POS accessible
        product_variant = serializer.validated_data.get('product_variant')
        user_pos_ids = [str(i) for i in stock_points_of_sale_for(self.request.user).values_list('id', flat=True)]
        
        if str(product_variant.product.point_of_sale.id) not in user_pos_ids:
            raise serializers.ValidationError(
                {"product_variant": "Vous n'avez pas accès à ce produit"}
            )
        
        serializer.save(user=self.request.user)

class StockMovementDetailView(generics.RetrieveUpdateDestroyAPIView):
    serializer_class = StockMovementSerializer
    permission_classes = [permissions.IsAuthenticated]
    lookup_field = 'id'

    def get_queryset(self):
        # Récupérer les POS de l'utilisateur connecté
        user_pos = stock_points_of_sale_for(self.request.user)
        return StockMovement.objects.filter(
            product_variant__product__point_of_sale__in=user_pos
        ).select_related('product_variant__product', 'user')

    def perform_update(self, serializer):
        # Vérifier que le nouveau produit fait partie d'un POS accessible
        product_variant = serializer.validated_data.get('product_variant')
        if product_variant:
            user_pos_ids = [str(i) for i in stock_points_of_sale_for(self.request.user).values_list('id', flat=True)]
            if str(product_variant.product.point_of_sale.id) not in user_pos_ids:
                raise serializers.ValidationError(
                    {"product_variant": "Vous n'avez pas accès à ce produit"}
                )
        serializer.save(user=self.request.user)

class ProductVariantListCreateView(generics.ListCreateAPIView):
    serializer_class = ProductVariantSerializer
    permission_classes = [permissions.IsAuthenticated]
    filter_backends = [DjangoFilterBackend, SearchFilter]
    filterset_fields = ['format']
    search_fields = ['barcode']

    def get_queryset(self):
        return ProductVariant.objects.filter(
            product__point_of_sale__in=stock_points_of_sale_for(self.request.user)
        ).select_related('product', 'format')

    def perform_create(self, serializer):
        # Vérifier que le produit parent fait partie d'un POS accessible
        product = serializer.validated_data.get('product')
        user_pos_ids = [str(i) for i in stock_points_of_sale_for(self.request.user).values_list('id', flat=True)]
        
        if str(product.point_of_sale.id) not in user_pos_ids:
            raise serializers.ValidationError(
                {"product": "Vous n'avez pas accès à ce produit"}
            )
        if product.point_of_sale.nature != 'distributeur_principal':
            raise serializers.ValidationError(
                {"product": "Les produits et leurs formats se créent uniquement chez un distributeur principal."})
        
        serializer.save()

class ProductVariantDetailView(generics.RetrieveUpdateDestroyAPIView):
    serializer_class = ProductVariantSerializer
    permission_classes = [permissions.IsAuthenticated]
    lookup_field = 'id'

    def get_queryset(self):
        # Récupérer les POS de l'utilisateur connecté
        user_pos = stock_points_of_sale_for(self.request.user)
        return ProductVariant.objects.filter(
            product__point_of_sale__in=user_pos
        ).select_related('product', 'format')

    def perform_update(self, serializer):
        # Vérifier que le nouveau produit parent fait partie d'un POS accessible
        product = serializer.validated_data.get('product')
        if product:
            user_pos_ids = [str(i) for i in stock_points_of_sale_for(self.request.user).values_list('id', flat=True)]
            if str(product.point_of_sale.id) not in user_pos_ids:
                raise serializers.ValidationError(
                    {"product": "Vous n'avez pas accès à ce produit"}
                )
        serializer.save()

class OrderListCreateView(generics.ListCreateAPIView):
    serializer_class = OrderSerializer
    permission_classes = [permissions.IsAuthenticated]
    filter_backends = [DjangoFilterBackend, SearchFilter]
    filterset_fields = ['status', 'priority']
    search_fields = ['customer_name', 'customer_email']

    def get_queryset(self):
        from lanfia.services.orders import orders_visible_to
        return orders_visible_to(self.request.user).select_related('point_of_sale', 'buyer_pos').prefetch_related('items', 'vendor_activities__vendor')

    def create(self, request, *args, **kwargs):
        # Les commandes passent par POST /orders/place/ (acheteur, fournisseur, réservation du stock)
        return Response({'detail': "Utilisez « Passer une commande » (POST /api/orders/place/)."},
                        status=status.HTTP_405_METHOD_NOT_ALLOWED)

    def list(self, request, *args, **kwargs):
        # ?page= : filtrée, triée et paginée en base (écran Commandes) ; sinon liste complète (applications).
        if not listings.wants_page(request.query_params):
            return super().list(request, *args, **kwargs)
        qs = listings.filter_orders(self.get_queryset(), request.query_params)
        qs = qs.prefetch_related('items__product_variant__product', 'items__product_variant__format')
        return Response(listings.paginate(request.query_params, qs, lambda rows: self.get_serializer(rows, many=True).data))


class OrderOverviewView(APIView):
    """GET /orders/overview/ : indicateurs du module Commandes (toutes les commandes du périmètre)."""
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        from collections import Counter
        from lanfia.services.orders import housekeeping, orders_visible_to
        housekeeping()  # expire les commandes non confirmées et passe les commandes programmées (au plus toutes les 10 min)
        qs = orders_visible_to(request.user)
        data = listings.orders_overview(qs)
        month = timezone.localdate().replace(day=1)
        data['to_approve'] = qs.filter(approval_status='a_valider').count()
        data['backorders'] = qs.filter(items__quantity_backorder__gt=0).exclude(status='cancelled').distinct().count()
        data['cancel_reasons'] = [{'reason': r, 'count': n} for r, n in Counter(
            qs.filter(status='cancelled', updated_at__date__gte=month).exclude(cancel_reason='')
            .values_list('cancel_reason', flat=True)).most_common(8)]
        return Response(data)

    def perform_create(self, serializer):
        # Récupérer le profil de l'utilisateur connecté comme customer
        user_profile = self.request.user.profile  # ← Ajouter .profile ici
        
        # Récupérer le point de vente depuis les données validées
        point_of_sale = serializer.validated_data.get('point_of_sale')
        
        # Si point_of_sale est fourni (cas où vous voulez le surcharger)
        if point_of_sale:
            # Vérifier que l'utilisateur a accès à ce POS
            if not self.request.user.profile.points_of_sale.filter(id=point_of_sale.id).exists():
                raise serializers.ValidationError(
                    {"point_of_sale": "Vous n'avez pas accès à ce point de vente"}
                )
        else:
            # Sinon, déterminer le POS automatiquement à partir des articles
            items_data = serializer.validated_data.get('items', [])
            if items_data:
                first_item = items_data[0]
                point_of_sale = first_item['product_variant'].product.point_of_sale
                serializer.validated_data['point_of_sale'] = point_of_sale
        
        # Sauvegarder avec le customer = profil de l'utilisateur connecté
        serializer.save(customer=user_profile)

class OrderDetailView(generics.RetrieveUpdateDestroyAPIView):
    serializer_class = OrderSerializer
    permission_classes = [permissions.IsAuthenticated]
    lookup_field = 'id'

    def get_queryset(self):
        from lanfia.services.orders import orders_visible_to
        return orders_visible_to(self.request.user).select_related('point_of_sale', 'buyer_pos')

    def update(self, request, *args, **kwargs):
        # Statut : POST /orders/<id>/status/ (effets sur le stock) ; le contenu d'une commande n'est plus modifié
        return Response({'detail': "Changez le statut via POST /api/orders/<id>/status/."},
                        status=status.HTTP_405_METHOD_NOT_ALLOWED)

    def perform_destroy(self, instance):
        if instance.status not in ('pending', 'cancelled'):
            raise serializers.ValidationError({'status': "Seule une commande en attente ou annulée peut être supprimée."})
        instance.delete()

    def perform_update(self, serializer):
        point_of_sale = serializer.validated_data.get('point_of_sale')
        
        if point_of_sale:
            # Vérifier directement si l'utilisateur a accès à ce POS
            if hasattr(point_of_sale, 'id'):
                point_of_sale_id = point_of_sale.id
            else:
                point_of_sale_id = point_of_sale
            
            has_access = self.request.user.profile.points_of_sale.filter(id=point_of_sale_id).exists()
            
            if not has_access:
                raise serializers.ValidationError(
                    {"point_of_sale": "Vous n'avez pas accès à ce point de vente"}
                )
        
        serializer.save()

def disputes_for(user):
    """Litiges visibles : tous pour l'équipe LanfiaLink, sinon ceux de ses commandes (vendeur ou acheteur) ou déposés par lui."""
    qs = Dispute.objects.select_related('order', 'complainant')
    if is_super_user(user):
        return qs
    mine = points_of_sale_for(user, market=False)
    return qs.filter(Q(complainant=user) | Q(order__point_of_sale__in=mine) | Q(order__buyer_pos__in=mine)).distinct()


class DisputeListCreateView(generics.ListCreateAPIView):
    def get_queryset(self):
        return disputes_for(self.request.user)

    serializer_class = DisputeSerializer
    permission_classes = [permissions.IsAuthenticated]
    filter_backends = [DjangoFilterBackend, SearchFilter]
    filterset_fields = ['order', 'complainant', 'status']
    search_fields = ['description']

class DisputeDetailView(generics.RetrieveUpdateDestroyAPIView):
    def get_queryset(self):
        return disputes_for(self.request.user)

    serializer_class = DisputeSerializer
    permission_classes = [permissions.IsAuthenticated]

class TokenListCreateView(generics.ListCreateAPIView):
    queryset = Token.objects.select_related('user')
    serializer_class = TokenSerializer
    permission_classes = [permissions.IsAuthenticated]
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ['user']

class TokenDetailView(generics.RetrieveUpdateAPIView):
    queryset = Token.objects.select_related('user')
    serializer_class = TokenSerializer
    permission_classes = [permissions.IsAuthenticated]

class TokenTransactionListCreateView(generics.ListCreateAPIView):
    queryset = TokenTransaction.objects.select_related('token', 'order')
    serializer_class = TokenTransactionSerializer
    permission_classes = [permissions.IsAuthenticated]
    filter_backends = [DjangoFilterBackend, SearchFilter]
    filterset_fields = ['token', 'type', 'order']
    search_fields = ['description']

class TokenTransactionDetailView(generics.RetrieveAPIView):
    queryset = TokenTransaction.objects.select_related('token', 'order')
    serializer_class = TokenTransactionSerializer
    permission_classes = [permissions.IsAuthenticated]

class NotificationListCreateView(generics.ListCreateAPIView):
    """Notifications de l'utilisateur connecté uniquement."""
    serializer_class = NotificationSerializer
    permission_classes = [permissions.IsAuthenticated]
    filter_backends = [DjangoFilterBackend, SearchFilter]
    filterset_fields = ['type', 'is_read']
    search_fields = ['message']

    def get_queryset(self):
        return Notification.objects.filter(user=self.request.user).select_related(
            'user', 'related_order', 'related_product'
        )

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)


class NotificationDetailView(generics.RetrieveUpdateAPIView):
    serializer_class = NotificationSerializer
    permission_classes = [permissions.IsAuthenticated]
    lookup_field = 'id'

    def get_queryset(self):
        return Notification.objects.filter(user=self.request.user)


class NotificationMarkAllReadView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        updated = Notification.objects.filter(user=request.user, is_read=False).update(is_read=True)
        return Response({'updated': updated})

from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import permissions, status
from django.utils import timezone
from datetime import timedelta
from django.db.models import Count, Sum, Q
from django.db.models.functions import Coalesce
from decimal import Decimal
from .models import PointOfSale, Order, UserProfile, ProductVariant, StockMovement, Notification, Product
from .serializers import DashboardSerializer, StockOverviewSerializer, ProductSerializer, SimpleProductSerializer
from django.utils import timezone
from django.db.models import Sum, Q
from django.db.models.functions import Coalesce
from rest_framework import permissions, status
from rest_framework.views import APIView
from rest_framework.response import Response
from decimal import Decimal
from datetime import timedelta
from .models import UserProfile, Order, StockMovement, Notification, PointOfSale
from .serializers import DashboardSerializer

class DashboardView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        try:
            # Get POS associated with the user
            user_profile = UserProfile.objects.get(user=request.user)
            user_pos = points_of_sale_for(request.user, market=False)
            today = timezone.now().date()
            yesterday = today - timedelta(days=1)
            this_month = today.replace(day=1)
            last_month = (this_month - timedelta(days=1)).replace(day=1)

            # Cumulative data (across all user's POS)
            pos_count = user_pos.count()
            pos_count_yesterday = user_pos.filter(created_at__date__lte=yesterday).count()
            pos_change = (
                f"+{((pos_count - pos_count_yesterday) / pos_count_yesterday * 100):.1f}%"
                if pos_count_yesterday > 0 else "0%"
            )

            orders_today = Order.objects.filter(point_of_sale__in=user_pos, date=today).count()
            orders_yesterday = Order.objects.filter(point_of_sale__in=user_pos, date=yesterday).count()
            orders_change = (
                f"+{((orders_today - orders_yesterday) / orders_yesterday * 100):.1f}%"
                if orders_yesterday > 0 else "0%"
            )

            revenue_this_month = Order.objects.filter(
                point_of_sale__in=user_pos, date__gte=this_month
            ).aggregate(total=Coalesce(Sum('total'), Decimal('0')))['total']
            revenue_last_month = Order.objects.filter(
                point_of_sale__in=user_pos, date__gte=last_month, date__lt=this_month
            ).aggregate(total=Coalesce(Sum('total'), Decimal('0')))['total']
            revenue_change = (
                f"+{((revenue_this_month - revenue_last_month) / revenue_last_month * 100):.1f}%"
                if revenue_last_month > 0 else "0%"
            )

            active_users = UserProfile.objects.filter(
                status='active', points_of_sale__in=user_pos
            ).distinct().count()
            active_users_yesterday = UserProfile.objects.filter(
                status='active', points_of_sale__in=user_pos, last_login__date__lte=yesterday
            ).distinct().count()
            users_change = (
                f"+{((active_users - active_users_yesterday) / active_users_yesterday * 100):.1f}%"
                if active_users_yesterday > 0 else "0%"
            )

            recent_movements = StockMovement.objects.filter(
                product_variant__product__point_of_sale__in=user_pos
            ).select_related('product_variant__product', 'user').order_by('-created_at')[:5]
            recent_orders = Order.objects.filter(
                point_of_sale__in=user_pos
            ).select_related('point_of_sale').order_by('-created_at')[:5]

            cumulative_activities = []
            for movement in recent_movements:
                cumulative_activities.append({
                    'action': f"{movement.type.capitalize()} de stock pour {movement.product_variant.product.name}",
                    'user': movement.user.username if movement.user else 'Système',
                    'time': (timezone.now() - movement.created_at).total_seconds() // 60,
                    'icon': 'Package',
                    'color': 'bg-orange-100'
                })
            for order in recent_orders:
                cumulative_activities.append({
                    'action': f"Commande {order.id} créée",
                    'user': (order.customer.establishment_name or order.customer.user.get_full_name()) if order.customer and order.customer.user else '—',
                    'time': (timezone.now() - order.created_at).total_seconds() // 60,
                    'icon': 'ShoppingCart',
                    'color': 'bg-purple-100'
                })
            cumulative_activities = sorted(cumulative_activities, key=lambda x: x['time'])[:5]
            cumulative_activities = [
                {**activity, 'time': self.format_time_ago(activity['time'])}
                for activity in cumulative_activities
            ]

            notifications = Notification.objects.filter(
                is_read=False,
                user=request.user,
                related_order__point_of_sale__in=user_pos
            ).filter(
                Q(related_product__point_of_sale__in=user_pos) | Q(related_product__isnull=True)
            ).select_related('related_order', 'related_product').order_by('-created_at')[:5]

            cumulative_alerts = []
            for notification in notifications:
                priority = (
                    'high' if notification.type in ['stock_alert', 'dispute'] else
                    'medium' if notification.type in ['order_update', 'promotion'] else
                    'low'
                )
                icon = (
                    'Package' if notification.type == 'stock_alert' else
                    'ShoppingCart' if notification.type == 'order_update' else
                    'AlertTriangle' if notification.type == 'dispute' else
                    'Bell'
                )
                cumulative_alerts.append({
                    'type': dict(notification.TYPE_CHOICES).get(notification.type, notification.type),
                    'message': notification.message,
                    'priority': priority,
                    'icon': icon
                })

            cumulative = {
                'pos_id': None,  # Nullable for cumulative
                'pos_name': 'Total Général',
                'stats': [
                    {
                        'title': 'Points de Vente',
                        'value': str(pos_count),
                        'change': pos_change,
                        'color': 'bg-blue-100 border-blue-200',
                        'icon': 'MapPin'
                    },
                    {
                        'title': 'Commandes du Jour',
                        'value': str(orders_today),
                        'change': orders_change,
                        'color': 'bg-green-100 border-green-200',
                        'icon': 'ShoppingCart'
                    },
                    {
                        'title': 'Revenus Mensuels',
                        'value': str(int(round(revenue_this_month or 0))),
                        'unit': 'FCFA',
                        'change': revenue_change,
                        'color': 'bg-purple-100 border-purple-200',
                        'icon': 'Coins'
                    },
                    {
                        'title': 'Utilisateurs Actifs',
                        'value': str(active_users),
                        'change': users_change,
                        'color': 'bg-orange-100 border-orange-200',
                        'icon': 'Users'
                    }
                ],
                'recent_activities': cumulative_activities,
                'alerts': cumulative_alerts
            }

            # Per-POS data
            pos_data = []
            for pos in user_pos:
                pos_count = 1
                pos_count_yesterday = 1 if pos.created_at.date() <= yesterday else 0
                pos_change = (
                    f"+{((pos_count - pos_count_yesterday) / pos_count_yesterday * 100):.1f}%"
                    if pos_count_yesterday > 0 else "0%"
                )

                orders_today = Order.objects.filter(point_of_sale=pos, date=today).count()
                orders_yesterday = Order.objects.filter(point_of_sale=pos, date=yesterday).count()
                orders_change = (
                    f"+{((orders_today - orders_yesterday) / orders_yesterday * 100):.1f}%"
                    if orders_yesterday > 0 else "0%"
                )

                revenue_this_month = Order.objects.filter(
                    point_of_sale=pos, date__gte=this_month
                ).aggregate(total=Coalesce(Sum('total'), Decimal('0')))['total']
                revenue_last_month = Order.objects.filter(
                    point_of_sale=pos, date__gte=last_month, date__lt=this_month
                ).aggregate(total=Coalesce(Sum('total'), Decimal('0')))['total']
                revenue_change = (
                    f"+{((revenue_this_month - revenue_last_month) / revenue_last_month * 100):.1f}%"
                    if revenue_last_month > 0 else "0%"
                )

                active_users = UserProfile.objects.filter(
                    status='active', points_of_sale=pos
                ).distinct().count()
                active_users_yesterday = UserProfile.objects.filter(
                    status='active', points_of_sale=pos, last_login__date__lte=yesterday
                ).distinct().count()
                users_change = (
                    f"+{((active_users - active_users_yesterday) / active_users_yesterday * 100):.1f}%"
                    if active_users_yesterday > 0 else "0%"
                )

                recent_movements = StockMovement.objects.filter(
                    product_variant__product__point_of_sale=pos
                ).select_related('product_variant__product', 'user').order_by('-created_at')[:5]
                recent_orders = Order.objects.filter(
                    point_of_sale=pos
                ).select_related('point_of_sale').order_by('-created_at')[:5]

                recent_activities = []
                for movement in recent_movements:
                    recent_activities.append({
                        'action': f"{movement.type.capitalize()} de stock pour {movement.product_variant.product.name}",
                        'user': movement.user.username if movement.user else 'Système',
                        'time': (timezone.now() - movement.created_at).total_seconds() // 60,
                        'icon': 'Package',
                        'color': 'bg-orange-100'
                    })
                for order in recent_orders:
                    recent_activities.append({
                        'action': f"Commande {order.id} créée",
                        'user': (order.customer.establishment_name or order.customer.user.get_full_name()) if order.customer and order.customer.user else '—',
                        'time': (timezone.now() - order.created_at).total_seconds() // 60,
                        'icon': 'ShoppingCart',
                        'color': 'bg-purple-100'
                    })
                recent_activities = sorted(recent_activities, key=lambda x: x['time'])[:5]
                recent_activities = [
                    {**activity, 'time': self.format_time_ago(activity['time'])}
                    for activity in recent_activities
                ]

                notifications = Notification.objects.filter(
                    is_read=False,
                    user=request.user,
                    related_order__point_of_sale=pos
                ).filter(
                    Q(related_product__point_of_sale=pos) | Q(related_product__isnull=True)
                ).select_related('related_order', 'related_product').order_by('-created_at')[:5]

                alerts = []
                for notification in notifications:
                    priority = (
                        'high' if notification.type in ['stock_alert', 'dispute'] else
                        'medium' if notification.type in ['order_update', 'promotion'] else
                        'low'
                    )
                    icon = (
                        'Package' if notification.type == 'stock_alert' else
                        'ShoppingCart' if notification.type == 'order_update' else
                        'AlertTriangle' if notification.type == 'dispute' else
                        'Bell'
                    )
                    alerts.append({
                        'type': dict(notification.TYPE_CHOICES).get(notification.type, notification.type),
                        'message': notification.message,
                        'priority': priority,
                        'icon': icon
                    })

                pos_data.append({
                    'pos_id': str(pos.id),
                    'pos_name': pos.name,
                    'stats': [
                        {
                            'title': 'Points de Vente',
                            'value': str(pos_count),
                            'change': pos_change,
                            'color': 'bg-blue-100 border-blue-200',
                            'icon': 'MapPin'
                        },
                        {
                            'title': 'Commandes du Jour',
                            'value': str(orders_today),
                            'change': orders_change,
                            'color': 'bg-green-100 border-green-200',
                            'icon': 'ShoppingCart'
                        },
                        {
                            'title': 'Revenus Mensuels',
                            'value': str(int(round(revenue_this_month or 0))),
                        'unit': 'FCFA',
                            'change': revenue_change,
                            'color': 'bg-purple-100 border-purple-200',
                            'icon': 'Coins'
                        },
                        {
                            'title': 'Utilisateurs Actifs',
                            'value': str(active_users),
                            'change': users_change,
                            'color': 'bg-orange-100 border-orange-200',
                            'icon': 'Users'
                        }
                    ],
                    'recent_activities': recent_activities,
                    'alerts': alerts
                })

            # Structure data
            data = {
                'cumulative': cumulative,
                'pos_data': pos_data
            }

            # Initialize and validate serializer
            serializer = DashboardSerializer(data=data)
            serializer.is_valid(raise_exception=True)
            payload = dict(serializer.data)
            # Santé du Merchant Graph et agents (le détail des recommandations est sur /intelligence/agents/)
            from lanfia.services import intelligence
            payload['merchant_graph_health'] = intelligence.graph_health(user_pos)
            payload['agents'] = [
                {k: v for k, v in agent.items() if k != 'items'}
                for agent in intelligence.agents(user_pos, is_super_user(request.user))
            ]
            return Response(payload, status=status.HTTP_200_OK)

        except UserProfile.DoesNotExist:
            return Response(
                {"error": "Profil utilisateur non trouvé"},
                status=status.HTTP_404_NOT_FOUND
            )
        except Exception as e:
            return Response(
                {"error": f"Erreur lors du chargement des données du tableau de bord: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    def format_time_ago(self, minutes):
        if minutes < 60:
            return f"{int(minutes)} min"
        hours = minutes // 60
        if hours < 24:
            return f"{int(hours)}h"
        days = hours // 24
        return f"{int(days)}j"

class StockOverviewView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        try:
            user_profile = UserProfile.objects.get(user=request.user)
            user_pos = stock_points_of_sale_for(request.user)

            today = timezone.now().date()

            # Cumulative data
            total_products = Product.objects.filter(point_of_sale__in=user_pos).count()
            stock_value = ProductVariant.objects.filter(
                product__point_of_sale__in=user_pos
            ).aggregate(
                total=Coalesce(Sum(F('current_stock') * F('price')), Decimal('0'))
            )['total']
            alert_count = ProductVariant.objects.filter(
                Q(current_stock=0) | Q(current_stock__lte=F('min_stock')),
                product__point_of_sale__in=user_pos
            ).count()
            today_movements = StockMovement.objects.filter(
                product_variant__product__point_of_sale__in=user_pos,
                date__date=today
            ).count()
            critical_variants = ProductVariant.objects.filter(
                Q(current_stock=0) | Q(current_stock__lte=F('min_stock')),
                product__point_of_sale__in=user_pos
            ).select_related('product').order_by('current_stock')[:5]

            cumulative = {
                'pos_id': None,
                'pos_name': 'Total Général',
                'total_products': total_products,
                'stock_value': float(stock_value or 0),
                'alert_count': alert_count,
                'today_movements': today_movements,
                'critical_products': SimpleProductSerializer(
                    [v.product for v in critical_variants],
                    many=True
                ).data
            }

            # Per POS
            pos_data = []
            for pos in user_pos:
                total_products = Product.objects.filter(point_of_sale=pos).count()
                stock_value = ProductVariant.objects.filter(
                    product__point_of_sale=pos
                ).aggregate(
                    total=Coalesce(Sum(F('current_stock') * F('price')), Decimal('0'))
                )['total']
                alert_count = ProductVariant.objects.filter(
                    Q(current_stock=0) | Q(current_stock__lte=F('min_stock')),
                    product__point_of_sale=pos
                ).count()
                today_movements = StockMovement.objects.filter(
                    product_variant__product__point_of_sale=pos,
                    date__date=today
                ).count()
                critical_variants = ProductVariant.objects.filter(
                    Q(current_stock=0) | Q(current_stock__lte=F('min_stock')),
                    product__point_of_sale=pos
                ).select_related('product').order_by('current_stock')[:5]

                pos_data.append({
                    'pos_id': str(pos.id),
                    'pos_name': pos.name,
                    'total_products': total_products,
                    'stock_value': float(stock_value or 0),
                    'alert_count': alert_count,
                    'today_movements': today_movements,
                    'critical_products': SimpleProductSerializer(
                        [v.product for v in critical_variants],
                        many=True
                    ).data
                })

            data = {
                'cumulative': cumulative,
                'pos_data': pos_data
            }

            serializer = StockOverviewSerializer(data=data)
            serializer.is_valid(raise_exception=True)
            return Response(serializer.data, status=status.HTTP_200_OK)

        except UserProfile.DoesNotExist:
            return Response(
                {"error": "Profil utilisateur non trouvé"},
                status=status.HTTP_404_NOT_FOUND
            )
        except Exception as e:
            return Response(
                {"error": f"Erreur lors du chargement des données de stock: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

        
from rest_framework import viewsets, filters, status
from rest_framework.decorators import action
from rest_framework.response import Response
from django_filters.rest_framework import DjangoFilterBackend
from django.db.models import Sum, Prefetch
from .models import MobileVendor, VendorActivity, VendorPerformance, Purchase, Sale
from .serializers import (
    MobileVendorSerializer,
    VendorActivitySerializer,
    VendorPerformanceSerializer,
    MobileVendorDetailSerializer,
    VendorActivitySummarySerializer,
    PurchaseSerializer1  # Vous devrez créer ce serializer
)

class MobileVendorViewSet(viewsets.ModelViewSet):
    queryset = MobileVendor.objects.select_related('point_of_sale', 'user').prefetch_related(
        Prefetch('purchases', queryset=Purchase.objects.annotate(
            total_sales=Sum('purchases__total_amount')
        ))
    ).all()
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['status', 'point_of_sale', 'vehicle_type', 'is_approved']
    search_fields = ['first_name', 'last_name', 'phone', 'email', 'user__username']
    ordering_fields = ['performance', 'date_joined', 'last_name']
    ordering = ['-created_at']

    def get_serializer_class(self):
        if self.action == 'retrieve':
            return MobileVendorDetailSerializer
        return MobileVendorSerializer

    def get_queryset(self):
        """Superviseur : commerciaux rattachés à ses points de vente (tous pour SuperU) ; commercial : lui-même."""
        qs = super().get_queryset()
        user = self.request.user
        if is_super_user(user):
            return qs
        if can_supervise(user):
            # Rattachés à ses points de vente, ou liés à l'un d'eux (vendeur-livreur partagé)
            mine = points_of_sale_for(user)
            return qs.filter(Q(point_of_sale__in=mine) | Q(distributors__in=mine)).distinct()
        return qs.filter(user=user)

    def check_permissions(self, request):
        super().check_permissions(request)
        if request.method not in ('GET', 'HEAD', 'OPTIONS') and not can_supervise(request.user):
            raise PermissionDenied("Seuls les superviseurs peuvent créer ou modifier des commerciaux.")

    def retrieve(self, request, *args, **kwargs):
        # Récupération normale de l'objet
        instance = self.get_object()
        
        # Récupération des achats avec la somme des ventes
        purchases = Purchase.objects.filter(vendor=instance).annotate(
            sales_total=Sum('purchases__total_amount')
        )

        # Récupération de la dernière activité pour quantity_assignes
        latest_activity = VendorActivity.objects.filter(
            vendor=instance
        ).order_by('-timestamp').first()
        
        # Calcul des totaux des activités
        activity_totals = VendorActivity.objects.filter(
            vendor=instance
        ).aggregate(
            total_assignes=Sum('quantity_assignes'),
            total_sales=Sum('quantity_sales')
        )
        # Sérialisation du vendeur
        serializer = self.get_serializer(instance)
        data = serializer.data
        
        # Ajout des achats avec la somme des ventes
        purchase_serializer = PurchaseSerializer1(purchases, many=True)
        data['purchases'] = purchase_serializer.data
        
        return Response(data)

    @action(detail=False, methods=['get'], url_path='sales-overview')
    def sales_overview(self, request):
        """Ventes POS et achats Pushcart de tous les commerciaux visibles (?point_of_sale=), agrégés en base."""
        vendors = self.filter_queryset(self.get_queryset()).order_by().values('pk')
        return Response(listings.vendors_sales_overview(vendors))

    @action(detail=True, methods=['get'])
    def stats(self, request, pk=None):
        vendor = self.get_object()
        
        # Calcul de la somme totale des ventes pour ce vendeur
        total_sales = Sale.objects.filter(vendor=vendor).aggregate(
            total=Sum('total_amount')
        )['total'] or 0
        
        stats = {
            'total_sales': total_sales,  # Utilisation du vrai total des ventes
            'active_days': VendorActivity.objects.filter(
                vendor=vendor,
                activity_type__in=['check_in', 'sale']
            ).dates('timestamp', 'day').distinct().count(),
            'current_performance': vendor.performance,
            'last_month_performance': VendorPerformance.objects.filter(
                vendor=vendor
            ).order_by('-month').first().performance_score if VendorPerformance.objects.filter(vendor=vendor).exists() else 0
        }
        return Response(stats)

    @action(detail=False, methods=['get'])
    def by_pos(self, request):
        pos_id = request.query_params.get('pos_id')
        if not pos_id:
            return Response(
                {"error": "Le paramètre pos_id est requis"},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        vendors = MobileVendor.objects.filter(point_of_sale_id=pos_id)
        serializer = self.get_serializer(vendors, many=True)
        return Response(serializer.data)
    

# ============================================
# views.py - VendorActivityViewSet (corrigé)
# ============================================
from rest_framework import viewsets, filters
from django_filters.rest_framework import DjangoFilterBackend

class VendorActivityViewSet(viewsets.ModelViewSet):
    queryset = VendorActivity.objects.select_related(
        'vendor', 'related_order'
    ).prefetch_related(
        'related_order__items',
        'related_order__items__product_variant',
        'related_order__items__product_variant__product'
    ).all()
    serializer_class = VendorActivitySerializer
    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    filterset_fields = ['vendor', 'activity_type', 'related_order']
    ordering_fields = ['timestamp']
    ordering = ['-timestamp']

    def get_queryset(self):
        queryset = super().get_queryset()
        # Vérification stricte - l'utilisateur doit être authentifié ET avoir un vendeur associé
        if not self.request.user.is_authenticated or self.request.user.is_anonymous:
            return queryset.none()
                
        try:
            # Récupérer le vendeur associé à l'utilisateur connecté
            vendor = self.request.user.mobile_vendor
            queryset = queryset.filter(vendor=vendor)
        except MobileVendor.DoesNotExist:
            return queryset.none()
        except AttributeError:
            return queryset.none()
                
        # Filtrer seulement les activités où il reste du stock
        #queryset = queryset.filter(quantity_restante__gt=0)
        queryset = queryset.filter(quantity_sales__lt=F('quantity_assignes'))
                
        return queryset
        
    # def perform_create(self, serializer):
    #     # S'assurer que quantity_restante = quantity_assignes à la création
    #     quantity_assignes = serializer.validated_data.get('quantity_assignes', 0)
    #     print(f"Quantité assignée: {quantity_assignes}")
    #     # CORRECTION : Passer quantity_restante comme paramètre à save()
    #     serializer.save(quantity_restante=quantity_assignes)

    def perform_create(self, serializer):
        from lanfia.services.vans import check_assignment
        check_assignment(serializer.validated_data.get('related_order'))  # une commande en tournée ne se confie pas
        quantity_assignes = serializer.validated_data.get('quantity_assignes', 0)
        instance = serializer.save()
        instance.quantity_restante = quantity_assignes
        instance.save()
    
    def perform_update(self, serializer):
        # CORRECTION : Compléter la méthode perform_update
        instance = serializer.save()
        return instance

class VendorActivitySummaryViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = VendorActivity.objects.select_related('related_order').prefetch_related('related_order__items').all()
    serializer_class = VendorActivitySummarySerializer
    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    filterset_fields = ['vendor', 'activity_type', 'related_order']
    ordering_fields = ['timestamp']
    ordering = ['-timestamp']

    def perform_update(self, serializer):
        instance = serializer.save()

from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from django_filters.rest_framework import DjangoFilterBackend
import rest_framework.filters as filters
from .models import VendorActivity, MobileVendor
from .serializers import VendorActivitySummarySerializer, VendorActivityCumulativeSerializer
from django.core.exceptions import ObjectDoesNotExist
from django.db.models.functions import ExtractYear, ExtractMonth  # <-- Ajoutez cette ligne

class VendorActivitySummaryViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = VendorActivity.objects.select_related('related_order').prefetch_related('related_order__items').all()
    serializer_class = VendorActivitySummarySerializer
    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    filterset_fields = ['activity_type', 'related_order']  # Remove 'vendor' from filterset_fields
    ordering_fields = ['timestamp']
    ordering = ['-timestamp']

    def get_queryset(self):
        """
        Filter activities for the connected user's MobileVendor instance.
        """
        queryset = super().get_queryset()
        user = self.request.user

        if not user.is_authenticated:
            return queryset.none()  # Return empty queryset for unauthenticated users

        try:
            # Assuming user has a OneToOneField to MobileVendor
            vendor = user.mobile_vendor  # Access the MobileVendor via the related_name
            return queryset.filter(vendor=vendor)
        except ObjectDoesNotExist:
            # If the user has no MobileVendor, return an empty queryset
            return queryset.none()

    @action(detail=False, methods=['get'], url_path='cumulative')
    def cumulative(self, request):
        """
        Return cumulative totals for the connected user's vendor.
        """
        user = request.user
        if not user.is_authenticated:
            return Response({"error": "Utilisateur non connecté"}, status=401)

        try:
            vendor = user.mobile_vendor
        except ObjectDoesNotExist:
            return Response({"error": "Aucun vendeur associé à cet utilisateur"}, status=400)

        serializer = VendorActivityCumulativeSerializer(data=self.get_cumulative_data(vendor))
        serializer.is_valid(raise_exception=True)
        return Response(serializer.data)

    def get_cumulative_data(self, vendor):
        """
        Calculate cumulative totals for the given vendor.
        """
        return VendorActivityCumulativeSerializer().get_cumulative_data(vendor)

    def perform_update(self, serializer):
        """
        Optional: If updates are needed, ensure proper validation.
        """
        instance = serializer.save()


class VendorPerformanceViewSet(viewsets.ModelViewSet):
    queryset = VendorPerformance.objects.select_related('vendor').all()
    serializer_class = VendorPerformanceSerializer
    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    filterset_fields = ['vendor', 'month']
    ordering_fields = ['month', 'performance_score']
    ordering = ['-month']


from rest_framework.permissions import IsAuthenticated
from rest_framework.exceptions import PermissionDenied, ValidationError
from .models import Purchase, MobileVendor
from .serializers import PurchaseSerializer
from datetime import datetime, date, timedelta

class PurchaseViewSet(viewsets.ModelViewSet):
    """
    ViewSet pour gérer les opérations CRUD sur le modèle Purchase.
 
    - POST   /purchases/       -> création (perform_create)
    - PATCH  /purchases/{id}/  -> mise à jour partielle (perform_update)
    - PUT    /purchases/{id}/  -> mise à jour complète (perform_update)
    - GET    /purchases/       -> liste
    - GET    /purchases/{id}/  -> détail
    """
    queryset = Purchase.objects.all()
    serializer_class = PurchaseSerializer
    permission_classes = [IsAuthenticated]
 
    def _get_vendor(self):
        try:
            return MobileVendor.objects.get(user=self.request.user)
        except MobileVendor.DoesNotExist:
            raise ValidationError(
                {"detail": "Aucun vendeur ambulant associé à cet utilisateur."}
            )
 
    def perform_create(self, serializer):
        """
        Associe automatiquement le vendeur connecté lors de la création.
        """
        vendor = self._get_vendor()
        serializer.save(vendor=vendor)
 
    def perform_update(self, serializer):
        """
        Empêche un vendeur de modifier un pushcard qui ne lui appartient pas,
        et interdit de changer le vendeur associé via la mise à jour
        (ex: quelqu'un qui enverrait 'vendor' dans le payload PATCH).
        """
        purchase = self.get_object()
        vendor = self._get_vendor()
 
        if purchase.vendor_id != vendor.id:
            raise PermissionDenied(
                "Vous ne pouvez modifier que vos propres pushcards."
            )
 
        # On force le vendeur d'origine, on ignore toute tentative
        # de le changer depuis le payload envoyé par le client.
        serializer.save(vendor=purchase.vendor)
 
    def get_queryset(self):
        """
        Filtre optionnel par vendeur si 'vendor_id' est fourni dans les
        paramètres, et filtre optionnel par état du branding via
        'etat_branding' (ex: ?etat_branding=mauvais).
        """
        queryset = super().get_queryset()
        if not can_supervise(self.request.user):
            # Un commercial ne voit que ses propres pushcards
            queryset = queryset.filter(vendor__user=self.request.user)
        vendor_id = self.request.query_params.get('vendor_id')
        etat_branding = self.request.query_params.get('etat_branding')
 
        if vendor_id:
            queryset = queryset.filter(vendor_id=vendor_id)
        if etat_branding:
            queryset = queryset.filter(etat_branding=etat_branding)
 
        return queryset.order_by('-purchase_date')
     

# views.py
from django.shortcuts import get_object_or_404
from .models import Sale
from .serializers import SaleSerializer
from django.db.models import Sum, Count
from django.utils import timezone
from datetime import datetime
from rest_framework import status

def sales_scope(qs, user):
    """
    Ventes terrain visibles : superviseur de l'équipe LanfiaLink → toutes ; compte établissement → celles des
    commerciaux de son réseau ; sinon ses propres ventes.
    """
    if is_super_user(user):
        return qs
    if establishments_of(user).exists():
        return qs.filter(vendor__point_of_sale__in=points_of_sale_for(user, market=False))
    return qs if can_supervise(user) else qs.filter(vendor__user=user)


class SaleViewSet(viewsets.ModelViewSet):
    serializer_class = SaleSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        """
        Retourne uniquement les ventes de l'utilisateur connecté
        """
        qs = Sale.objects.all()
        return sales_scope(qs, self.request.user)

    def perform_create(self, serializer):
        """
        Crée une vente et met à jour le stock
        """
        # Get the MobileVendor instance from the authenticated user
        try:
            # Access the MobileVendor instance through the OneToOne relationship
            vendor_instance = self.request.user.mobile_vendor
        except AttributeError:
            # If user doesn't have mobile_vendor attribute
            raise serializers.ValidationError({"error": "Utilisateur non associé à un vendeur mobile"})
        except MobileVendor.DoesNotExist:
            # If the MobileVendor instance doesn't exist for this user
            raise serializers.ValidationError({"error": "Profil vendeur mobile non trouvé pour cet utilisateur"})
        
        serializer.save(vendor=vendor_instance)
        

    def perform_update(self, serializer):
        """
        Met à jour une vente et ajuste le stock
        """
        # Sauvegarder l'ancienne quantité pour ajuster le stock
        old_quantity = self.get_object().quantity
        
        # Mettre à jour la vente
        updated_sale = serializer.save()
        
        # Ajuster le stock du produit
        product_variant = updated_sale.product_variant
        
        # Calculer la différence de quantité
        quantity_diff = old_quantity - updated_sale.quantity
        
        # Mettre à jour le stock
        if quantity_diff != 0:
            product_variant.current_stock += quantity_diff
            
            # Vérifier que le stock ne devient pas négatif
            if product_variant.current_stock < 0:
                raise serializers.ValidationError(
                    {"error": "La modification entraînerait un stock négatif"}
                )
            
            product_variant.save()

    def perform_destroy(self, instance):
        """
        Supprime une vente et restaure le stock
        """
        # Restaurer le stock avant de supprimer la vente
        product_variant = instance.product_variant
        product_variant.current_stock += instance.quantity
        product_variant.save()
        
        instance.delete()

    @action(detail=False, methods=['get'], url_path='customer/(?P<customer_id>[^/.]+)')
    def by_customer(self, request, customer_id=None):
        """
        Retourne les ventes pour un client spécifique
        """
        sales = self.get_queryset().filter(customer_id=customer_id)
        serializer = self.get_serializer(sales, many=True)
        return Response(serializer.data)

    @action(detail=False, methods=['get'], url_path='product/(?P<product_variant_id>[^/.]+)')
    def by_product(self, request, product_variant_id=None):
        """
        Retourne les ventes pour une variante de produit spécifique
        """
        sales = self.get_queryset().filter(product_variant_id=product_variant_id)
        serializer = self.get_serializer(sales, many=True)
        return Response(serializer.data)
    @action(detail=False, methods=['get'])
    def summary(self, request):
        """
        Retourne un résumé des ventes
        Permet de filtrer par date (format: YYYY-MM-DD) et par vendeur (vendor_id)
        Par défaut: date d'aujourd'hui et utilisateur connecté
        """
        # Récupérer l'ID du vendeur depuis les paramètres de requête
        vendor_id = request.query_params.get('vendor_id', None)
        
        # Déterminer quel vendeur utiliser
        if vendor_id:
            try:
                vendor = MobileVendor.objects.get(id=vendor_id)
                # Vérifier les permissions si nécessaire
                # if not request.user.has_perm('app.view_vendor_summary', vendor):
                #     return Response({"error": "Permission denied"}, status=status.HTTP_403_FORBIDDEN)
            except MobileVendor.DoesNotExist:
                return Response(
                    {"error": "Vendeur non trouvé"},
                    status=status.HTTP_404_NOT_FOUND
                )
            except ValueError:
                return Response(
                    {"error": "ID de vendeur invalide"},
                    status=status.HTTP_400_BAD_REQUEST
                )
        else:
            # Utiliser l'utilisateur connecté par défaut
            vendor = current_vendor(self.request.user)
        
        # Récupérer le queryset de base filtré par vendeur
        queryset = VendorActivity.objects.filter(vendor=vendor)
        queryset2 = Sale.objects.filter(vendor=vendor)
        
        # Récupérer la date depuis les paramètres de requête
        date_param = request.query_params.get('date', None)
        
        if date_param:
            try:
                # Convertir la date string en objet date
                target_date = datetime.strptime(date_param, '%Y-%m-%d').date()
                # Filtrer les ventes pour la date spécifiée
                queryset = queryset.filter(created_at__date=target_date)
            except ValueError:
                return Response(
                    {"error": "Format de date invalide. Utilisez YYYY-MM-DD"},
                    status=status.HTTP_400_BAD_REQUEST
                )
        else:
            # Par défaut, utiliser la date d'aujourd'hui
            today = timezone.now().date()
            #queryset = queryset.filter(created_at__date=today)
        
        # Calculer les statistiques
        total_sales = queryset2.count()

        total_revenue = queryset2.aggregate(total=Sum('total_amount'))['total'] or 0
        total_quantity = queryset2.aggregate(total=Sum('quantity'))['total'] or 0

        # Calcul des totaux à partir du queryset
        totals = queryset.aggregate(
            total_quantity=Sum('quantity_assignes'),
            total_quantite_restant=Sum('quantity_restante')
        )

        total_quantity_assigne = totals['total_quantity'] or 0
        total_quantite_restant = totals['total_quantite_restant'] or 0
        
        # Calculer le nombre de clients uniques
        unique_customers = queryset2.values('customer').distinct().count()
        
        # Produits les plus vendus (top 5)
        top_products = (
            queryset2.values('product_variant__product__name')
            .annotate(total_quantity=Sum('quantity'), total_revenue=Sum('total_amount'))
            .order_by('-total_quantity')[:5]
        )

        # CORRECTION: Utiliser l'objet vendor au lieu de vendor_id pour les filtres
        purchases = Purchase.objects.filter(vendor=vendor)
        sales = Sale.objects.filter(vendor=vendor)
        purchase_count = purchases.count()
        sales_count = sales.count()  # On peut réutiliser le queryset existant

        # CORRECTION: Utiliser le queryset existant au lieu de refaire le filtre
        total_amounts = sales.aggregate(total=Sum('total_amount'))['total'] or 0
        total_quantitys = sales.aggregate(total=Sum('quantity'))['total'] or 0

        # Zones les plus actives (top 3)
        top_zones = (
            purchases.values('zone')
            .annotate(count=Count('id'), revenue=Sum('amount'))
            .order_by('-count')[:3]
        )
        
        return Response({
            'date': date_param or timezone.now().date().isoformat(),
            'vendor_id': vendor.id,
            'vendor_name': vendor.full_name,
            'total_sales': total_sales,
            'total_revenue': float(total_revenue),
            'total_quantity': total_quantity,
            'total_quantity_assigne':total_quantity_assigne,
            'total_quantite_restant': total_quantite_restant,
            'unique_customers': unique_customers,
            'average_sale_amount': float(total_revenue / total_sales) if total_sales > 0 else 0,
            'top_products': list(top_products),
            'top_zones': list(top_zones),
            'purchase_count': purchase_count,
            'sales_count': sales_count,
            'total_amounts': float(total_amounts),
            'total_quantitys': total_quantitys
        })
    @action(detail=False, methods=['get'])
    def performance(self, request):
        """
        Retourne les performances mensuelles avec:
        - Nombre de clients par mois
        - Montant total vendu par mois
        - Nombre de produits vendus par mois
        - Calculs de performance mensuels
        Permet de filtrer par vendeur (vendor_id) et par période
        """
        # Récupérer l'ID du vendeur depuis les paramètres de requête
        vendor_id = request.query_params.get('vendor_id', None)
        
        # Déterminer quel vendeur utiliser
        if vendor_id:
            try:
                vendor = MobileVendor.objects.get(id=vendor_id)
            except MobileVendor.DoesNotExist:
                return Response(
                    {"error": "Vendeur non trouvé"},
                    status=status.HTTP_404_NOT_FOUND
                )
            except ValueError:
                return Response(
                    {"error": "ID de vendeur invalide"},
                    status=status.HTTP_400_BAD_REQUEST
                )
        else:
            # Utiliser l'utilisateur connecté par défaut
            vendor = current_vendor(self.request.user)
        
        # Récupérer les dates de début et fin depuis les paramètres de requête
        start_date_param = request.query_params.get('start_date')
        end_date_param = request.query_params.get('end_date')
        
        # Définir la période par défaut (6 derniers mois)
        if not start_date_param or not end_date_param:
            end_date = timezone.now().date()
            start_date = end_date - timedelta(days=180)  # 6 mois
        else:
            try:
                start_date = datetime.strptime(start_date_param, '%Y-%m-%d').date()
                end_date = datetime.strptime(end_date_param, '%Y-%m-%d').date()
            except ValueError:
                return Response(
                    {"error": "Format de date invalide. Utilisez YYYY-MM-DD"},
                    status=status.HTTP_400_BAD_REQUEST
                )
        
        sales_queryset = Sale.objects.filter(
        vendor=vendor,
        created_at__date__gte=start_date,
        created_at__date__lte=end_date
        )
        
        # Données globales (tous vendeurs)
        sales_queryset_TT = Sale.objects.filter(
            created_at__date__gte=start_date,
            created_at__date__lte=end_date
        )
        
        # Agrégation des données du vendeur par mois
        monthly_data = (
            sales_queryset
            .annotate(
                year=ExtractYear('created_at'),
                month=ExtractMonth('created_at')
            )
            .values('year', 'month')
            .annotate(
                total_customers=Count('customer', distinct=True),
                total_revenue=Sum('total_amount'),
                total_products_sold=Sum('quantity'),
                total_sales=Count('id')
            )
            .order_by('year', 'month')
        )
        
        # Agrégation des données globales par mois
        monthly_data_TT = (
            sales_queryset_TT
            .annotate(
                year=ExtractYear('created_at'),
                month=ExtractMonth('created_at')
            )
            .values('year', 'month')
            .annotate(
                total_customers_TT=Count('customer', distinct=True),
                total_revenue_TT=Sum('total_amount'),
                total_products_sold_TT=Sum('quantity'),
                total_sales_TT=Count('id')
            )
            .order_by('year', 'month')
        )
        
        # Convertir monthly_data_TT en dictionnaire pour accès facile
        tt_dict = {
            (item['year'], item['month']): {
                'total_revenue_TT': item['total_revenue_TT'],
                'total_customers_TT': item['total_customers_TT'],
                'total_products_sold_TT': item['total_products_sold_TT'],
                'total_sales_TT': item['total_sales_TT']
            }
            for item in monthly_data_TT
        }
        
        # Calcul des indicateurs de performance mensuels
        performance_data = []
        for data in monthly_data:
            month_date = date(data['year'], data['month'], 1)
            month_name = month_date.strftime('%B %Y')
            
            # Récupérer les données TT correspondantes
            tt_data = tt_dict.get((data['year'], data['month']), {})
            
            # PERFORMANCE: Ratio entre les revenus du vendeur et les revenus globaux
            # Indique la part de marché du vendeur
            performance_ratio = (
                data['total_revenue'] / tt_data.get('total_revenue_TT', 1) 
                if tt_data.get('total_revenue_TT', 0) > 0 else 0
            )
            
            # PANIER MOYEN: Basé sur les clients du vendeur (logique métier)
            average_basket = (
                data['total_revenue'] / data['total_customers'] 
                if data['total_customers'] > 0 else 0
            )
            
            performance_data.append({
                'month': month_name,
                'year': data['year'],
                'month_number': data['month'],
                'total_customers': data['total_customers'],
                'total_revenue': float(data['total_revenue'] or 0),
                'total_revenue_TT': float(tt_data.get('total_revenue_TT', 0) or 0),  # Utiliser tt_data
                'total_products_sold': data['total_products_sold'] or 0,
                'total_sales': data['total_sales'],
                'performance_ratio': float(performance_ratio),
                'average_basket': float(average_basket),
                'revenue_per_customer': (
                    float(data['total_revenue'] / data['total_customers']) 
                    if data['total_customers'] > 0 else 0
                )
            })
        
        # Calcul des totaux globaux
        total_summary = {
            'period_start': start_date.isoformat(),
            'period_end': end_date.isoformat(),
            'total_customers': sum(item['total_customers'] for item in performance_data),
            'total_revenue': sum(item['total_revenue'] for item in performance_data),
            'total_products_sold': sum(item['total_products_sold'] for item in performance_data),
            'total_sales': sum(item['total_sales'] for item in performance_data),
            'overall_performance': (
                sum(item['total_revenue'] for item in performance_data) / 
                sum(item['total_revenue_TT'] for item in performance_data) 
                if sum(item['total_revenue_TT'] for item in performance_data) > 0 else 0
            )
        }
        
        return Response({
            'vendor_id': vendor.id,
            'vendor_name': vendor.full_name,
            'period': {
                'start_date': start_date.isoformat(),
                'end_date': end_date.isoformat()
            },
            'monthly_performance': performance_data,
            'summary': total_summary,
            'performance_indicators': {
                'best_month': max(performance_data, key=lambda x: x['total_revenue']) if performance_data else None,
                'worst_month': min(performance_data, key=lambda x: x['total_revenue']) if performance_data else None,
                'growth_rate': self.calculate_growth_rate(performance_data) if len(performance_data) >= 2 else 0
            }
        })

    def calculate_growth_rate(self, performance_data):
        """
        Calcule le taux de croissance entre le premier et le dernier mois
        """
        if len(performance_data) < 2:
            return 0
        
        # Trier par année et mois pour être sûr de l'ordre
        sorted_data = sorted(performance_data, key=lambda x: (x['year'], x['month_number']))
        
        first_month = sorted_data[0]['total_revenue']
        last_month = sorted_data[-1]['total_revenue']
        
        if first_month == 0:
            return 0
        
        growth_rate = ((last_month - first_month) / first_month) * 100
        return float(growth_rate)
    
from django.db.models import Sum
from django.utils import timezone
from datetime import datetime
from django.http import JsonResponse
from .models import Purchase, Sale, MobileVendor
from rest_framework.decorators import api_view
from django.db.models import Prefetch


@api_view(['GET'])
def get_customer_sales(request):
    try:
        # Vérifier l'authentification
        if not request.user.is_authenticated:
            return JsonResponse({'error': 'Authentication required'}, status=401)
        
        # Récupérer les dates de début et fin
        start_date_str = request.GET.get('start_date')
        end_date_str = request.GET.get('end_date')
        
        # Définir les dates par défaut (mois courant) si non fournies
        today = timezone.now().date()
        
        if not start_date_str:
            # Premier jour du mois courant
            start_date = today.replace(day=1)
        else:
            start_date = datetime.strptime(start_date_str, '%Y-%m-%d').date()
        
        if not end_date_str:
            # Dernier jour du mois courant
            next_month = today.replace(day=28) + timezone.timedelta(days=4)  # Aller au mois suivant
            end_date = next_month - timezone.timedelta(days=next_month.day)  # Dernier jour du mois
        else:
            end_date = datetime.strptime(end_date_str, '%Y-%m-%d').date()
        
        # Convertir en datetime avec heure pour la comparaison
        start_datetime = timezone.make_aware(datetime.combine(start_date, datetime.min.time()))
        end_datetime = timezone.make_aware(datetime.combine(end_date, datetime.max.time()))
        
        # Récupérer les points de vente de l'utilisateur connecté
        user_points_of_sale = points_of_sale_for(request.user)
        
        # Récupérer les MobileVendor associés à ces points de vente
        vendors = MobileVendor.objects.filter(point_of_sale__in=user_points_of_sale)
        
        all_customer_data = []
        grand_total_sales = 0
        grand_total_quantity = 0
        total_customers_count = 0
        
        # Parcourir tous les vendors de l'utilisateur
        for vendor in vendors:
            # Récupérer les achats du vendeur dans la période spécifiée
            purchases = Purchase.objects.filter(
                vendor=vendor,
                purchase_date__gte=start_datetime,
                purchase_date__lte=end_datetime
            ).prefetch_related(
                Prefetch('purchases', queryset=Sale.objects.select_related(
                    'product_variant', 
                    'product_variant__product',
                    'product_variant__format'
                ))
            )
            
            customer_data = []
            
            for purchase in purchases:
                # Récupérer toutes les ventes associées à cet achat
                sales = purchase.purchases.all()
                
                # Calculer les totaux
                total_sales_amount = sales.aggregate(total=Sum('total_amount'))['total'] or 0
                total_quantity = sales.aggregate(total=Sum('quantity'))['total'] or 0
                
                # Générer l'URL de la photo
                photo_url = None
                if purchase.photo:
                    photo_url = request.build_absolute_uri(purchase.photo.url)
                
                customer_data.append({
                    'id': purchase.id,
                    'full_name': purchase.full_name,
                    'phone': purchase.phone,
                    'zone': purchase.zone,
                    'base': purchase.base,
                    'pushcard_type': purchase.pushcard_type,
                    'latitude': purchase.latitude,
                    'longitude': purchase.longitude,
                    'purchase_date': purchase.purchase_date.isoformat(),
                    'photo_url': photo_url,
                    'total_sales_amount': float(total_sales_amount),
                    'total_quantity': total_quantity,
                    'sales_count': sales.count(),
                    'vendor_id': vendor.id,
                    'vendor_name': f"{vendor.first_name} {vendor.last_name}",
                    'point_of_sale': vendor.point_of_sale.name if vendor.point_of_sale else 'N/A',
                    'sales_details': [
                        {
                            'product': sale.product_variant.product.name if sale.product_variant and sale.product_variant.product else 'N/A',
                            'variant_id': sale.product_variant.id if sale.product_variant else None,
                            'variant_name': str(sale.product_variant) if sale.product_variant else 'N/A',
                            'format': sale.product_variant.format.name if sale.product_variant and sale.product_variant.format else 'N/A',
                            'price': float(sale.product_variant.price) if sale.product_variant else 0.0,
                            'quantity': sale.quantity,
                            'amount': float(sale.total_amount),
                            'date': sale.created_at.isoformat()
                        }
                        for sale in sales
                    ]
                })
            
            # Ajouter les données de ce vendor à la liste globale
            all_customer_data.extend(customer_data)
            
            # Mettre à jour les totaux globaux
            grand_total_sales += sum(customer['total_sales_amount'] for customer in customer_data)
            grand_total_quantity += sum(customer['total_quantity'] for customer in customer_data)
            total_customers_count += len(customer_data)
        
        # Grouper les données par vendeur pour les statistiques
        vendors_summary = []
        for vendor in vendors:
            vendor_purchases = [c for c in all_customer_data if c['vendor_id'] == vendor.id]
            vendors_summary.append({
                'vendor_id': vendor.id,
                'vendor_name': f"{vendor.first_name} {vendor.last_name}",
                'point_of_sale': vendor.point_of_sale.name if vendor.point_of_sale else 'N/A',
                'total_customers': len(vendor_purchases),
                'total_sales': sum(customer['total_sales_amount'] for customer in vendor_purchases),
                'total_quantity': sum(customer['total_quantity'] for customer in vendor_purchases)
            })
        
        return JsonResponse({
            'period': {
                'start_date': start_date.strftime('%Y-%m-%d'),
                'end_date': end_date.strftime('%Y-%m-%d'),
                'period_type': 'custom' if start_date_str and end_date_str else 'current_month'
            },
            'user_points_of_sale': [pos.name for pos in user_points_of_sale],
            'vendors_summary': vendors_summary,
            'customers': all_customer_data,
            'total_customers': total_customers_count,
            'grand_total_sales': grand_total_sales,
            'grand_total_quantity': grand_total_quantity,
            'total_vendors': vendors.count()
        })
        
    except ValueError:
        return JsonResponse({'error': 'Invalid date format. Use YYYY-MM-DD'}, status=400)
    except Exception as e:
        return JsonResponse({'error': f'Server error: {str(e)}'}, status=500)

def get_customer_sales_optimized(request):
    start_date_str = request.GET.get('start_date')
    end_date_str = request.GET.get('end_date')
    
    # Conversion des dates
    start_date = datetime.strptime(start_date_str, '%Y-%m-%d') if start_date_str else timezone.now().date() - timezone.timedelta(days=30)
    end_date = datetime.strptime(end_date_str, '%Y-%m-%d') if end_date_str else timezone.now().date()
    end_date = timezone.make_aware(datetime.combine(end_date, datetime.max.time()))
    
    # Requête optimisée avec aggregation
    purchases = Purchase.objects.filter(
        purchase_date__gte=start_date,
        purchase_date__lte=end_date
    ).annotate(
        total_sales_amount=Sum('purchases__total_amount'),
        total_quantity=Sum('purchases__quantity'),
        sales_count=Count('purchases')
    ).select_related('vendor').prefetch_related('purchases__product_variant__product')
    
    customer_data = []
    
    for purchase in purchases:
        customer_data.append({
            'id': purchase.id,
            'full_name': purchase.full_name,
            'phone': purchase.phone,
            'zone': purchase.zone,
            'base': purchase.base,
            'pushcard_type': purchase.pushcard_type,
            'latitude': purchase.latitude,
            'longitude': purchase.longitude,
            'purchase_date': purchase.purchase_date.isoformat(),
            'total_sales_amount': float(purchase.total_sales_amount or 0),
            'total_quantity': purchase.total_quantity or 0,
            'sales_count': purchase.sales_count,
            'vendor_name': f"{purchase.vendor.first_name} {purchase.vendor.last_name}" if purchase.vendor else 'N/A'
        })
    
    return JsonResponse({'customers': customer_data})


def get_customer_sales_simple(request):
    vendor = request.user.id
    start_date_str = request.GET.get('start_date')
    end_date_str = request.GET.get('end_date')
    
    # Conversion des dates
    start_date = datetime.strptime(start_date_str, '%Y-%m-%d') if start_date_str else timezone.now().date() - timezone.timedelta(days=30)
    end_date = datetime.strptime(end_date_str, '%Y-%m-%d') if end_date_str else timezone.now().date()
    end_date = timezone.make_aware(datetime.combine(end_date, datetime.max.time()))
    
    purchases = Purchase.objects.filter(
        vendor=vendor,
        purchase_date__gte=start_date,
        purchase_date__lte=end_date
    ).annotate(
        total_sales_amount=Sum('purchases__total_amount'),
        total_quantity=Sum('purchases__quantity'),
        sales_count=Count('purchases')
    )
    
    customer_data = []
    
    for purchase in purchases:
        # Générer l'URL complète de la photo
        photo_url = None
        if purchase.photo:
            photo_url = request.build_absolute_uri(purchase.photo.url)
        
        customer_data.append({
            'id': purchase.id,
            'full_name': purchase.full_name,
            'phone': str(purchase.phone) if purchase.phone else None,
            'zone': str(purchase.zone) if purchase.zone else None,
            'base': str(purchase.base) if purchase.base else None,
            'pushcard_type': str(purchase.pushcard_type) if purchase.pushcard_type else None,
            'latitude': float(purchase.latitude) if purchase.latitude else None,
            'longitude': float(purchase.longitude) if purchase.longitude else None,
            'purchase_date': purchase.purchase_date.isoformat() if purchase.purchase_date else None,
            'photo_url': photo_url,
            'total_sales_amount': float(purchase.total_sales_amount or 0),
            'total_quantity': purchase.total_quantity or 0,
            'sales_count': purchase.sales_count or 0
        })
    
    return JsonResponse({'customers': customer_data})

from rest_framework.decorators import api_view
from rest_framework.response import Response
from rest_framework import status
from django.db.models import Sum, Count, Q
from django.utils import timezone
from datetime import datetime
from .models import PointOfSale, Order
from django.http import JsonResponse

@api_view(['GET'])
def get_point_of_sale_orders_simple(request):
    """
    Version simplifiée sans les détails des items de commande
    Retourne les commandes des points de vente pour l'utilisateur connecté
    """
    try:
        user = request.user
        start_date_str = request.GET.get('start_date')
        end_date_str = request.GET.get('end_date')
        
        # Conversion des dates
        start_date = datetime.strptime(start_date_str, '%Y-%m-%d') if start_date_str else timezone.now().date() - timezone.timedelta(days=30)
        end_date = datetime.strptime(end_date_str, '%Y-%m-%d') if end_date_str else timezone.now().date()
        
        # Récupérer les points de vente de l'utilisateur avec les statistiques de commandes
        points_of_sale = points_of_sale_for(user).prefetch_related(
            'orders__items'
        ).annotate(
            total_orders_count=Count('orders', filter=Q(orders__date__gte=start_date, orders__date__lte=end_date)),
            total_revenue=Sum('orders__total', filter=Q(orders__date__gte=start_date, orders__date__lte=end_date)),
            total_items=Sum('orders__items__quantity', filter=Q(orders__date__gte=start_date, orders__date__lte=end_date))
        )
        
        pos_data = []
        
        for pos in points_of_sale:
            # Générer l'URL de l'avatar
            avatar_url = None
            if pos.avatar:
                avatar_url = request.build_absolute_uri(pos.avatar.url)
            
            pos_data.append({
                'id': pos.id,
                'name': pos.name,
                'owner': pos.owner,
                'type': pos.type,
                'type_display': pos.get_type_display(),
                'status': pos.status,
                'status_display': pos.get_status_display(),
                'phone': pos.phone,
                'email': pos.email,
                'address': pos.address,
                'district': pos.district,
                'region': pos.region,
                'commune': pos.commune,
                'latitude': float(pos.latitude) if pos.latitude else None,
                'longitude': float(pos.longitude) if pos.longitude else None,
                'avatar_url': avatar_url,
                'turnover': float(pos.turnover),
                'monthly_orders': pos.monthly_orders,
                # 'evaluation_score': float(pos.evaluation_score),
                'registration_date': pos.registration_date.isoformat() if pos.registration_date else None,
                'orders_summary': {
                    'total_orders': pos.total_orders_count or 0,
                    'total_revenue': float(pos.total_revenue or 0),
                    'total_items': pos.total_items or 0
                }
            })
        
        return Response({
            'period': {
                'start_date': start_date.strftime('%Y-%m-%d'),
                'end_date': end_date.strftime('%Y-%m-%d')
            },
            'points_of_sale': pos_data
        })
        
    except ValueError as e:
        return Response(
            {'error': 'Format de date invalide. Utilisez YYYY-MM-DD'},
            status=status.HTTP_400_BAD_REQUEST
        )
    except Exception as e:
        return Response(
            {'error': f'Erreur interne: {str(e)}'},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR
        )
    


# views.py
from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.response import Response
from django.db.models import Sum, Count, F, Avg
from django.db import models
from .models import Purchase, Sale, ProductVariant, Product
from .serializers_reports import (
    PurchaseSummarySerializer, 
    SaleDetailSerializer,
    ProductVariantDetailSerializer,PurchaseSummarySerializerPOS
)

class PurchaseViewSetData(viewsets.ModelViewSet):
    """
    Prospects (clients pushcart) avec statistiques des ventes, en lecture seule.
    Superviseur : tous ; commercial : les siens ; autres comptes : aucun.
    """
    http_method_names = ['get', 'head', 'options']
    queryset = Purchase.objects.all()
    serializer_class = PurchaseSummarySerializer

    def get_queryset(self):
        """
        Retourne les purchases avec les statistiques agrégées des sales
        """
        queryset = Purchase.objects.annotate(
            total_sales_amount=Sum('purchases__total_amount', default=0),
            total_sales_quantity=Sum('purchases__quantity', default=0),
            sales_count=Count('purchases'),
            # Nouveaux champs calculés
            total_products=Count('purchases__product_variant', distinct=True),
            total_variants=Count('purchases__product_variant', distinct=False)
        ).select_related('vendor').prefetch_related(
            'purchases__product_variant__product',
            'purchases__product_variant__format'
        )
        user = self.request.user
        return queryset if can_supervise(user) else queryset.filter(vendor__user=user)

    @action(detail=True, methods=['get'])
    def sales_details(self, request, pk=None):
        """
        Retourne toutes les sales pour un purchase spécifique
        avec détails complets des produits
        """
        purchase = self.get_object()
        sales = Sale.objects.filter(customer=purchase).select_related(
            'product_variant__product',
            'product_variant__format',
            'vendor'
        )
        
        serializer = SaleDetailSerializer(sales, many=True)
        
        # Statistiques détaillées
        total_stats = sales.aggregate(
            grand_total_amount=Sum('total_amount'),
            grand_total_quantity=Sum('quantity'),
            total_products=Count('product_variant__product', distinct=True),
            total_variants=Count('product_variant', distinct=True),
            average_price=Avg(F('total_amount') / F('quantity'))
        )
        
        return Response({
            'purchase': {
                'id': purchase.id,
                'full_name': purchase.full_name,
                'zone': purchase.zone,
                'purchase_date': purchase.purchase_date,
                'vendor': purchase.vendor.first_name if purchase.vendor else None
            },
            'sales': serializer.data,
            'statistics': total_stats
        })

    @action(detail=False, methods=['get'])
    def sales_summary(self, request):
        """
        Retourne un résumé de toutes les ventes groupées par purchase
        """
        purchases = self.get_queryset()
        
        # Agrégation globale avec détails produits
        global_stats = Sale.objects.aggregate(
            overall_total_amount=Sum('total_amount'),
            overall_total_quantity=Sum('quantity'),
            total_purchases=Count('customer', distinct=True),
            total_products_sold=Count('product_variant__product', distinct=True),
            total_variants_sold=Count('product_variant', distinct=True)
        )
        
        serializer = self.get_serializer(purchases, many=True)
        
        return Response({
            'purchases': serializer.data,
            'global_statistics': global_stats
        })
    

class PurchaseViewSetDataPOS(viewsets.ModelViewSet):
    """
    Points de vente avec statistiques des ventes, en lecture seule, limités au périmètre de l'utilisateur.
    """
    http_method_names = ['get', 'head', 'options']
    queryset = PointOfSale.objects.all()
    serializer_class = PurchaseSummarySerializerPOS

    def get_queryset(self):
        """
        Retourne les purchases avec les statistiques agrégées des sales
        """
        # Ventes aux boutiques : les pushcarts ont leur propre rapport (clients pushcart / prospects)
        queryset = PointOfSale.objects.filter(
            id__in=points_of_sale_for(self.request.user).values('id')).exclude(type='pushcart').annotate(
            total_sales_amount=Sum('purchasespos__total_amount', default=0),
            total_sales_quantity=Sum('purchasespos__quantity', default=0),
            sales_count=Count('purchasespos'),
            # Nouveaux champs calculés
            total_products=Count('purchasespos__product_variant', distinct=True),
            total_variants=Count('purchasespos__product_variant', distinct=False)
        ).select_related('user').prefetch_related(  # Changé 'vendor' en 'user'
            'purchasespos__product_variant__product',
            'purchasespos__product_variant__format'
        )
        
        return queryset

    @action(detail=True, methods=['get'])
    def sales_details(self, request, pk=None):
        """
        Retourne toutes les sales pour un purchase spécifique
        avec détails complets des produits
        """
        purchase = self.get_object()
        sales = SalePOS.objects.filter(customer=purchase).select_related(
            'product_variant__product',
            'product_variant__format',
            'vendor'
        )
        
        serializer = SaleDetailSerializer(sales, many=True)
        
        # Statistiques détaillées
        total_stats = sales.aggregate(
            grand_total_amount=Sum('total_amount'),
            grand_total_quantity=Sum('quantity'),
            total_products=Count('product_variant__product', distinct=True),
            total_variants=Count('product_variant', distinct=True),
            average_price=Avg(F('total_amount') / F('quantity'))
        )
        
        return Response({
            'purchase': {
                'id': purchase.id,
                'full_name': purchase.name,
                'zone': purchase.address,
                'vendor': purchase.user.first_name if purchase.user else None  # Changé ici aussi
            },
            'sales': serializer.data,
            'statistics': total_stats
        })

    @action(detail=False, methods=['get'])
    def sales_summary(self, request):
        """
        Retourne un résumé de toutes les ventes groupées par purchase
        """
        purchases = self.get_queryset()
        
        # Agrégation globale avec détails produits
        global_stats = SalePOS.objects.aggregate(
            overall_total_amount=Sum('total_amount'),
            overall_total_quantity=Sum('quantity'),
            total_purchases=Count('customer', distinct=True),
            total_products_sold=Count('product_variant__product', distinct=True),
            total_variants_sold=Count('product_variant', distinct=True)
        )
        
        serializer = self.get_serializer(purchases, many=True)
        
        return Response({
            'purchases': serializer.data,
            'global_statistics': global_stats
        })
    
class SaleViewSetPOS(viewsets.ModelViewSet):
    serializer_class = SaleSerializerPOS
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        """
        Retourne uniquement les ventes de l'utilisateur connecté
        """
        qs = SalePOS.objects.all()
        return sales_scope(qs, self.request.user)

    def perform_create(self, serializer):
        """
        Crée une vente et met à jour le stock
        """
        # Get the MobileVendor instance from the authenticated user
        try:
            # Access the MobileVendor instance through the OneToOne relationship
            vendor_instance = self.request.user.mobile_vendor
        except AttributeError:
            # If user doesn't have mobile_vendor attribute
            raise serializers.ValidationError({"error": "Utilisateur non associé à un vendeur mobile"})
        except MobileVendor.DoesNotExist:
            # If the MobileVendor instance doesn't exist for this user
            raise serializers.ValidationError({"error": "Profil vendeur mobile non trouvé pour cet utilisateur"})
        
        self._check_customer(serializer)
        serializer.save(vendor=vendor_instance)
        

    def _check_customer(self, serializer):
        """Le PDV client doit faire partie du périmètre du commercial (cf. scoping.points_of_sale_for)."""
        customer = serializer.validated_data.get("customer")
        if not customer or points_of_sale_for(self.request.user).filter(pk=customer.pk).exists():
            return
        # Commande d'une boutique confiée à ce vendeur-livreur (même hors de ses communes) : il livre ce client-là
        from lanfia.services.network import reserved_buyer
        activity = serializer.validated_data.get("vendor_activity")
        if activity is not None and activity.vendor.user_id == self.request.user.id:
            reserved = reserved_buyer(activity)
            if reserved is not None and reserved.pk == customer.pk:
                return
        raise PermissionDenied("Ce point de vente n'est pas dans votre périmètre.")

    def perform_update(self, serializer):
        """
        Met à jour une vente et ajuste le stock
        """
        self._check_customer(serializer)
        # Sauvegarder l'ancienne quantité pour ajuster le stock
        old_quantity = self.get_object().quantity
        
        # Mettre à jour la vente
        updated_sale = serializer.save()
        
        # Ajuster le stock du produit
        product_variant = updated_sale.product_variant
        
        # Calculer la différence de quantité
        quantity_diff = old_quantity - updated_sale.quantity
        
        # Mettre à jour le stock
        if quantity_diff != 0:
            product_variant.current_stock += quantity_diff
            
            # Vérifier que le stock ne devient pas négatif
            if product_variant.current_stock < 0:
                raise serializers.ValidationError(
                    {"error": "La modification entraînerait un stock négatif"}
                )
            
            product_variant.save()

    def perform_destroy(self, instance):
        """
        Supprime une vente et restaure le stock
        """
        # Restaurer le stock avant de supprimer la vente
        product_variant = instance.product_variant
        product_variant.current_stock += instance.quantity
        product_variant.save()
        
        instance.delete()

    @action(detail=False, methods=['get'], url_path='customer/(?P<customer_id>[^/.]+)')
    def by_customer(self, request, customer_id=None):
        """
        Retourne les ventes pour un client spécifique
        """
        sales = self.get_queryset().filter(customer_id=customer_id)
        serializer = self.get_serializer(sales, many=True)
        return Response(serializer.data)

    @action(detail=False, methods=['get'], url_path='product/(?P<product_variant_id>[^/.]+)')
    def by_product(self, request, product_variant_id=None):
        """
        Retourne les ventes pour une variante de produit spécifique
        """
        sales = self.get_queryset().filter(product_variant_id=product_variant_id)
        serializer = self.get_serializer(sales, many=True)
        return Response(serializer.data)
    @action(detail=False, methods=['get'])
    def summary(self, request):
        """
        Retourne un résumé des ventes
        Permet de filtrer par date (format: YYYY-MM-DD) et par vendeur (vendor_id)
        Par défaut: date d'aujourd'hui et utilisateur connecté
        """
        # Récupérer l'ID du vendeur depuis les paramètres de requête
        vendor_id = request.query_params.get('vendor_id', None)
        
        # Déterminer quel vendeur utiliser
        if vendor_id:
            try:
                vendor = MobileVendor.objects.get(id=vendor_id)
                # Vérifier les permissions si nécessaire
                # if not request.user.has_perm('app.view_vendor_summary', vendor):
                #     return Response({"error": "Permission denied"}, status=status.HTTP_403_FORBIDDEN)
            except MobileVendor.DoesNotExist:
                return Response(
                    {"error": "Vendeur non trouvé"},
                    status=status.HTTP_404_NOT_FOUND
                )
            except ValueError:
                return Response(
                    {"error": "ID de vendeur invalide"},
                    status=status.HTTP_400_BAD_REQUEST
                )
        else:
            # Utiliser l'utilisateur connecté par défaut
            vendor = current_vendor(self.request.user)
        
        # Récupérer le queryset de base filtré par vendeur
        queryset = VendorActivity.objects.filter(vendor=vendor)
        queryset2 = SalePOS.objects.filter(vendor=vendor)
        
        # Récupérer la date depuis les paramètres de requête
        date_param = request.query_params.get('date', None)
        
        if date_param:
            try:
                # Convertir la date string en objet date
                target_date = datetime.strptime(date_param, '%Y-%m-%d').date()
                # Filtrer les ventes pour la date spécifiée
                queryset = queryset.filter(created_at__date=target_date)
            except ValueError:
                return Response(
                    {"error": "Format de date invalide. Utilisez YYYY-MM-DD"},
                    status=status.HTTP_400_BAD_REQUEST
                )
        else:
            # Par défaut, utiliser la date d'aujourd'hui
            today = timezone.now().date()
            #queryset = queryset.filter(created_at__date=today)
        
        # Calculer les statistiques
        total_sales = queryset2.count()

        total_revenue = queryset2.aggregate(total=Sum('total_amount'))['total'] or 0
        total_quantity = queryset2.aggregate(total=Sum('quantity'))['total'] or 0

        # Calcul des totaux à partir du queryset
        totals = queryset.aggregate(
            total_quantity=Sum('quantity_assignes'),
            total_quantite_restant=Sum('quantity_restante')
        )

        total_quantity_assigne = totals['total_quantity'] or 0
        total_quantite_restant = totals['total_quantite_restant'] or 0
        
        # Calculer le nombre de clients uniques
        unique_customers = queryset2.values('customer').distinct().count()
        
        # Produits les plus vendus (top 5)
        top_products = (
            queryset2.values('product_variant__product__name')
            .annotate(total_quantity=Sum('quantity'), total_revenue=Sum('total_amount'))
            .order_by('-total_quantity')[:5]
        )

        vendorID = self.request.user.id

        # CORRECTION: Utiliser l'objet vendor au lieu de vendor_id pour les filtres
        purchases = PointOfSale.objects.filter(user=vendorID)
        sales = SalePOS.objects.filter(vendor=vendor)
        purchase_count = purchases.count()
        sales_count = sales.count()  # On peut réutiliser le queryset existant

        # CORRECTION: Utiliser le queryset existant au lieu de refaire le filtre
        total_amounts = sales.aggregate(total=Sum('total_amount'))['total'] or 0
        total_quantitys = sales.aggregate(total=Sum('quantity'))['total'] or 0

        # Zones les plus actives (top 3)
        # top_zones = (
        #     purchases.values('zone')
        #     .annotate(count=Count('id'), revenue=Sum('amount'))
        #     .order_by('-count')[:3]
        # )
        
        return Response({
            'date': date_param or timezone.now().date().isoformat(),
            'vendor_id': vendor.id,
            'vendor_name': vendor.full_name,
            'total_sales': total_sales,
            'total_revenue': float(total_revenue),
            'total_quantity': total_quantity,
            'total_quantity_assigne':total_quantity_assigne,
            'total_quantite_restant': total_quantite_restant,
            'unique_customers': unique_customers,
            'average_sale_amount': float(total_revenue / total_sales) if total_sales > 0 else 0,
            'top_products': list(top_products),
            # 'top_zones': list(top_zones),
            'purchase_count': purchase_count,
            'sales_count': sales_count,
            'total_amounts': float(total_amounts),
            'total_quantitys': total_quantitys
        })
    @action(detail=False, methods=['get'])
    def performance(self, request):
        """
        Retourne les performances mensuelles avec:
        - Nombre de clients par mois
        - Montant total vendu par mois
        - Nombre de produits vendus par mois
        - Calculs de performance mensuels
        Permet de filtrer par vendeur (vendor_id) et par période
        """
        # Récupérer l'ID du vendeur depuis les paramètres de requête
        vendor_id = request.query_params.get('vendor_id', None)
        
        # Déterminer quel vendeur utiliser
        if vendor_id:
            try:
                vendor = MobileVendor.objects.get(id=vendor_id)
            except MobileVendor.DoesNotExist:
                return Response(
                    {"error": "Vendeur non trouvé"},
                    status=status.HTTP_404_NOT_FOUND
                )
            except ValueError:
                return Response(
                    {"error": "ID de vendeur invalide"},
                    status=status.HTTP_400_BAD_REQUEST
                )
        else:
            # Utiliser l'utilisateur connecté par défaut
            vendor = current_vendor(self.request.user)
        
        # Récupérer les dates de début et fin depuis les paramètres de requête
        start_date_param = request.query_params.get('start_date')
        end_date_param = request.query_params.get('end_date')
        
        # Définir la période par défaut (6 derniers mois)
        if not start_date_param or not end_date_param:
            end_date = timezone.now().date()
            start_date = end_date - timedelta(days=180)  # 6 mois
        else:
            try:
                start_date = datetime.strptime(start_date_param, '%Y-%m-%d').date()
                end_date = datetime.strptime(end_date_param, '%Y-%m-%d').date()
            except ValueError:
                return Response(
                    {"error": "Format de date invalide. Utilisez YYYY-MM-DD"},
                    status=status.HTTP_400_BAD_REQUEST
                )
        
        sales_queryset = SalePOS.objects.filter(
        vendor=vendor,
        created_at__date__gte=start_date,
        created_at__date__lte=end_date
        )
        
        # Données globales (tous vendeurs)
        sales_queryset_TT = SalePOS.objects.filter(
            created_at__date__gte=start_date,
            created_at__date__lte=end_date
        )
        
        # Agrégation des données du vendeur par mois
        monthly_data = (
            sales_queryset
            .annotate(
                year=ExtractYear('created_at'),
                month=ExtractMonth('created_at')
            )
            .values('year', 'month')
            .annotate(
                total_customers=Count('customer', distinct=True),
                total_revenue=Sum('total_amount'),
                total_products_sold=Sum('quantity'),
                total_sales=Count('id')
            )
            .order_by('year', 'month')
        )
        
        # Agrégation des données globales par mois
        monthly_data_TT = (
            sales_queryset_TT
            .annotate(
                year=ExtractYear('created_at'),
                month=ExtractMonth('created_at')
            )
            .values('year', 'month')
            .annotate(
                total_customers_TT=Count('customer', distinct=True),
                total_revenue_TT=Sum('total_amount'),
                total_products_sold_TT=Sum('quantity'),
                total_sales_TT=Count('id')
            )
            .order_by('year', 'month')
        )
        
        # Convertir monthly_data_TT en dictionnaire pour accès facile
        tt_dict = {
            (item['year'], item['month']): {
                'total_revenue_TT': item['total_revenue_TT'],
                'total_customers_TT': item['total_customers_TT'],
                'total_products_sold_TT': item['total_products_sold_TT'],
                'total_sales_TT': item['total_sales_TT']
            }
            for item in monthly_data_TT
        }
        
        # Calcul des indicateurs de performance mensuels
        performance_data = []
        for data in monthly_data:
            month_date = date(data['year'], data['month'], 1)
            month_name = month_date.strftime('%B %Y')
            
            # Récupérer les données TT correspondantes
            tt_data = tt_dict.get((data['year'], data['month']), {})
            
            # PERFORMANCE: Ratio entre les revenus du vendeur et les revenus globaux
            # Indique la part de marché du vendeur
            performance_ratio = (
                data['total_revenue'] / tt_data.get('total_revenue_TT', 1) 
                if tt_data.get('total_revenue_TT', 0) > 0 else 0
            )
            
            # PANIER MOYEN: Basé sur les clients du vendeur (logique métier)
            average_basket = (
                data['total_revenue'] / data['total_customers'] 
                if data['total_customers'] > 0 else 0
            )
            
            performance_data.append({
                'month': month_name,
                'year': data['year'],
                'month_number': data['month'],
                'total_customers': data['total_customers'],
                'total_revenue': float(data['total_revenue'] or 0),
                'total_revenue_TT': float(tt_data.get('total_revenue_TT', 0) or 0),  # Utiliser tt_data
                'total_products_sold': data['total_products_sold'] or 0,
                'total_sales': data['total_sales'],
                'performance_ratio': float(performance_ratio),
                'average_basket': float(average_basket),
                'revenue_per_customer': (
                    float(data['total_revenue'] / data['total_customers']) 
                    if data['total_customers'] > 0 else 0
                )
            })
        
        # Calcul des totaux globaux
        total_summary = {
            'period_start': start_date.isoformat(),
            'period_end': end_date.isoformat(),
            'total_customers': sum(item['total_customers'] for item in performance_data),
            'total_revenue': sum(item['total_revenue'] for item in performance_data),
            'total_products_sold': sum(item['total_products_sold'] for item in performance_data),
            'total_sales': sum(item['total_sales'] for item in performance_data),
            'overall_performance': (
                sum(item['total_revenue'] for item in performance_data) / 
                sum(item['total_revenue_TT'] for item in performance_data) 
                if sum(item['total_revenue_TT'] for item in performance_data) > 0 else 0
            )
        }
        
        return Response({
            'vendor_id': vendor.id,
            'vendor_name': vendor.full_name,
            'period': {
                'start_date': start_date.isoformat(),
                'end_date': end_date.isoformat()
            },
            'monthly_performance': performance_data,
            'summary': total_summary,
            'performance_indicators': {
                'best_month': max(performance_data, key=lambda x: x['total_revenue']) if performance_data else None,
                'worst_month': min(performance_data, key=lambda x: x['total_revenue']) if performance_data else None,
                'growth_rate': self.calculate_growth_rate(performance_data) if len(performance_data) >= 2 else 0
            }
        })

    def calculate_growth_rate(self, performance_data):
        """
        Calcule le taux de croissance entre le premier et le dernier mois
        """
        if len(performance_data) < 2:
            return 0
        
        # Trier par année et mois pour être sûr de l'ordre
        sorted_data = sorted(performance_data, key=lambda x: (x['year'], x['month_number']))
        
        first_month = sorted_data[0]['total_revenue']
        last_month = sorted_data[-1]['total_revenue']
        
        if first_month == 0:
            return 0
        
        growth_rate = ((last_month - first_month) / first_month) * 100
        return float(growth_rate)
    


from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.response import Response
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework.filters import SearchFilter
from .models import District, Ville, Quartier
from .serializers import DistrictSerializer, VilleSerializer, QuartierSerializer

class DistrictViewSet(viewsets.ModelViewSet):
    queryset = District.objects.all()
    serializer_class = DistrictSerializer
    filter_backends = [DjangoFilterBackend, SearchFilter]
    search_fields = ['nom']
    
    @action(detail=True, methods=['get'])
    def villes(self, request, pk=None):
        district = self.get_object()
        villes = Ville.objects.filter(district=district)
        serializer = VilleSerializer(villes, many=True)
        return Response(serializer.data)

class VilleViewSet(viewsets.ModelViewSet):
    queryset = Ville.objects.all()
    serializer_class = VilleSerializer
    filter_backends = [DjangoFilterBackend, SearchFilter]
    filterset_fields = ['district']
    search_fields = ['nom']
    
    @action(detail=True, methods=['get'])
    def quartiers(self, request, pk=None):
        ville = self.get_object()
        quartiers = Quartier.objects.filter(ville=ville)
        serializer = QuartierSerializer(quartiers, many=True)
        return Response(serializer.data)

class QuartierViewSet(viewsets.ModelViewSet):
    queryset = Quartier.objects.all()
    serializer_class = QuartierSerializer
    filter_backends = [DjangoFilterBackend, SearchFilter]
    filterset_fields = ['ville']
    search_fields = ['nom']


class PortefeuillePOSViewSet(viewsets.ModelViewSet):
    queryset = PortefeuillePOS.objects.all().prefetch_related('points_of_sale', 'utilisateurs')
    serializer_class = PortefeuillePOSSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        if user.is_superuser:
            return self.queryset.all()
        return self.queryset.filter(owner=user)

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context['request'] = self.request
        return context

class MobileVendorProfileGenericView(generics.RetrieveUpdateAPIView):
    """
    Version utilisant les vues génériques de DRF
    """
    serializer_class = MobileVendorSerializer
    permission_classes = [permissions.IsAuthenticated]
    
    def get_object(self):
        return get_object_or_404(MobileVendor, user=self.request.user)
