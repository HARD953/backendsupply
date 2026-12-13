"""
Synchronisation de l'app Terrain après une coupure : un envoi rejoué avec la même clé d'idempotence
(réponse perdue, nouvel essai au retour du réseau) n'est exécuté qu'une fois.
"""
from datetime import date

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from rest_framework.test import APIClient

from api.models import Campaign, Mission, MissionEvent, PointOfSale, PointOfSalePhoto


class OfflineReplayTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.supervisor = User.objects.create_superuser('sup', password='x')
        cls.pos = PointOfSale.objects.create(
            user=cls.supervisor, name='Boutique', owner='O', phone='0700000000', address='A', district='ABIDJAN',
            region='ABIDJAN', commune='COCODY', type='boutique', nature='pdv', registration_date=date.today())
        campaign = Campaign.objects.create(client_name='Client', name='Campagne', start_date=date.today(),
                                           end_date=date.today(), checklist=[], min_photos=0)
        agent = User.objects.create_user('agent', password='x')
        cls.mission = Mission.objects.create(campaign=campaign, point_of_sale=cls.pos, agent=agent, status='soumise')

    def api(self):
        # Vrai jeton JWT, comme l'app : la mémoire des envois est rattachée au compte du jeton
        client = APIClient(HTTP_X_CLIENT_APP='terrain')
        token = client.post('/api/token/', {'username': 'sup', 'password': 'x'}, format='json').json()['access']
        client.credentials(HTTP_AUTHORIZATION=f'Bearer {token}')
        return client

    def test_supervisor_decision_replayed_once(self):
        client, url = self.api(), f'/api/activations/missions/{self.mission.id}/reject/'
        first = client.post(url, {'reason': 'Photo floue'}, format='json', HTTP_IDEMPOTENCY_KEY='job-123')
        again = client.post(url, {'reason': 'Photo floue'}, format='json', HTTP_IDEMPOTENCY_KEY='job-123')
        self.assertEqual((first.status_code, again.status_code), (200, 200))
        self.assertEqual(MissionEvent.objects.filter(mission=self.mission, type='mission_rejetee').count(), 1)

    def test_photo_deletion_replayed_once(self):
        photo = PointOfSalePhoto.objects.create(point_of_sale=self.pos, type='facade',
                                                image=SimpleUploadedFile('f.jpg', b'x', content_type='image/jpeg'))
        url = f'/api/points-of-vente/{self.pos.id}/photos/{photo.id}/'
        first = self.api().delete(url, HTTP_IDEMPOTENCY_KEY='job-456')
        again = self.api().delete(url, HTTP_IDEMPOTENCY_KEY='job-456')
        self.assertIn(first.status_code, (200, 204))
        self.assertEqual(again.status_code, first.status_code)
        self.assertFalse(PointOfSalePhoto.objects.filter(pk=photo.pk).exists())
