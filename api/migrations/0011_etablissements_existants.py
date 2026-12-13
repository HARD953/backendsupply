"""
Les établissements saisis dans les profils utilisateurs (ancien menu « Etablissement ») deviennent des fiches
Établissement : une par nom, pour les comptes (hors équipe LanfiaLink) qui ont créé des distributeurs.
Ces comptes sont rattachés à la fiche, et leurs distributeurs aussi.
"""
from django.db import migrations

DISTRIBUTOR_NATURES = ('distributeur_principal', 'distributeur_secondaire')


def forwards(apps, schema_editor):
    UserProfile = apps.get_model('api', 'UserProfile')
    PointOfSale = apps.get_model('api', 'PointOfSale')
    Client = apps.get_model('lanfia', 'Client')
    for profile in UserProfile.objects.exclude(establishment_name='').select_related('role', 'user'):
        if profile.user.is_superuser or (profile.role and profile.role.name == 'SuperU'):
            continue
        distributors = PointOfSale.objects.filter(user=profile.user, nature__in=DISTRIBUTOR_NATURES,
                                                  establishment__isnull=True)
        if not distributors.exists():
            continue
        establishment, _ = Client.objects.get_or_create(
            name=profile.establishment_name.strip()[:200],
            defaults={'type': 'distributeur', 'status': 'client', 'offer': 'reseau',
                      'contact_phone': profile.establishment_phone or '', 'contact_email': profile.establishment_email or '',
                      'address': (profile.establishment_address or '')[:255]})
        establishment.users.add(profile.user)
        distributors.update(establishment=establishment)


class Migration(migrations.Migration):
    dependencies = [
        ('api', '0010_reseau_acces'),
        ('lanfia', '0005_etablissement_offre'),
    ]
    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
