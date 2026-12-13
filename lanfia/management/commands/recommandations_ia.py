"""
Analyse IA de nuit : pour chaque établissement client (et la plateforme), Claude relit les constats des agents
et propose des recommandations priorisées, à valider dans Pilotage › Recommandations IA.

Cron conseillé (serveur, 2 h du matin) :
    0 2 * * * cd ~/backendsupply && venv/bin/python manage.py recommandations_ia >> logs/ia.log 2>&1
"""
from django.core.management.base import BaseCommand

from lanfia.models import Client
from lanfia.services import ai_analyst


class Command(BaseCommand):
    help = "Lance l'analyse IA des recommandations (une analyse par établissement + la plateforme)."

    def add_arguments(self, parser):
        parser.add_argument('--client', type=int, help="Analyser un seul établissement (id)")
        parser.add_argument('--plateforme', action='store_true', help="Analyser seulement la plateforme entière")
        parser.add_argument('--apercu', action='store_true',
                            help="Afficher les faits anonymisés qui seraient envoyés, sans appeler l'IA")

    def handle(self, *args, **opts):
        if opts['client']:
            scopes = [Client.objects.get(pk=opts['client'])]
        elif opts['plateforme']:
            scopes = [None]
        else:
            scopes = ai_analyst.nightly_clients()

        for client in scopes:
            label = client.name if client else 'Plateforme'
            if opts['apercu']:
                payload, ids = ai_analyst.build_facts(ai_analyst.outlets_of(client))
                n = sum(len(a['constats']) for a in payload['agents'])
                self.stdout.write(f"{label} : {n} constats, {len(ids)} PDV cités, "
                                  f"{len(str(payload)) // 4} jetons environ")
                continue
            try:
                run = ai_analyst.start_run(client, 'nuit')
            except ai_analyst.AiUnavailable as exc:
                self.stdout.write(f"{label} : ignoré — {exc}")
                continue
            run = ai_analyst.execute_run(run)
            self.stdout.write(f"{label} : {run.get_status_display()} — {run.recommendations.count()} recommandation(s), "
                              f"{run.input_tokens}+{run.output_tokens} jetons, {run.cost_usd:.4f} $"
                              + (f" — {run.error}" if run.error else ''))
