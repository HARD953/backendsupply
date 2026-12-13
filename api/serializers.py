from rest_framework import serializers
from .models import (
    Category, Supplier, PointOfSale, Permission, Role, UserProfile,
    Product, ProductFormat, ProductVariant, ProductImage, StockMovement, 
    Order, OrderItem, Dispute, Token, TokenTransaction, Notification, Sale
)
from django.contrib.auth.models import User
from django.db.models import Count, Sum
from datetime import datetime, timedelta
from django.utils import timezone



class CategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = Category
        fields = ['id', 'name', 'description', 'image']

class SupplierSerializer(serializers.ModelSerializer):
    class Meta:
        model = Supplier
        fields = ['id', 'name', 'contact', 'address', 'email', 'logo', 'created_at']

class PointOfSaleSerializer(serializers.ModelSerializer):
    user = serializers.PrimaryKeyRelatedField(read_only=True, default=serializers.CurrentUserDefault())

    class Meta:
        model = PointOfSale
        fields = [
            'id', 'name', 'owner', 'phone', 'email', 'address', 'latitude', 'longitude',
            'district', 'region', 'commune', 'type', 'status', 'registration_date',
            'turnover', 'monthly_orders', 'evaluation_score', 'created_at', 'updated_at', 'user','avatar','brander','marque_brander','branding_image'
        ]


class PermissionSerializer(serializers.ModelSerializer):
    class Meta:
        model = Permission
        fields = ['id', 'name', 'category', 'description']

class RoleSerializer(serializers.ModelSerializer):
    permissions = PermissionSerializer(many=True, read_only=True)
    users = serializers.IntegerField(source='users.count', read_only=True)

    class Meta:
        model = Role
        fields = ['id', 'name', 'description', 'color', 'permissions', 'users', 'rights', *Role.MENU_PERMISSIONS]

    def validate_rights(self, value):
        """{module: {create, update, delete, export}} : modules et actions connus seulement."""
        if not isinstance(value, dict):
            raise serializers.ValidationError("Format attendu : {module: {action: true|false}}.")
        clean = {}
        for module, actions in value.items():
            if module not in Role.MENU_PERMISSIONS or not isinstance(actions, dict):
                continue
            clean[module] = {a: bool(actions.get(a)) for a in Role.ACTIONS}
        return clean
        
from django.contrib.auth.hashers import make_password

class UserSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ['id', 'username', 'email', 'first_name', 'last_name', 'password']
        extra_kwargs = {
            'password': {'write_only': True, 'required': True},
            'username': {'required': True},
            'email': {'required': True}
        }

    def create(self, validated_data):
        validated_data['password'] = make_password(validated_data['password'])
        return super().create(validated_data)
    
class PointOfSaleNameSerializer(serializers.ModelSerializer):
    class Meta:
        model = PointOfSale
        fields = ['id', 'name']

from rest_framework import serializers
from django.contrib.auth.models import User
from django.contrib.auth.hashers import make_password
from .models import UserProfile, Role, PointOfSale

class UserCreateSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, required=True)
    
    class Meta:
        model = User
        fields = ['username', 'email', 'first_name', 'last_name', 'password']
        extra_kwargs = {
            'username': {'required': True},
            'email': {'required': True},
            'password': {'required': True}
        }

class PointOfSaleSerializerCreate(serializers.ModelSerializer):
    class Meta:
        model = PointOfSale
        # on inclut tous les champs sauf "user"
        exclude = ('user',)
        
        # champs en lecture seule
        read_only_fields = (
            'created_at',
            'updated_at'
        )

class PointOfSaleSerializer(serializers.ModelSerializer):
    class Meta:
        model = PointOfSale
        fields = ['id', 'name', 'phone', 'email', 'address', 'type', 'registration_date']

# class UserProfileSerializer(serializers.ModelSerializer):
#     user = UserCreateSerializer(required=True)
    
#     # CORRECTION ICI : Utiliser le serializer au lieu de PrimaryKeyRelatedField
#     points_of_sale = PointOfSaleSerializer(many=True, read_only=True)
    
#     # Champ pour l'écriture des points de vente (garder PrimaryKeyRelatedField pour l'écriture)
#     points_of_sale_ids = serializers.PrimaryKeyRelatedField(
#         queryset=PointOfSale.objects.all(),
#         many=True,
#         source='points_of_sale',
#         write_only=True,
#         required=False
#     )
    
#     role_name = serializers.CharField(source='role.name', read_only=True)
    
#     # Champ pour l'écriture du rôle
#     role_id = serializers.PrimaryKeyRelatedField(
#         queryset=Role.objects.all(), 
#         source='role', 
#         write_only=True,
#         required=False,
#         allow_null=True
#     )

#     class Meta:
#         model = UserProfile
#         fields = [
#             'id', 'user', 'phone', 'location', 'role', 'join_date', 
#             'last_login', 'status', 'avatar', 'points_of_sale', 'points_of_sale_ids',
#             'establishment_name', 'establishment_phone', 'establishment_email',
#             'establishment_address', 'establishment_type', 'establishment_registration_date',
#             'owner',
#             # Champs supplémentaires
#             'role_name',
#             # Champs write-only
#             'role_id'
#         ]
#         read_only_fields = ['join_date', 'last_login', 'owner']

#     def create(self, validated_data):
#         # Extraire les données de l'utilisateur
#         user_data = validated_data.pop('user')
        
#         # Vérifier que l'username n'existe pas déjà
#         if User.objects.filter(username=user_data['username']).exists():
#             raise serializers.ValidationError({"username": "Cet username existe déjà."})
        
#         # Vérifier que l'email n'existe pas déjà
#         if User.objects.filter(email=user_data['email']).exists():
#             raise serializers.ValidationError({"email": "Cet email existe déjà."})
        
#         # Extraire les points de vente
#         points_of_sale = validated_data.pop('points_of_sale', [])
        
#         # Créer le nouvel utilisateur
#         password = user_data.pop('password')
#         user = User.objects.create(**user_data)
#         user.set_password(password)
#         user.save()
        
#         # Récupérer l'owner (utilisateur connecté) depuis le contexte
#         owner = self.context['request'].user
        
#         # Créer le profil utilisateur avec l'owner
#         user_profile = UserProfile.objects.create(
#             user=user, 
#             owner=owner,
#             **validated_data
#         )
        
#         # Ajouter les points de vente
#         if points_of_sale:
#             user_profile.points_of_sale.set(points_of_sale)
        
#         return user_profile

#     def update(self, instance, validated_data):
#         # Mettre à jour les données de l'utilisateur si fournies
#         user_data = validated_data.pop('user', None)
#         if user_data:
#             user = instance.user
#             for attr, value in user_data.items():
#                 if attr == 'password':
#                     user.set_password(value)
#                 else:
#                     setattr(user, attr, value)
#             user.save()
        
#         # Mettre à jour les points de vente
#         points_of_sale = validated_data.pop('points_of_sale', None)
        
#         # Mettre à jour le profil
#         for attr, value in validated_data.items():
#             setattr(instance, attr, value)
        
#         instance.save()
        
#         if points_of_sale is not None:
#             instance.points_of_sale.set(points_of_sale)
        
#         return instance



class UserProfileSerializer(serializers.ModelSerializer):
    user = UserCreateSerializer(required=True)
 
    # Lecture : retourne les objets complets
    points_of_sale = PointOfSaleSerializer(many=True, read_only=True)
 
    # Écriture : accepte une liste d'IDs entiers
    points_of_sale_ids = serializers.PrimaryKeyRelatedField(
        queryset=PointOfSale.objects.all(),
        many=True,
        source='points_of_sale',
        write_only=True,
        required=False
    )
 
    # Lecture du nom du rôle
    role_name = serializers.CharField(source='role.name', read_only=True)
 
    # Écriture du rôle via son PK
    role_id = serializers.PrimaryKeyRelatedField(
        queryset=Role.objects.all(),
        source='role',
        write_only=True,
        required=False,
        allow_null=True
    )
 
    # ⚠️ FIX : 'role' en lecture seule (ne pas l'inclure en écriture car role_id le gère)
    role = serializers.PrimaryKeyRelatedField(read_only=True)
 
    class Meta:
        model = UserProfile
        fields = [
            'id', 'user', 'phone', 'location',
            'role',           # read_only → retourne l'ID du rôle
            'role_id',        # write_only → pour créer/modifier le rôle
            'role_name',      # read_only → nom lisible du rôle
            'join_date', 'last_login', 'status', 'avatar',
            'points_of_sale',     # read_only → objets complets
            'points_of_sale_ids', # write_only → liste d'IDs
            'establishment_name', 'establishment_phone', 'establishment_email',
            'establishment_address', 'establishment_type',
            'establishment_registration_date', 'owner',
        ]
        read_only_fields = ['join_date', 'last_login', 'owner']
 
    def validate_role_id(self, role):
        """Un compte ne peut donner que des droits qu'il possède lui-même (jamais SuperU, sauf par SuperU)."""
        from .access import menu_flags
        from .scoping import is_super_user
        requester = self.context['request'].user
        if role is None or is_super_user(requester):
            return role
        if role.name == 'SuperU':
            raise serializers.ValidationError("Seule l'équipe LanfiaLink peut attribuer le rôle SuperU.")
        extra = {n for n in Role.MENU_PERMISSIONS if getattr(role, n, False)} - menu_flags(requester)
        if extra:
            raise serializers.ValidationError(
                f"Ce rôle donne des droits que vous n'avez pas : {', '.join(sorted(extra))}.")
        return role

    def validate_points_of_sale_ids(self, points_of_sale):
        """On ne peut rattacher un utilisateur qu'à des points de vente de son propre périmètre."""
        from .scoping import points_of_sale_for
        allowed = set(points_of_sale_for(self.context['request'].user).values_list('id', flat=True))
        outside = [p.id for p in points_of_sale if p.id not in allowed]
        if outside:
            raise serializers.ValidationError("Certains points de vente sont hors de votre périmètre.")
        return points_of_sale

    def create(self, validated_data):
        user_data = validated_data.pop('user')
        points_of_sale = validated_data.pop('points_of_sale', [])
 
        # Vérifications d'unicité
        if User.objects.filter(username=user_data['username']).exists():
            raise serializers.ValidationError({"username": "Cet username existe déjà."})
        if User.objects.filter(email=user_data['email']).exists():
            raise serializers.ValidationError({"email": "Cet email existe déjà."})
 
        password = user_data.pop('password')
        user = User.objects.create(**user_data)
        user.set_password(password)
        user.save()
 
        owner = self.context['request'].user
 
        user_profile = UserProfile.objects.create(
            user=user,
            owner=owner,
            **validated_data
        )
 
        if points_of_sale:
            user_profile.points_of_sale.set(points_of_sale)
 
        return user_profile
 
    def update(self, instance, validated_data):
        user_data = validated_data.pop('user', None)
 
        if user_data:
            user = instance.user
            for attr, value in user_data.items():
                if attr == 'password':
                    # ⚠️ FIX : n'écraser le mot de passe que s'il est non vide
                    if value and value.strip():
                        user.set_password(value)
                else:
                    setattr(user, attr, value)
            user.save()
 
        points_of_sale = validated_data.pop('points_of_sale', None)
 
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
 
        instance.save()
 
        if points_of_sale is not None:
            instance.points_of_sale.set(points_of_sale)
 
        return instance

from rest_framework import serializers
from django.contrib.auth.models import User
from .models import UserProfile, Role, PointOfSale
from django.db import IntegrityError

class UserCreateSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, required=True)
    
    class Meta:
        model = User
        fields = ['username', 'email', 'first_name', 'last_name', 'password']
        extra_kwargs = {
            'username': {'required': True},
            'email': {'required': True},
            'password': {'required': True}
        }

class PointOfSaleSerializer(serializers.ModelSerializer):
    class Meta:
        model = PointOfSale
        fields = ['id', 'name', 'phone', 'email', 'address', 'type', 'registration_date']

# class UserProfileSerializer(serializers.ModelSerializer):
#     user = UserCreateSerializer(required=True)
#     # points_of_sale_name = PointOfSaleSerializer(many=True, read_only=True)  # Pour la lecture
#     role_name = serializers.CharField(source='role.name', read_only=True)
#     point_of_sale_name = serializers.CharField(source='point_of_sale.name', read_only=True)
    
#     # Champs pour l'écriture - UTILISEZ LE MÊME NOM QUE LE MODÈLE
#     points_of_sale = serializers.PrimaryKeyRelatedField(  # ← Même nom que le champ ManyToMany
#         queryset=PointOfSale.objects.all(),
#         many=True,
#         required=False,
#         write_only=False  # ← Changez à False pour permettre lecture et écriture
#     )
#     role_id = serializers.PrimaryKeyRelatedField(
#         queryset=Role.objects.all(), 
#         source='role', 
#         write_only=True,
#         required=False,
#         allow_null=True
#     )

#     class Meta:
#         model = UserProfile
#         fields = [
#             'id', 'user', 'phone', 'location', 'role', 'join_date',
#             'last_login', 'status', 'avatar', 'points_of_sale',
#             'establishment_name', 'establishment_phone', 'establishment_email','point_of_sale_name',
#             'establishment_address', 'establishment_type', 'establishment_registration_date',
#             'owner',
#             # Champs supplémentaires
#             'role_name',
#             # Champs write-only
#             'role_id'
#         ]
#         read_only_fields = ['join_date', 'last_login', 'owner']

#     def create(self, validated_data):
#         # Extraire les données de l'utilisateur
#         user_data = validated_data.pop('user')
        
#         # Vérifier que l'username n'existe pas déjà
#         if User.objects.filter(username=user_data['username']).exists():
#             raise serializers.ValidationError({"username": "Cet username existe déjà."})
        
#         # Vérifier que l'email n'existe pas déjà
#         if User.objects.filter(email=user_data['email']).exists():
#             raise serializers.ValidationError({"email": "Cet email existe déjà."})
        
#         # Extraire les points de vente - le champ s'appelle points_of_sale
#         points_of_sale = validated_data.pop('points_of_sale', [])
        
#         # Créer le nouvel utilisateur
#         password = user_data.pop('password')
#         user = User.objects.create(**user_data)
#         user.set_password(password)
#         user.save()
        
#         # Récupérer l'owner (utilisateur connecté) depuis le contexte
#         owner = self.context['request'].user
        
#         # Créer le profil utilisateur avec l'owner
#         user_profile = UserProfile.objects.create(
#             user=user, 
#             owner=owner,
#             **validated_data
#         )
        
#         # Ajouter les points de vente
#         if points_of_sale:
#             user_profile.points_of_sale.set(points_of_sale)
        
#         return user_profile

#     def update(self, instance, validated_data):
#         # Mettre à jour les données de l'utilisateur si fournies
#         user_data = validated_data.pop('user', None)
#         if user_data:
#             user = instance.user
#             for attr, value in user_data.items():
#                 if attr == 'password':
#                     user.set_password(value)
#                 else:
#                     setattr(user, attr, value)
#             user.save()
        
#         # Mettre à jour les points de vente
#         points_of_sale = validated_data.pop('points_of_sale', None)
        
#         # Mettre à jour le profil
#         for attr, value in validated_data.items():
#             setattr(instance, attr, value)
        
#         instance.save()
        
#         if points_of_sale is not None:
#             instance.points_of_sale.set(points_of_sale)
        
#         return instance

# class UserProfileSerializer(serializers.ModelSerializer):
#     role = RoleSerializer(read_only=True)
#     username = serializers.CharField(source='user.username', read_only=True)
#     email = serializers.EmailField(source='user.email', read_only=True)

#     class Meta:
#         model = UserProfile
#         fields = [
#             'id', 'username', 'email', 'phone', 'location', 'role',
#             'join_date', 'last_login', 'status', 'avatar'
#         ]

class ProductFormatSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProductFormat
        fields = ['id', 'name', 'description']

class ProductImageSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProductImage
        fields = ['id', 'image', 'caption', 'is_featured', 'order']


class SimpleProductSerializer1(serializers.ModelSerializer):
    class Meta:
        model = Product
        fields = ['id', 'name', 'sku', 'status']

class ThumbnailField(serializers.SerializerMethodField):
    """Vignette 128 px du produit (api/product_images.py) : `kind` = 'variant' | 'product', `path` vers l'objet."""

    def __init__(self, kind='variant', path=None, **kwargs):
        self.kind, self.path = kind, path
        super().__init__(**kwargs)

    def bind(self, field_name, parent):
        super().bind(field_name, parent)
        self.method_name = None

    def to_representation(self, obj):
        from .product_images import product_thumb, variant_thumb
        for attr in (self.path.split('.') if self.path else []):
            obj = getattr(obj, attr, None)
            if obj is None:
                return None
        request = self.context.get('request')
        return product_thumb(obj, request) if self.kind == 'product' else variant_thumb(obj, request)


class ProductVariantSerializer(serializers.ModelSerializer):
    format = ProductFormatSerializer(read_only=True)
    format_id = serializers.PrimaryKeyRelatedField(
        # queryset=ProductFormat.objects.all(), source='format', write_only=True, allow_null=True,
        queryset=ProductFormat.objects.all(), 
        source='format', 
        write_only=True, 
        allow_null=True
    )
    product = SimpleProductSerializer1(read_only=True)
    product_id = serializers.PrimaryKeyRelatedField(
        queryset=Product.objects.all(),
        source='product',
        write_only=True,
        required=True  # Ajout de required=True pour s'assurer que product_id est toujours fourni
    )

    thumbnail = ThumbnailField()

    # En dépôt = disponible + réservé par des commandes pas encore parties
    on_hand = serializers.IntegerField(read_only=True)

    class Meta:
        model = ProductVariant
        fields = [
            'id', 'product', 'product_id', 'format', 'format_id', 
            'current_stock', 'reserved_stock', 'on_hand', 'min_stock', 'max_stock', 'price', 'barcode', 'image', 'thumbnail',
            'unit_weight_kg', 'unit_volume_l',
        ]
        read_only_fields = ['reserved_stock', 'on_hand']

class ProductSerializer(serializers.ModelSerializer):
    category = CategorySerializer(read_only=True)
    category_id = serializers.PrimaryKeyRelatedField(
        queryset=Category.objects.all(), source='category', write_only=True
    )
    supplier = SupplierSerializer(read_only=True)
    supplier_id = serializers.PrimaryKeyRelatedField(
        queryset=Supplier.objects.all(), source='supplier', write_only=True
    )
    point_of_sale = PointOfSaleSerializer(read_only=True)
    point_of_sale_id = serializers.PrimaryKeyRelatedField(
        queryset=PointOfSale.objects.all(), source='point_of_sale', write_only=True
    )
    variants = ProductVariantSerializer(many=True, read_only=True)
    images = ProductImageSerializer(many=True, read_only=True)
    thumbnail = ThumbnailField(kind='product')
    # format_id = serializers.PrimaryKeyRelatedField(
    #     queryset=ProductFormat.objects.all(), source='format', write_only=True, allow_null=True
    # )

    class Meta:
        model = Product
        fields = [
            'id', 'name', 'category', 'category_id', 'sku', 'supplier', 'supplier_id',
            'point_of_sale', 'point_of_sale_id', 'description', 'status', 'main_image', 'thumbnail',
            'last_updated', 'created_at', 'variants', 'images'
        ]

    def validate(self, data):
        # Chaque produit a une image : elle s'affiche (en vignette) partout où il est cité
        if self.instance is None and not data.get('main_image'):
            raise serializers.ValidationError({'main_image': "Ajoutez une photo du produit."})
        return data

class SimpleProductSerializer(serializers.ModelSerializer):
    thumbnail = ThumbnailField(kind='product')  # vignette des cartes « Produits en alerte »

    class Meta:
        model = Product
        fields = ['id', 'name', 'sku', 'status', 'thumbnail']

def movement_origin(m):
    """Libellé de l'opération qui a fait bouger le stock (« Commande #12 · Transfert #4 », « Inventaire #3 »…)."""
    parts = []
    if m.order_id:
        parts.append(f"Commande #{m.order_id}")
    if m.transfer_id:
        parts.append(f"Transfert #{m.transfer_id}")
    if m.supplier_order_id:
        parts.append(f"Achat fabricant #{m.supplier_order_id}")
    if m.stock_count_id:
        parts.append(f"Inventaire #{m.stock_count_id}")
    return " · ".join(parts) or "Saisie manuelle"


class StockMovementSerializer(serializers.ModelSerializer):
    # Champs en lecture seule
    product_variant = ProductVariantSerializer(read_only=True)
    product_name = serializers.CharField(source='product_variant.product.name', read_only=True)
    user = serializers.CharField(source='user.username', read_only=True)
    # Opération à l'origine du mouvement (commande, transfert, achat fabricant, inventaire), en clair
    origin = serializers.SerializerMethodField()

    def get_origin(self, obj):
        return movement_origin(obj)
    
    # Champs en écriture seule pour la création
    product_variant_id = serializers.PrimaryKeyRelatedField(
        queryset=ProductVariant.objects.all(), 
        source='product_variant', 
        write_only=True
    )

    class Meta:
        model = StockMovement
        fields = [
            'id', 'product_variant', 'product_variant_id', 'product_name',
            'type', 'quantity', 'date', 'reason', 'user', 'created_at',
            'order', 'transfer', 'supplier_order', 'stock_count', 'origin'
        ]
        read_only_fields = ['id', 'user', 'created_at', 'order', 'transfer', 'supplier_order', 'stock_count']

    def validate_quantity(self, value):
        """Valider que la quantité est positive"""
        if value <= 0:
            raise serializers.ValidationError("La quantité doit être supérieure à 0")
        return value

    def validate(self, data):
        """Validation personnalisée"""
        product_variant = data.get('product_variant')
        movement_type = data.get('type')
        quantity = data.get('quantity')

        # Vérifier que pour une sortie, on a assez de stock
        if movement_type == 'sortie' and product_variant:
            if quantity > product_variant.current_stock:
                raise serializers.ValidationError({
                    "quantity": f"Stock insuffisant. Stock actuel: {product_variant.current_stock}"
                })

        return data

        

class OrderItemSerializer(serializers.ModelSerializer):
    product_variant = ProductVariantSerializer(read_only=True)
    product_variant_id = serializers.PrimaryKeyRelatedField(
        queryset=ProductVariant.objects.all(),
        source='product_variant',
        write_only=True
    )
    product_name = serializers.CharField(source='product_variant.product.name', read_only=True)
    name = serializers.CharField(required=False)
    thumbnail = ThumbnailField(path='product_variant')
    # Lots d'où sont partis les produits (premier périmé, premier sorti)
    lots = serializers.SerializerMethodField()

    def get_lots(self, obj):
        return [{'lot': l.lot.lot_number, 'expiry_date': l.lot.expiry_date, 'quantity': l.quantity}
                for l in obj.lots.select_related('lot')]

    class Meta:
        model = OrderItem
        fields = [
            'id', 'product_variant', 'product_variant_id', 'product_name', 'thumbnail',
            'name', 'quantity', 'price', 'total','quantity_affecte', 'quantity_received', 'quantity_backorder', 'lots'
        ]
        extra_kwargs = {
            'total': {'required': False},
            'price': {'required': False}
        }
        read_only_fields = ['quantity_affecte']

    def validate(self, data):
        product_variant = data.get('product_variant')
        quantity = data.get('quantity')

        if not product_variant or not quantity:
            raise serializers.ValidationError("Product variant and quantity are required")

        # Calculate total automatically
        data['total'] = str(float(product_variant.price) * quantity)
        
        # Generate name if not provided
        if 'name' not in data or not data['name']:
            data['name'] = (
                f"{product_variant.product.name} - "
                f"{product_variant.format.name if product_variant.format else 'No format'}"
            )
        
        return data

class OrderSerializer(serializers.ModelSerializer):
    items = OrderItemSerializer(many=True)
    point_of_sale = serializers.PrimaryKeyRelatedField(
        queryset=PointOfSale.objects.all(),
        required=False,
        allow_null=True
    )
    point_of_sale_details = PointOfSaleSerializer(
        source='point_of_sale',
        read_only=True
    )
    # Boutique acheteuse (commande passée depuis LanfiaLink Commerce) : c'est elle qui paie.
    buyer_pos_details = serializers.SerializerMethodField()

    def get_buyer_pos_details(self, obj):
        b = obj.buyer_pos
        return {'id': b.id, 'name': b.name, 'commune': b.commune} if b else None

    # Reliquat encore dû, commandes de reliquat créées, validation, annulation
    backorder_units = serializers.SerializerMethodField()
    backorders = serializers.SerializerMethodField()
    approval_status_label = serializers.CharField(source='get_approval_status_display', read_only=True)
    kind_label = serializers.CharField(source='get_kind_display', read_only=True)

    def get_backorder_units(self, obj):
        return sum(i.quantity_backorder for i in obj.items.all())

    def get_backorders(self, obj):
        return list(obj.backorders.values_list('id', flat=True))

    # Commercial à qui la commande est confiée (il la livre en la vendant au client)
    assigned_vendor = serializers.SerializerMethodField()

    def get_assigned_vendor(self, obj):
        if obj.kind != 'commande':
            return None
        a = next(iter(obj.vendor_activities.all()), None)
        return {'id': a.vendor_id, 'name': f"{a.vendor.first_name} {a.vendor.last_name}".strip()} if a else None

    class Meta:
        model = Order
        fields = [
            'id','point_of_sale', 'buyer_pos', 'buyer_pos_details',
            'point_of_sale_details', 'status', 'total', 'date', 
            'delivery_date', 'priority', 'notes', 'created_at', 
            'updated_at', 'items','customer',
            'kind', 'kind_label', 'approval_status', 'approval_status_label', 'approval_note', 'cancel_reason',
            'backorder_of', 'backorder_units', 'backorders', 'assigned_vendor',
        ]
        read_only_fields = ['status', 'total', 'created_at', 'updated_at','customer', 'buyer_pos', 'kind', 'approval_status',
                            'approval_note', 'cancel_reason', 'backorder_of']

    def validate(self, data):
        items = data.get('items', [])
        if not items:
            raise serializers.ValidationError("At least one item is required")

        # Determine point_of_sale from first item if not provided
        if 'point_of_sale' not in data or not data['point_of_sale']:
            first_item = items[0]
            product_variant = first_item.get('product_variant')
            if not product_variant:
                raise serializers.ValidationError("Product variant is required in items")
            data['point_of_sale'] = product_variant.product.point_of_sale

        # Verify all items belong to the same point_of_sale
        # point_of_sale = data['point_of_sale']
        # for item in items:
        #     item_variant = item.get('product_variant')
        #     if item_variant.product.point_of_sale != point_of_sale:
        #         raise serializers.ValidationError(
        #             "All items must belong to the same point of sale"
        #         )

        # Calculate order total
        total = sum(
            float(item.get('product_variant').price) * item.get('quantity', 0)
            for item in items
        )
        data['total'] = str(total)

        return data

    def create(self, validated_data):
        items_data = validated_data.pop('items')
        order = Order.objects.create(**validated_data)

        for item_data in items_data:
            product_variant = item_data['product_variant']
            OrderItem.objects.create(
                order=order,
                product_variant=product_variant,
                quantity=item_data['quantity'],
                price=product_variant.price,
                total=float(product_variant.price) * item_data['quantity'],
                name=item_data.get('name', 
                    f"{product_variant.product.name} - "
                    f"{product_variant.format.name if product_variant.format else ''}"
                )
            )

        return order

    def update(self, instance, validated_data):
        items_data = validated_data.pop('items', None)
        
        # Update order fields
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()

        # Update or recreate items if provided
        if items_data is not None:
            instance.items.all().delete()
            for item_data in items_data:
                product_variant = item_data['product_variant']
                OrderItem.objects.create(
                    order=instance,
                    product_variant=product_variant,
                    quantity=item_data['quantity'],
                    price=product_variant.price,
                    total=float(product_variant.price) * item_data['quantity'],
                    name=item_data.get('name', 
                        f"{product_variant.product.name} - "
                        f"{product_variant.format.name if product_variant.format else ''}"
                    )
                )

        return instance

class DisputeSerializer(serializers.ModelSerializer):
    order = OrderSerializer(read_only=True)
    order_id = serializers.IntegerField(source='order.id', write_only=True, allow_null=True)
    complainant = serializers.CharField(source='complainant.username', read_only=True)
    complainant_id = serializers.PrimaryKeyRelatedField(
        queryset=User.objects.all(), source='complainant', write_only=True, allow_null=True
    )

    class Meta:
        model = Dispute
        fields = [
            'id', 'order', 'order_id', 'complainant', 'complainant_id',
            'description', 'status', 'resolution_details', 'created_at', 'updated_at'
        ]

class TokenSerializer(serializers.ModelSerializer):
    user = serializers.CharField(source='user.username', read_only=True)
    user_id = serializers.PrimaryKeyRelatedField(
        queryset=User.objects.all(), source='user', write_only=True
    )

    class Meta:
        model = Token
        fields = ['id', 'user', 'user_id', 'balance', 'created_at', 'updated_at']

class TokenTransactionSerializer(serializers.ModelSerializer):
    token = TokenSerializer(read_only=True)
    token_id = serializers.IntegerField(source='token.id', write_only=True)
    order = OrderSerializer(read_only=True)
    order_id = serializers.IntegerField(source='order.id', write_only=True, allow_null=True)

    class Meta:
        model = TokenTransaction
        fields = [
            'id', 'token', 'token_id', 'type', 'amount', 'order', 'order_id',
            'description', 'created_at'
        ]

class NotificationSerializer(serializers.ModelSerializer):
    user = serializers.CharField(source='user.username', read_only=True)
    user_id = serializers.PrimaryKeyRelatedField(
        queryset=User.objects.all(), source='user', write_only=True
    )
    related_order = OrderSerializer(read_only=True)
    related_order_id = serializers.IntegerField(source='related_order.id', write_only=True, allow_null=True)
    related_product = ProductSerializer(read_only=True)
    related_product_id = serializers.IntegerField(source='related_product.id', write_only=True, allow_null=True)

    class Meta:
        model = Notification
        fields = [
            'id', 'user', 'user_id', 'type', 'message', 'is_read',
            'related_order', 'related_order_id', 'related_product', 'related_product_id',
            'created_at'
        ]


from rest_framework import serializers

class PosDashboardSerializer(serializers.Serializer):
    pos_id = serializers.IntegerField(allow_null=True)  # Allow null for cumulative
    pos_name = serializers.CharField()
    stats = serializers.ListField(
        child=serializers.DictField(
            child=serializers.CharField(allow_blank=True)
        )
    )
    recent_activities = serializers.ListField(
        child=serializers.DictField(
            child=serializers.CharField(allow_blank=True)
        )
    )
    alerts = serializers.ListField(
        child=serializers.DictField(
            child=serializers.CharField(allow_blank=True)
        )
    )


class DashboardSerializer(serializers.Serializer):
    cumulative = PosDashboardSerializer()
    pos_data = serializers.ListField(child=PosDashboardSerializer())

class PosStockOverviewSerializer(serializers.Serializer):
    pos_id = serializers.IntegerField(allow_null=True)  # Allow null for cumulative
    pos_name = serializers.CharField()
    total_products = serializers.IntegerField()
    stock_value = serializers.FloatField()
    alert_count = serializers.IntegerField()
    today_movements = serializers.IntegerField()
    critical_products = serializers.ListField(
        child=serializers.DictField(
            child=serializers.CharField(allow_blank=True)
        )
    )

class StockOverviewSerializer(serializers.Serializer):
    cumulative = PosStockOverviewSerializer()
    pos_data = serializers.ListField(child=PosStockOverviewSerializer())



from .models import MobileVendor, VendorActivity, VendorPerformance
from .models import PointOfSale

class MobileVendorSerializer(serializers.ModelSerializer):
    point_of_sale_name = serializers.CharField(source='point_of_sale.name', read_only=True)
    # Dépôt principal et distributeurs liés : à qui ce vendeur-livreur peut être confié
    distributor_ids = serializers.SerializerMethodField()
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    vehicle_type_display = serializers.CharField(source='get_vehicle_type_display', read_only=True)
    full_name = serializers.SerializerMethodField()
    
    # Champs pour la création de l'utilisateur
    username = serializers.CharField(write_only=True, required=False)
    password = serializers.CharField(write_only=True, required=False)

    zones = serializers.ListField(
        child=serializers.CharField(),
        allow_empty=True
    )

    class Meta:
        model = MobileVendor
        fields = [
            'id', 'distributor_ids', 'first_name', 'last_name', 'full_name', 'phone', 'email', 
            'photo', 'status', 'status_display', 'vehicle_type', 'vehicle_type_display',
            'vehicle_id', 'zones', 'performance', 'average_daily_sales',
            'point_of_sale', 'point_of_sale_name', 'date_joined', 'last_activity',
            'is_approved', 'notes', 'created_at', 'username', 'password'
        ]
        extra_kwargs = {
            'point_of_sale': {'required': True},
            'phone': {'required': True}
        }

    def get_distributor_ids(self, obj):
        return obj.distributor_ids()

    def get_full_name(self, obj):
        return f"{obj.first_name} {obj.last_name}"

    def validate_zones(self, value):
        if not isinstance(value, list):
            raise serializers.ValidationError("Les zones doivent être une liste")
        return value

    def create(self, validated_data):
        # Extraire les données pour la création de l'utilisateur
        username = validated_data.pop('username', None)
        password = validated_data.pop('password', None)
        
        # Créer l'utilisateur si les informations sont fournies
        user = None
        if username and password:
            # Vérifier si l'utilisateur existe déjà
            if User.objects.filter(username=username).exists():
                raise serializers.ValidationError({"username": "Ce nom d'utilisateur existe déjà."})
            
            # Créer le nouvel utilisateur
            user = User.objects.create_user(
                username=username,
                password=password,
                first_name=validated_data.get('first_name', ''),
                last_name=validated_data.get('last_name', ''),
                email=validated_data.get('email', '')
            )
        
        # Créer le MobileVendor
        mobile_vendor = MobileVendor.objects.create(user=user, **validated_data)
        return mobile_vendor

    def update(self, instance, validated_data):
        # Gérer la mise à jour du mot de passe si fourni
        password = validated_data.pop('password', None)
        
        if password and instance.user:
            instance.user.set_password(password)
            instance.user.save()
        
        # Mettre à jour les autres champs
        return super().update(instance, validated_data)


# ============================================
# serializers.py - VendorActivitySerializer (corrigé)
# ============================================

class VendorActivitySerializer(serializers.ModelSerializer):
    vendor_name = serializers.CharField(source='vendor.full_name', read_only=True)
    activity_type_display = serializers.CharField(source='get_activity_type_display', read_only=True)
    order_items = OrderItemSerializer(source='related_order.items', many=True, read_only=True)
    # Stock d'une commande de point de vente / pushcart : ne se vend qu'à ce client (lanfia.services.network)
    reserved_for = serializers.SerializerMethodField()

    def get_reserved_for(self, obj):
        from lanfia.services.network import reserved_buyer
        b = reserved_buyer(obj)
        return {'id': b.id, 'name': b.name, 'merchant_id': b.merchant_id, 'phone': b.phone,
                'kind': 'pushcart' if b.type == 'pushcart' else 'pdv'} if b else None
    total_products = serializers.SerializerMethodField()
    total_amount = serializers.SerializerMethodField()
    # Stock de la commande produit par produit (l'app vend sur ces quantités, pas sur le total de l'activité)
    lines = serializers.SerializerMethodField()

    def get_lines(self, obj):
        from lanfia.services.vans import order_lines
        return order_lines(obj)

    class Meta:
        model = VendorActivity
        fields = [
            'id', 'vendor', 'vendor_name', 'activity_type', 'activity_type_display',
            'timestamp', 'location', 'notes', 'related_order', 'order_items', 'reserved_for', 'lines',
            'quantity_assignes', 'quantity_sales', 'total_products', 'total_amount', 
            'created_at', 'quantity_restante'
        ]
        extra_kwargs = {
            'quantity_restante': {'read_only': True}  # Important : rendre en lecture seule
        }

    def get_total_products(self, obj):
        if obj.related_order:
            return sum(item.quantity for item in obj.related_order.items.all())
        return 0

    def get_total_amount(self, obj):
        if obj.related_order:
            return str(sum(item.total for item in obj.related_order.items.all()))
        return "0.00"


class VendorActivitySummarySerializer(serializers.ModelSerializer):
    total_products = serializers.SerializerMethodField()
    total_amount = serializers.SerializerMethodField()

    class Meta:
        model = VendorActivity
        fields = ['id', 'total_products', 'total_amount']

    def get_total_products(self, obj):
        if obj.related_order:
            return sum(item.quantity for item in obj.related_order.items.all())
        return 0

    def get_total_amount(self, obj):
        if obj.related_order:
            return str(sum(item.total for item in obj.related_order.items.all()))  # Convert Decimal to string for JSON
        return "0.00"


from decimal import Decimal

class VendorActivityCumulativeSerializer(serializers.Serializer):
    total_products = serializers.IntegerField()
    total_amount = serializers.CharField()

    def get_cumulative_data(self, vendor):
        activities = VendorActivity.objects.filter(vendor=vendor).select_related('related_order').prefetch_related('related_order__items')
        total_products = 0
        total_amount = Decimal('0.00')
        
        for activity in activities:
            if activity.related_order:
                total_products += sum(item.quantity for item in activity.related_order.items.all())
                total_amount += sum(item.total for item in activity.related_order.items.all())
        
        return {
            'total_products': total_products,
            'total_amount': str(total_amount)
        }
    
class VendorPerformanceSerializer(serializers.ModelSerializer):
    vendor_name = serializers.CharField(source='vendor.full_name', read_only=True)
    month_formatted = serializers.SerializerMethodField()
    
    class Meta:
        model = VendorPerformance
        fields = [
            'id', 'vendor', 'vendor_name', 'month', 'month_formatted',
            'total_sales', 'orders_completed', 'days_worked',
            'distance_covered', 'performance_score', 'bonus_earned',
            'notes', 'created_at', 'updated_at'
        ]
    
    def get_month_formatted(self, obj):
        return obj.month.strftime("%B %Y")

class MobileVendorDetailSerializer(MobileVendorSerializer):
    activities = VendorActivitySerializer(many=True, read_only=True)
    performances = VendorPerformanceSerializer(many=True, read_only=True)
    
    class Meta(MobileVendorSerializer.Meta):
        fields = MobileVendorSerializer.Meta.fields + ['activities', 'performances']

from .models import Purchase, MobileVendor

class PurchaseSerializer(serializers.ModelSerializer):
    """
    Serializer pour le modèle Purchase
    """
    vendor = serializers.PrimaryKeyRelatedField(queryset=MobileVendor.objects.all(),required=False)
    full_name = serializers.CharField(read_only=True)
    merchant_id = serializers.CharField(source='merchant.merchant_id', read_only=True, default=None)

    class Meta:
        model = Purchase
        fields = [
            'id', 'vendor', 'first_name', 'last_name', 'full_name','etat_branding', 
            'zone', 'amount', 'photo', 'purchase_date', 'base','pushcard_type','latitude','longitude','phone',
            'merchant_id', 'created_at', 'updated_at'
        ]
        read_only_fields = ['created_at', 'updated_at','vendor']

    def validate(self, data):
        """
        Validation personnalisée pour s'assurer que les données sont cohérentes
        """
        if data['amount'] < 0:
            raise serializers.ValidationError({"amount": "Le montant ne peut pas être négatif."})
        return data
    

# serializers.py
from .models import Sale
from django.db import transaction

class SaleSerializer(serializers.ModelSerializer):
    product_variant_name = serializers.CharField(source='product_variant.product.name', read_only=True)
    format = serializers.CharField(source='product_variant.format.name', read_only=True)
    customer_name = serializers.CharField(source='customer.full_name', read_only=True)
    vendor_name = serializers.CharField(source='vendor.full_name', read_only=True)
    product_thumbnail = ThumbnailField(path='product_variant')

    class Meta:
        model = Sale
        fields = [
            'id', 
            'product_variant', 
            'customer', 
            'quantity', 
            'total_amount',
            'created_at',
            'updated_at',
            'vendor',
            'product_variant_name',
            'format',
            'customer_name',
            'vendor_name',
            'vendor_activity',
            'latitude',
            'longitude',
            'product_thumbnail',
        ]
        read_only_fields = ['created_at', 'updated_at', 'vendor']

    def create(self, validated_data):
        """
        Création d'une vente avec gestion atomique
        Le signal pre_save gérera automatiquement la mise à jour des quantités
        """
        from lanfia.services.vans import record_sale
        return record_sale(Sale, validated_data)
    
    def update(self, instance, validated_data):
        """
        Mise à jour d'une vente avec gestion atomique
        """
        with transaction.atomic():
            for attr, value in validated_data.items():
                setattr(instance, attr, value)
            instance.save()
            return instance

# serializers.py
from .models import Sale
from django.db import transaction

class SaleSerializer(serializers.ModelSerializer):
    product_variant_name = serializers.CharField(source='product_variant.product.name', read_only=True)
    format = serializers.CharField(source='product_variant.format.name', read_only=True)
    customer_name = serializers.CharField(source='customer.full_name', read_only=True)
    vendor_name = serializers.CharField(source='vendor.full_name', read_only=True)
    product_thumbnail = ThumbnailField(path='product_variant')

    class Meta:
        model = Sale
        fields = [
            'id', 
            'product_variant', 
            'customer', 
            'quantity', 
            'total_amount',
            'created_at',
            'updated_at',
            'vendor',
            'product_variant_name',
            'format',
            'customer_name',
            'vendor_name',
            'vendor_activity',
            'latitude',
            'longitude',
            'product_thumbnail',
        ]
        read_only_fields = ['created_at', 'updated_at', 'vendor']

    def validate(self, data):
        """Vente réservée au client qui a commandé quand le stock vient de sa commande (voir lanfia.services.network)."""
        from lanfia.services.network import check_field_sale
        request = self.context.get('request')
        vendor = getattr(request.user, 'mobile_vendor', None) if request else None
        if self.instance is None or 'customer' in data or 'vendor_activity' in data:
            check_field_sale(vendor or getattr(self.instance, 'vendor', None),
                             data.get('vendor_activity', getattr(self.instance, 'vendor_activity', None)),
                             purchase=data.get('customer', getattr(self.instance, 'customer', None)))
        if self.instance is None:
            from lanfia.services.vans import check_line_stock
            check_line_stock(data.get('vendor_activity'), data.get('product_variant'), data.get('quantity'))
        return data

    def create(self, validated_data):
        """
        Création d'une vente avec gestion atomique
        Le signal pre_save gérera automatiquement la mise à jour des quantités
        """
        from lanfia.services.vans import record_sale
        return record_sale(Sale, validated_data)
    
    def update(self, instance, validated_data):
        """
        Mise à jour d'une vente avec gestion atomique
        """
        with transaction.atomic():
            for attr, value in validated_data.items():
                setattr(instance, attr, value)
            instance.save()
            return instance

# serializers.py
from .models import Sale,SalePOS
from django.db import transaction

class SaleSerializerPOS(serializers.ModelSerializer):
    product_variant_name = serializers.CharField(source='product_variant.product.name', read_only=True)
    format = serializers.CharField(source='product_variant.format.name', read_only=True)
    customer_name = serializers.CharField(source='customer.name', read_only=True)
    vendor_name = serializers.CharField(source='vendor.full_name', read_only=True)
    product_thumbnail = ThumbnailField(path='product_variant')

    class Meta:
        model = SalePOS
        fields = [
            'id', 
            'product_variant', 
            'customer', 
            'quantity', 
            'total_amount',
            'created_at',
            'updated_at',
            'vendor',
            'product_variant_name',
            'format',
            'customer_name',
            'vendor_name',
            'vendor_activity',
            'latitude',
            'longitude',
            'product_thumbnail',
        ]
        read_only_fields = ['created_at', 'updated_at', 'vendor']

    def validate(self, data):
        """Vente réservée au client qui a commandé quand le stock vient de sa commande (voir lanfia.services.network)."""
        from lanfia.services.network import check_field_sale
        request = self.context.get('request')
        vendor = getattr(request.user, 'mobile_vendor', None) if request else None
        if self.instance is None or 'customer' in data or 'vendor_activity' in data:
            check_field_sale(vendor or getattr(self.instance, 'vendor', None),
                             data.get('vendor_activity', getattr(self.instance, 'vendor_activity', None)),
                             pos=data.get('customer', getattr(self.instance, 'customer', None)))
        if self.instance is None:
            from lanfia.services.vans import check_line_stock
            check_line_stock(data.get('vendor_activity'), data.get('product_variant'), data.get('quantity'))
        return data

    def create(self, validated_data):
        """
        Création d'une vente avec gestion atomique
        Le signal pre_save gérera automatiquement la mise à jour des quantités
        """
        from lanfia.services.vans import record_sale
        return record_sale(SalePOS, validated_data)
    
    def update(self, instance, validated_data):
        """
        Mise à jour d'une vente avec gestion atomique
        """
        with transaction.atomic():
            for attr, value in validated_data.items():
                setattr(instance, attr, value)
            instance.save()
            return instance
        
class PointOfSaleSerializers(serializers.ModelSerializer):
    user = serializers.PrimaryKeyRelatedField(read_only=True, default=serializers.CurrentUserDefault())
    orders_summary = serializers.DictField()
    orders = OrderSerializer(many=True, read_only=True)
    class Meta:
        model = PointOfSale
        fields = [
            'id', 'name', 'owner', 'phone', 'email', 'address', 'latitude', 'longitude',
            'district', 'region', 'commune', 'type', 'status', 'registration_date',
            'turnover', 'monthly_orders', 'evaluation_score', 'created_at', 'updated_at', 'user','avatar','orders_summary','orders'
        ]



class PurchaseSerializer1(serializers.ModelSerializer):
    sales_total = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    
    class Meta:
        model = Purchase
        fields = '__all__'

from .models import District, Ville, Quartier

class QuartierSerializer(serializers.ModelSerializer):
    ville_nom = serializers.CharField(source='ville.nom', read_only=True)
    district_nom = serializers.CharField(source='ville.district.nom', read_only=True)
    
    class Meta:
        model = Quartier
        fields = ['id', 'nom', 'ville', 'ville_nom', 'district_nom', 'date_creation']

class VilleSerializer(serializers.ModelSerializer):
    district_nom = serializers.CharField(source='district.nom', read_only=True)
    quartiers_count = serializers.SerializerMethodField()
    
    class Meta:
        model = Ville
        fields = ['id', 'nom', 'district', 'district_nom', 'quartiers_count', 'date_creation']
    
    def get_quartiers_count(self, obj):
        return obj.quartiers.count()

class DistrictSerializer(serializers.ModelSerializer):
    villes_count = serializers.SerializerMethodField()
    
    class Meta:
        model = District
        fields = ['id', 'nom', 'villes_count', 'date_creation']
    
    def get_villes_count(self, obj):
        return obj.villes.count()
    


from rest_framework import serializers
from .models import PortefeuillePOS, PointOfSale, UserProfile, User, Role

class PortefeuillePOSSerializer(serializers.ModelSerializer):
    # Lecture : objets POS complets
    points_of_sale = PointOfSaleSerializer(many=True, read_only=True)

    # Écriture : liste d'IDs
    points_of_sale_ids = serializers.PrimaryKeyRelatedField(
        queryset=PointOfSale.objects.all(),
        many=True,
        source='points_of_sale',
        write_only=True,
        required=False
    )

    pos_count = serializers.IntegerField(read_only=True)
    utilisateurs_count = serializers.SerializerMethodField()

    class Meta:
        model = PortefeuillePOS
        fields = [
            'id', 'name', 'description',
            'points_of_sale',      # read_only
            'points_of_sale_ids',  # write_only
            'pos_count',
            'utilisateurs_count',
            'owner', 'created_at', 'updated_at',
        ]
        read_only_fields = ['owner', 'created_at', 'updated_at']

    def get_utilisateurs_count(self, obj):
        return obj.utilisateurs.count()

    def validate_points_of_sale_ids(self, points_of_sale):
        """Un portefeuille ne peut contenir que des points de vente du périmètre de son créateur."""
        from .scoping import points_of_sale_for
        allowed = set(points_of_sale_for(self.context['request'].user).values_list('id', flat=True))
        if any(p.id not in allowed for p in points_of_sale):
            raise serializers.ValidationError("Certains points de vente sont hors de votre périmètre.")
        return points_of_sale

    def create(self, validated_data):
        points_of_sale = validated_data.pop('points_of_sale', [])
        portefeuille = PortefeuillePOS.objects.create(
            owner=self.context['request'].user,
            **validated_data
        )
        if points_of_sale:
            portefeuille.points_of_sale.set(points_of_sale)
        return portefeuille

    def update(self, instance, validated_data):
        points_of_sale = validated_data.pop('points_of_sale', None)
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        if points_of_sale is not None:
            instance.points_of_sale.set(points_of_sale)
            # Mettre à jour les points_of_sale de tous les utilisateurs liés
            for profile in instance.utilisateurs.all():
                profile.points_of_sale.set(points_of_sale)
        return instance
