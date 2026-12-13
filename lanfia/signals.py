"""
Alimentation automatique du Merchant Graph : chaque création ou changement significatif
(fiche, commande, litige, activation, visite, disponibilité) devient un événement daté.
"""
from django.db.models.signals import post_delete, post_save, pre_save
from django.dispatch import receiver

from api.models import Dispute, Mission, Order, PointOfSale, Purchase, Sale, SalePOS

from .models import AuditLog, AvailabilityCheck, Visit
from .services.events import CONFIDENCE, current_user, log_event, mark_verified

TRACKED_POS_FIELDS = [
    'name', 'owner', 'phone', 'address', 'commune', 'quartier', 'latitude', 'longitude', 'type',
    'status', 'nature', 'brander', 'marque_brander', 'consent_data_sharing',
]


@receiver(pre_save, sender=PointOfSale)
def remember_previous_pos(sender, instance, **kwargs):
    if kwargs.get('raw'):  # chargement de données (loaddata) : rien à journaliser ni recalculer
        return
    instance._previous = (
        PointOfSale.objects.filter(pk=instance.pk).values(*TRACKED_POS_FIELDS).first() if instance.pk else None
    )


@receiver(post_save, sender=PointOfSale)
def journal_pos(sender, instance, created, **kwargs):
    if kwargs.get('raw'):  # chargement de données (loaddata) : rien à journaliser ni recalculer
        return
    user = current_user()
    if created:
        log_event(instance, 'recensement', f"Fiche créée : {instance.name} ({instance.commune})",
                  {'agent': instance.agent_name or '', 'gps_valid': instance.gps_valid})
        mark_verified(instance, 'recensement', confidence=CONFIDENCE['recensement'])
        AuditLog.objects.create(user=user, action='create', model='PointOfSale', object_id=str(instance.pk),
                                object_label=instance.name)
        return

    previous = getattr(instance, '_previous', None) or {}
    changes = {
        field: [previous.get(field), getattr(instance, field)]
        for field in TRACKED_POS_FIELDS
        if field in previous and previous.get(field) != getattr(instance, field)
    }
    if not changes:
        return
    AuditLog.objects.create(user=user, action='update', model='PointOfSale', object_id=str(instance.pk),
                            object_label=instance.name, changes={k: [str(a), str(b)] for k, (a, b) in changes.items()})
    if 'consent_data_sharing' in changes:
        log_event(instance, 'consentement',
                  'Consentement au partage accordé' if instance.consent_data_sharing else 'Consentement retiré')
    if set(changes) - {'consent_data_sharing'}:
        log_event(instance, 'mise_a_jour', "Fiche modifiée : " + ", ".join(sorted(set(changes) - {'consent_data_sharing'})),
                  {k: [str(a), str(b)] for k, (a, b) in changes.items()})


@receiver(post_delete, sender=PointOfSale)
def audit_pos_delete(sender, instance, **kwargs):
    AuditLog.objects.create(user=current_user(), action='delete', model='PointOfSale',
                            object_id=str(instance.pk), object_label=instance.name)


@receiver(pre_save, sender=Order)
def remember_previous_order_status(sender, instance, **kwargs):
    if kwargs.get('raw'):  # chargement de données (loaddata) : rien à journaliser ni recalculer
        return
    instance._previous_status = (
        Order.objects.filter(pk=instance.pk).values_list('status', flat=True).first() if instance.pk else None
    )


@receiver(post_save, sender=Order)
def journal_order(sender, instance, created, **kwargs):
    if kwargs.get('raw'):  # chargement de données (loaddata) : rien à journaliser ni recalculer
        return
    # Journal du vendeur et, si elle est connue, de la boutique acheteuse
    parties = [instance.point_of_sale] + ([instance.buyer_pos] if instance.buyer_pos_id and instance.buyer_pos_id != instance.point_of_sale_id else [])
    if created:
        for pos in parties:
            role = 'passée' if pos == instance.buyer_pos else 'reçue'
            log_event(pos, 'commande', f"Commande #{instance.id} {role} : {instance.total} FCFA",
                      {'order_id': instance.id, 'total': str(instance.total), 'status': instance.status})
    elif getattr(instance, '_previous_status', None) != instance.status:
        for pos in parties:
            log_event(pos, 'commande', f"Commande #{instance.id} : {instance.get_status_display()}",
                      {'order_id': instance.id, 'status': instance.status})
        if instance.status == 'delivered':
            for pos in parties:
                mark_verified(pos, 'transaction')


@receiver(post_save, sender=Dispute)
def journal_dispute(sender, instance, created, **kwargs):
    if kwargs.get('raw'):  # chargement de données (loaddata) : rien à journaliser ni recalculer
        return
    if created and instance.order_id:
        log_event(instance.order.buyer_pos or instance.order.point_of_sale, 'litige', f"Litige ouvert sur la commande #{instance.order_id}",
                  {'dispute_id': instance.id, 'description': instance.description[:200]})


@receiver(pre_save, sender=Mission)
def remember_previous_mission_status(sender, instance, **kwargs):
    if kwargs.get('raw'):  # chargement de données (loaddata) : rien à journaliser ni recalculer
        return
    instance._previous_status = (
        Mission.objects.filter(pk=instance.pk).values_list('status', flat=True).first() if instance.pk else None
    )


@receiver(post_save, sender=Mission)
def journal_mission(sender, instance, created, **kwargs):
    if kwargs.get('raw'):  # chargement de données (loaddata) : rien à journaliser ni recalculer
        return
    if getattr(instance, '_previous_status', None) == instance.status:
        return
    if instance.status in ('validee', 'rejetee', 'soumise'):
        log_event(instance.point_of_sale, 'activation',
                  f"Mission « {instance.campaign.name} » : {instance.get_status_display()}",
                  {'mission_id': instance.id, 'campaign_id': instance.campaign_id, 'status': instance.status})


@receiver(post_save, sender=Visit)
def journal_visit(sender, instance, created, **kwargs):
    if kwargs.get('raw'):  # chargement de données (loaddata) : rien à journaliser ni recalculer
        return
    if not created:
        return
    # Contrôle qualité anti-fraude (géofence, vitesse, horodatage, photo de façade) avec l'heure du serveur
    from .services.audit import apply_quality
    apply_quality(instance)
    proof = 'avec preuve GPS' if instance.within_geofence else 'hors périmètre GPS'
    log_event(instance.point_of_sale, 'visite',
              f"Visite ({instance.get_purpose_display()}) — PDV {instance.get_outlet_status_display().lower()}, {proof}",
              {'visit_id': instance.id, 'distance_m': instance.distance_m, 'outlet_status': instance.outlet_status},
              actor=instance.agent, occurred_at=instance.visited_at)
    if instance.is_proof:
        mark_verified(instance.point_of_sale, 'visite_photo' if instance.photo else 'visite', at=instance.visited_at)
    if instance.outlet_status in ('demenage', 'introuvable'):
        PointOfSale.objects.filter(pk=instance.point_of_sale_id).update(status='suspendu')


@receiver(post_save, sender=AvailabilityCheck)
def journal_availability(sender, instance, created, **kwargs):
    if kwargs.get('raw'):  # chargement de données (loaddata) : rien à journaliser ni recalculer
        return
    if created:
        log_event(instance.point_of_sale, 'disponibilite',
                  f"{instance.product} : {instance.get_status_display().lower()}",
                  {'product_id': instance.product_id, 'status': instance.status,
                   'price': str(instance.price_observed) if instance.price_observed is not None else None},
                  actor=instance.agent, occurred_at=instance.checked_at)


@receiver(post_save, sender=Purchase)
def link_pushcart_purchase(sender, instance, created, **kwargs):
    """Achat d'un client pushcart (app Commerce) : rattaché à la fiche du pushcart dans le graphe."""
    if kwargs.get('raw'):  # chargement de données (loaddata) : rien à journaliser ni recalculer
        return
    if instance.merchant_id is None:
        from .services.pushcarts import merchant_for_purchase
        merchant_for_purchase(instance)


@receiver(post_save, sender=SalePOS)
def journal_pos_sale(sender, instance, created, **kwargs):
    """Vente d'un commercial à une boutique : dans le journal de la boutique, avec le distributeur d'origine."""
    if kwargs.get('raw'):  # chargement de données (loaddata) : rien à journaliser ni recalculer
        return
    if created:
        from .services.network import sale_journal_hook
        from .services.vans import deliver_by_sales
        sale_journal_hook(instance, 'pdv')
        deliver_by_sales(instance)  # vente au client d'une commande confiée au commercial : la commande avance


@receiver(post_save, sender=Sale)
def journal_pushcart_sale(sender, instance, created, **kwargs):
    if kwargs.get('raw'):  # chargement de données (loaddata) : rien à journaliser ni recalculer
        return
    if created:
        from .services.network import sale_journal_hook
        from .services.vans import deliver_by_sales
        sale_journal_hook(instance, 'pushcart')
        deliver_by_sales(instance)
