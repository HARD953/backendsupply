"""
Tests de non-régression : sécurité de l'API, périmètre des données, routes sans erreur 500.
Lancer : python manage.py test api
"""
from datetime import date

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import URLPattern, URLResolver, get_resolver
from rest_framework.test import APIClient

from .models import Notification, PointOfSale, Role, UserProfile


def make_pos(user, name, commune="COCODY", nature="pdv"):
    return PointOfSale.objects.create(
        user=user, name=name, owner="Propriétaire", address="Adresse", district="ABIDJAN",
        region="ABIDJAN", commune=commune, type="boutique", nature=nature,
        registration_date=date.today(), latitude=5.36, longitude=-3.97,
    )


def make_profile(user, role=None):
    return UserProfile.objects.create(
        user=user, role=role, establishment_name="Établissement",
        establishment_address="Abidjan", establishment_type="boutique",
    )


class ApiTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.super_role = Role.objects.create(
            name="SuperU", **{name: True for name in Role.MENU_PERMISSIONS}
        )
        cls.limited_role = Role.objects.create(name="Commercial", tableau=True, distributeurs=True)

        cls.admin = User.objects.create_user("admin_test", password="x")
        make_profile(cls.admin, cls.super_role)

        cls.alice = User.objects.create_user("alice", password="x")
        cls.alice_profile = make_profile(cls.alice, cls.limited_role)
        cls.bob = User.objects.create_user("bob", password="x")
        cls.bob_profile = make_profile(cls.bob, cls.limited_role)

        cls.pos_alice = make_pos(cls.alice, "Boutique Alice")
        cls.pos_bob = make_pos(cls.bob, "Boutique Bob")
        cls.alice_profile.points_of_sale.add(cls.pos_alice)
        cls.bob_profile.points_of_sale.add(cls.pos_bob)

    def client_for(self, user=None):
        client = APIClient()
        if user:
            client.force_authenticate(user)
        return client


class AnonymousAccessTests(ApiTestCase):
    def test_anonymous_cannot_read_business_data(self):
        anon = self.client_for()
        for url in ["/api/points-vente/", "/api/points-of-vente/", f"/api/points-vente/{self.pos_alice.id}/",
                    "/api/products/", "/api/roles/", "/api/statistics/dashboard_summary/",
                    "/api/mobile-vendors/", "/api/notifications/"]:
            self.assertEqual(anon.get(url).status_code, 401, url)

    def test_login_returns_tokens(self):
        response = self.client_for().post("/api/token/", {"username": "alice", "password": "x"}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertIn("access", response.data)


class PointOfSaleScopeTests(ApiTestCase):
    def test_user_only_lists_own_points_of_sale(self):
        for url in ["/api/points-vente/", "/api/points-of-vente/"]:
            data = self.client_for(self.alice).get(url).data
            rows = data["results"] if isinstance(data, dict) and "results" in data else data
            names = {row["name"] for row in rows}
            self.assertIn("Boutique Alice", names, url)
            self.assertNotIn("Boutique Bob", names, url)

    def test_user_cannot_read_update_or_delete_others_point_of_sale(self):
        alice = self.client_for(self.alice)
        url = f"/api/points-vente/{self.pos_bob.id}/"
        self.assertEqual(alice.get(url).status_code, 404)
        self.assertEqual(alice.patch(url, {"name": "Piraté"}, format="json").status_code, 404)
        self.assertEqual(alice.delete(url).status_code, 404)
        self.assertTrue(PointOfSale.objects.filter(pk=self.pos_bob.pk, name="Boutique Bob").exists())

    def test_super_user_sees_all_points_of_sale(self):
        data = self.client_for(self.admin).get("/api/points-vente/").data
        rows = data["results"] if isinstance(data, dict) and "results" in data else data
        self.assertEqual({row["name"] for row in rows}, {"Boutique Alice", "Boutique Bob"})

    def test_portfolio_points_of_sale_are_visible(self):
        from .models import PortefeuillePOS

        portfolio = PortefeuillePOS.objects.create(name="Zone Nord")
        shared = make_pos(self.bob, "Boutique Portefeuille")
        portfolio.points_of_sale.add(shared)
        self.alice_profile.portefeuille = portfolio
        self.alice_profile.save()
        self.assertEqual(
            self.client_for(self.alice).get(f"/api/points-vente/{shared.id}/").status_code, 200
        )


class NotificationTests(ApiTestCase):
    def test_notifications_are_private_and_can_be_marked_read(self):
        Notification.objects.create(user=self.alice, type="stock_alert", message="Pour Alice")
        bob_note = Notification.objects.create(user=self.bob, type="stock_alert", message="Pour Bob")

        alice = self.client_for(self.alice)
        messages = [n["message"] for n in alice.get("/api/notifications/").data]
        self.assertEqual(messages, ["Pour Alice"])
        self.assertEqual(alice.get(f"/api/notifications/{bob_note.id}/").status_code, 404)

        self.assertEqual(alice.post("/api/notifications/mark-all-read/").data["updated"], 1)
        self.assertFalse(Notification.objects.get(pk=bob_note.pk).is_read)


class CurrentUserTests(ApiTestCase):
    def test_me_exposes_menu_permissions(self):
        role = self.client_for(self.alice).get("/api/me/").data["profile"]["role"]
        for name in Role.MENU_PERMISSIONS:
            self.assertIn(name, role)
        self.assertTrue(role["tableau"])
        self.assertFalse(role["paiements"])

    def test_dashboard_works_without_point_of_sale(self):
        carol = User.objects.create_user("carol", password="x")
        make_profile(carol)
        self.assertEqual(self.client_for(carol).get("/api/dashboard/").status_code, 200)


class NoServerErrorTests(ApiTestCase):
    """Chaque route GET sans paramètre doit répondre sans erreur 500, pour un admin comme pour un utilisateur simple."""

    def collect_urls(self, patterns, prefix=""):
        for pattern in patterns:
            if isinstance(pattern, URLResolver):
                yield from self.collect_urls(pattern.url_patterns, prefix + str(pattern.pattern))
            elif isinstance(pattern, URLPattern):
                yield prefix + str(pattern.pattern)

    def test_get_routes_never_crash(self):
        urls = sorted({
            "/" + url.replace("^", "").replace("$", "")
            for url in self.collect_urls(get_resolver().url_patterns)
            if url.startswith("api/") and "<" not in url and "(?P" not in url and "\\." not in url
        })
        self.assertGreater(len(urls), 40)
        for user in (self.admin, self.alice):
            client = self.client_for(user)
            for url in urls:
                with self.subTest(user=user.username, url=url):
                    self.assertLess(client.get(url).status_code, 500)


def png_file(name="preuve.png"):
    import io

    from django.core.files.uploadedfile import SimpleUploadedFile
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (2, 2)).save(buf, "PNG")
    return SimpleUploadedFile(name, buf.getvalue(), content_type="image/png")


class FieldTeamTestCase(ApiTestCase):
    """Commerciaux terrain (alice, bob) et superviseur (rôle avec le droit « commerciaux »)."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from .models import Campaign, MobileVendor, Mission

        cls.supervisor_role = Role.objects.create(name="Superviseur", commerciaux=True)
        cls.supervisor = User.objects.create_user("superviseur", password="x")
        make_profile(cls.supervisor, cls.supervisor_role)

        cls.vendor_alice = MobileVendor.objects.create(
            user=cls.alice, point_of_sale=cls.pos_alice, first_name="Alice", last_name="A",
            phone="0700000001", zones=["COCODY"], is_approved=True,
        )
        cls.vendor_bob = MobileVendor.objects.create(
            user=cls.bob, point_of_sale=cls.pos_bob, first_name="Bob", last_name="B",
            phone="0700000002", zones=["ABOBO"], is_approved=True,
        )

        cls.campaign = Campaign.objects.create(
            client_name="Client", name="Campagne", start_date=date.today(), end_date=date.today(),
            checklist=[], min_photos=0,
        )
        cls.mission_alice = Mission.objects.create(campaign=cls.campaign, point_of_sale=cls.pos_alice, agent=cls.alice)
        cls.mission_bob = Mission.objects.create(campaign=cls.campaign, point_of_sale=cls.pos_bob, agent=cls.bob)
        cls.mission_supervisor = Mission.objects.create(
            campaign=cls.campaign, point_of_sale=make_pos(cls.supervisor, "Boutique Superviseur"),
            agent=cls.supervisor, status="soumise",
        )

    def client_for(self, user=None):
        # Commerciaux et superviseur travaillent dans l'app Terrain
        client = APIClient(HTTP_X_CLIENT_APP="terrain")
        if user:
            client.force_authenticate(user)
        return client

    def ids(self, response):
        data = response.data
        rows = data["results"] if isinstance(data, dict) and "results" in data else data
        return {row["id"] for row in rows}


class MissionPermissionTests(FieldTeamTestCase):
    def test_agent_only_lists_own_missions(self):
        self.assertEqual(self.ids(self.client_for(self.alice).get("/api/activations/missions/")),
                         {self.mission_alice.id})
        bob_url = f"/api/activations/missions/{self.mission_bob.id}/"
        self.assertEqual(self.client_for(self.alice).get(bob_url).status_code, 404)

    def test_supervisor_lists_all_missions(self):
        self.assertEqual(
            self.ids(self.client_for(self.supervisor).get("/api/activations/missions/")),
            {self.mission_alice.id, self.mission_bob.id, self.mission_supervisor.id},
        )

    def test_agent_cannot_start_or_submit_others_mission(self):
        for user in (self.alice, self.supervisor):
            for action in ("start", "submit"):
                response = self.client_for(user).post(f"/api/activations/missions/{self.mission_bob.id}/{action}/")
                self.assertIn(response.status_code, (403, 404), (user.username, action))
        self.mission_bob.refresh_from_db()
        self.assertEqual(self.mission_bob.status, "a_faire")

    def test_agent_runs_own_mission_and_supervisor_validates(self):
        alice = self.client_for(self.alice)
        url = f"/api/activations/missions/{self.mission_alice.id}"
        self.assertEqual(alice.post(f"{url}/start/").status_code, 200)
        self.assertEqual(alice.post(f"{url}/submit/", {"checklist_result": {}}, format="json").status_code, 200)
        self.assertEqual(alice.post(f"{url}/validate/").status_code, 403)
        self.assertEqual(self.client_for(self.supervisor).post(f"{url}/validate/").status_code, 200)
        self.mission_alice.refresh_from_db()
        self.assertEqual(self.mission_alice.status, "validee")

    def test_agent_cannot_review_assign_or_edit(self):
        alice = self.client_for(self.alice)
        url = f"/api/activations/missions/{self.mission_alice.id}"
        self.assertEqual(alice.post(f"{url}/reject/", {"reason": "x"}, format="json").status_code, 403)
        self.assertEqual(alice.post(f"{url}/assign/", {"agent_id": self.bob.id}, format="json").status_code, 403)
        self.assertEqual(alice.patch(f"{url}/", {"status": "validee"}, format="json").status_code, 403)
        self.mission_alice.refresh_from_db()
        self.assertEqual((self.mission_alice.status, self.mission_alice.agent_id), ("a_faire", self.alice.id))

    def test_supervisor_cannot_review_own_mission(self):
        url = f"/api/activations/missions/{self.mission_supervisor.id}"
        supervisor = self.client_for(self.supervisor)
        self.assertEqual(supervisor.post(f"{url}/validate/").status_code, 403)
        self.assertEqual(supervisor.post(f"{url}/reject/", {"reason": "x"}, format="json").status_code, 403)
        # Un SuperU peut la contrôler
        self.assertEqual(self.client_for(self.admin).post(f"{url}/validate/").status_code, 200)

    def test_supervisor_can_assign(self):
        url = f"/api/activations/missions/{self.mission_bob.id}/assign/"
        self.assertEqual(self.client_for(self.supervisor).post(url, {"agent_id": self.alice.id}, format="json").status_code, 200)
        self.mission_bob.refresh_from_db()
        self.assertEqual(self.mission_bob.agent_id, self.alice.id)


class ProofPermissionTests(FieldTeamTestCase):
    def post_proof(self, user, mission):
        return self.client_for(user).post("/api/activations/proofs/", {
            "mission": mission.id, "type": "apres", "latitude": "5.36", "longitude": "-3.97", "image": png_file(),
        }, format="multipart")

    def test_proofs_only_on_own_started_mission(self):
        import tempfile

        from django.test import override_settings

        with tempfile.TemporaryDirectory() as media, override_settings(MEDIA_ROOT=media):
            self.assertEqual(self.post_proof(self.alice, self.mission_alice).status_code, 400)  # pas démarrée
            self.mission_alice.status = self.mission_bob.status = "en_cours"
            self.mission_alice.save()
            self.mission_bob.save()
            self.assertEqual(self.post_proof(self.alice, self.mission_bob).status_code, 403)
            self.assertEqual(self.post_proof(self.supervisor, self.mission_bob).status_code, 403)
            self.assertEqual(self.post_proof(self.alice, self.mission_alice).status_code, 201)
            self.assertEqual(self.post_proof(self.bob, self.mission_bob).status_code, 201)

            alice_proofs = self.client_for(self.alice).get("/api/activations/proofs/").data
            self.assertEqual({p["mission"] for p in alice_proofs}, {self.mission_alice.id})
            all_proofs = self.client_for(self.supervisor).get("/api/activations/proofs/").data
            self.assertEqual(len(all_proofs), 2)


class PurchaseAndSaleScopeTests(FieldTeamTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from .models import Category, Product, ProductVariant, Purchase, Sale, SalePOS, VendorActivity

        product = Product.objects.create(
            sku="T-EAU", name="Eau", category=Category.objects.create(name="Boissons"), point_of_sale=cls.pos_alice,
        )
        cls.variant = ProductVariant.objects.create(product=product, current_stock=100, min_stock=1, max_stock=1000, price=300)
        cls.activity_alice, activity_bob = (
            VendorActivity.objects.create(vendor=v, activity_type="stock_replenishment",
                                          quantity_assignes=50, quantity_restante=50, status="comptabilise")
            for v in (cls.vendor_alice, cls.vendor_bob)
        )
        cls.purchase_alice = Purchase.objects.create(vendor=cls.vendor_alice, first_name="Client", last_name="A",
                                                     zone="COCODY", amount=1000, phone="0101")
        cls.purchase_bob = Purchase.objects.create(vendor=cls.vendor_bob, first_name="Client", last_name="B",
                                                   zone="ABOBO", amount=1000, phone="0102")
        cls.sale_alice = Sale.objects.create(product_variant=cls.variant, customer=cls.purchase_alice, quantity=1,
                                             total_amount=300, vendor=cls.vendor_alice, vendor_activity=cls.activity_alice)
        cls.sale_bob = Sale.objects.create(product_variant=cls.variant, customer=cls.purchase_bob, quantity=1,
                                           total_amount=300, vendor=cls.vendor_bob, vendor_activity=activity_bob)
        cls.salepos_alice = SalePOS.objects.create(product_variant=cls.variant, customer=cls.pos_alice, quantity=1,
                                                   total_amount=300, vendor=cls.vendor_alice, vendor_activity=cls.activity_alice)
        cls.salepos_bob = SalePOS.objects.create(product_variant=cls.variant, customer=cls.pos_bob, quantity=1,
                                                 total_amount=300, vendor=cls.vendor_bob, vendor_activity=activity_bob)

    def test_vendor_only_sees_own_purchases_and_sales(self):
        alice = self.client_for(self.alice)
        cases = [("/api/purchases/", self.purchase_alice, self.purchase_bob),
                 ("/api/sales/", self.sale_alice, self.sale_bob),
                 ("/api/salespos/", self.salepos_alice, self.salepos_bob)]
        for url, own, other in cases:
            with self.subTest(url=url):
                self.assertEqual(self.ids(alice.get(url)), {own.id})
                self.assertEqual(alice.get(f"{url}{other.id}/").status_code, 404)
                self.assertEqual(self.ids(self.client_for(self.admin).get(url)), {own.id, other.id})

    def test_salespos_rejects_point_of_sale_outside_scope(self):
        outside = make_pos(self.bob, "Boutique Abobo", commune="ABOBO")
        alice = self.client_for(self.alice)
        payload = {"product_variant": self.variant.id, "quantity": 1, "total_amount": "300",
                   "vendor_activity": self.activity_alice.id}
        self.assertEqual(alice.post("/api/salespos/", {**payload, "customer": outside.id}, format="json").status_code, 403)
        self.assertEqual(alice.post("/api/salespos/", {**payload, "customer": self.pos_alice.id}, format="json").status_code, 201)


class ProductionAccessTests(TestCase):
    """Données sensibles : un compte boutique ne voit que son périmètre (contrôles avant mise en production)."""

    @classmethod
    def setUpTestData(cls):
        from datetime import date as _date
        from django.utils import timezone
        from .models import MobileVendor, Purchase
        role = Role.objects.create(name='SuperU', **{n: True for n in Role.MENU_PERMISSIONS})
        cls.admin = User.objects.create_user('admin_p', password='x')
        UserProfile.objects.create(user=cls.admin, role=role, establishment_name='L', establishment_address='A',
                                   establishment_type='x')
        cls.shop_user = User.objects.create_user('boutique_p', password='x')
        shop_profile = UserProfile.objects.create(user=cls.shop_user, establishment_name='B', establishment_address='A',
                                                  establishment_type='x')
        kw = dict(owner='O', phone='0100000000', address='A', district='ABIDJAN', region='ABIDJAN', commune='COCODY',
                  quartier='Q', type='boutique', registration_date=_date.today(), nature='pdv')
        cls.own = PointOfSale.objects.create(user=cls.admin, name='Ma boutique', **kw)
        cls.other = PointOfSale.objects.create(user=cls.admin, name='Autre boutique', **kw)
        shop_profile.points_of_sale.add(cls.own)
        vendor_user = User.objects.create_user('vendeur_p', password='x')
        cls.vendor = MobileVendor.objects.create(user=vendor_user, point_of_sale=cls.other, first_name='Ali',
                                                 last_name='K', phone='0700000001', zones=['COCODY'])
        Purchase.objects.create(vendor=cls.vendor, first_name='Client', last_name='Secret', zone='Z', amount=1000,
                                purchase_date=timezone.now(), base='B', pushcard_type='standard', phone='0700000002')

    def api(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client

    def ids(self, response):
        if response.status_code == 403:  # compte boutique : pas d'accès au module, donc aucune donnée
            return set()
        data = response.json()
        rows = data['results'] if isinstance(data, dict) and 'results' in data else data
        return {row['id'] for row in rows}

    def test_shop_sees_only_its_point_of_sale_sales(self):
        # Un compte boutique (sans droit de menu) n'a pas accès au reporting du dashboard.
        self.assertEqual(self.api(self.shop_user).get('/api/purchasedatapos/').status_code, 403)
        role = Role.objects.create(name='Gérant', analytique=True)
        UserProfile.objects.filter(user=self.shop_user).update(role=role)
        manager = User.objects.get(pk=self.shop_user.pk)
        # Ancien reporting (plus utilisé par aucun écran) : fermé aux rôles du dashboard, ouvert à l'équipe LanfiaLink
        self.assertEqual(self.api(manager).get('/api/purchasedatapos/').status_code, 403)
        self.assertEqual(len(self.ids(self.api(self.admin).get('/api/purchasedatapos/'))), 2)

    def test_shop_cannot_see_prospects_or_vendors(self):
        self.assertEqual(self.ids(self.api(self.shop_user).get('/api/purchasedata/')), set())
        self.assertEqual(self.ids(self.api(self.shop_user).get('/api/mobile-vendors/')), set())

    def test_reporting_endpoints_are_read_only(self):
        r = self.api(self.admin).patch(f'/api/purchasedatapos/{self.own.id}/', {'name': 'Piraté'}, format='json')
        self.assertEqual(r.status_code, 405)

    def test_only_supervisors_manage_vendors(self):
        r = self.api(self.shop_user).delete(f'/api/mobile-vendors/{self.vendor.id}/')
        self.assertIn(r.status_code, (403, 404))
        self.assertTrue(type(self.vendor).objects.filter(pk=self.vendor.pk).exists())
