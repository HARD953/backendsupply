"""Santé du Merchant Graph, agents de recommandation et tableau de pilotage."""
from rest_framework.response import Response
from rest_framework.views import APIView

from api.scoping import is_super_user

from ..services import intelligence
from .common import outlets_for


class GraphHealthView(APIView):
    def get(self, request):
        return Response(intelligence.graph_health(outlets_for(request)))


class AgentsView(APIView):
    def get(self, request):
        return Response(intelligence.agents(outlets_for(request), is_super_user(request.user)))


class PilotageView(APIView):
    def get(self, request):
        return Response(intelligence.pilotage(outlets_for(request), is_super_user(request.user)))


# ── Recommandations IA (analyste Claude, validation par un responsable) ─────

from django.conf import settings
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status as http
from rest_framework.exceptions import PermissionDenied

from ..models import AiRecommendation, AiRun
from ..services import ai_analyst


def _scope_key(client):
    return str(client.pk) if client else 'plateforme'


def _resolve_scope(request, key):
    scopes = ai_analyst.clients_for(request.user)
    if not scopes:
        return scopes, None, False
    for c in scopes:
        if key and _scope_key(c) == str(key):
            return scopes, c, True
    if key:
        raise PermissionDenied("Ce périmètre n'est pas le vôtre.")
    return scopes, scopes[0], True


def _run_json(run):
    if not run:
        return None
    return {'id': run.id, 'status': run.status, 'status_label': run.get_status_display(), 'trigger': run.get_trigger_display(),
            'model': run.model, 'summary': run.summary, 'error': run.error, 'outlets_count': run.outlets_count,
            'facts_count': run.facts_count, 'rejected_count': run.rejected_count, 'cost_usd': float(run.cost_usd),
            'created_at': run.created_at, 'finished_at': run.finished_at}


def _recs_json(request, recs):
    ids = {i for r in recs for i in r.point_of_sale_ids}
    names = {p['id']: p for p in outlets_for(request).filter(id__in=ids).values('id', 'name', 'merchant_id', 'commune')}
    return [{'id': r.id, 'priority': r.priority, 'title': r.title, 'action': r.action, 'why': r.why, 'impact': r.impact,
             'owner': r.owner, 'owner_label': r.get_owner_display(), 'agents': r.agents, 'status': r.status,
             'status_label': r.get_status_display(), 'decision_note': r.decision_note, 'decided_at': r.decided_at,
             'decided_by': (r.decided_by.get_full_name() or r.decided_by.username) if r.decided_by else None,
             'points_of_sale': [names[i] for i in dict.fromkeys(r.point_of_sale_ids) if i in names]} for r in recs]


class AiRecommendationsView(APIView):
    """Dernière analyse IA du périmètre choisi et ses recommandations."""

    def get(self, request):
        scopes, client, ok = _resolve_scope(request, request.query_params.get('scope'))
        base = {'enabled': bool(settings.ANTHROPIC_API_KEY),
                'scopes': [{'value': _scope_key(c), 'label': c.name if c else 'Toute la plateforme'} for c in scopes]}
        if not ok:
            return Response({**base, 'scope': None, 'run': None, 'recommendations': [], 'budget': None})
        runs = AiRun.objects.filter(client=client)
        current = runs.filter(status='en_cours').first()
        last = runs.filter(status__in=['ok', 'erreur', 'refus', 'budget']).first()
        shown = runs.filter(status='ok').first()
        recs = (AiRecommendation.objects.filter(run=shown).select_related('decided_by') if shown else [])
        return Response({**base, 'scope': _scope_key(client), 'running': _run_json(current), 'run': _run_json(last),
                         'recommendations': _recs_json(request, list(recs)),
                         'budget': {'spent_usd': float(ai_analyst.month_spend(client)),
                                    'cap_usd': settings.AI_MONTHLY_BUDGET_USD}})


class AiAnalyzeView(APIView):
    """Lance une analyse à la demande (en arrière-plan) ; le dashboard suit ensuite son statut."""

    def post(self, request):
        _, client, ok = _resolve_scope(request, request.data.get('scope'))
        if not ok:
            raise PermissionDenied("Aucun périmètre d'analyse pour ce compte.")
        try:
            run = ai_analyst.start_run(client, 'manuel', request.user)
        except ai_analyst.AiUnavailable as exc:
            return Response({'detail': str(exc)}, status=http.HTTP_400_BAD_REQUEST)
        ai_analyst.execute_in_background(run.id)
        return Response(_run_json(run), status=http.HTTP_202_ACCEPTED)


class AiDecisionView(APIView):
    """Valider ou rejeter une recommandation IA (aucune action n'est exécutée automatiquement)."""

    def post(self, request, pk):
        rec = get_object_or_404(AiRecommendation, pk=pk)
        if rec.client not in ai_analyst.clients_for(request.user):
            raise PermissionDenied("Cette recommandation n'est pas dans votre périmètre.")
        decision = request.data.get('status')
        if decision not in ('validee', 'rejetee', 'proposee'):
            return Response({'detail': "Décision attendue : validee, rejetee ou proposee."}, status=http.HTTP_400_BAD_REQUEST)
        if rec.status == 'remplacee':
            return Response({'detail': "Recommandation remplacée par une analyse plus récente."}, status=http.HTTP_400_BAD_REQUEST)
        rec.status = decision
        rec.decision_note = (request.data.get('note') or '')[:300]
        rec.decided_by = request.user if decision != 'proposee' else None
        rec.decided_at = timezone.now() if decision != 'proposee' else None
        rec.save()
        return Response(_recs_json(request, [rec])[0])
