"""Menu Configuration : profil, mot de passe, préférences, réglages de la plateforme. Lancer : python manage.py test configuration"""
from datetime import date

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from api.models import PointOfSale, Role, UserProfile
from lanfia.models import Visit

from .models import PlatformSettings


class ConfigurationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        role = Role.objects.create(name='SuperU', **{n: True for n in Role.MENU_PERMISSIONS})
        cls.admin = User.objects.create_user('admin_c', password='Ancien-mdp-2026')
        UserProfile.objects.create(user=cls.admin, role=role, establishment_name='L', establishment_address='A',
                                   establishment_type='x')
        cls.member = User.objects.create_user('membre_c', password='Ancien-mdp-2026')
        UserProfile.objects.create(user=cls.member, establishment_name='M', establishment_address='A',
                                   establishment_type='x')

    def setUp(self):
        cache.clear()

    def api(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client

    def test_profile_update(self):
        r = self.api(self.member).patch('/api/me/', {'first_name': 'Awa', 'email': 'awa@example.com',
                                                      'phone': '0700000000'}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual((r.data['first_name'], r.data['profile']['phone']), ('Awa', '0700000000'))

    def test_profile_email_must_be_unique(self):
        User.objects.filter(pk=self.admin.pk).update(email='pris@example.com')
        r = self.api(self.member).patch('/api/me/', {'email': 'PRIS@example.com'}, format='json')
        self.assertEqual(r.status_code, 400)

    def test_password_change(self):
        client = self.api(self.member)
        bad = client.post('/api/me/password/', {'current_password': 'faux', 'new_password': 'Nouveau-mdp-2026',
                                                'confirm_password': 'Nouveau-mdp-2026'}, format='json')
        self.assertEqual(bad.status_code, 400)
        weak = client.post('/api/me/password/', {'current_password': 'Ancien-mdp-2026', 'new_password': '123',
                                                 'confirm_password': '123'}, format='json')
        self.assertEqual(weak.status_code, 400)
        ok = client.post('/api/me/password/', {'current_password': 'Ancien-mdp-2026',
                                               'new_password': 'Nouveau-mdp-2026', 'confirm_password': 'Nouveau-mdp-2026'},
                         format='json')
        self.assertEqual(ok.status_code, 200, ok.data)
        self.member.refresh_from_db()
        self.assertTrue(self.member.check_password('Nouveau-mdp-2026'))

    def test_preferences_are_personal(self):
        self.api(self.member).patch('/api/me/preferences/', {'notify_sms': True, 'date_format': 'yyyy-mm-dd'},
                                    format='json')
        self.assertTrue(self.api(self.member).get('/api/me/preferences/').data['notify_sms'])
        self.assertFalse(self.api(self.admin).get('/api/me/preferences/').data['notify_sms'])

    def test_only_superuser_edits_platform_settings(self):
        self.assertFalse(self.api(self.member).get('/api/configuration/').data['can_edit'])
        self.assertEqual(self.api(self.member).patch('/api/configuration/', {'freshness_days': 30},
                                                     format='json').status_code, 403)
        r = self.api(self.admin).patch('/api/configuration/', {'freshness_days': 30}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(PlatformSettings.load().updated_by, self.admin)

    def test_invalid_values_are_refused(self):
        client = self.api(self.admin)
        self.assertEqual(client.patch('/api/configuration/', {'visit_geofence_m': 2}, format='json').status_code, 400)
        self.assertEqual(client.patch('/api/configuration/', {'payment_provider': 'inconnu'},
                                      format='json').status_code, 400)

    def test_geofence_setting_is_applied_to_visits(self):
        pos = PointOfSale.objects.create(user=self.admin, name='B', owner='O', phone='01', address='A',
                                         district='ABIDJAN', region='ABIDJAN', commune='COCODY', quartier='Q',
                                         type='boutique', registration_date=date.today(), latitude=5.36,
                                         longitude=-3.97, nature='pdv')
        far = dict(point_of_sale=pos, agent=self.admin, latitude=5.3609, longitude=-3.97)  # ~100 m
        self.assertFalse(Visit.objects.create(**far).within_geofence)
        self.api(self.admin).patch('/api/configuration/', {'visit_geofence_m': 150}, format='json')
        self.assertTrue(Visit.objects.create(**far).within_geofence)

    def test_about_gives_real_counts(self):
        r = self.api(self.member).get('/api/configuration/about/')
        self.assertEqual(r.data['counts']['users'], 2)

    def test_export_reserved_to_superuser(self):
        self.assertEqual(self.api(self.member).get('/api/configuration/export/utilisateurs/').status_code, 403)
        r = self.api(self.admin).get('/api/configuration/export/utilisateurs/')
        self.assertEqual(r.status_code, 200)
        self.assertIn('membre_c', r.content.decode('utf-8'))
