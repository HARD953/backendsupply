"""
Donner ou retirer un droit dans « Comptes & accès » change immédiatement ce que le compte peut lire et faire.

Lancer : python manage.py test api.test_access_rights
"""
from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from api.models import Role
from api.tests import make_profile


class AccessRightsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.role = Role.objects.create(name='Commandes seules', commande=True)
        cls.user = User.objects.create_user('agent_commandes', password='x')
        make_profile(cls.user, cls.role)

    def api(self, app='dashboard'):
        client = APIClient(HTTP_X_CLIENT_APP=app)
        client.force_authenticate(User.objects.get(pk=self.user.pk))
        return client

    def set_role(self, **fields):
        Role.objects.filter(pk=self.role.pk).update(**fields)

    def test_reading_follows_the_menu_right(self):
        self.assertEqual(self.api().get('/api/orders/').status_code, 200)
        self.assertEqual(self.api().get('/api/stock-counts/').status_code, 403)   # Stock & produits
        self.assertEqual(self.api().get('/api/network/commercials/').status_code, 403)  # Commerciaux
        self.assertEqual(self.api().get('/api/accounts/').status_code, 403)       # Comptes & accès
        self.set_role(inventaire=True)
        self.assertEqual(self.api().get('/api/stock-counts/').status_code, 200)
        self.set_role(commande=False)
        self.assertEqual(self.api().get('/api/orders/').status_code, 403)

    def test_shared_references_stay_readable(self):
        for url in ('/api/districts/', '/api/performance/options/', '/api/points-of-vente/filter-options/', '/api/me/'):
            self.assertEqual(self.api().get(url).status_code, 200, url)

    def test_actions_follow_the_checked_boxes(self):
        self.set_role(inventaire=True, rights={'inventaire': {'create': False, 'update': True, 'delete': True,
                                                              'export': True}})
        self.assertEqual(self.api().post('/api/stock-counts/', {}, format='json').status_code, 403)
        self.set_role(rights={'inventaire': {'create': True, 'update': True, 'delete': True, 'export': True}})
        self.assertNotEqual(self.api().post('/api/stock-counts/', {}, format='json').status_code, 403)

    def test_export_needs_the_export_box(self):
        self.set_role(rights={'commande': {'create': True, 'update': True, 'delete': True, 'export': False}})
        self.assertEqual(self.api().get('/api/accounting/export/').status_code, 403)
        self.set_role(rights={'commande': {'create': True, 'update': True, 'delete': True, 'export': True}})
        self.assertNotEqual(self.api().get('/api/accounting/export/').status_code, 403)

    def test_unknown_or_old_routes_are_closed(self):
        self.assertEqual(self.api().get('/api/statistics/dashboard_summary/').status_code, 403)
        self.assertEqual(self.api().get('/api/purchasedata/').status_code, 403)

    def test_role_admin_screen_is_reserved(self):
        self.assertEqual(self.api().get('/api/roles/').status_code, 403)
        self.set_role(utilisateur=True)
        self.assertEqual(self.api().get('/api/roles/').status_code, 200)
        self.assertEqual(self.api().post('/api/roles/', {'name': 'x'}, format='json').status_code, 403)  # équipe LanfiaLink

    def test_me_reports_the_current_rights(self):
        self.assertTrue(self.api().get('/api/me/').json()['profile']['role']['commande'])
        self.set_role(commande=False, inventaire=True)
        role = self.api().get('/api/me/').json()['profile']['role']
        self.assertFalse(role['commande'])
        self.assertTrue(role['inventaire'])

    def test_field_app_keeps_its_routes(self):
        self.assertEqual(self.api('terrain').get('/api/visits/').status_code, 200)
        self.assertEqual(self.api('terrain').get('/api/merchants/').status_code, 200)
