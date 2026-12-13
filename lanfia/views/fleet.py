"""
Véhicules des dépôts et plan de chargement (voir services/fleet.py).

    GET/POST   /fleet/vehicles/?depot=        véhicules, avec ce qu'ils portent et leur taux de remplissage
    PATCH/DEL  /fleet/vehicles/<id>/          {name, plate, kind, max_weight_kg, max_volume_l, max_units, vendor, status}
    POST       /fleet/check/                  {vehicle | vendor, lines[{variant, quantity}], orders[], transfers[]} : simulation
    GET        /fleet/defaults/               capacités proposées par type de véhicule
"""
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from api.models import MobileVendor, StockTransfer, vendors_of

from ..models import Vehicle
from ..services import fleet
from ..services.operations import drivers_for
from .operations import pick_distributor
from .performance import distributors_for


def visible_vehicles(user):
    return Vehicle.objects.filter(depot__in=distributors_for(user)).select_related('depot', 'vendor')


def _decimal(value, field):
    if value in (None, ''):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValidationError({field: "Nombre attendu."})
    if number < 0:
        raise ValidationError({field: "La capacité ne peut pas être négative."})
    return number


def apply_vehicle(request, vehicle, data):
    if 'depot' in data or vehicle.pk is None:
        vehicle.depot = pick_distributor(request) if not data.get('depot') else get_object_or_404(distributors_for(request.user), pk=data['depot'])
    for field in ('name', 'plate', 'note'):
        if field in data:
            setattr(vehicle, field, (data.get(field) or '').strip())
    if data.get('kind') in dict(Vehicle.KINDS):
        vehicle.kind = data['kind']
    if data.get('status') in ('actif', 'inactif'):
        vehicle.status = data['status']
    for field in ('max_weight_kg', 'max_volume_l'):
        if field in data:
            setattr(vehicle, field, _decimal(data.get(field), field))
    if 'max_units' in data:
        units = _decimal(data.get('max_units'), 'max_units')
        vehicle.max_units = int(units) if units else None
    if vehicle.pk is None:  # capacités proposées selon le type, si rien n'est saisi
        for field, value in fleet.DEFAULTS.get(vehicle.kind, {}).items():
            if getattr(vehicle, field) is None and field not in data:
                setattr(vehicle, field, value)
    if 'vendor' in data:
        vehicle.vendor = get_object_or_404(drivers_for(vehicle.depot), pk=data['vendor']) if data.get('vendor') else None
    if not vehicle.name:
        raise ValidationError({'name': "Donnez un nom au véhicule (ex. Tricycle 1, plaque)."})
    # Un vendeur-livreur n'a qu'un véhicule : on le retire de l'ancien
    if vehicle.vendor_id:
        Vehicle.objects.filter(vendor_id=vehicle.vendor_id).exclude(pk=vehicle.pk).update(vendor=None)
    vehicle.save()
    return vehicle


def with_load(v):
    return fleet.vehicle_data(v, fleet.measure(fleet.current_lines(v)))


class VehicleListView(APIView):
    def get(self, request):
        qs = visible_vehicles(request.user)
        if request.query_params.get('depot'):
            qs = qs.filter(depot_id=request.query_params['depot'])
        return Response([with_load(v) for v in qs])

    def post(self, request):
        vehicle = apply_vehicle(request, Vehicle(), request.data)
        return Response(with_load(vehicle), status=status.HTTP_201_CREATED)


class VehicleDetailView(APIView):
    def patch(self, request, pk):
        vehicle = apply_vehicle(request, get_object_or_404(visible_vehicles(request.user), pk=pk), request.data)
        return Response(with_load(vehicle))

    def delete(self, request, pk):
        vehicle = get_object_or_404(visible_vehicles(request.user), pk=pk)
        if vehicle.runs.filter(status__in=('planifiee', 'en_cours')).exists():
            raise ValidationError({'vehicle': "Ce véhicule a une tournée en cours : désactivez-le plutôt."})
        vehicle.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class FleetCheckView(APIView):
    """Simulation avant de charger : ce qui est déjà à bord + ce qu'on ajoute, comparé à la capacité. Ne refuse rien."""

    def post(self, request):
        data = request.data
        vehicle, aboard, who = None, {}, ''
        if data.get('vendor'):
            vendor = get_object_or_404(vendors_of(distributors_for(request.user)), pk=data['vendor'])
            vehicle, aboard, who = getattr(vendor, 'fleet_vehicle', None), fleet.vendor_lines(vendor), f"{vendor.first_name} {vendor.last_name}".strip()
        if data.get('vehicle'):
            vehicle = get_object_or_404(visible_vehicles(request.user), pk=data['vehicle'])
        added = fleet.add({l['variant']: l.get('quantity') for l in (data.get('lines') or []) if l.get('variant')},
                          fleet.orders_lines(data.get('orders') or []),
                          fleet.transfer_lines_of(StockTransfer.objects.filter(pk__in=data.get('transfers') or [],
                                                                               source__in=distributors_for(request.user))))
        total = fleet.add(aboard, added)
        if vehicle is None:
            return Response({'vehicle': None, 'who': who, 'load': fleet.measure(total)})
        return Response({**fleet.vehicle_data(vehicle, fleet.measure(total)), 'who': who,
                         'aboard': fleet.measure(aboard) if aboard else None})


class FleetDefaultsView(APIView):
    def get(self, request):
        return Response([{'kind': k, 'label': label, **fleet.DEFAULTS.get(k, {})} for k, label in Vehicle.KINDS])
