"""Tests du service d'audit terrain récurrent (dossier FMCG oct. 2026)."""
from datetime import date, timedelta

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from api.models import PointOfSale, Role, UserProfile

from .models import AuditPlan, AvailabilityCheck, Brand, Client, EquipmentCheck, TrackedProduct, Visit
from .services import audit


def make_pos(user, name, lat, lng):
    return PointOfSale.objects.create(
        user=user, name=name, owner='Gérant', phone='0700000000', address='A', district='ABIDJAN', region='ABIDJAN',
        commune='YOPOUGON', quartier='Selmer', type='boutique', nature='pdv', registration_date=date.today(),
        latitude=lat, longitude=lng)


class AuditTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        role = Role.objects.create(name='SuperU', **{n: True for n in Role.MENU_PERMISSIONS})
        cls.admin = User.objects.create_user('admin_a', password='x')
        UserProfile.objects.create(user=cls.admin, role=role, establishment_name='L', establishment_address='A',
                                   establishment_type='x')
        cls.agent = User.objects.create_user('auditeur', password='x')
        profile = UserProfile.objects.create(user=cls.agent, establishment_name='A', establishment_address='A',
                                             establishment_type='x')
        cls.p1 = make_pos(cls.admin, 'Boutique 1', 5.3400, -4.0700)
        cls.p2 = make_pos(cls.admin, 'Boutique 2', 5.3410, -4.0710)
        cls.p3 = make_pos(cls.admin, 'Boutique 3', 5.3420, -4.0720)
        profile.points_of_sale.add(cls.p1, cls.p2, cls.p3)
        client = Client.objects.create(name='Eaux Test')
        brand = Brand.objects.create(name='Eau Test', client=client, category='eau')
        rival = Brand.objects.create(name='Rivale', category='eau', is_competitor=True)
        cls.sku = TrackedProduct.objects.create(brand=brand, name='Eau', format='1,5 L', reference_price=500)
        cls.rival_sku = TrackedProduct.objects.create(brand=rival, name='Eau', format='1,5 L', reference_price=450)
        cls.plan = AuditPlan.objects.create(client=client, name='Baromètre Yopougon', formula='barometre',
                                            status='actif', visits_per_month=1, cost_per_visit=2000)
        cls.plan.panel.add(cls.p1, cls.p2, cls.p3)
        cls.plan.products.add(cls.sku, cls.rival_sku)
        cls.plan.auditors.add(cls.agent)

    def api(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client

    def visit(self, pos, lat, lng, at=None, photo=True):
        return Visit.objects.create(point_of_sale=pos, agent=self.agent, latitude=lat, longitude=lng,
                                    visited_at=at or timezone.now(), photo='visits/facade.jpg' if photo else None)

    def test_strict_30m_geofence_and_flags(self):
        near = self.visit(self.p1, 5.34010, -4.07000)          # ~11 m
        far = self.visit(self.p2, 5.34150, -4.07100)           # ~55 m : hors des 30 m
        near.refresh_from_db(); far.refresh_from_db()
        self.assertTrue(near.within_geofence)
        self.assertEqual(near.review_status, 'valide')
        self.assertIn('hors_perimetre', far.flags)
        self.assertEqual(far.review_status, 'a_verifier')

    def test_impossible_travel_is_flagged(self):
        t0 = timezone.now() - timedelta(minutes=10)
        self.visit(self.p1, 5.3400, -4.0700, at=t0)
        jump = Visit.objects.create(point_of_sale=self.p3, agent=self.agent, latitude=5.60, longitude=-4.07,
                                    visited_at=t0 + timedelta(minutes=5), photo='visits/f.jpg')
        jump.refresh_from_db()
        self.assertIn('deplacement_incoherent', jump.flags)

    def test_missing_facade_photo_is_flagged(self):
        v = self.visit(self.p1, 5.3400, -4.0700, photo=False)
        v.refresh_from_db()
        self.assertIn('photo_facade_manquante', v.flags)

    def test_kpis_dn_oos_and_price_drift(self):
        v1, v2, v3 = (self.visit(p, p.latitude, p.longitude) for p in (self.p1, self.p2, self.p3))
        AvailabilityCheck.objects.create(point_of_sale=self.p1, product=self.sku, visit=v1, status='disponible', price_observed=600)
        AvailabilityCheck.objects.create(point_of_sale=self.p2, product=self.sku, visit=v2, status='rupture')
        AvailabilityCheck.objects.create(point_of_sale=self.p3, product=self.sku, visit=v3, status='non_reference')
        rows = list(AvailabilityCheck.objects.select_related('product'))
        k = audit.kpis(rows)
        self.assertEqual(k['numeric_distribution'], 33.3)      # 1 PDV avec stock / 3 audités
        self.assertEqual(k['oos_rate'], 50.0)                  # 1 rupture / 2 distributeurs habituels
        self.assertEqual(k['price_drift'], 20.0)               # 600 vs PVC 500

    def test_rejected_visit_is_excluded_from_reports(self):
        v = self.visit(self.p1, 5.34, -4.07)
        AvailabilityCheck.objects.create(point_of_sale=self.p1, product=self.sku, visit=v, status='disponible')
        admin = self.api(self.admin)
        self.assertEqual(admin.post(f'/api/audit/review/{v.id}/', {'decision': 'rejete', 'note': 'photo floue'},
                                    format='json').status_code, 200)
        report = admin.get(f'/api/audit/plans/{self.plan.id}/report/').data
        self.assertEqual(report['kpis']['audited'], 0)
        self.assertEqual(report['quality']['rejected'], 1)

    def test_agent_cannot_review_but_can_send_equipment(self):
        agent = self.api(self.agent)
        v = self.visit(self.p1, 5.34, -4.07)
        self.assertEqual(agent.get('/api/audit/review/').status_code, 403)
        r = agent.post('/api/audit/equipment/', [{'visit': v.id, 'point_of_sale': self.p1.id, 'kind': 'frigo',
                                                  'state': 'fonctionnel', 'temperature_c': '4.5', 'foreign_products': True}],
                       format='json')
        self.assertEqual(r.status_code, 201, r.data)
        self.assertFalse(EquipmentCheck.objects.get().compliant)   # frigo détourné

    def test_field_config_exposes_protocol(self):
        data = self.api(self.agent).get('/api/audit/field-config/').data
        self.assertEqual(data['geofence_m'], 30)
        self.assertEqual({p['id'] for p in data['products']}, {self.sku.id, self.rival_sku.id})
        self.assertEqual(data['plans'][0]['id'], self.plan.id)

    def test_plan_progress_routes_and_budget(self):
        admin = self.api(self.admin)
        self.visit(self.p1, 5.34, -4.07)
        progress = admin.get(f'/api/audit/plans/{self.plan.id}/progress/').data
        self.assertEqual((progress['expected_visits'], progress['completed_visits']), (3, 1))
        self.assertEqual(float(progress['monthly_budget']), 6000.0)
        routes = admin.post(f'/api/audit/plans/{self.plan.id}/generate-routes/', {}, format='json').data
        self.assertEqual(sum(len(r['stops']) for r in routes), 2)  # les 2 boutiques restantes
        self.assertEqual(routes[0]['agent'], self.agent.id)
        self.assertEqual(len(admin.get('/api/audit/plans/formulas/').data), 4)

    def test_panel_from_criteria(self):
        admin = self.api(self.admin)
        r = admin.post(f'/api/audit/plans/{self.plan.id}/panel/', {'criteria': {'communes': ['YOPOUGON']}}, format='json')
        self.assertEqual(r.data['panel_size'], 3)

    def test_closing_only_by_visit_author(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from io import BytesIO
        from PIL import Image
        buf = BytesIO()
        Image.new('RGB', (10, 10)).save(buf, 'JPEG')
        v = self.visit(self.p1, 5.34, -4.07)
        photo = SimpleUploadedFile('rayon.jpg', buf.getvalue(), content_type='image/jpeg')
        r = self.api(self.agent).post(f'/api/visits/{v.id}/closing/', {'closing_photo': photo, 'shelf_share': 25},
                                      format='multipart')
        self.assertEqual(r.status_code, 200, r.data)
        v.refresh_from_db()
        self.assertEqual(v.shelf_share, 25)
        self.assertTrue(v.closing_photo)
        self.assertEqual(self.api(self.admin).post(f'/api/visits/{v.id}/closing/', {'shelf_share': 10}).status_code, 403)
