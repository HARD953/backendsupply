"""
Importe les pushcarts d'un export de la table api_purchase (base restaurée) dans LanfiaLink.

Chaque ligne de l'export est un ACHAT d'un commercial à un pushcart, pas un pushcart : un même pushcart revient
à chaque achat, avec un suffixe « _1234 » ajouté à son téléphone (le champ était unique). La commande :
  1. nettoie les téléphones (partie avant « _ », 10 chiffres commençant par 01, 05 ou 07 ; le reste est factice) ;
  2. regroupe les lignes par pushcart : même numéro réel, ou à défaut même nom et même zone ;
  3. crée une fiche PointOfSale « pushcart » par pushcart absent de LanfiaLink (retrouvé par téléphone, ou par nom) ;
  4. ajoute à sa fiche l'historique de ses achats (événements « commande » à leur date d'origine, avec le montant),
     sans les doubles saisies (même pushcart, même montant, moins de 5 s d'écart).

Relançable sans doublon : les fiches sont retrouvées, chaque achat importé porte son id d'origine.

    python manage.py import_pushcarts export.csv                              # simulation : rien n'est écrit
    python manage.py import_pushcarts export.csv --commit --vendors vendeurs.csv
Options : --user (compte collecteur, défaut : premier superutilisateur), --vendors (export api_mobilevendor,
pour afficher le nom du commercial ; sinon « Commercial n° X »), --details (liste chaque fiche).
"""
import csv
import math
import re
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timedelta

from django.contrib.auth.models import User
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from api.models import PointOfSale
from lanfia.models import MerchantEvent
from lanfia.services.events import CONFIDENCE, log_event, mark_verified
from lanfia.services.pushcarts import find_pushcart

ABIDJAN = ("DISTRICT D'ABIDJAN", 'ABIDJAN')
# commune → (district, région), libellés de la base ; Abidjan par défaut
OUTSIDE = {'BOUAKE': ('REGION DU GBEKE', 'BOUAKE'), 'YAMOUSSOUKRO': ('DISTRICT AUTONOME DE YAMOUSSOUKRO', 'YAMOUSSOUKRO')}
# mot repéré dans la zone ou la base (sans accents, majuscules) → commune ; fautes de saisie fréquentes incluses
KEYWORDS = [
    ('YAMOUSSOUKRO', 'YAMOUSSOUKRO'), ('YAMOUSSOKRO', 'YAMOUSSOUKRO'), ('BOUAKE', 'BOUAKE'),
    ('PORT BOUET', 'PORT-BOUET'), ('PORT-BOUET', 'PORT-BOUET'), ('PORTBOUET', 'PORT-BOUET'),
    ('TREICHVILLE', 'TREICHVILLE'), ('TREICH', 'TREICHVILLE'), ('MARCORY', 'MARCORY'), ('KOUMASSI', 'KOUMASSI'),
    ('YOPOUGON', 'YOPOUGON'), ('YOUPOGO', 'YOPOUGON'), ('YOPOUGO', 'YOPOUGON'), ('YOP ', 'YOPOUGON'),
    ('ABOBO', 'ABOBO'), ('ADJAME', 'ADJAME'), ('ADJAM', 'ADJAME'), ('ATTECOUBE', 'ATTECOUBE'),
    ('DEUX PLATEAUX', 'COCODY'), ('2 PLATEAU', 'COCODY'), ('RIVIERA', 'COCODY'), ('ANGRE', 'COCODY'),
    ('VALLON', 'COCODY'), ('COCODY', 'COCODY'), ('PLATEAU', 'PLATEAU'), ('SIPOREX', 'YOPOUGON'), ('BINGERVILLE', 'BINGERVILLE'), ('ANYAMA', 'ANYAMA'),
    ('SONGON', 'SONGON'),
]
NEAREST_MAX_KM = 3.0
TYPES = {'pushcard': 'pushcart', 'pushcart': 'pushcart', 'toptop': 'toptop', 'owner': 'owner'}
UNKNOWN = 'NON PRECISEE'


def plain(text):
    text = unicodedata.normalize('NFKD', text or '').encode('ascii', 'ignore').decode()
    return ' '.join(re.sub(r'[^A-Z0-9 -]', ' ', text.upper()).split())


def clean_phone(raw):
    digits = re.sub(r'\D', '', (raw or '').split('_')[0])
    if len(digits) == 13 and digits.startswith('225'):
        digits = digits[3:]
    return digits if re.fullmatch(r'0[157]\d{8}', digits) else ''


def to_float(value):
    try:
        return float(value) if str(value).strip() else None
    except ValueError:
        return None


def to_datetime(value):
    value = (value or '').strip()
    try:
        moment = datetime.fromisoformat(re.sub(r'([+-]\d{2})$', r'\1:00', value))
    except ValueError:
        return None
    return moment if timezone.is_aware(moment) else timezone.make_aware(moment)


def distance_km(a, b):
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


def read_rows(path):
    try:
        with open(path, newline='', encoding='utf-8-sig') as fh:
            text = fh.read()
    except OSError as exc:
        raise CommandError(f"Lecture impossible : {exc}")
    first = text.split('\n', 1)[0]
    return list(csv.DictReader(text.splitlines(), delimiter=';' if first.count(';') > first.count(',') else ','))


class Command(BaseCommand):
    help = "Importe les pushcarts (et l'historique de leurs achats) d'un export api_purchase."

    def add_arguments(self, parser):
        parser.add_argument('csv_path')
        parser.add_argument('--commit', action='store_true', help="Enregistre. Sans cette option : simulation.")
        parser.add_argument('--user', help="Compte enregistré comme collecteur (défaut : premier superutilisateur).")
        parser.add_argument('--vendors', help="Export api_mobilevendor (CSV) pour nommer les commerciaux.")
        parser.add_argument('--details', action='store_true', help="Liste chaque fiche créée.")

    def handle(self, csv_path, commit=False, user=None, vendors=None, details=False, **options):
        owner = (User.objects.filter(username=user).first() if user
                 else User.objects.filter(is_superuser=True).order_by('id').first())
        if owner is None:
            raise CommandError(f"Compte introuvable : {user or 'aucun superutilisateur'}")
        rows = read_rows(csv_path)
        missing = {'id', 'first_name', 'last_name', 'phone'} - set(rows[0] if rows else [])
        if missing:
            raise CommandError(f"Colonnes manquantes : {', '.join(sorted(missing))}")
        self.vendor_names = self.read_vendors(vendors) if vendors else {}
        self.known = [((p.latitude, p.longitude), p.commune) for p in
                      PointOfSale.objects.filter(latitude__isnull=False, longitude__isnull=False,
                                                 merged_into__isnull=True)
                      .exclude(type='pushcart').exclude(commune='').only('latitude', 'longitude', 'commune')]

        groups = defaultdict(list)
        for row in rows:
            row['_phone'] = clean_phone(row.get('phone'))
            row['_name'] = ' '.join(f"{row.get('first_name', '')} {row.get('last_name', '')}".split())
            row['_at'] = to_datetime(row.get('purchase_date'))
            key = row['_phone'] or f"nom:{plain(row['_name'])}|{plain(row.get('zone'))}"
            groups[key].append(row)

        stats = Counter(lignes=len(rows), pushcarts=len(groups))
        communes, created_rows = Counter(), []
        already = set(MerchantEvent.objects.filter(payload__has_key='legacy_purchase_id')
                      .values_list('payload__legacy_purchase_id', flat=True))
        with transaction.atomic():
            for key, items in groups.items():
                items.sort(key=lambda r: (r['_at'] or timezone.now(), int(r['id'])))
                pos, created = self.pushcart_for(items, owner)
                stats['creees' if created else 'existantes'] += 1
                if not items[0]['_phone']:
                    stats['sans_numero'] += 1
                if created:
                    communes[pos.commune] += 1
                    created_rows.append(pos)
                stats['achats_importes'] += self.import_history(pos, items, already, stats)

            self.report(stats, communes, created_rows, details)
            if not commit:
                transaction.set_rollback(True)
                self.stdout.write(self.style.WARNING("SIMULATION : rien n'est enregistré. Relancez avec --commit."))
            else:
                self.stdout.write(self.style.SUCCESS("Import enregistré."))

    # ── fiche du pushcart ───────────────────────────────────────────────────
    def pushcart_for(self, items, owner):
        first, phone = items[0], items[0]['_phone']
        existing = find_pushcart(phone) if phone else (
            PointOfSale.objects.filter(type='pushcart', merged_into__isnull=True, owner__iexact=first['_name'],
                                       phone__isnull=True).first())
        if existing:
            return existing, False

        pick = lambda field: next((r[field].strip() for r in items if (r.get(field) or '').strip()), '')
        located = next((r for r in items if to_float(r.get('latitude')) is not None
                        and to_float(r.get('longitude')) is not None), None)
        lat = to_float(located['latitude']) if located else None
        lng = to_float(located['longitude']) if located else None
        zone, base = pick('zone'), pick('base')
        commune = self.commune_of(' '.join(f"{r.get('zone', '')} {r.get('base', '')}" for r in items), lat, lng)
        district, region = OUTSIDE.get(commune, ABIDJAN)
        day = (first['_at'] or timezone.now()).date()
        vendor = first.get('vendor_id', '')
        pos = PointOfSale(
            user=owner, name=f"Pushcart {first['_name']}"[:200], owner=first['_name'][:200], phone=phone or None,
            address=', '.join(filter(None, [base, zone, commune])) or commune,
            district=district, region=region, commune=commune, quartier=zone[:100],
            latitude=lat, longitude=lng, type='pushcart', nature='pdv', status='actif',
            registration_date=day, date_collecte=day,
            agent_name=self.vendor_names.get(vendor) or (f"Commercial n° {vendor}" if vendor else 'Import'),
            pushcart_type=TYPES.get(plain(pick('pushcard_type')).lower(), ''), pushcart_base=(base or zone)[:200],
        )
        photo = next((r['photo'].strip() for r in reversed(items) if (r.get('photo') or '').strip()
                      and default_storage.exists(r['photo'].strip())), '')
        if photo:
            pos.avatar.name = photo
        pos.save()
        return pos, True

    def commune_of(self, text, lat, lng):
        words = f" {plain(text)} "
        for word, commune in KEYWORDS:
            if word in words:
                return commune
        if lat is not None and lng is not None and self.known:
            dist, commune = min((distance_km((lat, lng), where), c) for where, c in self.known)
            if dist <= NEAREST_MAX_KM:
                return commune
        return UNKNOWN

    # ── historique des achats ───────────────────────────────────────────────
    def import_history(self, pos, items, already, stats):
        added, last = 0, None
        for row in items:
            amount = to_float(row.get('amount')) or 0.0
            if last and row['_at'] and last['_at'] and amount == (to_float(last.get('amount')) or 0.0) \
                    and abs(row['_at'] - last['_at']) < timedelta(seconds=5):
                stats['doubles_saisies'] += 1
                continue
            last = row
            legacy_id = int(row['id'])
            if legacy_id in already:
                continue
            vendor = row.get('vendor_id', '')
            who = self.vendor_names.get(vendor) or f"commercial n° {vendor}"
            log_event(pos, 'commande', f"Achat pushcart : {amount:,.0f} FCFA ({who})".replace(',', ' '),
                      {'legacy_purchase_id': legacy_id, 'amount': amount, 'vendor_id': vendor},
                      source='import', occurred_at=row['_at'])
            already.add(legacy_id)
            stats['montant'] += amount
            added += 1
        if added and last and last['_at']:
            mark_verified(pos, 'transaction', at=last['_at'], confidence=CONFIDENCE['transaction'])
        return added

    def read_vendors(self, path):
        names = {}
        for row in read_rows(path):
            name = ' '.join(filter(None, [row.get('first_name'), row.get('last_name')])) or row.get('full_name') \
                or row.get('name') or ''
            if row.get('id') and name.strip():
                names[row['id']] = name.strip()
        return names

    def report(self, stats, communes, created, details):
        w = self.stdout.write
        w(f"Lignes lues (achats)          : {stats['lignes']}")
        w(f"Pushcarts distincts           : {stats['pushcarts']}  (dont {stats['sans_numero']} sans numéro exploitable)")
        w(f"Fiches créées                 : {stats['creees']}")
        w(f"Déjà dans LanfiaLink          : {stats['existantes']}  (historique ajouté à leur fiche)")
        w(f"Achats importés               : {stats['achats_importes']}  ({stats['montant']:,.0f} FCFA)".replace(',', ' '))
        w(f"Doubles saisies écartées      : {stats['doubles_saisies']}")
        w(f"Fiches avec photo / GPS       : {sum(1 for p in created if p.avatar)} / "
          f"{sum(1 for p in created if p.latitude is not None)}")
        w("Communes des fiches créées    : " + ', '.join(f"{c} {n}" for c, n in communes.most_common()))
        if details:
            for p in created:
                w(f"  + {p.name} · {p.phone or 'sans numéro'} · {p.commune} · {p.pushcart_base}")
