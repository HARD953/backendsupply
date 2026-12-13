"""
Réintègre les données de l'ancienne base, exportées table par table en Excel :
  auth_user, api_district, api_ville, api_quartier, api_pointofsale, api_pointofsalephoto,
  api_userprofile, api_userprofile_points_of_sale (.xlsx, première feuille, en-têtes = noms de colonnes)

Principes :
  - SIMULATION par défaut : tout est fait dans une transaction annulée à la fin. --commit pour écrire.
  - Les anciens identifiants ne sont PAS repris (ils entreraient en collision avec les données actuelles) :
    comptes rapprochés par nom d'utilisateur, géographie par nom, points de vente par
    (nom, propriétaire, téléphone, GPS). Relancer la commande ne crée pas de doublons.
  - Les comptes absents sont créés avec leur ancien mot de passe (hash conservé) : les utilisateurs
    se reconnectent comme avant. Un compte déjà présent n'est jamais modifié.
  - Les points de vente passent par save() : scores recalculés avec la formule actuelle, merchant_id attribué,
    événement « recensement » au journal du Merchant Graph (daté de la création d'origine).
  - Les rôles de l'ancienne base ne sont pas dans l'export : --role 1=SuperU --role 2=... pour les rattacher,
    sinon les profils sont créés sans rôle (à attribuer dans Comptes & accès).
  - Les fichiers (avatars, photos) ne sont pas copiés : seuls les chemins le sont. Le rapport indique
    combien de fichiers manquent dans MEDIA_ROOT.

Usage :
  python manage.py import_legacy_excel --dir /chemin/vers/excels              (simulation + rapport)
  python manage.py import_legacy_excel --dir /chemin/vers/excels --commit     (écriture)
"""
import os
import re
import unicodedata
from datetime import date, datetime

from django.conf import settings
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from api.models import District, PointOfSale, PointOfSalePhoto, Quartier, Role, UserProfile, Ville

FILES = ["auth_user", "api_district", "api_ville", "api_quartier", "api_pointofsale",
         "api_pointofsalephoto", "api_userprofile", "api_userprofile_points_of_sale"]


class Rollback(Exception):
    """Annule la transaction en mode simulation."""


# ── Lecture et conversion des cellules ─────────────────────────────────────────

def read_sheet(path):
    import openpyxl
    ws = openpyxl.load_workbook(path, read_only=True, data_only=True).worksheets[0]
    rows = ws.iter_rows(values_only=True)
    header = [str(h).strip() for h in next(rows)]
    return [dict(zip(header, r)) for r in rows if any(v is not None and v != "" for v in r)]


def s(v, default=""):
    if v is None:
        return default
    v = str(v).strip()
    return v if v not in ("", "None", "NULL", "nan") else default


def i(v, default=None):
    v = s(v)
    if not v:
        return default
    try:
        return int(float(v))
    except ValueError:
        return default


def f(v):
    v = s(v)
    try:
        return float(v) if v else None
    except ValueError:
        return None


def b(v):
    if isinstance(v, bool):
        return v
    return s(v).lower() in ("true", "1", "t", "oui", "yes", "vrai")


def dt(v):
    """Date-heure avec ou sans fuseau (« 2026-09-05 11:32:24.99+02 ») → datetime avec fuseau."""
    if isinstance(v, datetime):
        d = v
    else:
        v = s(v)
        if not v:
            return None
        if len(v) > 3 and v[-3] in "+-" and v[-2:].isdigit():  # « +02 » → « +02:00 »
            v += ":00"
        try:
            d = datetime.fromisoformat(v)
        except ValueError:
            return None
    return timezone.make_aware(d) if timezone.is_naive(d) else d


def norm(name):
    """Clé de rapprochement des noms de lieux : sans accents, casse, ponctuation ni le mot AUTONOME
    (« DISTRICT AUTONOME D'ABIDJAN » = « District d'Abidjan », « ATTECOUBE » = « ATTÉCOUBÉ »)."""
    name = unicodedata.normalize("NFKD", s(name)).encode("ascii", "ignore").decode().upper()
    return re.sub(r"[^A-Z0-9]", "", name.replace("AUTONOME", ""))


def d(v):
    x = v if isinstance(v, (datetime, date)) else dt(v)
    if isinstance(x, datetime):
        return x.date()
    return x


class Command(BaseCommand):
    help = "Réintègre les données de l'ancienne base (exports Excel). Simulation par défaut, --commit pour écrire."

    def add_arguments(self, parser):
        parser.add_argument("--dir", required=True, help="Dossier contenant les fichiers .xlsx")
        parser.add_argument("--commit", action="store_true", help="Écrire réellement (sinon simulation)")
        parser.add_argument("--role", action="append", default=[],
                            help="Correspondance ancien rôle → rôle actuel, ex. --role 1=SuperU (répétable)")

    def handle(self, *args, **opts):
        folder = opts["dir"]
        missing = [n for n in FILES if not os.path.exists(os.path.join(folder, n + ".xlsx"))]
        if missing:
            raise CommandError(f"Fichiers absents dans {folder} : {', '.join(n + '.xlsx' for n in missing)}")
        self.data = {n: read_sheet(os.path.join(folder, n + ".xlsx")) for n in FILES}
        self.role_map = self.parse_roles(opts["role"])
        self.stats = {}
        self.warnings = []

        mode = "ÉCRITURE" if opts["commit"] else "SIMULATION (rien n'est enregistré)"
        self.stdout.write(self.style.WARNING(f"Mode : {mode}"))
        try:
            with transaction.atomic():
                self.import_users()
                self.import_geography()
                self.import_points_of_sale()
                self.import_photos()
                self.import_profiles()
                if not opts["commit"]:
                    raise Rollback()
        except Rollback:
            pass
        self.report(opts["commit"])

    # ── Étapes ─────────────────────────────────────────────────────────────────

    def count(self, key, n=1):
        self.stats[key] = self.stats.get(key, 0) + n

    def parse_roles(self, pairs):
        mapping = {}
        for pair in pairs:
            old, _, name = pair.partition("=")
            role = Role.objects.filter(name=name.strip()).first()
            if not old.strip().isdigit() or not role:
                raise CommandError(f"--role {pair} : attendu ancien_id=NomDuRole, avec un rôle existant "
                                   f"({', '.join(Role.objects.values_list('name', flat=True))})")
            mapping[int(old)] = role
        return mapping

    def import_users(self):
        self.users = {}
        for r in self.data["auth_user"]:
            username = s(r.get("username"))
            if not username:
                continue
            user = User.objects.filter(username=username).first()
            if user:
                self.count("comptes déjà présents (inchangés)")
            else:
                user = User(username=username, password=s(r.get("password")) or "!", email=s(r.get("email")),
                            first_name=s(r.get("first_name")), last_name=s(r.get("last_name")),
                            is_superuser=b(r.get("is_superuser")), is_staff=b(r.get("is_staff")),
                            is_active=b(r.get("is_active")), last_login=dt(r.get("last_login")),
                            date_joined=dt(r.get("date_joined")) or timezone.now())
                user.save()
                self.count("comptes créés")
            self.users[i(r["id"])] = user

    def import_geography(self):
        # Les noms déjà en base l'emportent (orthographe actuelle) ; rapprochement par norm()
        self.districts, self.villes = {}, {}
        known_districts = {norm(x.nom): x for x in District.objects.all()}
        for r in self.data["api_district"]:
            obj = known_districts.get(norm(r["nom"]))
            if obj:
                self.count("districts déjà présents")
            else:
                obj = District.objects.create(nom=s(r["nom"]))
                District.objects.filter(pk=obj.pk).update(date_creation=dt(r.get("date_creation")) or timezone.now())
                known_districts[norm(obj.nom)] = obj
                self.count("districts créés")
            self.districts[i(r["id"])] = obj
        known_villes = {(x.district_id, norm(x.nom)): x for x in Ville.objects.all()}
        for r in self.data["api_ville"]:
            district = self.districts.get(i(r.get("district_id")))
            if not district:
                self.warnings.append(f"Ville « {s(r['nom'])} » ignorée : district {r.get('district_id')} inconnu")
                continue
            obj = known_villes.get((district.pk, norm(r["nom"])))
            if obj:
                self.count("villes déjà présentes")
            else:
                obj = Ville.objects.create(nom=s(r["nom"]), district=district)
                known_villes[(district.pk, norm(obj.nom))] = obj
                self.count("villes créées")
            self.villes[i(r["id"])] = obj
        known_quartiers = {(x.ville_id, norm(x.nom)) for x in Quartier.objects.all()}
        for r in self.data["api_quartier"]:
            ville = self.villes.get(i(r.get("ville_id")))
            if not ville:
                self.warnings.append(f"Quartier « {s(r['nom'])} » ignoré : ville {r.get('ville_id')} inconnue")
                continue
            if (ville.pk, norm(r["nom"])) in known_quartiers:
                self.count("quartiers déjà présents")
                continue
            Quartier.objects.create(nom=s(r["nom"]), ville=ville)
            known_quartiers.add((ville.pk, norm(r["nom"])))
            self.count("quartiers créés")
        # Orthographe actuelle pour les champs texte des points de vente (filtres du dashboard)
        self.district_names = {norm(x.nom): x.nom for x in District.objects.all()}
        self.commune_names = {norm(x.nom): x.nom for x in Ville.objects.all()}

    def canon(self, names, value):
        return names.get(norm(value), s(value))

    def import_points_of_sale(self):
        from lanfia.models import MerchantEvent
        self.pos, self.new_pos = {}, set()
        for r in self.data["api_pointofsale"]:
            user = self.users.get(i(r.get("user_id")))
            if not user:
                self.warnings.append(f"PDV {r['id']} « {s(r.get('name'))} » ignoré : compte {r.get('user_id')} inconnu")
                continue
            lat, lon = f(r.get("latitude")), f(r.get("longitude"))
            key = dict(name=s(r.get("name")), owner=s(r.get("owner")), phone=s(r.get("phone")) or None)
            existing = PointOfSale.objects.filter(**key)
            existing = existing.filter(latitude__isnull=True) if lat is None else existing.filter(
                latitude__range=(lat - 1e-6, lat + 1e-6), longitude__range=(lon - 1e-6, lon + 1e-6))
            found = existing.first()
            if found:
                self.pos[i(r["id"])] = found
                self.count("points de vente déjà présents")
                continue
            created_at = dt(r.get("created_at")) or timezone.now()
            p = PointOfSale(
                user=user, avatar=s(r.get("avatar")) or None, phone=key["phone"], email=s(r.get("email")) or None,
                name=key["name"], owner=key["owner"], address=s(r.get("address")), latitude=lat, longitude=lon,
                district=self.canon(self.district_names, r.get("district")), region=self.canon(self.district_names, r.get("region")),
                commune=self.canon(self.commune_names, r.get("commune")),
                quartier=s(r.get("quartier")), type=s(r.get("type"), "boutique"), status=s(r.get("status"), "en_attente"),
                nature=s(r.get("nature"), "pdv"), potentiel=s(r.get("potentiel"), "standard"),
                registration_date=d(r.get("registration_date")) or created_at.date(),
                turnover=f(r.get("turnover")) or 0, monthly_turnover=f(r.get("monthly_turnover")) or 0,
                monthly_orders=i(r.get("monthly_orders"), 0), brander=b(r.get("brander")),
                branding_image=s(r.get("branding_image")) or None, marque_brander=s(r.get("marque_brander")) or None,
                visibilite=i(r.get("visibilite"), 0), accessibilite=i(r.get("accessibilite"), 0),
                affluence=i(r.get("affluence"), 0), moov=b(r.get("moov")), orange=b(r.get("orange")),
                mtn=b(r.get("mtn")), wave=b(r.get("wave")), digitalisation=i(r.get("digitalisation"), 0),
                nb_concurrents=s(r.get("nb_concurrents"), "aucun"), classe_quartier=s(r.get("classe_quartier"), "populaire"),
                anciennete_annees=i(r.get("anciennete_annees"), 0), facade_metres=f(r.get("facade_metres")) or 0,
                eligibilite_branding=b(r.get("eligibilite_branding")), eligibilite_exclusivite=b(r.get("eligibilite_exclusivite")),
                eligibilite_activation=b(r.get("eligibilite_activation")), gps_valid=b(r.get("gps_valid")),
                fiche_complete=b(r.get("fiche_complete")), grande_voie=b(r.get("grande_voie")),
                agent_name=s(r.get("agent_name")) or None, date_collecte=d(r.get("date_collecte")),
            )
            try:
                p.full_clean(exclude=["user", "avatar", "branding_image", "merchant_id"])
            except ValidationError as e:
                self.warnings.append(f"PDV {r['id']} « {key['name']} » ignoré : {'; '.join(f'{k} {v[0]}' for k, v in e.message_dict.items())}")
                continue
            p.save()  # scores recalculés, merchant_id, journal « recensement »
            # Dates d'origine (et non celles de l'import)
            PointOfSale.objects.filter(pk=p.pk).update(
                created_at=created_at, updated_at=dt(r.get("updated_at")) or created_at, last_verified_at=created_at)
            MerchantEvent.objects.filter(point_of_sale=p).update(occurred_at=created_at)
            self.pos[i(r["id"])] = p
            self.new_pos.add(p.pk)
            self.count("points de vente créés")

    def import_photos(self):
        for r in self.data["api_pointofsalephoto"]:
            p = self.pos.get(i(r.get("point_of_sale_id")))
            if not p:
                self.count("photos ignorées (point de vente non importé)")
                continue
            if p.pk not in self.new_pos and PointOfSalePhoto.objects.filter(point_of_sale=p, image=s(r.get("image"))).exists():
                self.count("photos déjà présentes")
                continue
            photo = PointOfSalePhoto.objects.create(
                point_of_sale=p, image=s(r.get("image")), thumbnail=s(r.get("thumbnail")) or None,
                type=s(r.get("type"), "facade"), caption=s(r.get("caption")), order=i(r.get("order"), 0))
            PointOfSalePhoto.objects.filter(pk=photo.pk).update(created_at=dt(r.get("created_at")) or timezone.now())
            self.count("photos créées")

    def import_profiles(self):
        links = {}
        for r in self.data["api_userprofile_points_of_sale"]:
            links.setdefault(i(r.get("userprofile_id")), []).append(i(r.get("pointofsale_id")))
        for r in self.data["api_userprofile"]:
            user = self.users.get(i(r.get("user_id")))
            if not user:
                self.warnings.append(f"Profil {r['id']} ignoré : compte {r.get('user_id')} inconnu")
                continue
            if UserProfile.objects.filter(user=user).exists():
                self.count("profils déjà présents (inchangés)")
                continue
            old_role = i(r.get("role_id"))
            role = self.role_map.get(old_role)
            if old_role and not role:
                self.warnings.append(f"Profil de « {user.username} » créé sans rôle (ancien rôle {old_role}) : "
                                     f"à attribuer dans Comptes & accès, ou relancer avec --role {old_role}=NomDuRole")
            profile = UserProfile.objects.create(
                user=user, owner=self.users.get(i(r.get("owner_id"))), role=role,
                phone=s(r.get("phone")) or None, location=s(r.get("location")) or None,
                join_date=d(r.get("join_date")) or timezone.now().date(), status=s(r.get("status"), "active"),
                avatar=s(r.get("avatar")) or None, establishment_name=s(r.get("establishment_name")) or None,
                establishment_phone=s(r.get("establishment_phone")) or None,
                establishment_email=s(r.get("establishment_email")) or None,
                establishment_address=s(r.get("establishment_address")) or None,
                establishment_type=s(r.get("establishment_type")) or None,
                establishment_registration_date=d(r.get("establishment_registration_date")),
            )
            pos = [self.pos[x] for x in links.get(i(r["id"]), []) if x in self.pos]
            profile.points_of_sale.add(*pos)
            self.count("profils créés")

    # ── Rapport ────────────────────────────────────────────────────────────────

    def report(self, committed):
        self.stdout.write("")
        for k, v in self.stats.items():
            self.stdout.write(f"  {k:<48} {v:>6}")
        files = [r.get(c) for r in self.data["api_pointofsale"] for c in ("avatar", "branding_image")]
        files += [r.get(c) for r in self.data["api_pointofsalephoto"] for c in ("image", "thumbnail")]
        files = [s(x) for x in files if s(x)]
        absent = [x for x in files if not os.path.exists(os.path.join(settings.MEDIA_ROOT, x))]
        self.stdout.write(f"\n  fichiers référencés absents de MEDIA_ROOT ({settings.MEDIA_ROOT}) : {len(absent)} / {len(files)}")
        if absent:
            self.stdout.write(f"    ex. {', '.join(absent[:3])}")
        for w in self.warnings[:30]:
            self.stdout.write(self.style.WARNING(f"  ! {w}"))
        if len(self.warnings) > 30:
            self.stdout.write(self.style.WARNING(f"  ! … et {len(self.warnings) - 30} autre(s) avertissement(s)"))
        self.stdout.write("")
        if committed:
            self.stdout.write(self.style.SUCCESS("Import enregistré."))
        else:
            self.stdout.write(self.style.WARNING("Simulation terminée : rien n'a été enregistré. Relancer avec --commit pour écrire."))
