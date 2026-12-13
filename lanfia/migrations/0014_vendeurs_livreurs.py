"""
Un seul métier : le vendeur-livreur. Chaque livreur du référentiel devient un vendeur-livreur (MobileVendor) rattaché à
son dépôt (sinon au dépôt principal de son établissement), avec son compte de l'app, ses tournées et son véhicule.
Le référentiel des livreurs disparaît ensuite (migration 0015).
"""
from django.db import migrations


def merge_couriers(apps, schema_editor):
    Courier = apps.get_model('lanfia', 'Courier')
    MobileVendor = apps.get_model('api', 'MobileVendor')
    PointOfSale = apps.get_model('api', 'PointOfSale')
    DeliveryRun = apps.get_model('lanfia', 'DeliveryRun')
    Vehicle = apps.get_model('lanfia', 'Vehicle')
    for c in Courier.objects.all():
        depot = c.depot
        if depot is None and c.establishment_id:
            depots = PointOfSale.objects.filter(establishment_id=c.establishment_id, nature__startswith='distributeur')
            depot = depots.filter(nature='distributeur_principal').first() or depots.first()
        vendor = MobileVendor.objects.filter(phone=c.phone).first() or (
            MobileVendor.objects.filter(user_id=c.user_id).first() if c.user_id else None)
        if vendor is None:
            if depot is None:
                continue  # livreur sans dépôt ni établissement : rien à quoi le rattacher
            vendor = MobileVendor.objects.create(
                point_of_sale=depot, first_name=c.first_name, last_name=c.last_name or '', phone=c.phone,
                status='actif' if c.status == 'actif' else 'inactif', vehicle_id=(c.vehicle or '')[:50] or None,
                is_approved=True, notes="Ancien livreur, devenu vendeur-livreur")
        if c.user_id and vendor.user_id is None and not MobileVendor.objects.filter(user_id=c.user_id).exists():
            vendor.user_id = c.user_id
            vendor.save(update_fields=['user'])
        DeliveryRun.objects.filter(courier=c, driver__isnull=True).update(driver=vendor)
        vehicle = Vehicle.objects.filter(courier=c).first()
        if vehicle and not Vehicle.objects.filter(vendor=vendor).exists():
            vehicle.vendor = vendor
            vehicle.courier = None
            vehicle.save(update_fields=['vendor', 'courier'])


class Migration(migrations.Migration):
    dependencies = [('lanfia', '0013_livraison_achats'), ('api', '0021_score_d_sans_ca')]
    # Données seulement : PostgreSQL refuse de modifier une table dans la transaction qui vient d'en changer des lignes
    # (« il reste des événements sur les triggers »). La suppression des colonnes est dans 0015.
    operations = [migrations.RunPython(merge_couriers, migrations.RunPython.noop)]
