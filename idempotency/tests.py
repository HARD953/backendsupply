"""Envois rejoués par les applis hors ligne. Lancer : python manage.py test idempotency"""
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from api.models import UserProfile
from lanfia.models import Visit
from lanfia.tests import make_pos
from lanfia.views.graph import VisitViewSet

from .models import IdempotentRequest

VISIT = {'purpose': 'verification', 'outlet_status': 'ouvert', 'latitude': 5.36001, 'longitude': -3.97001}


class IdempotencyTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.agent = User.objects.create_user('agent_i', password='x')
        profile = UserProfile.objects.create(user=cls.agent, establishment_name='A', establishment_address='A',
                                             establishment_type='x')
        cls.other = User.objects.create_user('other_i', password='x')
        other_profile = UserProfile.objects.create(user=cls.other, establishment_name='O', establishment_address='A',
                                                   establishment_type='x')
        cls.pos = make_pos(cls.agent, 'Boutique Idem')
        profile.points_of_sale.add(cls.pos)
        other_profile.points_of_sale.add(cls.pos)

    def client_for(self, user, key=None):
        # En-tête JWT réel : le middleware identifie l'utilisateur avant l'authentification DRF.
        client = APIClient(raise_request_exception=False)
        headers = {'HTTP_AUTHORIZATION': f'Bearer {RefreshToken.for_user(user).access_token}'}
        if key:
            headers['HTTP_IDEMPOTENCY_KEY'] = key
        client.credentials(**headers)
        return client

    def post_visit(self, user, key, **extra):
        return self.client_for(user, key).post('/api/visits/', {'point_of_sale': self.pos.id, **VISIT, **extra},
                                               format='json')

    def test_same_key_creates_once_and_replays_response(self):
        first = self.post_visit(self.agent, 'visite-1')
        self.assertEqual(first.status_code, 201, first.content)
        second = self.post_visit(self.agent, 'visite-1')
        self.assertEqual(second.status_code, 201)
        self.assertEqual(second['Idempotent-Replayed'], 'true')
        self.assertEqual(second.json()['id'], first.json()['id'])
        self.assertEqual(Visit.objects.count(), 1)

    def test_without_key_each_request_creates(self):
        self.post_visit(self.agent, None)
        self.post_visit(self.agent, None)
        self.assertEqual(Visit.objects.count(), 2)
        self.assertFalse(IdempotentRequest.objects.exists())

    def test_different_keys_create_distinct_objects(self):
        self.post_visit(self.agent, 'visite-a')
        self.post_visit(self.agent, 'visite-b')
        self.assertEqual(Visit.objects.count(), 2)

    def test_key_is_scoped_to_the_user(self):
        self.post_visit(self.agent, 'meme-cle')
        response = self.post_visit(self.other, 'meme-cle')
        self.assertEqual(response.status_code, 201)
        self.assertNotIn('Idempotent-Replayed', response)
        self.assertEqual(Visit.objects.count(), 2)

    def test_validation_error_is_not_remembered(self):
        refused = self.post_visit(self.agent, 'visite-x', outlet_status='inconnu')
        self.assertEqual(refused.status_code, 400)
        self.assertFalse(IdempotentRequest.objects.exists())
        accepted = self.post_visit(self.agent, 'visite-x')
        self.assertEqual(accepted.status_code, 201)
        self.assertEqual(Visit.objects.count(), 1)

    def test_server_error_rolls_back_so_retry_succeeds(self):
        original = VisitViewSet.perform_create

        def crash_after_save(view, serializer):
            original(view, serializer)
            raise RuntimeError('panne simulée')

        with mock.patch.object(VisitViewSet, 'perform_create', crash_after_save):
            failed = self.post_visit(self.agent, 'visite-panne')
        self.assertEqual(failed.status_code, 500)
        self.assertEqual(Visit.objects.count(), 0)  # rien n'est resté à moitié enregistré
        retried = self.post_visit(self.agent, 'visite-panne')
        self.assertEqual(retried.status_code, 201)
        self.assertEqual(Visit.objects.count(), 1)

    def test_key_reused_on_another_route_is_refused(self):
        self.post_visit(self.agent, 'cle-unique')
        response = self.client_for(self.agent, 'cle-unique').post(
            f'/api/merchants/{self.pos.merchant_id}/consent/', {'granted': True}, format='json')
        self.assertEqual(response.status_code, 422)

    def test_unauthenticated_request_is_not_recorded(self):
        client = APIClient()
        client.credentials(HTTP_IDEMPOTENCY_KEY='anonyme')
        response = client.post('/api/visits/', {'point_of_sale': self.pos.id, **VISIT}, format='json')
        self.assertEqual(response.status_code, 401)
        self.assertFalse(IdempotentRequest.objects.exists())

    def test_too_long_key_is_refused(self):
        response = self.post_visit(self.agent, 'x' * 101)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(Visit.objects.count(), 0)
