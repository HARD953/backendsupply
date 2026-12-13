"""
Importe les 30 comptes clés FMCG du « Dossier Stratégique & Opérationnel » (1er oct. 2026) comme prospects.
Idempotent : relancer la commande met à jour les fiches sans créer de doublons ni écraser un statut déjà avancé.

Usage : python manage.py import_fmcg_prospects
"""
from django.core.management.base import BaseCommand

from ...models import Client

HIGH, MEDIUM = 'haute', 'moyenne'
# nom, secteur, marques, interlocuteurs, téléphone, siège, angle d'accroche, priorité, type
ACCOUNTS = [
    # A. Boissons, eaux minérales & brasseries (priorité haute : guerre de visibilité & frigos)
    ('SOLIBRA', 'Boissons & brasseries', 'Bock, Castel, Awa, Coca-Cola', 'Dir. Commercial, Trade Marketing Manager, Resp. Distribution',
     '+225 27 21 21 12 00', 'Treichville, Rue des Brasseurs', "Respect du prix conseillé (PVC) et traque des ruptures sur la bière et l'eau Awa.", HIGH, 'fabricant'),
    ('BRASSIVOIRE', 'Boissons & brasseries', 'Ivoire, Heineken, Desperados', 'Directeur Commercial & Ventes, Field Force Manager',
     '+225 27 23 53 54 00', 'PK 24, Zone Anyama', "Contrôle de l'allumage des frigos Iv'Ice et détection des maquis exclusifs SOLIBRA.", HIGH, 'fabricant'),
    ('SNBCI', 'Boissons & brasseries', 'Bières & boissons gazeuses', 'Directeur des Ventes, Chef des Ventes Abidjan',
     '+225 27 21 75 00 00', 'Vridi, Zone Industrielle', "Mesure de pénétration des nouvelles références face aux deux brasseries historiques.", HIGH, 'fabricant'),
    ('CONTINENTAL BEVERAGE COMPANY (CBC)', 'Eaux minérales', 'Olgane', 'Directeur Commercial, Resp. Réseau Proximité',
     '+225 27 22 44 31 22', 'Cocody, Bd de l\'Université', "Audit de couverture face à Awa et Céleste dans les boutiques de quartier.", HIGH, 'fabricant'),
    ('SECI', 'Eaux minérales', 'Céleste', 'Dir. Commercial & Marketing, Resp. Logistique',
     '+225 27 21 21 68 00', 'Vridi, Boulevard du Port', "Contrôle des marges abusives des commerçants sur le format 1,5 L en saison sèche.", HIGH, 'fabricant'),
    ('AFRICA JUICE / TROPICALL', 'Jus de fruits', 'Jus locaux & nectars', 'Directeur Ventes & Réseau Distribution',
     '+225 07 08 30 24 84', 'Zone Industrielle Yopougon', "Identification des commerces équipés de congélateurs aptes à distribuer les jus.", HIGH, 'fabricant'),
    ('COCA-COLA BOTTLING / AVEDIST', 'Boissons gazeuses', 'Gamme Coca-Cola CI', 'Head of Route-to-Market, Field Operations Director',
     '+225 27 21 25 15 15', 'Zone 3, Treichville', "Vérification du retour des bouteilles en verre consigné (RGB) et taux d'exposition.", HIGH, 'fabricant'),
    # B. Produits laitiers & nutrition infantile (forte rotation & sensibilité prix)
    ('FRIESLANDCAMPINA WAMCO', 'Produits laitiers', 'Bonnet Rouge', 'Sales Director, Trade Marketing Lead',
     '+225 27 21 21 24 00', 'Vridi Port', "Contrôle de présence de la boîte Bonnet Rouge face aux laits concentrés concurrents.", HIGH, 'fabricant'),
    ("NESTLÉ CÔTE D'IVOIRE", 'Nutrition & culinaire', 'Maggi, Nescafé, Nido', 'Dir. Ventes Traditionnelles, Retail Lead',
     '+225 27 20 25 45 00', 'Plateau, Rue Gourgas', "Taux de présence des formats sticks économiques (100 FCFA) sur les marchés.", HIGH, 'fabricant'),
    ('SAPLED', 'Produits laitiers', 'Candy, Dolait, Yaourts', 'Directeur Commercial & Ventes',
     '+225 27 23 51 52 00', 'Zone Industrielle Yopougon', "Suivi de la chaîne du froid en boutique et alertes sur les dates de péremption.", HIGH, 'fabricant'),
    ('PROLAIT CI', 'Produits laitiers', 'Produits laitiers & dérivés', 'Responsable Commercial Réseau',
     '+225 27 21 25 80 80', 'Marcory, Zone 4C', "Cartographie des demi-grossistes en rupture d'approvisionnement récurrent.", HIGH, 'fabricant'),
    ('EUROLAT CI', 'Produits laitiers', 'Lait en poudre & dérivés', 'Responsable Distribution Gros & Détail',
     '+225 27 21 35 20 30', 'Treichville, Bd de Marseille', "Suivi des prix de vente réels des sachets 25 g dans les communes populaires.", HIGH, 'fabricant'),
    # Comptes 13 à 30 (tableau du dossier : correspondances interlocuteurs / téléphones à confirmer)
    ('SANIA CIE', 'Huiles alimentaires', 'Dinor, Palme d\'Or', '', '+225 27 21 25 31 00', 'Vridi', "Audit de pénétration des formats bidons et surveillance des marges.", MEDIUM, 'fabricant'),
    ("GRANDS MOULINS D'ABIDJAN", 'Farines & dérivés', '', 'Resp. Ventes Farines & Dérivés', '+225 27 21 21 74 00', 'Port', "Recensement des boulangeries de quartier et dépôts utilisateurs.", MEDIUM, 'fabricant'),
    ('SIPRA / COQIVOIRE', 'Avicole', 'Œufs, volaille', '', '+225 27 21 21 22 22', 'Vridi', "Détection des ruptures de stock d'œufs dans les alimentations générales.", MEDIUM, 'fabricant'),
    ('SCODI', 'Conserves de thon', '', '', '+225 27 21 25 32 72', 'Treichville', "Part de linéaire face aux marques de conserves importées.", MEDIUM, 'fabricant'),
    ('PATISEN CI', 'Culinaire & confiserie', 'Adja, Choco Pain', '', '+225 27 21 24 55 55', 'Zone 3', "Guerre de positionnement face à Maggi sur les tablettes des kiosques.", MEDIUM, 'fabricant'),
    ('CARGILL WEST AFRICA', 'Agro-industrie', '', '', '+225 27 21 75 25 00', 'Treichville', "Suivi de la disponibilité des produits transformés en demi-gros.", MEDIUM, 'fabricant'),
    ('OLHEOL INDUSTRIE CI', 'Huiles alimentaires', '', '', '+225 27 31 65 83 78', 'Bouaké / Abidjan', "Traçabilité de l'acheminement des huiles vers le détail abidjanais.", MEDIUM, 'fabricant'),
    ("CÉMOI CÔTE D'IVOIRE", 'Chocolat', '', '', '+225 27 23 46 82 59', 'Yopougon', "Audit des conditions de stockage du chocolat dans les boutiques.", MEDIUM, 'fabricant'),
    ('UNILEVER CI', 'Hygiène & entretien', 'Omo, Sunlight, Geisha', '', '+225 27 21 21 40 00', 'Vridi', "Pénétration des mono-doses (savons/lessives) en zone informelle.", MEDIUM, 'fabricant'),
    ('COSMARIN / SIPRO-CHIM', 'Détergents', '', '', '+225 27 23 51 45 45', 'Yopougon', "Positionnement prix des détergents face aux savons locaux artisanaux.", MEDIUM, 'fabricant'),
    ('NP GANDOUR', 'Parfumerie & hygiène', '', '', '+225 27 21 35 44 44', 'Treichville', "Cartographie des kiosques et boutiques de cosmétique populaire.", MEDIUM, 'fabricant'),
    ('SIVOP', 'Savons & soins corporels', '', '', '+225 27 23 53 60 00', 'Yopougon', "Mesure de part de linéaire des savons de toilette face à Unilever.", MEDIUM, 'fabricant'),
    ('ORCA INDUSTRIE / PLASTIBA', 'Plastiques ménagers', '', '', '+225 27 21 25 60 00', 'Zone 3', "Recensement des quincailleries de quartier distribuant les plastiques.", MEDIUM, 'fabricant'),
    ('LGI', 'Produits de nettoyage', '', '', '+225 27 23 46 60 34', 'Yopougon', "Diagnostic des zones blanches pour l'introduction de nouvelles marques.", MEDIUM, 'fabricant'),
    ('SDTM', 'Riz, sucre, huiles', '', '', '+225 27 21 21 30 00', 'Treichville', "Fluidité du déstockage des entrepôts vers les grossistes d'Adjamé.", MEDIUM, 'importateur'),
    ('COFRAPEX CI', 'Alimentaire import', '', '', '+225 27 21 24 16 16', 'Zone 3', "Taux de référencement des confiseries et biscuits dans le réseau de détail.", MEDIUM, 'importateur'),
    ('CDCI', 'Réseau gros & détail', '', '', '+225 27 21 75 11 00', 'Marcory', "Audit du rayon de chalandise des magasins vis-à-vis des boutiques alentour.", MEDIUM, 'distributeur'),
    ('CFAO RETAIL / SUPECO PROXI', 'Distribution', 'Supeco, Proxi', 'Resp. Ventes B2B Proximité', '+225 27 21 21 88 88', 'Marcory', "Recrutement de boutiques de quartier partenaires pour le réseau de gros.", MEDIUM, 'distributeur'),
]


class Command(BaseCommand):
    help = "Importe les 30 comptes clés FMCG du dossier stratégique comme prospects."

    def handle(self, *args, **options):
        created = updated = 0
        for i, (name, sector, brands, roles, phone, hq, angle, priority, kind) in enumerate(ACCOUNTS):
            to_confirm = i >= 12
            client, is_new = Client.objects.get_or_create(name=name, defaults={'type': kind, 'status': 'prospect'})
            client.sector, client.brands_text, client.headquarters = sector, brands, hq
            client.pitch_angle, client.priority = angle, priority
            client.contact_role = client.contact_role or roles
            client.contact_phone = client.contact_phone or phone
            if to_confirm and 'à confirmer' not in client.notes:
                client.notes = (client.notes + "\nSource : dossier stratégique du 01/10/2026 — interlocuteur et "
                                "téléphone à confirmer (tableau du PDF mal structuré).").strip()
            client.save()
            created += is_new
            updated += not is_new
        self.stdout.write(self.style.SUCCESS(f"Prospects FMCG : {created} créés, {updated} mis à jour."))
