"""
Détection des doublons de points de vente : proximité GPS + similarité de nom + téléphone partagé.
Le résultat est une suspicion ; la décision (fusionner ou garder les deux) reste humaine.
"""
import re
import unicodedata
from collections import Counter, defaultdict
from difflib import SequenceMatcher

from django.db import transaction
from django.utils import timezone

from api.models import PointOfSale, haversine_m

from ..models import DuplicateCandidate
from .events import log_event

MIN_SCORE = 60
STOP_WORDS = {'boutique', 'chez', 'la', 'le', 'les', 'de', 'du', 'des', 'et', 'superette', 'epicerie', 'magasin'}


def normalize_name(name):
    text = unicodedata.normalize('NFKD', name or '').encode('ascii', 'ignore').decode().lower()
    words = [w for w in re.findall(r'[a-z0-9]+', text) if w not in STOP_WORDS]
    return ' '.join(words)


def normalize_phone(phone):
    digits = re.sub(r'\D', '', phone or '')
    return digits[-8:] if len(digits) >= 8 else ''


def pair_score(a, b, phone_counts):
    """Retourne (score 0-100, raisons, distance)."""
    reasons, score, distance = [], 0, None
    similarity = SequenceMatcher(None, normalize_name(a.name), normalize_name(b.name)).ratio()
    if similarity >= 0.6:
        score += round(similarity * 50)
        reasons.append(f"Noms proches ({round(similarity * 100)} %)")

    if None not in (a.latitude, a.longitude, b.latitude, b.longitude):
        distance = round(haversine_m(a.latitude, a.longitude, b.latitude, b.longitude), 1)
        if distance <= 15:
            score += 40
        elif distance <= 40:
            score += 30
        elif distance <= 100:
            score += 15
        if distance <= 100:
            reasons.append(f"À {distance:.0f} m l'un de l'autre")

    phone_a, phone_b = normalize_phone(a.phone), normalize_phone(b.phone)
    # Un numéro partagé par beaucoup de fiches est un numéro générique (agent, placeholder) : on l'ignore.
    if phone_a and phone_a == phone_b and phone_counts[phone_a] <= 2:
        score += 30
        reasons.append("Même numéro de téléphone")
    return min(score, 100), reasons, distance


def detect_duplicates(queryset=None):
    """Compare les fiches actives d'une même commune et enregistre les nouvelles suspicions."""
    queryset = (queryset or PointOfSale.objects.all()).filter(merged_into__isnull=True).exclude(status='suspendu')
    outlets = list(queryset.only('id', 'name', 'phone', 'latitude', 'longitude', 'commune'))
    phone_counts = Counter(normalize_phone(p.phone) for p in outlets if normalize_phone(p.phone))
    by_commune = defaultdict(list)
    for outlet in outlets:
        by_commune[(outlet.commune or '').upper()].append(outlet)

    existing = set(DuplicateCandidate.objects.values_list('pos_a_id', 'pos_b_id'))
    created = 0
    for group in by_commune.values():
        for i, a in enumerate(group):
            for b in group[i + 1:]:
                low, high = (a, b) if a.id < b.id else (b, a)
                if (low.id, high.id) in existing:
                    continue
                score, reasons, distance = pair_score(low, high, phone_counts)
                if score >= MIN_SCORE:
                    DuplicateCandidate.objects.create(pos_a=low, pos_b=high, score=score,
                                                      reasons=reasons, distance_m=distance)
                    created += 1
    return created


@transaction.atomic
def resolve(candidate, decision, user, keep_id=None):
    """decision = 'doublon' (fusion : la fiche non conservée est suspendue) ou 'distinct'."""
    candidate.status = decision
    candidate.resolved_by = user
    candidate.resolved_at = timezone.now()
    candidate.save()
    if decision != 'doublon':
        return candidate
    keep = candidate.pos_a if keep_id in (None, candidate.pos_a_id) else candidate.pos_b
    drop = candidate.pos_b if keep is candidate.pos_a else candidate.pos_a
    drop.merged_into = keep
    drop.status = 'suspendu'
    drop.save()
    log_event(keep, 'doublon', f"Fiche {drop.merchant_id} fusionnée dans celle-ci", {'merged': drop.merchant_id}, actor=user)
    log_event(drop, 'doublon', f"Doublon de {keep.merchant_id} — fiche suspendue", {'kept': keep.merchant_id}, actor=user)
    return candidate
