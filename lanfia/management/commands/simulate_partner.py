"""
Joue le rôle du partenaire financier en local, en passant par la vraie API partenaire
(/api/partner/v1/financing/…, en-tête « Authorization: ApiKey … »).

    python manage.py simulate_partner setup                       # partenaire + clé API de démo
    python manage.py simulate_partner list                        # dossiers transmis au partenaire
    python manage.py simulate_partner approve 12 --amount 150000 --reference MFI-12
    python manage.py simulate_partner refuse 12 --reason "Historique trop court"
    python manage.py simulate_partner disburse 12 --reference VIR-001
    python manage.py simulate_partner repay 12 --amount 50000 --reference RB-001
    python manage.py simulate_partner incident 12 --reason "Boutique fermée"

La clé de démo est écrite dans backendsupply/.local-credentials.txt (non versionné) ; à n'utiliser qu'en local.
"""
import json
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from rest_framework.test import APIClient

from lanfia.models import ApiClient, FinancingPartner

PARTNER_NAME = 'MicroFinance Démo'
KEY_NAME = 'MicroFinance Démo — accès financement (local)'
CREDENTIALS = Path(settings.BASE_DIR) / '.local-credentials.txt'
MARKER = 'Clé API partenaire financier (simulate_partner) : '


def saved_key():
    if CREDENTIALS.exists():
        for line in CREDENTIALS.read_text().splitlines():
            if line.startswith(MARKER):
                return line[len(MARKER):].strip()
    return None


class Command(BaseCommand):
    help = "Simule les retours d'un partenaire financier (décision, décaissement, remboursements) via l'API partenaire."

    def add_arguments(self, parser):
        parser.add_argument('action', choices=['setup', 'list', 'approve', 'refuse', 'disburse', 'repay', 'incident'])
        parser.add_argument('dossier', nargs='?', type=int, help='Identifiant du dossier')
        parser.add_argument('--amount')
        parser.add_argument('--reference', default='')
        parser.add_argument('--reason', default='')
        parser.add_argument('--date', help='AAAA-MM-JJ')
        parser.add_argument('--due-date', help='Échéance AAAA-MM-JJ')

    def setup(self):
        if settings.DATABASES['default']['ENGINE'].endswith('postgresql') or not settings.DEBUG:
            raise CommandError('Commande réservée au développement local (SQLite, DEBUG=True).')
        partner, _ = FinancingPartner.objects.get_or_create(name=PARTNER_NAME, defaults={
            'type': 'mfi', 'min_score': 40, 'max_amount': Decimal('750000'), 'monthly_rate': Decimal('2.5'),
            'max_duration_days': 30})
        key = saved_key()
        if key and ApiClient.objects.filter(key_prefix=key.split('_')[1], active=True).exists():
            return partner, key
        ApiClient.objects.filter(name=KEY_NAME).update(active=False)
        _, key = ApiClient.issue(name=KEY_NAME, financing_partner=partner, scopes=['financing:write', 'merchants:read'])
        lines = [l for l in (CREDENTIALS.read_text().splitlines() if CREDENTIALS.exists() else [])
                 if not l.startswith(MARKER)]
        CREDENTIALS.write_text('\n'.join(lines + [MARKER + key]) + '\n')
        return partner, key

    def handle(self, *args, **o):
        partner, key = self.setup()
        if o['action'] == 'setup':
            self.stdout.write(self.style.SUCCESS(f'Partenaire « {partner.name} » prêt (id {partner.id}).'))
            self.stdout.write(f'Clé API enregistrée dans {CREDENTIALS.name}.')
            return
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f'ApiKey {key}')
        base = '/api/partner/v1/financing/dossiers/'
        if o['action'] == 'list':
            response = client.get(base, SERVER_NAME='localhost')
        else:
            if not o['dossier']:
                raise CommandError('Indiquez le numéro du dossier.')
            path, body = {
                'approve': ('decision/', {'decision': 'approve', 'approved_amount': o['amount'],
                                          'partner_reference': o['reference'], 'reason': o['reason']}),
                'refuse': ('decision/', {'decision': 'refuse', 'reason': o['reason'],
                                         'partner_reference': o['reference']}),
                'disburse': ('disbursement/', {'amount': o['amount'], 'reference': o['reference'], 'date': o['date'],
                                               'due_date': o['due_date']}),
                'repay': ('repayments/', {'amount': o['amount'], 'reference': o['reference'], 'date': o['date']}),
                'incident': ('incident/', {'reason': o['reason']}),
            }[o['action']]
            body = {k: v for k, v in body.items() if v not in (None, '')}
            response = client.post(f"{base}{o['dossier']}/{path}", body, format='json', SERVER_NAME='localhost')
        style = self.style.SUCCESS if response.status_code < 300 else self.style.ERROR
        self.stdout.write(style(f'HTTP {response.status_code}'))
        self.stdout.write(json.dumps(response.data, indent=2, ensure_ascii=False, default=str))
