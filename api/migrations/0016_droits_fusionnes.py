"""
Droits devenus sans écran : on reporte ce qu'ils ouvraient sur le droit qui porte désormais la fonction.

- « Qualité des données » : la fiabilité des fiches vit dans Analyse des points de vente › Merchant Graph.
- « Createcommande » / « Vuecommande » (anciens écrans) : les commandes se gèrent avec le droit « Commandes » ;
  un rôle qui ne faisait que voir les commandes garde la seule consultation.
- « Geolocalisations » : la carte du marché a disparu, les cartes sont dans les écrans qu'elles illustrent.
Les anciennes colonnes restent (sans effet) pour ne pas casser d'éventuels exports.
"""
from django.db import migrations

NO_ACTIONS = {'create': False, 'update': False, 'delete': False, 'export': False}


def merge(apps, schema_editor):
    Role = apps.get_model('api', 'Role')
    for role in Role.objects.all():
        rights = dict(role.rights or {})
        if role.qualite and not role.dashboard_analytique:
            role.dashboard_analytique = True
            if 'qualite' in rights:
                rights['dashboard_analytique'] = rights['qualite']
        if (role.createcommande or role.vuecommande) and not role.commande:
            role.commande = True
            rights['commande'] = ({'create': True, 'update': True, 'delete': False, 'export': True}
                                  if role.createcommande else dict(NO_ACTIONS))
        role.qualite = role.createcommande = role.vuecommande = role.geolocalisation = False
        for legacy in ('qualite', 'createcommande', 'vuecommande', 'geolocalisation'):
            rights.pop(legacy, None)
        role.rights = rights
        role.save()


class Migration(migrations.Migration):
    dependencies = [('api', '0015_droits_actions')]
    operations = [migrations.RunPython(merge, migrations.RunPython.noop)]
