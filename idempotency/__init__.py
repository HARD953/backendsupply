"""
Envois sans doublon depuis les applis mobiles hors ligne.

L'appli attribue un identifiant à chaque opération (en-tête ``Idempotency-Key``) et le renvoie
tel quel à chaque nouvel essai. Le serveur exécute l'opération une seule fois et rejoue ensuite
la réponse enregistrée : une vente, une visite ou une commande n'est jamais créée deux fois,
même si la réponse s'est perdue en route (réseau coupé juste après l'envoi).
"""
