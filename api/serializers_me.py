"""Sérialisation du profil de l'utilisateur connecté (/api/me/)."""
from rest_framework import serializers
from django.contrib.auth.models import User
from .models import UserProfile, Role

class RoleSerializer(serializers.ModelSerializer):
    class Meta:
        model = Role
        fields = ['id', 'name', 'description', 'color', 'permissions', 'users', *Role.MENU_PERMISSIONS]

class UserProfileSerializer(serializers.ModelSerializer):
    role = RoleSerializer(read_only=True)
    points_of_sale = serializers.StringRelatedField(many=True, read_only=True)
    
    class Meta:
        model = UserProfile
        fields = [
            'phone', 
            'location', 
            'role', 
            'join_date', 
            'last_login', 
            'status', 
            'avatar',
            'points_of_sale'
        ]

class UserProfileDetailSerializer(serializers.ModelSerializer):
    profile = UserProfileSerializer(read_only=True)
    establishments = serializers.SerializerMethodField()
    offer = serializers.SerializerMethodField()
    account_kind = serializers.SerializerMethodField()
    branding = serializers.SerializerMethodField()

    BRAND_KEYS = ('primary', 'dark', 'light', 'ink', 'banner', 'pale', 'tint', 'surface', 'line', 'line_light')

    def get_branding(self, user):
        """Charte de l'établissement du compte (marque blanche du dashboard), ou None : charte LanfiaLink."""
        import re
        from .scoping import establishments_of, is_super_user
        if is_super_user(user):
            return None
        for e in establishments_of(user):
            colors = {k: v for k, v in (e.brand_colors or {}).items()
                      if k in self.BRAND_KEYS and isinstance(v, str) and re.fullmatch(r'#[0-9A-Fa-f]{6}', v)}
            if colors or e.brand_logo:
                request = self.context.get('request')
                logo = e.brand_logo.url if e.brand_logo else None
                if logo and request:
                    logo = request.build_absolute_uri(logo)
                return {'name': e.name, 'logo': logo, 'colors': colors}
        return None

    def get_establishments(self, user):
        from .scoping import establishments_of
        return [{'id': e.id, 'name': e.name, 'offer': e.offer, 'offer_label': e.get_offer_display()}
                for e in establishments_of(user)]

    def get_offer(self, user):
        from .scoping import offer_rights
        return offer_rights(user)

    def get_account_kind(self, user):
        from .scoping import account_kind
        return account_kind(user)
    
    class Meta:
        model = User
        fields = [
            'id',
            'username',
            'email',
            'first_name',
            'last_name',
            'date_joined',
            'is_active',
            'is_staff',
            'is_superuser',
            'profile',
            'establishments',
            'offer',
            'account_kind',
            'branding',
        ]