"""Parcours d'un dossier de financement de stock et retours du partenaire. Lancer : python manage.py test lanfia.test_financing"""
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from api.models import Role, UserProfile

from .models import ApiClient, FinancingDossier, FinancingPartner, MerchantEvent
from .tests import make_pos


class FinancingFlowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        role = Role.objects.create(name='SuperU', **{n: True for n in Role.MENU_PERMISSIONS})
        cls.admin = User.objects.create_user('admin_f', password='x')
        UserProfile.objects.create(user=cls.admin, role=role, establishment_name='L', establishment_address='A',
                                   establishment_type='x')
        cls.pos = make_pos(cls.admin, 'Boutique Financée')
        cls.partner = FinancingPartner.objects.create(name='MFI Test', min_score=0, max_amount=Decimal('500000'),
                                                      max_duration_days=45)
        cls.other_partner = FinancingPartner.objects.create(name='Autre MFI', min_score=0)
        cls.api_client, cls.key = ApiClient.issue(name='MFI Test (API)', financing_partner=cls.partner,
                                                  scopes=['financing:write'])
        _, cls.other_key = ApiClient.issue(name='Autre (API)', financing_partner=cls.other_partner,
                                           scopes=['financing:write'])

    def setUp(self):
        self.client_admin = APIClient()
        self.client_admin.force_authenticate(self.admin)
        self.dossier = FinancingDossier.objects.create(point_of_sale=self.pos, requested_amount=Decimal('200000'))

    def url(self, action=''):
        return f'/api/financing/dossiers/{self.dossier.id}/{action}'

    def post(self, action, data=None):
        return self.client_admin.post(self.url(f'{action}/'), data or {}, format='json')

    def as_partner(self, key=None):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f'ApiKey {key or self.key}')
        return client

    def partner_url(self, action=''):
        return f'/api/partner/v1/financing/dossiers/{self.dossier.id}/{action}'

    def test_full_flow_with_partner_returns(self):
        r = self.post('transmit', {'partner': self.partner.id})
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data['status'], 'transmis')
        self.assertEqual(r.data['next_actions'], ['approve', 'refuse', 'reject'])

        # Le partenaire voit le dossier et répond par l'API
        listed = self.as_partner().get('/api/partner/v1/financing/dossiers/?status=transmis')
        self.assertEqual([d['id'] for d in listed.data], [self.dossier.id])
        r = self.as_partner().post(self.partner_url('decision/'), {'decision': 'approve', 'approved_amount': 150000,
                                                                'partner_reference': 'MFI-42'}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data['status'], 'approuve')
        r = self.as_partner().post(self.partner_url('disbursement/'), {'reference': 'VIR-1', 'date': '2026-10-01'},
                                format='json')
        self.assertEqual(r.data['status'], 'decaisse')
        self.assertEqual(r.data['disbursed_amount'], Decimal('150000.00'))
        self.assertEqual(r.data['due_date'], date(2026, 10, 1) + timedelta(days=45))

        # Remboursements : le même retour envoyé deux fois ne compte qu'une fois
        for _ in range(2):
            r = self.as_partner().post(self.partner_url('repayments/'), {'amount': 100000, 'reference': 'RB-1'},
                                    format='json')
        self.assertTrue(r.data['already_recorded'])
        self.assertEqual(r.data['amount_due'], Decimal('50000.00'))
        r = self.as_partner().post(self.partner_url('repayments/'), {'amount': 50000, 'reference': 'RB-2'}, format='json')
        self.assertEqual(r.data['status'], 'rembourse')

        detail = self.client_admin.get(self.url()).data
        self.assertEqual([e['kind'] for e in detail['events']],
                         ['transmission', 'approbation', 'decaissement', 'remboursement', 'remboursement'])
        self.assertEqual({e['source'] for e in detail['events'][1:]}, {'partenaire'})
        self.assertTrue(MerchantEvent.objects.filter(point_of_sale=self.pos, type='financement').count() >= 5)

    def test_steps_out_of_order_are_refused(self):
        r = self.post('disbursement')
        self.assertEqual(r.status_code, 400)
        r = self.post('transmit')  # pas de partenaire
        self.assertEqual(r.status_code, 400)
        r = self.client_admin.post(self.url('transition/'), {'status': 'rembourse'}, format='json')
        self.assertEqual(r.status_code, 400)
        self.dossier.refresh_from_db()
        self.assertEqual(self.dossier.status, 'preparation')

    def test_amount_limits(self):
        self.assertEqual(self.post('transmit', {'partner': self.partner.id, 'requested_amount': 900000}).status_code, 400)
        self.post('transmit', {'partner': self.partner.id})
        self.post('decision', {'decision': 'approve', 'approved_amount': 100000})
        self.assertEqual(self.post('disbursement', {'amount': 120000}).status_code, 400)
        self.post('disbursement')
        self.assertEqual(self.post('repayment', {'amount': 150000}).status_code, 400)

    def test_refusal_needs_a_reason(self):
        self.post('transmit', {'partner': self.partner.id})
        self.assertEqual(self.post('decision', {'decision': 'refuse'}).status_code, 400)
        r = self.post('decision', {'decision': 'refuse', 'reason': 'Historique trop court'})
        self.assertEqual(r.data['status'], 'refuse')
        self.assertEqual(r.data['decision_reason'], 'Historique trop court')

    def test_incident_late_and_resume(self):
        self.post('transmit', {'partner': self.partner.id})
        self.post('decision', {'decision': 'approve'})
        r = self.post('disbursement', {'date': '2026-01-01', 'due_date': '2026-02-01'})
        self.assertTrue(r.data['is_late'])
        self.assertGreater(r.data['days_late'], 0)
        r = self.as_partner().post(self.partner_url('incident/'), {'reason': 'Boutique fermée 2 semaines'}, format='json')
        self.assertEqual(r.data['status'], 'suspendu')
        r = self.post('repayment', {'amount': 50000})
        self.assertEqual(r.data['status'], 'suspendu')
        self.assertEqual(self.post('resume').data['status'], 'decaisse')
        summary = self.client_admin.get('/api/financing/dossiers/summary/').data
        self.assertEqual(summary['outstanding'], Decimal('150000.00'))
        self.assertEqual(summary['late'], 1)

    def test_partner_only_sees_its_transmitted_dossiers(self):
        self.assertEqual(self.as_partner().get(self.partner_url()).status_code, 404)  # encore en préparation
        self.post('transmit', {'partner': self.partner.id})
        self.assertEqual(self.as_partner(self.other_key).get(self.partner_url()).status_code, 404)
        self.assertEqual(self.as_partner().get(self.partner_url()).status_code, 200)
        _, read_only = ApiClient.issue(name='Lecture', financing_partner=self.partner, scopes=['merchants:read'])
        self.assertEqual(self.as_partner(read_only).get(self.partner_url()).status_code, 403)

    def test_decision_replay_is_harmless(self):
        self.post('transmit', {'partner': self.partner.id})
        first = self.as_partner().post(self.partner_url('decision/'), {'decision': 'approve'}, format='json')
        again = self.as_partner().post(self.partner_url('decision/'), {'decision': 'approve'}, format='json')
        self.assertEqual(first.status_code, 200)
        self.assertTrue(again.data['already_recorded'])
        self.dossier.refresh_from_db()
        self.assertEqual(self.dossier.events.filter(kind='approbation').count(), 1)

    def test_amounts_cannot_be_patched_directly(self):
        r = self.client_admin.patch(self.url(), {'repaid_amount': 999999, 'status': 'rembourse', 'note': 'ok'},
                                    format='json')
        self.assertEqual(r.status_code, 200)
        self.dossier.refresh_from_db()
        self.assertEqual((self.dossier.status, self.dossier.repaid_amount, self.dossier.note),
                         ('preparation', Decimal('0'), 'ok'))
