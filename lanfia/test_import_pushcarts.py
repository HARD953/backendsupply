"""import_pushcarts : un pushcart par numéro réel, historique de ses achats, relançable sans doublon."""
import io
import os
import tempfile

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase

from api.models import PointOfSale
from lanfia.models import MerchantEvent

from .test_pilotage import make_pos

HEAD = 'id;first_name;last_name;zone;amount;photo;purchase_date;created_at;updated_at;base;pushcard_type;latitude;longitude;phone;vendor_id'
ROWS = [
    # même pushcart, 3 achats (le 2e est une double saisie du 1er, le 3e porte le suffixe « _1234 »)
    '1;Test;Un;Yopougon;5000.00;;2025-10-01 09:00:00.100+02;;;Siporex;pushcard;5.35;-4.08;0700000101;6',
    '2;Test;Un;Yopougon;5000.00;;2025-10-01 09:00:00.200+02;;;Siporex;pushcard;5.35;-4.08;0700000101_9999;6',
    '3;Test;Un;Yopougon;8000.00;;2025-10-15 10:00:00+02;;;Siporex;pushcard;5.35;-4.08;0700000101_1234;6',
    # commune retrouvée par le point de vente le plus proche
    '4;Test;Deux;Carrefour;0.00;;2025-10-02 09:00:00+02;;;Station;Owner;5.36;-3.99;0500000102;5',
    # hors Abidjan, numéro factice : regroupé par nom et zone
    '5;Test;Trois;Bouaké;0.00;;2025-11-02 09:00:00+01;;;Grand marché;toptop;;;0000000000;9',
    '6;Test;Trois;Bouaké;2000.00;;2025-11-09 09:00:00+01;;;Grand marché;toptop;;;0000000000_1131;9',
]


class ImportPushcartsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.team = User.objects.create_superuser('equipe', password='x')
        make_pos(cls.team, 'Boutique repère', phone='0709999999', latitude=5.361, longitude=-3.991)  # COCODY

    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix='.csv')
        with os.fdopen(fd, 'w', encoding='utf-8-sig') as fh:
            fh.write('\n'.join([HEAD] + ROWS) + '\n')
        self.addCleanup(os.remove, self.path)

    def run_import(self, **kw):
        out = io.StringIO()
        call_command('import_pushcarts', self.path, stdout=out, **kw)
        return out.getvalue()

    def test_simulation_writes_nothing(self):
        out = self.run_import()
        self.assertIn('SIMULATION', out)
        self.assertIn('Fiches créées                 : 3', out)
        self.assertFalse(PointOfSale.objects.filter(type='pushcart').exists())

    def test_import_groups_purchases_and_is_rerunnable(self):
        self.run_import(commit=True)
        carts = {p.owner: p for p in PointOfSale.objects.filter(type='pushcart')}
        self.assertEqual(set(carts), {'Test Un', 'Test Deux', 'Test Trois'})
        one, two, three = carts['Test Un'], carts['Test Deux'], carts['Test Trois']
        self.assertEqual((one.commune, one.phone, one.pushcart_type), ('YOPOUGON', '0700000101', 'pushcart'))
        self.assertEqual(two.commune, 'COCODY')
        self.assertEqual((three.commune, three.district, three.phone, three.pushcart_type),
                         ('BOUAKE', 'REGION DU GBEKE', None, 'toptop'))
        self.assertEqual(str(one.registration_date), '2025-10-01')
        self.assertEqual(one.agent_name, 'Commercial n° 6')
        history = MerchantEvent.objects.filter(point_of_sale=one, payload__has_key='legacy_purchase_id')
        self.assertEqual(sorted(e.payload['amount'] for e in history), [5000.0, 8000.0])  # double saisie écartée
        self.assertEqual(MerchantEvent.objects.filter(payload__has_key='legacy_purchase_id').count(), 5)

        out = self.run_import(commit=True)  # relancer ne crée ni fiche ni achat
        self.assertIn('Fiches créées                 : 0', out)
        self.assertEqual(PointOfSale.objects.filter(type='pushcart').count(), 3)
        self.assertEqual(MerchantEvent.objects.filter(payload__has_key='legacy_purchase_id').count(), 5)
