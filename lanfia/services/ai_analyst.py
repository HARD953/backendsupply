"""
Analyste IA (API Claude) au-dessus des agents à règles.

1. Les agents à règles détectent les faits (intelligence.agents) sur le périmètre d'un établissement.
2. Les faits sont anonymisés : identifiants de PDV, communes, chiffres. Jamais de nom de marchand ni de téléphone.
3. Claude croise les agents et renvoie des recommandations priorisées dans un format JSON imposé.
4. Une recommandation qui cite un PDV absent des faits est écartée. Le reste attend la validation d'un responsable.

Chaque appel est journalisé (AiRun : jetons, coût) et plafonné par un budget mensuel par périmètre.
"""
import json
import logging
import threading
from decimal import Decimal

from django.conf import settings
from django.db import close_old_connections
from django.db.models import Q, Sum
from django.utils import timezone

from api.models import PointOfSale

from ..models import AiRecommendation, AiRun, Client
from . import intelligence

log = logging.getLogger(__name__)

# Prix en dollars par million de jetons (entrée, sortie). Les jetons de réflexion sont comptés en sortie.
PRICES = {'claude-opus-5-5': (4, 20), 'claude-sonnet-5-5': (2, 10), 'claude-haiku-5-5': (Decimal('0.10'), Decimal('0.50')),
          'claude-opus-5': (5, 25), 'claude-sonnet-5': (2, 10), 'claude-opus-4-8': (5, 25)}
AGENT_KEYS = ['scout', 'territory', 'trade', 'copilot', 'finance', 'compliance']
MAX_RECOMMENDATIONS = 8


class AiUnavailable(Exception):
    """Analyse impossible (pas de clé, budget atteint, trop d'analyses à la demande)."""


# ── Périmètre ───────────────────────────────────────────────────────────────

def establishment_outlets(client):
    """PDV que voit un établissement (mêmes règles que api.scoping pour un compte d'établissement)."""
    scope = Q(establishment=client) | Q(parent__establishment=client)
    if client.sees_points_of_sale:
        scope |= Q(nature='pdv') & ~Q(type='pushcart')
    if client.sees_pushcarts:
        scope |= Q(type='pushcart')
    return PointOfSale.objects.filter(scope).distinct()


def outlets_of(client):
    return establishment_outlets(client) if client else PointOfSale.objects.all()


def clients_for(user):
    """Établissements dont l'utilisateur voit et valide les recommandations IA (None = plateforme, équipe LanfiaLink)."""
    from api.scoping import establishments_of, is_super_user
    if is_super_user(user):
        return [None] + list(Client.objects.filter(ai_runs__isnull=False).distinct().order_by('name'))
    return list(establishments_of(user).order_by('name'))


def nightly_clients():
    """Périmètres analysés chaque nuit : établissements clients (ou en Proof of Value) ayant une offre réseau, + plateforme."""
    return [None] + list(Client.objects.filter(status__in=['client', 'pov']).exclude(offer='').order_by('name'))


# ── Faits envoyés à l'IA (anonymisés) ───────────────────────────────────────

def build_facts(outlets):
    agents = [a for a in intelligence.agents(outlets, False) if a['id'] in AGENT_KEYS]
    pos_ids = set()
    facts = []
    for a in agents:
        items = []
        for it in a['items']:
            row = {'action': it['action'], 'detail': it['detail'], 'commune': it['commune']}
            if it['point_of_sale_id']:
                row['pdv'] = it['point_of_sale_id']
                pos_ids.add(it['point_of_sale_id'])
            else:
                row['cible'] = it['name']  # zone (quartier, commune) ou compteur, jamais un marchand
            items.append(row)
        facts.append({'agent': a['id'], 'mission': a['mission'], 'indicateur': f"{a['metric_label']} : {a['metric_value']}",
                      'constats': items})

    pdv = {p['id']: {'commune': p['commune'], 'quartier': p['quartier'], 'nature': p['nature'], 'type': p['type'],
                     'score_terrain': p['score_global'], 'potentiel': p['potentiel'], 'brande': p['brander']}
           for p in PointOfSale.objects.filter(id__in=pos_ids).values(
               'id', 'commune', 'quartier', 'nature', 'type', 'score_global', 'potentiel', 'brander')}

    pilot = intelligence.pilotage(outlets, False)
    health = intelligence.graph_health(outlets)
    summary = {
        'date': timezone.localdate().isoformat(),
        'pdv_actifs': intelligence.active_outlets(outlets).count(),
        'north_star': pilot['north_star'],
        'indicateurs': [{'axe': k['axis'], 'indicateur': k['kpi'], 'valeur': k['value']} for k in pilot['kpis']],
        'sante_des_donnees': {v['label']: {'valeur': v['value'], 'statut': v['status']} for v in health.values()},
    }
    return {'resume_chiffre': summary, 'agents': facts, 'pdv': pdv}, pos_ids


SYSTEM_PROMPT = """Tu es l'analyste de LanfiaLink, plateforme de distribution et de route-to-market en Côte d'Ivoire \
(boutiques de quartier, distributeurs principaux et secondaires, pushcarts, mobile money, branding de façades).

Tu reçois, pour le périmètre d'un établissement, les constats de six agents à règles (scout : qualité des fiches ; \
territory : zones blanches et PDV à activer ; trade : branding ; copilot : ruptures et commandes en retard ; \
finance : éligibilité au financement de stock et retards ; compliance : autorisations d'affichage et taxes), \
des indicateurs de pilotage et une fiche courte par point de vente cité (identifiant numérique, commune, score).

Ton travail : transformer ces listes séparées en un plan d'action court et priorisé pour la semaine.
- Croise les agents : un même PDV, une même commune ou une même cause qui revient chez plusieurs agents vaut plus qu'un constat isolé.
- Regroupe les constats similaires en une seule action (par exemple une tournée par commune plutôt qu'une action par PDV).
- Au plus 8 recommandations, de la plus urgente à la moins urgente. Moins si les données ne justifient pas plus.
- « why » cite les faits reçus (agents, chiffres, nombre de PDV). « impact » décrit l'effet attendu sans inventer de chiffre absent des données.
- point_of_sale_ids : uniquement des identifiants présents dans les données reçues. Liste vide si l'action porte sur une zone.
- owner : qui doit agir (direction_commerciale, direction_marketing, gestionnaire_reseau, equipe_terrain, finance).
- Si les données sont incomplètes ou de mauvaise qualité, dis-le dans le résumé et fais de leur correction une recommandation.
- Écris en français simple, au vouvoiement, avec les mots du terrain ivoirien (tournée, réassort, boutique, quartier). Pas de jargon anglais.
- Tu proposes seulement : un responsable valide chaque recommandation avant toute action."""

OUTPUT_SCHEMA = {
    'type': 'object',
    'properties': {
        'summary': {'type': 'string', 'description': "Synthèse de la situation en 2 à 4 phrases"},
        'recommendations': {
            'type': 'array',
            'items': {
                'type': 'object',
                'properties': {
                    'priority': {'type': 'string', 'enum': ['haute', 'moyenne', 'basse']},
                    'title': {'type': 'string'},
                    'action': {'type': 'string'},
                    'why': {'type': 'string'},
                    'impact': {'type': 'string'},
                    'owner': {'type': 'string', 'enum': [k for k, _ in AiRecommendation.OWNERS]},
                    'agents': {'type': 'array', 'items': {'type': 'string', 'enum': AGENT_KEYS}},
                    'point_of_sale_ids': {'type': 'array', 'items': {'type': 'integer'}},
                },
                'required': ['priority', 'title', 'action', 'why', 'impact', 'owner', 'agents', 'point_of_sale_ids'],
                'additionalProperties': False,
            },
        },
    },
    'required': ['summary', 'recommendations'],
    'additionalProperties': False,
}


# ── Appel à Claude ──────────────────────────────────────────────────────────

def call_claude(payload):
    """Renvoie (données JSON, jetons entrée, jetons sortie, modèle, request_id, stop_reason). Remplacé dans les tests."""
    import anthropic

    client = anthropic.Anthropic(api_key=settings.ANTHROPIC_API_KEY, timeout=600, max_retries=2)
    response = client.beta.messages.create(
        model=settings.AI_MODEL,
        max_tokens=16000,
        betas=['server-side-fallback-2026-07-01'],
        fallbacks='default',  # si le modèle décline, l'API relance la même requête sur un modèle de repli
        thinking={'type': 'adaptive'},
        output_config={'effort': settings.AI_EFFORT, 'format': {'type': 'json_schema', 'schema': OUTPUT_SCHEMA}},
        system=SYSTEM_PROMPT,
        messages=[{'role': 'user', 'content': "Données du périmètre (JSON) :\n" + json.dumps(payload, ensure_ascii=False, default=str)}],
    )
    data = None
    if response.stop_reason == 'end_turn':
        text = next((b.text for b in response.content if b.type == 'text'), '')
        data = json.loads(text)
    return (data, response.usage.input_tokens, response.usage.output_tokens, response.model,
            getattr(response, '_request_id', '') or '', response.stop_reason)


def cost_usd(model, input_tokens, output_tokens):
    price_in, price_out = PRICES.get(model, PRICES['claude-opus-5-5'])
    return (Decimal(input_tokens) * Decimal(price_in) + Decimal(output_tokens) * Decimal(price_out)) / Decimal(1_000_000)


def month_spend(client):
    start = timezone.now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return AiRun.objects.filter(client=client, created_at__gte=start).aggregate(v=Sum('cost_usd'))['v'] or Decimal('0')


# ── Analyse ─────────────────────────────────────────────────────────────────

def start_run(client, trigger='nuit', user=None):
    """Crée l'analyse (contrôles : clé, budget, quota à la demande). Lève AiUnavailable si impossible."""
    if not settings.ANTHROPIC_API_KEY:
        raise AiUnavailable("L'analyse IA n'est pas activée sur ce serveur (clé API absente).")
    if AiRun.objects.filter(client=client, status='en_cours', created_at__gte=timezone.now() - timezone.timedelta(minutes=20)).exists():
        raise AiUnavailable("Une analyse est déjà en cours pour ce périmètre.")
    if month_spend(client) >= Decimal(str(settings.AI_MONTHLY_BUDGET_USD)):
        AiRun.objects.create(client=client, trigger=trigger, triggered_by=user, status='budget', finished_at=timezone.now(),
                             error="Budget mensuel atteint")
        raise AiUnavailable("Le budget mensuel d'analyse IA de ce périmètre est atteint.")
    if trigger == 'manuel':
        today = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)
        if AiRun.objects.filter(client=client, trigger='manuel', created_at__gte=today).count() >= settings.AI_MANUAL_RUNS_PER_DAY:
            raise AiUnavailable(f"Limite de {settings.AI_MANUAL_RUNS_PER_DAY} analyses à la demande par jour atteinte.")
    return AiRun.objects.create(client=client, trigger=trigger, triggered_by=user, model=settings.AI_MODEL)


def execute_run(run):
    """Construit les faits, appelle Claude, valide et enregistre les recommandations."""
    try:
        outlets = outlets_of(run.client)
        payload, known_ids = build_facts(outlets)
        run.outlets_count = payload['resume_chiffre']['pdv_actifs']
        run.facts_count = sum(len(a['constats']) for a in payload['agents'])
        if not run.facts_count:
            run.status, run.summary = 'ok', "Aucun constat des agents sur ce périmètre : rien à recommander."
            return run

        data, tin, tout, model, request_id, stop_reason = call_claude(payload)
        run.input_tokens, run.output_tokens, run.model, run.request_id = tin, tout, model or run.model, request_id
        run.cost_usd = cost_usd(run.model, tin, tout)
        if stop_reason == 'refusal':
            run.status, run.error = 'refus', "Le modèle a décliné l'analyse."
            return run
        if data is None:
            run.status, run.error = 'erreur', f"Réponse incomplète (arrêt : {stop_reason})."
            return run

        kept, rejected = [], 0
        for rec in data.get('recommendations', [])[:MAX_RECOMMENDATIONS]:
            ids = list(dict.fromkeys(i for i in rec.get('point_of_sale_ids', []) if isinstance(i, int)))
            if any(i not in known_ids for i in ids):
                rejected += 1  # PDV cité mais absent des faits : recommandation écartée
                continue
            kept.append({**rec, 'point_of_sale_ids': ids})

        AiRecommendation.objects.filter(client=run.client, status='proposee').exclude(run=run).update(status='remplacee')
        AiRecommendation.objects.bulk_create([AiRecommendation(
            run=run, client=run.client, rank=i, priority=r['priority'], title=r['title'][:200], action=r['action'],
            why=r['why'], impact=r.get('impact', ''), owner=r['owner'],
            agents=[a for a in r.get('agents', []) if a in AGENT_KEYS], point_of_sale_ids=r.get('point_of_sale_ids', []),
        ) for i, r in enumerate(kept)])
        run.summary, run.rejected_count, run.status = data.get('summary', ''), rejected, 'ok'
        return run
    except Exception as exc:  # journalisé dans l'analyse, sans planter la commande de nuit
        log.exception("Analyse IA %s en échec", run.pk)
        run.status, run.error = 'erreur', f"{type(exc).__name__}: {exc}"[:2000]
        return run
    finally:
        run.finished_at = timezone.now()
        run.save()


def execute_in_background(run_id):
    """Analyse à la demande : exécutée hors de la requête HTTP (le dashboard interroge ensuite son statut)."""
    def work():
        close_old_connections()
        try:
            execute_run(AiRun.objects.get(pk=run_id))
        finally:
            close_old_connections()
    threading.Thread(target=work, daemon=True).start()
