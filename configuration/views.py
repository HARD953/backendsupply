"""
Routes du menu « Configuration » :

    GET/PATCH /api/me/                 profil (nom, e-mail, téléphone, localisation)
    POST      /api/me/avatar/          photo de profil (multipart, champ « avatar »)
    POST      /api/me/password/        changement de mot de passe
    GET/PATCH /api/me/preferences/     notifications, alertes, langue, format de date
    GET/PATCH /api/configuration/      réglages de la plateforme (modification : SuperU)
    GET       /api/configuration/about/  version, base de données, volumes réels
    GET       /api/configuration/export/<kind>/  export CSV (SuperU) : points-de-vente, commandes, utilisateurs
"""
import csv
import io

from django.conf import settings as dj_settings
from django.contrib.auth import password_validation, update_session_auth_hash
from django.contrib.auth.models import User
from django.db import connection
from django.db.migrations.recorder import MigrationRecorder
from django.http import HttpResponse
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from api.models import Order, PointOfSale, UserProfile
from api.serializers_me import UserProfileDetailSerializer
from lanfia.services import payments
from api.scoping import is_super_user

from .models import PlatformSettings, UserPreferences
from .services import invalidate

VERSION = '2.0.0'


# ── Profil ──────────────────────────────────────────────────────────────────

class ProfileUpdateSerializer(serializers.Serializer):
    first_name = serializers.CharField(max_length=150, required=False, allow_blank=True)
    last_name = serializers.CharField(max_length=150, required=False, allow_blank=True)
    email = serializers.EmailField(required=False, allow_blank=True)
    phone = serializers.CharField(max_length=20, required=False, allow_blank=True)
    location = serializers.CharField(max_length=200, required=False, allow_blank=True)

    def validate_email(self, value):
        user = self.context['request'].user
        if value and User.objects.filter(email__iexact=value).exclude(pk=user.pk).exists():
            raise ValidationError('Cette adresse e-mail est déjà utilisée par un autre compte.')
        return value


class MeView(APIView):
    def get(self, request):
        return Response(UserProfileDetailSerializer(request.user).data)

    def patch(self, request):
        ser = ProfileUpdateSerializer(data=request.data, context={'request': request})
        ser.is_valid(raise_exception=True)
        user, data = request.user, ser.validated_data
        for field in ('first_name', 'last_name', 'email'):
            if field in data:
                setattr(user, field, data[field])
        user.save()
        if 'phone' in data or 'location' in data:
            profile, _ = UserProfile.objects.get_or_create(
                user=user, defaults={'establishment_name': user.username, 'establishment_address': '-',
                                     'establishment_type': '-'})
            for field in ('phone', 'location'):
                if field in data:
                    setattr(profile, field, data[field])
            profile.save()
        user.refresh_from_db()
        return Response(UserProfileDetailSerializer(user).data)


class AvatarView(APIView):
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        image = request.FILES.get('avatar')
        if not image:
            raise ValidationError({'avatar': 'Choisissez une image.'})
        if image.size > 3 * 1024 * 1024:
            raise ValidationError({'avatar': 'Image trop lourde (3 Mo maximum).'})
        if not (image.content_type or '').startswith('image/'):
            raise ValidationError({'avatar': 'Le fichier doit être une image.'})
        profile, _ = UserProfile.objects.get_or_create(
            user=request.user, defaults={'establishment_name': request.user.username, 'establishment_address': '-',
                                         'establishment_type': '-'})
        profile.avatar = image
        profile.save()
        return Response(UserProfileDetailSerializer(request.user).data)


class PasswordView(APIView):
    def post(self, request):
        current, new, confirm = (request.data.get(k, '') for k in ('current_password', 'new_password', 'confirm_password'))
        if not request.user.check_password(current):
            raise ValidationError({'current_password': 'Mot de passe actuel incorrect.'})
        if new != confirm:
            raise ValidationError({'confirm_password': 'Les deux nouveaux mots de passe ne correspondent pas.'})
        try:
            password_validation.validate_password(new, request.user)
        except Exception as e:
            raise ValidationError({'new_password': list(getattr(e, 'messages', [str(e)]))})
        request.user.set_password(new)
        request.user.save()
        update_session_auth_hash(request, request.user)
        return Response({'detail': 'Mot de passe modifié.'})


# ── Préférences ─────────────────────────────────────────────────────────────

class PreferencesSerializer(serializers.ModelSerializer):
    class Meta:
        model = UserPreferences
        exclude = ['id', 'user']


class PreferencesView(APIView):
    def prefs(self, request):
        return UserPreferences.objects.get_or_create(user=request.user)[0]

    def get(self, request):
        return Response(PreferencesSerializer(self.prefs(request)).data)

    def patch(self, request):
        ser = PreferencesSerializer(self.prefs(request), data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        ser.save()
        return Response(ser.data)


# ── Réglages de la plateforme ───────────────────────────────────────────────

class PlatformSettingsSerializer(serializers.ModelSerializer):
    updated_by_name = serializers.CharField(source='updated_by.username', read_only=True, default=None)

    class Meta:
        model = PlatformSettings
        exclude = ['id', 'updated_by']
        read_only_fields = ['updated_at']

    def validate_payment_provider(self, value):
        available = payments.available_providers()
        if value not in available:
            raise ValidationError(f"Fournisseur indisponible. Configurés : {', '.join(available) or 'aucun'}.")
        return value


class PlatformSettingsView(APIView):
    def get(self, request):
        data = PlatformSettingsSerializer(PlatformSettings.load()).data
        data['can_edit'] = is_super_user(request.user)
        data['payment_providers'] = [{'code': code, 'label': p.label}
                                     for code, p in payments.available_providers().items()]
        return Response(data)

    def patch(self, request):
        if not is_super_user(request.user):
            raise PermissionDenied("Seule l'équipe LanfiaLink peut modifier les réglages de la plateforme.")
        obj = PlatformSettings.load()
        ser = PlatformSettingsSerializer(obj, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        ser.save(updated_by=request.user)
        invalidate()
        return self.get(request)


class AboutView(APIView):
    """Informations réelles sur l'installation (remplace les chiffres d'exemple)."""

    def get(self, request):
        last = MigrationRecorder.Migration.objects.order_by('-applied').first()
        return Response({
            'version': VERSION,
            'environment': 'développement' if dj_settings.DEBUG else 'production',
            'database': connection.vendor,
            'last_migration': f'{last.app}.{last.name}' if last else None,
            'last_migration_at': last.applied if last else None,
            'server_time': timezone.now(),
            'counts': {
                'users': User.objects.filter(is_active=True).count(),
                'points_of_sale': PointOfSale.objects.count(),
                'points_of_sale_with_consent': PointOfSale.objects.filter(consent_data_sharing=True).count(),
                'orders': Order.objects.count(),
            },
        })


# ── Sauvegarde : exports CSV ────────────────────────────────────────────────

EXPORTS = {
    'points-de-vente': (
        lambda: PointOfSale.objects.order_by('id'),
        [('merchant_id', 'Merchant ID'), ('name', 'Nom'), ('owner', 'Propriétaire'), ('phone', 'Téléphone'),
         ('type', 'Type'), ('commune', 'Commune'), ('quartier', 'Quartier'), ('latitude', 'Latitude'),
         ('longitude', 'Longitude'), ('status', 'Statut'), ('consent_data_sharing', 'Accord de partage'),
         ('last_verified_at', 'Dernière vérification')]),
    'commandes': (
        lambda: Order.objects.select_related('point_of_sale').order_by('-date'),
        [('id', 'N°'), ('date', 'Date'), ('point_of_sale.name', 'Point de vente'), ('status', 'Statut'),
         ('total', 'Total')]),
    'utilisateurs': (
        lambda: User.objects.select_related('profile__role').order_by('username'),
        [('username', 'Identifiant'), ('first_name', 'Prénom'), ('last_name', 'Nom'), ('email', 'E-mail'),
         ('profile.role.name', 'Rôle'), ('is_active', 'Actif'), ('last_login', 'Dernière connexion')]),
}


def _get(obj, path):
    for part in path.split('.'):
        obj = getattr(obj, part, None)
        if obj is None:
            return ''
    return obj


class ExportView(APIView):
    def get(self, request, kind):
        if not is_super_user(request.user):
            raise PermissionDenied("Export réservé à l'équipe LanfiaLink.")
        if kind not in EXPORTS:
            return Response({'detail': 'Export inconnu.'}, status=status.HTTP_404_NOT_FOUND)
        queryset, columns = EXPORTS[kind]
        buf = io.StringIO()
        buf.write('﻿')  # Excel lit correctement les accents
        writer = csv.writer(buf, delimiter=';')
        writer.writerow([label for _, label in columns])
        for row in queryset().iterator():
            writer.writerow([_get(row, path) for path, _ in columns])
        response = HttpResponse(buf.getvalue(), content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = f'attachment; filename="lanfialink-{kind}-{timezone.localdate()}.csv"'
        return response
