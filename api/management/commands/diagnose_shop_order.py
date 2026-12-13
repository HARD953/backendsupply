"""
Rejoue une commande de boutique comme l'appli Commerce (POST /api/boutique/orders/) et affiche l'erreur complète.
Rien n'est enregistré : tout se passe dans une transaction annulée.

Usage : python manage.py diagnose_shop_order <nom_utilisateur_boutique> [--supplier ID] [--variant ID]
"""
import json
import traceback
import uuid

from django.conf import settings
from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.test import Client
from rest_framework_simplejwt.tokens import RefreshToken


class Command(BaseCommand):
    help = "Rejoue une commande de boutique (sans rien enregistrer) et affiche l'erreur éventuelle."

    def add_arguments(self, parser):
        parser.add_argument("username")
        parser.add_argument("--supplier", type=int)
        parser.add_argument("--variant", type=int)

    def handle(self, *args, **o):
        user = User.objects.filter(username=o["username"]).first()
        if not user:
            raise CommandError(f"Compte {o['username']} introuvable")
        host = next((h for h in settings.ALLOWED_HOSTS if h and h != "*" and not h.startswith(".")), "localhost")
        client = Client(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(user).access_token}",
                        HTTP_X_CLIENT_APP="commerce", HTTP_HOST=host)

        def call(method, path, **kw):
            try:
                r = getattr(client, method)(path, secure=True, **kw)  # HTTPS, sinon redirection 301 en production
            except Exception:
                self.stdout.write(self.style.ERROR(f"{method.upper()} {path} : le serveur plante\n"))
                self.stdout.write(traceback.format_exc())
                raise SystemExit(1)
            self.stdout.write(f"{method.upper()} {path} → {r.status_code}")
            if r.status_code >= 300:
                self.stdout.write(r.content.decode(errors="replace")[:1500])
                raise SystemExit(1)
            return json.loads(r.content or b"null")

        with transaction.atomic():
            call("get", "/api/boutique/me/")
            suppliers = call("get", "/api/boutique/suppliers/")
            supplier = o["supplier"] or (suppliers[0]["id"] if suppliers else None)
            if not supplier:
                raise CommandError("Aucun distributeur proposé à cette boutique")
            catalog = call("get", f"/api/boutique/catalog/?supplier={supplier}")
            variant = o["variant"] or (catalog[0]["id"] if catalog else None)
            if not variant:
                raise CommandError(f"Catalogue vide chez le distributeur {supplier}")
            order = call("post", "/api/boutique/orders/", content_type="application/json",
                         HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                         data=json.dumps({"supplier": supplier, "items": [{"variant": variant, "quantity": 1}], "notes": "diagnostic"}))
            self.stdout.write(self.style.SUCCESS(f"Commande acceptée (n° {order.get('id')}) — annulée, rien n'est enregistré."))
            transaction.set_rollback(True)
