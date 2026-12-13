"""Recommandations IA : faits anonymisés, rejet des PDV inventés, budget, périmètre et validation (appel Claude simulé)."""
import json
from datetime import date
from decimal import Decimal
from io import StringIO
from unittest import mock

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from api.models import PointOfSale, Role, UserProfile

from .models import AiRecommendation, AiRun, Client
from .services import ai_analyst


def make_pos(user, name, nature='pdv', type_='boutique', **extra):
    fields = dict(user=user, name=name, owner='O', phone='0700000000', address='A', district='ABIDJAN',
                  region='ABIDJAN', commune='COCODY', type=type_, nature=nature, registration_date=date.today())
    fields.update(extra)
    return PointOfSale.objects.create(**fields)


def fake_answer(pos_ids):
    return {
        'summary': "Deux priorités cette semaine.",
        'recommendations': [
            {'priority': 'haute', 'title': 'Tournée de vérification à Cocody', 'action': 'Vérifier les fiches',
             'why': 'Scout : fiches non vérifiées', 'impact': 'Fiches fiables', 'owner': 'equipe_terrain',
             'agents': ['scout', 'inconnu'], 'point_of_sale_ids': pos_ids},
            {'priority': 'basse', 'title': 'PDV inventé', 'action': 'x', 'why': 'x', 'impact': 'x',
             'owner': 'direction_commerciale', 'agents': ['trade'], 'point_of_sale_ids': [999999]},
        ],
    }


@override_settings(ANTHROPIC_API_KEY='test-key', AI_MONTHLY_BUDGET_USD=1, AI_MANUAL_RUNS_PER_DAY=2)
class AiRecommendationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.team = User.objects.create_superuser('equipe', password='x')
        cls.est = Client.objects.create(name='Distrib CI', type='distributeur', offer='reseau', status='client')
        cls.other = Client.objects.create(name='Autre CI', type='distributeur', offer='reseau', status='client')
        cls.principal = make_pos(cls.team, 'Principal', 'distributeur_principal', 'grossiste', establishment=cls.est)
        cls.secondary = make_pos(cls.team, 'Boutique Awa Secrète', 'distributeur_secondaire', phone='0711223344',
                                 parent=cls.principal)
        cls.foreign = make_pos(cls.team, 'Autre principal', 'distributeur_principal', establishment=cls.other)
        cls.manager = User.objects.create_user('gestion', password='x')
        UserProfile.objects.create(user=cls.manager, role=Role.objects.create(name='Gestion', tableau=True, intelligence=True))
        cls.est.users.add(cls.manager)

    def api(self, user):
        c = APIClient(HTTP_X_CLIENT_APP='dashboard')
        c.force_authenticate(user)
        return c

    def test_facts_are_anonymized_and_scoped(self):
        payload, ids = ai_analyst.build_facts(ai_analyst.outlets_of(self.est))
        text = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn('Awa Secrète', text)
        self.assertNotIn('0711223344', text)
        self.assertIn(self.secondary.id, ids)
        self.assertNotIn(self.foreign.id, ids)

    def test_run_keeps_valid_and_rejects_unknown_outlets(self):
        with mock.patch.object(ai_analyst, 'call_claude',
                               return_value=(fake_answer([self.secondary.id]), 10_000, 5_000, 'claude-opus-5-5', 'req', 'end_turn')):
            run = ai_analyst.execute_run(ai_analyst.start_run(self.est))
        self.assertEqual(run.status, 'ok')
        self.assertEqual(run.rejected_count, 1)
        self.assertEqual(run.cost_usd, Decimal('0.14'))  # 10k × 4 $ + 5k × 20 $ par million
        rec = run.recommendations.get()
        self.assertEqual(rec.agents, ['scout'])
        self.assertEqual(rec.status, 'proposee')

        # Une nouvelle analyse remplace les propositions non traitées, garde les décisions
        rec.status = 'validee'
        rec.save()
        with mock.patch.object(ai_analyst, 'call_claude',
                               return_value=(fake_answer([]), 1, 1, 'claude-opus-5-5', '', 'end_turn')):
            ai_analyst.execute_run(ai_analyst.start_run(self.est))
        rec.refresh_from_db()
        self.assertEqual(rec.status, 'validee')
        self.assertEqual(AiRecommendation.objects.filter(status='proposee').count(), 1)

    def test_refusal_and_budget(self):
        with mock.patch.object(ai_analyst, 'call_claude', return_value=(None, 100, 0, 'claude-opus-5-5', '', 'refusal')):
            run = ai_analyst.execute_run(ai_analyst.start_run(self.est))
        self.assertEqual(run.status, 'refus')
        AiRun.objects.create(client=self.est, status='ok', cost_usd=Decimal('1.5'))
        with self.assertRaises(ai_analyst.AiUnavailable):
            ai_analyst.start_run(self.est)
        self.assertTrue(AiRun.objects.filter(client=self.est, status='budget').exists())

    @override_settings(ANTHROPIC_API_KEY='')
    def test_disabled_without_key(self):
        with self.assertRaises(ai_analyst.AiUnavailable):
            ai_analyst.start_run(self.est)
        out = StringIO()
        call_command('recommandations_ia', stdout=out)
        self.assertIn('ignoré', out.getvalue())

    def test_api_scope_and_decision(self):
        with mock.patch.object(ai_analyst, 'call_claude',
                               return_value=(fake_answer([self.secondary.id]), 1, 1, 'claude-opus-5-5', '', 'end_turn')):
            ai_analyst.execute_run(ai_analyst.start_run(self.est))
        with mock.patch.object(ai_analyst, 'call_claude',
                               return_value=(fake_answer([self.foreign.id]), 1, 1, 'claude-opus-5-5', '', 'end_turn')):
            ai_analyst.execute_run(ai_analyst.start_run(self.other))
        manager = self.api(self.manager)
        data = manager.get('/api/intelligence/ia/').json()
        self.assertEqual([s['label'] for s in data['scopes']], ['Distrib CI'])
        self.assertEqual(len(data['recommendations']), 1)
        self.assertEqual(manager.get('/api/intelligence/ia/', {'scope': self.other.pk}).status_code, 403)

        other_rec = AiRecommendation.objects.get(client=self.other)
        self.assertEqual(manager.post(f'/api/intelligence/ia/{other_rec.pk}/decision/', {'status': 'validee'}).status_code, 403)
        rec_id = data['recommendations'][0]['id']
        res = manager.post(f'/api/intelligence/ia/{rec_id}/decision/', {'status': 'validee', 'note': 'OK pour lundi'})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()['decided_by'], 'gestion')

        # Analyse à la demande : quota par jour
        with mock.patch.object(ai_analyst, 'execute_in_background'):
            self.assertEqual(manager.post('/api/intelligence/ia/analyser/', {}).status_code, 202)
            AiRun.objects.filter(status='en_cours').update(status='ok')
            self.assertEqual(manager.post('/api/intelligence/ia/analyser/', {}).status_code, 202)
            AiRun.objects.filter(status='en_cours').update(status='ok')
            self.assertEqual(manager.post('/api/intelligence/ia/analyser/', {}).status_code, 400)

        team = self.api(self.team).get('/api/intelligence/ia/').json()
        self.assertEqual(team['scopes'][0]['label'], 'Toute la plateforme')
