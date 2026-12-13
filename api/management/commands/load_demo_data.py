"""
Charge les données de démonstration (demo_data.json, produit par dumpdata) dans une base qui contient déjà
des données réelles, SANS les mélanger ni les écraser :

  - nouveaux identifiants partout (les anciens id du fichier sont remappés) : aucune ligne existante n'est modifiée ;
  - tout est marqué : points de vente « [DÉMO] … », établissements « … (démo) », comptes « demo_… » ;
  - les comptes de démo reçoivent de nouveaux mots de passe, écrits dans un fichier (chmod 600), jamais à l'écran ;
    aucun n'est superutilisateur ni staff ;
  - les référentiels communs sont réutilisés s'ils existent déjà (districts, villes, quartiers, rôles, formats,
    catégories) au lieu d'être dupliqués ;
  - les réglages de la plateforme (configuration) ne sont pas touchés ;
  - un manifeste liste chaque ligne créée : --remove supprime exactement la démo, et rien d'autre
    (les référentiels ajoutés — rôles, quartiers, formats, catégories — restent : ils peuvent servir aux vraies données) ;
  - les clés d'accès API de test ne sont pas reprises.

SIMULATION par défaut (transaction annulée) ; --commit pour écrire.

Usage :
  python manage.py load_demo_data --file demo_data.json                      (simulation)
  python manage.py load_demo_data --file demo_data.json --commit             (chargement)
  python manage.py load_demo_data --remove --commit                          (retrait de la démo)
"""
import json
import os
import re
import secrets
import unicodedata
from collections import defaultdict

from django.apps import apps
from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError
from django.db import models, transaction

# Modèles ignorés : réglages globaux de la plateforme, préférences, et clés d'accès API de test
# (elles ouvriraient un vrai accès à l'API de production)
SKIP = {"configuration.platformsettings", "configuration.userpreferences", "lanfia.apiclient", "lanfia.apiusage"}
# Référentiels réutilisés s'ils existent déjà : champs de rapprochement (FK remappées avant comparaison)
REUSE = {
    "api.district": ["nom"], "api.ville": ["nom", "district"], "api.quartier": ["nom", "ville"],
    "api.role": ["name"], "api.productformat": ["name"], "api.category": ["name"],
}
DEMO_POS = "[DÉMO] "
DEMO_SUFFIX = " (démo)"


class Rollback(Exception):
    pass


def norm(v):
    v = unicodedata.normalize("NFKD", str(v or "")).encode("ascii", "ignore").decode().upper()
    return re.sub(r"[^A-Z0-9]", "", v.replace("AUTONOME", ""))


class Command(BaseCommand):
    help = "Charge (ou retire) les données de démo sans toucher aux données existantes. Simulation par défaut."

    def add_arguments(self, parser):
        parser.add_argument("--file", help="Fichier demo_data.json")
        parser.add_argument("--commit", action="store_true", help="Écrire réellement (sinon simulation)")
        parser.add_argument("--remove", action="store_true", help="Retirer la démo listée dans le manifeste")
        parser.add_argument("--manifest", default=os.path.expanduser("~/demo_manifest.json"),
                            help="Manifeste des lignes créées (défaut : ~/demo_manifest.json)")
        parser.add_argument("--credentials", default=os.path.expanduser("~/demo_comptes.txt"),
                            help="Fichier des identifiants des comptes de démo (défaut : ~/demo_comptes.txt)")

    def handle(self, *args, **o):
        self.stdout.write(self.style.WARNING("Mode : " + ("ÉCRITURE" if o["commit"] else "SIMULATION (rien n'est enregistré)")))
        if o["remove"]:
            return self.remove(o)
        if not o["file"] or not os.path.exists(o["file"]):
            raise CommandError("--file demo_data.json introuvable")
        if os.path.exists(o["manifest"]):
            raise CommandError(f"Une démo est déjà chargée (manifeste {o['manifest']}). La retirer d'abord avec --remove --commit.")
        objects = [x for x in json.load(open(o["file"], encoding="utf-8")) if x["model"] not in SKIP]
        self.created = []          # (label, pk) dans l'ordre de création
        self.map = defaultdict(dict)  # label -> {ancien pk -> nouveau pk}
        self.passwords = {}
        self.stats = defaultdict(int)
        try:
            with transaction.atomic():
                self.load(objects)
                if not o["commit"]:
                    raise Rollback()
        except Rollback:
            pass
        self.report()
        if o["commit"]:
            json.dump(self.created, open(o["manifest"], "w"))
            with open(o["credentials"], "w") as fh:
                fh.write("Comptes de démonstration LanfiaLink (à garder confidentiel)\n\n")
                for u, p in self.passwords.items():
                    fh.write(f"{u}\t{p}\n")
            os.chmod(o["credentials"], 0o600)
            self.stdout.write(self.style.SUCCESS(f"Démo chargée. Manifeste : {o['manifest']}"))
            self.stdout.write(self.style.SUCCESS(f"Identifiants des comptes de démo : {o['credentials']} (lisible par vous seul)"))
        else:
            self.stdout.write(self.style.WARNING("Simulation terminée : rien n'a été enregistré. Relancer avec --commit."))

    # ── Chargement ─────────────────────────────────────────────────────────────

    def order(self, labels):
        """Ordre de création : chaque modèle après ceux dont il dépend par une FK obligatoire."""
        deps = {}
        for label in labels:
            M = apps.get_model(label)
            deps[label] = {f.related_model._meta.label_lower for f in M._meta.fields
                           if f.is_relation and not f.null and f.related_model._meta.label_lower in labels
                           and f.related_model._meta.label_lower != label}
        done, out = set(), []
        while len(out) < len(labels):
            ready = [l for l in labels if l not in done and deps[l] <= done]
            if not ready:
                raise CommandError(f"Dépendances circulaires : {[l for l in labels if l not in done]}")
            for l in ready:
                done.add(l)
                out.append(l)
        return out

    def resolve(self, field, value):
        """Ancienne valeur de FK (pk ou clé naturelle) → nouveau pk, ou None si pas encore créé."""
        if value is None:
            return None
        target = field.related_model._meta.label_lower
        if target == "auth.user" and isinstance(value, list):
            return self.users.get(value[0])
        return self.map[target].get(value)

    def load(self, objects):
        by_model = defaultdict(list)
        for x in objects:
            by_model[x["model"]].append(x)
        self.users = {}  # ancien username -> nouveau pk
        deferred = []    # (label, nouveau pk, champ, ancienne valeur) : FK facultatives résolues à la fin
        m2m = []         # (label, nouveau pk, champ, anciennes valeurs)
        for label in self.order(list(by_model)):
            M = apps.get_model(label)
            for x in by_model[label]:
                fields = dict(x["fields"])
                obj = M()
                pending = []  # FK facultatives visant une ligne pas encore créée
                for f in M._meta.concrete_fields:
                    if f.primary_key or f.name not in fields:
                        continue
                    v = fields[f.name]
                    if f.is_relation:
                        new = self.resolve(f, v)
                        if v is not None and new is None:
                            if not f.null:
                                raise CommandError(f"{label} {x['pk']} : {f.name}={v} introuvable")
                            pending.append((f.name, v))
                        setattr(obj, f.attname, new)
                    else:
                        setattr(obj, f.attname, f.to_python(v) if not isinstance(f, models.JSONField) else v)
                existing = self.reuse(label, M, obj)
                if existing is not None:
                    self.map[label][x["pk"]] = existing.pk
                    self.stats[f"{label} réutilisés"] += 1
                    continue
                self.mark(label, M, obj)
                obj.save_base(raw=True)  # ni save() personnalisé ni signaux : les données sont déjà cohérentes
                if label == "api.pointofsale":
                    obj.merchant_id = M.build_merchant_id(obj.pk)
                    M.objects.filter(pk=obj.pk).update(merchant_id=obj.merchant_id)
                if label == "auth.user":
                    self.users[x["fields"]["username"]] = obj.pk
                self.map[label][x["pk"]] = obj.pk
                if label not in REUSE:  # référentiels créés : partagés, ils restent après le retrait de la démo
                    self.created.append((label, obj.pk))
                self.stats[f"{label} créés"] += 1
                deferred += [(label, obj.pk, name, v) for name, v in pending]
                for f in M._meta.many_to_many:
                    if fields.get(f.name):
                        m2m.append((label, obj.pk, f, fields[f.name]))
        # FK facultatives qui visaient une ligne créée plus tard (ex. point de vente parent)
        for label, pk, name, v in deferred:
            M = apps.get_model(label)
            f = M._meta.get_field(name)
            new = self.resolve(f, v)
            if new:
                M.objects.filter(pk=pk).update(**{f.attname: new})
        for label, pk, f, values in m2m:
            target = f.related_model._meta.label_lower
            if target not in self.map and target != "auth.user":
                continue  # ex. permissions : non reprises
            ids = [self.resolve(f, v) for v in values]
            getattr(apps.get_model(label).objects.get(pk=pk), f.name).add(*[i for i in ids if i])

    def reuse(self, label, M, obj):
        keys = REUSE.get(label)
        if not keys:
            return None
        candidates = M.objects.all()
        for k in keys:
            f = M._meta.get_field(k)
            if f.is_relation:
                candidates = candidates.filter(**{f.attname: getattr(obj, f.attname)})
        text = [k for k in keys if not M._meta.get_field(k).is_relation]
        for c in candidates:
            if all(norm(getattr(c, k)) == norm(getattr(obj, k)) for k in text):
                return c
        return None

    def mark(self, label, M, obj):
        """Marquage visible + valeurs uniques libres."""
        if label == "auth.user":
            obj.username = obj.username if obj.username.endswith("_demo") else f"demo_{obj.username}"
            if User.objects.filter(username=obj.username).exists():
                raise CommandError(f"Le compte {obj.username} existe déjà : démo déjà chargée ?")
            password = secrets.token_urlsafe(9)
            obj.set_password(password)
            self.passwords[obj.username] = password
            obj.is_superuser = obj.is_staff = False
            obj.email = ""
        elif label == "api.pointofsale":
            obj.name = (DEMO_POS + obj.name)[:M._meta.get_field("name").max_length]
            obj.merchant_id = None
        elif label in ("lanfia.client", "lanfia.financingpartner"):
            obj.name = (obj.name + DEMO_SUFFIX)[:M._meta.get_field("name").max_length]
        # Toute autre valeur unique déjà prise (sku, code-barres, référence de paiement, nom de marque…)
        for f in M._meta.concrete_fields:
            if f.unique and not f.primary_key and not f.is_relation and f.name not in ("merchant_id", "username"):
                v = getattr(obj, f.attname)
                if v not in (None, "") and M.objects.filter(**{f.attname: v}).exists():
                    setattr(obj, f.attname, f"{v}-DEMO"[:f.max_length] if f.max_length else v)

    # ── Retrait ────────────────────────────────────────────────────────────────

    def remove(self, o):
        if not os.path.exists(o["manifest"]):
            raise CommandError(f"Aucun manifeste {o['manifest']} : rien à retirer.")
        created = json.load(open(o["manifest"]))
        stats = defaultdict(int)
        try:
            with transaction.atomic():
                AuditLog = apps.get_model("lanfia.auditlog")
                last_log = AuditLog.objects.order_by("-pk").values_list("pk", flat=True).first() or 0
                for label, pk in reversed(created):
                    n, _ = apps.get_model(label).objects.filter(pk=pk).delete()
                    stats[label] += 1 if n else 0
                # Le retrait ne laisse pas de trace « suppression » des points de vente de démo dans le journal d'audit
                demo_pos = [str(pk) for label, pk in created if label == "api.pointofsale"]
                AuditLog.objects.filter(pk__gt=last_log, model="PointOfSale", action="delete", object_id__in=demo_pos).delete()
                if not o["commit"]:
                    raise Rollback()
        except Rollback:
            pass
        for k, v in sorted(stats.items()):
            self.stdout.write(f"  {k:<36} {v:>6} supprimé(s)")
        if o["commit"]:
            os.rename(o["manifest"], o["manifest"] + ".retire")
            self.stdout.write(self.style.SUCCESS("Démo retirée."))
        else:
            self.stdout.write(self.style.WARNING("Simulation : rien n'a été supprimé. Relancer avec --commit."))

    def report(self):
        self.stdout.write("")
        for k, v in sorted(self.stats.items()):
            self.stdout.write(f"  {k:<40} {v:>6}")
        self.stdout.write("")
