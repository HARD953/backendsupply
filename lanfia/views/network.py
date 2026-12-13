"""
Réseau de distribution (transferts principal → secondaire, ventes terrain) et administration des comptes.

  GET/POST /network/transfers/                 transferts visibles / envoi
  POST     /network/transfers/<id>/receive/    {items: {item_id: quantité reçue}, note}
  POST     /network/transfers/<id>/cancel/       (une proposition : refusée)
  POST     /network/transfers/<id>/confirm/      {items: {item_id: quantité}} : proposition confirmée, le stock part
  POST     /network/transfers/proposals/         {distributor?} : détecte les stocks faibles des secondaires
  GET      /network/field-sales/?kind=&commercial=&distributor=&start=&end=&group=client
  GET      /network/overview/                  distributeurs de l'établissement, en arbre
  GET      /network/ranking/?start=&end=       secondaires classés au sein de leur principal (mois en cours par défaut)
  GET      /network/distributors/<id>/?start=&end=  fiche : identité, chiffres, produits du réseau, points servis,
                                               commerciaux, transferts, campagnes

  GET/POST /accounts/                          comptes (dashboard, app Terrain, app Commerce)
  GET/PATCH /accounts/<id>/
  POST     /accounts/<id>/password/            nouveau mot de passe défini par l'administrateur
  GET      /accounts/options/                  rôles, établissements, distributeurs, PDV pour les formulaires
  GET      /accounts/events/?user=&app=&event=  journal des connexions / déconnexions
"""
from datetime import date

from django.contrib.auth import password_validation
from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Count, Prefetch, Q, Sum
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from api.access import menu_flags
from api.models import (AccessEvent, MobileVendor, PointOfSale, ProductVariant, Role, StockTransfer, UserProfile)
from api.product_images import absolutize, point_of_sale_thumb, variant_thumb
from api.scoping import establishments_of, is_super_user

from ..models import Client
from ..services import distributors as distributor_service
from ..services import network
from ..services.operations import delivery_of
from .common import outlets_for


def parse_day(value):
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def distributors_in_scope(request):
    return outlets_for(request).filter(nature__in=network.DISTRIBUTOR_NATURES)


# ─── Transferts ────────────────────────────────────────────────────────────

def transfer_data(t, request=None):
    return {
        'id': t.id, 'status': t.status, 'status_label': t.get_status_display(), 'note': t.note,
        'origin': t.origin, 'origin_label': t.get_origin_display(), 'order': t.order_id,
        'delivery': delivery_of(list(t.delivery_stops.all())),
        # Transfert entre dépôts en route sans livreur : à confier (une commande se livre comme commande)
        'to_assign': t.status == 'envoye' and not t.order_id and not any(
            s.status == 'a_livrer' and s.run.status != 'terminee' for s in t.delivery_stops.all()),
        'source': {'id': t.source_id, 'name': t.source.name},
        'destination': {'id': t.destination_id, 'name': t.destination.name},
        'sent_by': (t.sent_by.get_full_name() or t.sent_by.username) if t.sent_by else None, 'sent_at': t.sent_at,
        'received_by': (t.received_by.get_full_name() or t.received_by.username) if t.received_by else None,
        'received_at': t.received_at, 'reception_note': t.reception_note,
        'items': [{'id': i.id, 'variant': i.variant_id, 'product': i.variant.product.name,
                   'thumbnail': variant_thumb(i.variant, request), 'stock_source': i.variant.current_stock,
                   'format': getattr(i.variant.format, 'name', ''), 'quantity_sent': i.quantity_sent,
                   'quantity_received': i.quantity_received} for i in t.items.all()],
        'total_sent': sum(i.quantity_sent for i in t.items.all()),
        'total_received': sum(i.quantity_received or 0 for i in t.items.all()) if t.received_at else None,
    }


class TransferListView(APIView):
    def get(self, request):
        scope = distributors_in_scope(request)
        qs = (StockTransfer.objects.filter(Q(source__in=scope) | Q(destination__in=scope))
              .select_related('source', 'destination', 'sent_by', 'received_by')
              .prefetch_related('items__variant__product', 'items__variant__format', 'delivery_stops__run').distinct())
        params = request.query_params
        if params.get('status'):
            qs = qs.filter(status=params['status'])
        if params.get('distributor'):
            qs = qs.filter(Q(source_id=params['distributor']) | Q(destination_id=params['distributor']))
        return Response([transfer_data(t, request) for t in qs[:300]])

    def post(self, request):
        scope = distributors_in_scope(request)
        source = get_object_or_404(scope, pk=request.data.get('source'))
        destination = get_object_or_404(scope, pk=request.data.get('destination'))
        transfer = network.send_transfer(source, destination, request.data.get('items') or [], request.user,
                                         request.data.get('note') or '')
        return Response(transfer_data(transfer, request), status=status.HTTP_201_CREATED)


class TransferActionView(APIView):
    def post(self, request, pk, action):
        scope = distributors_in_scope(request)
        transfer = get_object_or_404(StockTransfer.objects.filter(Q(source__in=scope) | Q(destination__in=scope)), pk=pk)
        if action == 'receive':
            if not scope.filter(pk=transfer.destination_id).exists():
                raise PermissionDenied("Seul le distributeur destinataire confirme la réception.")
            transfer = network.receive_transfer(transfer, request.data.get('items') or {}, request.user,
                                                request.data.get('note') or '')
        elif action == 'cancel':
            if not scope.filter(pk=transfer.source_id).exists():
                raise PermissionDenied("Seul le distributeur expéditeur peut annuler.")
            transfer = network.cancel_transfer(transfer, request.user)
        elif action == 'confirm':
            if not scope.filter(pk=transfer.source_id).exists():
                raise PermissionDenied("Seul le gestionnaire du distributeur principal confirme un réassort.")
            items = request.data.get('items')
            transfer = network.confirm_transfer(transfer, request.user, items if isinstance(items, dict) else None)
        else:
            raise ValidationError({'action': "Action inconnue."})
        transfer = StockTransfer.objects.select_related('source', 'destination').prefetch_related(
            'items__variant__product').get(pk=transfer.pk)
        return Response(transfer_data(transfer, request))


class TransferProposalView(APIView):
    """Détection des stocks faibles chez les secondaires : un transfert proposé par secondaire, à confirmer."""

    def post(self, request):
        principals = distributors_in_scope(request).filter(nature=network.PRINCIPAL)
        if request.data.get('distributor'):
            principals = principals.filter(pk=request.data['distributor'])
        created = network.propose_restock(list(principals), request.user)
        return Response({'created': len(created), 'transfers': [transfer_data(t, request) for t in created]},
                        status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)


class TransferStockView(APIView):
    """GET /network/transfers/stock/?distributor= : produits en stock d'un principal (formulaire d'envoi)."""

    def get(self, request):
        source = get_object_or_404(distributors_in_scope(request), pk=request.query_params.get('distributor'))
        variants = (ProductVariant.objects.filter(product__point_of_sale=source, current_stock__gt=0)
                    .select_related('product', 'format').order_by('product__name'))
        return Response([{'id': v.id, 'product': v.product.name, 'format': getattr(v.format, 'name', ''),
                          'thumbnail': variant_thumb(v, request),
                          'stock': v.current_stock, 'price': v.price} for v in variants])


# ─── Réseau & ventes terrain ───────────────────────────────────────────────

class NetworkOverviewView(APIView):
    """Distributeurs visibles, principaux avec leurs secondaires, stock et transferts en attente."""

    def get(self, request):
        qs = (distributors_in_scope(request).select_related('establishment', 'parent')
              .annotate(stock_units=Sum('products__variants__current_stock'),
                        pending_in=Count('transfers_in', filter=Q(transfers_in__status='envoye'), distinct=True),
                        commercials=Count('mobile_vendors', distinct=True)))
        if request.query_params.get('establishment'):
            qs = qs.filter(establishment_id=request.query_params['establishment'])

        def node(p):
            return {'id': p.id, 'name': p.name, 'nature': p.nature, 'commune': p.commune, 'status': p.status,
                    'phone': p.phone, 'owner': p.owner, 'merchant_id': p.merchant_id,
                    'establishment': p.establishment.name if p.establishment else None,
                    'establishment_id': p.establishment_id, 'parent_id': p.parent_id,
                    'stock_units': p.stock_units or 0, 'pending_in': p.pending_in, 'commercials': p.commercials}

        rows = [node(p) for p in qs.order_by('name')]
        principals = [r for r in rows if r['nature'] == network.PRINCIPAL]
        ids = {r['id'] for r in principals}
        for r in principals:
            r['secondaries'] = [s for s in rows if s['parent_id'] == r['id']]
        orphans = [r for r in rows if r['nature'] == network.SECONDARY and r['parent_id'] not in ids]
        return Response({'principals': principals, 'unattached_secondaries': orphans,
                         'counts': {'principals': len(principals),
                                    'secondaries': sum(r['nature'] == network.SECONDARY for r in rows)}})


def period(params):
    """Période demandée (mois en cours par défaut)."""
    today = date.today()
    start = parse_day(params.get('start')) or today.replace(day=1)
    end = parse_day(params.get('end')) or today
    if end < start:
        raise ValidationError({'end': "La fin doit suivre le début."})
    return start, end


class DistributorRankingView(APIView):
    """Classement des distributeurs secondaires au sein de leur distributeur principal."""

    def get(self, request):
        start, end = period(request.query_params)
        dists = distributors_in_scope(request).filter(merged_into__isnull=True)
        return Response({'start': start, 'end': end, 'groups': distributor_service.ranking(dists, start, end)})


class DistributorDetailView(APIView):
    """Fiche d'un distributeur du réseau du compte connecté."""

    def get(self, request, pk):
        pos = get_object_or_404(distributors_in_scope(request).select_related('establishment', 'parent'), pk=pk)
        start, end = period(request.query_params)
        return Response(distributor_service.detail(pos, start, end, request))


class FieldSalesView(APIView):
    """Ventes des commerciaux aux PDV et pushcarts, avec le distributeur d'origine du produit."""

    def get(self, request):
        user, params = request.user, request.query_params
        scope_ids = vendor_ids = None
        if not is_super_user(user):
            vendor = getattr(user, 'mobile_vendor', None)
            if not menu_flags(user) and vendor is not None:
                vendor_ids = [vendor.id]  # un commercial ne voit que ses ventes
            else:
                scope_ids = list(distributors_in_scope(request).values_list('id', flat=True))
        # Commerciaux du réseau (même périmètre que l'écran Commerciaux) : toutes leurs ventes comptent
        from .commercials import commercials_for
        team = [] if scope_ids is None else list(commercials_for(user).values_list('id', flat=True))
        rows = network.field_sales(scope_ids, vendor_ids, team)
        start, end = parse_day(params.get('start')), parse_day(params.get('end'))
        absolutize(rows, request)
        rows = [r for r in rows
                if (not params.get('kind') or r['kind'] == params['kind'])
                and (not params.get('commercial') or str(r['commercial_id']) == params['commercial'])
                and (not params.get('distributor') or str(r['distributor_id']) == params['distributor'])
                and (not start or r['date'].date() >= start) and (not end or r['date'].date() <= end)
                and (not params.get('search') or params['search'].lower() in
                     f"{r['client_name']} {r['merchant_id'] or ''} {r['product']}".lower())]
        totals = {'sales': len(rows), 'quantity': sum(r['quantity'] for r in rows),
                  'amount': sum(float(r['amount']) for r in rows),
                  'clients': len({(r['kind'], r['client_id'] or r['client_name']) for r in rows}),
                  'pdv': sum(r['kind'] == 'pdv' for r in rows), 'pushcart': sum(r['kind'] == 'pushcart' for r in rows)}
        if params.get('group') == 'client':
            return Response({'totals': totals, 'rows': network.summarize_by_client(rows)})
        return Response({'totals': totals, 'rows': rows[:1000]})


# ─── Comptes & accès ───────────────────────────────────────────────────────

APP_FIELDS = ('access_dashboard', 'access_terrain', 'access_commerce')


def can_manage_accounts(user):
    return is_super_user(user) or 'utilisateur' in menu_flags(user)


def manageable_users(request):
    """Équipe LanfiaLink : tous les comptes ; administrateur d'établissement : les comptes de ses établissements."""
    if not can_manage_accounts(request.user):
        raise PermissionDenied("Réservé aux administrateurs des comptes.")
    users = User.objects.all()
    if is_super_user(request.user):
        return users
    establishments = establishments_of(request.user)
    return users.filter(Q(lanfia_clients__in=establishments) | Q(profile__owner=request.user)
                        | Q(pk=request.user.pk)).distinct()


def profile_of(user):
    profile, _ = UserProfile.objects.get_or_create(user=user)
    return profile


def account_data(user):
    profile = getattr(user, 'profile', None)
    vendor = getattr(user, 'mobile_vendor', None)
    attached = list(profile.points_of_sale.all()) if profile else []
    kind = ('equipe' if is_super_user(user) else 'commercial' if vendor
            else 'distributeur' if any(p.nature != 'pdv' for p in attached)
            else 'pushcart' if any(p.type == 'pushcart' for p in attached)
            else 'boutique' if attached else 'dashboard')
    return {
        'id': user.id, 'username': user.username, 'first_name': user.first_name, 'last_name': user.last_name,
        'full_name': user.get_full_name() or user.username, 'email': user.email,
        'phone': (profile.phone if profile else '') or (vendor.phone if vendor else ''),
        'is_active': user.is_active, 'last_login': user.last_login, 'date_joined': user.date_joined, 'kind': kind,
        'role': {'id': profile.role_id, 'name': profile.role.name} if profile and profile.role else None,
        'establishments': [{'id': e.id, 'name': e.name} for e in user.lanfia_clients.all()],
        'points_of_sale': [{'id': p.id, 'name': p.name, 'nature': p.nature, 'type': p.type,
                            'merchant_id': p.merchant_id} for p in attached],
        'commercial': {'id': vendor.id, 'distributor_id': vendor.point_of_sale_id,
                       'distributor': vendor.point_of_sale.name, 'zones': vendor.zones,
                       'status': vendor.status} if vendor else None,
        **{f: (getattr(profile, f) if profile else True) for f in APP_FIELDS},
    }


def accounts_queryset(qs):
    return qs.select_related('profile__role', 'mobile_vendor__point_of_sale').prefetch_related(
        'lanfia_clients', Prefetch('profile__points_of_sale'))


class AccountListView(APIView):
    def get(self, request):
        qs = accounts_queryset(manageable_users(request)).order_by('-date_joined')
        params = request.query_params
        if params.get('search'):
            term = params['search']
            qs = qs.filter(Q(username__icontains=term) | Q(first_name__icontains=term) | Q(last_name__icontains=term)
                           | Q(email__icontains=term))
        if params.get('status') in ('active', 'suspended'):
            qs = qs.filter(is_active=params['status'] == 'active')
        if params.get('establishment'):
            qs = qs.filter(lanfia_clients=params['establishment'])
        rows = [account_data(u) for u in qs[:500]]
        if params.get('kind'):
            rows = [r for r in rows if r['kind'] == params['kind']]
        if params.get('app') in ('dashboard', 'terrain', 'commerce'):
            rows = [r for r in rows if r[f"access_{params['app']}"]]
        return Response(rows)

    @transaction.atomic
    def post(self, request):
        manageable_users(request)  # contrôle du droit
        data = request.data
        username = (data.get('username') or '').strip()
        if not username:
            raise ValidationError({'username': "L'identifiant est obligatoire."})
        if User.objects.filter(username__iexact=username).exists():
            raise ValidationError({'username': "Cet identifiant est déjà utilisé."})
        password = data.get('password') or ''
        try:
            password_validation.validate_password(password)
        except Exception as e:
            raise ValidationError({'password': list(getattr(e, 'messages', [str(e)]))})
        user = User.objects.create_user(username=username, password=password, email=data.get('email') or '',
                                        first_name=data.get('first_name') or '', last_name=data.get('last_name') or '')
        profile = profile_of(user)
        profile.owner = request.user
        profile.save(update_fields=['owner'])
        apply_account(request, user, data, created=True)
        return Response(account_data(accounts_queryset(User.objects.filter(pk=user.pk)).get()),
                        status=status.HTTP_201_CREATED)


def apply_account(request, user, data, created=False):
    """Rôle, rattachements (établissements, distributeurs / PDV / pushcarts), profil commercial, accès."""
    profile = profile_of(user)
    actor = request.user
    for field in ('first_name', 'last_name', 'email'):
        if field in data and not created:
            setattr(user, field, data[field] or '')
    if 'is_active' in data:
        if user.pk == actor.pk and not data['is_active']:
            raise ValidationError({'is_active': "Vous ne pouvez pas suspendre votre propre compte."})
        user.is_active = bool(data['is_active'])
    user.save()

    if 'role' in data:
        role = Role.objects.filter(pk=data['role']).first() if data['role'] else None
        if role and role.name == 'SuperU' and not is_super_user(actor):
            raise PermissionDenied("Seule l'équipe LanfiaLink attribue le rôle SuperU.")
        profile.role = role
    if 'phone' in data:
        profile.phone = data['phone'] or ''
    for field in APP_FIELDS:
        if field in data:
            setattr(profile, field, bool(data[field]))
    profile.save()

    if 'establishments' in data:
        allowed = Client.objects.all() if is_super_user(actor) else establishments_of(actor)
        chosen = list(allowed.filter(pk__in=data['establishments'] or []))
        if len(chosen) != len(set(data['establishments'] or [])):
            raise PermissionDenied("Établissement hors de votre périmètre.")
        user.lanfia_clients.set(chosen)
    if 'points_of_sale' in data:
        scope = points_scope(actor)
        chosen = list(scope.filter(pk__in=data['points_of_sale'] or []))
        if len(chosen) != len(set(data['points_of_sale'] or [])):
            raise PermissionDenied("Point de vente hors de votre périmètre.")
        profile.points_of_sale.set(chosen)

    if data.get('commercial'):
        set_commercial(actor, user, data['commercial'])
    elif 'commercial' in data and data['commercial'] is None and hasattr(user, 'mobile_vendor'):
        user.mobile_vendor.status = 'inactif'
        user.mobile_vendor.save(update_fields=['status'])


def points_scope(actor):
    from api.scoping import points_of_sale_for
    return points_of_sale_for(actor)


def set_commercial(actor, user, info):
    """Profil commercial : distributeur (secondaire en général) dont il vend le stock, communes, téléphone."""
    distributor = points_scope(actor).filter(pk=info.get('distributor')).first()
    if distributor is None:
        raise ValidationError({'commercial': "Choisissez le distributeur du commercial."})
    phone = (info.get('phone') or '').strip()
    vendor = getattr(user, 'mobile_vendor', None)
    if vendor is None:
        if not phone:
            raise ValidationError({'commercial': "Le téléphone du commercial est obligatoire."})
        if MobileVendor.objects.filter(phone=phone).exists():
            raise ValidationError({'commercial': "Ce téléphone est déjà celui d'un autre commercial."})
        vendor = MobileVendor(user=user, phone=phone)
    elif phone:
        vendor.phone = phone
    vendor.point_of_sale = distributor
    vendor.first_name = user.first_name or user.username
    vendor.last_name = user.last_name or '-'
    vendor.zones = [z.upper() for z in info.get('zones') or []]
    vendor.status = 'actif'
    vendor.is_approved = True
    vendor.save()


class AccountDetailView(APIView):
    def get_user(self, request, pk):
        return get_object_or_404(accounts_queryset(manageable_users(request)), pk=pk)

    def get(self, request, pk):
        return Response(account_data(self.get_user(request, pk)))

    @transaction.atomic
    def patch(self, request, pk):
        user = self.get_user(request, pk)
        if is_super_user(user) and not is_super_user(request.user):
            raise PermissionDenied("Ce compte appartient à l'équipe LanfiaLink.")
        apply_account(request, user, request.data)
        return Response(account_data(self.get_user(request, pk)))


class AccountPasswordView(APIView):
    def post(self, request, pk):
        user = get_object_or_404(manageable_users(request), pk=pk)
        if is_super_user(user) and not is_super_user(request.user):
            raise PermissionDenied("Ce compte appartient à l'équipe LanfiaLink.")
        password = request.data.get('password') or ''
        try:
            password_validation.validate_password(password, user)
        except Exception as e:
            raise ValidationError({'password': list(getattr(e, 'messages', [str(e)]))})
        user.set_password(password)
        user.save(update_fields=['password'])
        return Response({'detail': 'Mot de passe mis à jour.'})


class AccountOptionsView(APIView):
    def get(self, request):
        manageable_users(request)
        actor = request.user
        establishments = Client.objects.all() if is_super_user(actor) else establishments_of(actor)
        roles = Role.objects.all() if is_super_user(actor) else Role.objects.exclude(name='SuperU')
        scope = points_scope(actor)
        return Response({
            'roles': [{'id': r.id, 'name': r.name, 'description': r.description or '',
                       'menus': [m for m in Role.MENU_PERMISSIONS if getattr(r, m)]} for r in roles],
            'establishments': [{'id': e.id, 'name': e.name, 'offer': e.offer} for e in establishments],
            'distributors': list(scope.filter(nature__in=network.DISTRIBUTOR_NATURES)
                                 .values('id', 'name', 'nature', 'establishment_id', 'commune')),
            'points_of_sale': list(scope.filter(nature='pdv').values('id', 'name', 'type', 'commune', 'merchant_id')[:3000]),
        })


class AccessEventListView(APIView):
    def get(self, request):
        users = manageable_users(request)
        qs = AccessEvent.objects.select_related('user')
        if not is_super_user(request.user):
            # échecs de connexion compris (sans compte reconnu : rattachés par l'identifiant saisi)
            qs = qs.filter(Q(user__in=users) | Q(user__isnull=True, username__in=users.values('username')))
        params = request.query_params
        for key in ('app', 'event'):
            if params.get(key):
                qs = qs.filter(**{key: params[key]})
        if params.get('user'):
            qs = qs.filter(user_id=params['user'])
        if params.get('search'):
            qs = qs.filter(username__icontains=params['search'])
        start, end = parse_day(params.get('start')), parse_day(params.get('end'))
        if start:
            qs = qs.filter(at__date__gte=start)
        if end:
            qs = qs.filter(at__date__lte=end)
        return Response([{'id': e.id, 'at': e.at, 'username': e.username, 'user_id': e.user_id,
                          'full_name': (e.user.get_full_name() if e.user else '') or e.username,
                          'app': e.app, 'app_label': e.get_app_display(), 'event': e.event,
                          'event_label': e.get_event_display(), 'ip': e.ip, 'user_agent': e.user_agent}
                         for e in qs[:1000]])


class DistributorPhotosView(APIView):
    """
    GET /network/photos/ : vignette de chaque distributeur visible (photo de profil, sinon photo de façade),
    par identifiant et par nom. Le dashboard la charge une fois et l'affiche partout où un distributeur est cité.
    """

    def get(self, request):
        points = (outlets_for(request).filter(nature__in=('distributeur_principal', 'distributeur_secondaire'),
                                               merged_into__isnull=True)
                  .prefetch_related('photos').only('id', 'name', 'avatar'))
        by_id, by_name = {}, {}
        for pos in points:
            url = point_of_sale_thumb(pos, request)
            if url:
                by_id[pos.id] = url
                by_name.setdefault(pos.name, url)
        return Response({'by_id': by_id, 'by_name': by_name})
