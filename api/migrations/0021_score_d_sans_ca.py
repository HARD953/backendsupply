"""Critère D sans CA ni commandes déclarés : recalcul des scores A/D/E de tous les points de vente."""
from django.db import migrations

SCORE_FIELDS = ['digitalisation', 'score_a', 'score_d', 'score_e', 'score_global', 'potentiel',
                'eligibilite_branding', 'eligibilite_exclusivite', 'eligibilite_activation', 'gps_valid', 'fiche_complete']


def recompute(apps, schema_editor):
    from api.models import compute_terrain_scores
    PointOfSale = apps.get_model('api', 'PointOfSale')
    batch = []
    for pos in PointOfSale.objects.all().iterator(chunk_size=500):
        compute_terrain_scores(pos)
        batch.append(pos)
        if len(batch) >= 500:
            PointOfSale.objects.bulk_update(batch, SCORE_FIELDS)
            batch = []
    if batch:
        PointOfSale.objects.bulk_update(batch, SCORE_FIELDS)


class Migration(migrations.Migration):
    dependencies = [('api', '0020_encombrement_produits')]
    operations = [migrations.RunPython(recompute, migrations.RunPython.noop)]
