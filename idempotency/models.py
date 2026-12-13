from django.conf import settings
from django.db import models


class IdempotentRequest(models.Model):
    """Réponse d'une opération déjà exécutée, rejouée si l'appli renvoie le même identifiant."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='+')
    key = models.CharField(max_length=100)
    method = models.CharField(max_length=10)
    path = models.CharField(max_length=255)
    status_code = models.PositiveSmallIntegerField()
    content_type = models.CharField(max_length=100, blank=True)
    body = models.BinaryField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['user', 'key'], name='idempotency_unique_user_key')]

    def __str__(self):
        return f'{self.method} {self.path} ({self.key})'
