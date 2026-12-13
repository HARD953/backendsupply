"""
Recommandations IA : l'analyste (API Claude) relit chaque nuit les constats des agents à règles et propose
des actions priorisées. Rien n'est appliqué sans la validation d'un responsable.
"""
from django.contrib.auth.models import User
from django.db import models


class AiRun(models.Model):
    """Un appel à l'analyste IA pour un périmètre (un établissement, ou toute la plateforme). Journal des coûts."""
    STATUSES = [('en_cours', 'En cours'), ('ok', 'Terminée'), ('erreur', 'Erreur'), ('budget', 'Budget mensuel atteint'),
                ('refus', "Refusée par le modèle")]
    TRIGGERS = [('nuit', 'Analyse de nuit'), ('manuel', 'Lancée à la demande')]

    client = models.ForeignKey('lanfia.Client', null=True, blank=True, on_delete=models.CASCADE, related_name='ai_runs',
                               help_text="Vide = analyse de toute la plateforme (équipe LanfiaLink)")
    trigger = models.CharField(max_length=10, choices=TRIGGERS, default='nuit')
    triggered_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    status = models.CharField(max_length=10, choices=STATUSES, default='en_cours')
    model = models.CharField(max_length=60, blank=True, default='')
    summary = models.TextField(blank=True, default='')
    error = models.TextField(blank=True, default='')
    outlets_count = models.PositiveIntegerField(default=0)
    facts_count = models.PositiveIntegerField(default=0)
    rejected_count = models.PositiveIntegerField(default=0, help_text="Recommandations écartées (PDV inconnus)")
    input_tokens = models.PositiveIntegerField(default=0)
    output_tokens = models.PositiveIntegerField(default=0)
    cost_usd = models.DecimalField(max_digits=10, decimal_places=4, default=0)
    request_id = models.CharField(max_length=120, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'Analyse IA'
        verbose_name_plural = 'Analyses IA'

    def __str__(self):
        return f"Analyse IA {self.client or 'plateforme'} — {self.created_at:%d/%m/%Y %H:%M}"


class AiRecommendation(models.Model):
    PRIORITIES = [('haute', 'Haute'), ('moyenne', 'Moyenne'), ('basse', 'Basse')]
    OWNERS = [('direction_commerciale', 'Direction commerciale'), ('direction_marketing', 'Direction marketing'),
              ('gestionnaire_reseau', 'Gestionnaire de réseau'), ('equipe_terrain', 'Équipe terrain'),
              ('finance', 'Finance / crédit')]
    STATUSES = [('proposee', 'À valider'), ('validee', 'Validée'), ('rejetee', 'Rejetée'),
                ('remplacee', 'Remplacée par une analyse plus récente')]

    run = models.ForeignKey(AiRun, on_delete=models.CASCADE, related_name='recommendations')
    client = models.ForeignKey('lanfia.Client', null=True, blank=True, on_delete=models.CASCADE, related_name='+')
    rank = models.PositiveSmallIntegerField(default=0)
    priority = models.CharField(max_length=10, choices=PRIORITIES, default='moyenne')
    title = models.CharField(max_length=200)
    action = models.TextField()
    why = models.TextField()
    impact = models.TextField(blank=True, default='')
    owner = models.CharField(max_length=30, choices=OWNERS, default='direction_commerciale')
    agents = models.JSONField(default=list, blank=True)
    point_of_sale_ids = models.JSONField(default=list, blank=True)
    status = models.CharField(max_length=10, choices=STATUSES, default='proposee')
    decided_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.CharField(max_length=300, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['run', 'rank']
        verbose_name = 'Recommandation IA'
        verbose_name_plural = 'Recommandations IA'

    def __str__(self):
        return self.title
