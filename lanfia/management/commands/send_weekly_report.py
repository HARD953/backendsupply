"""
Rapport commercial de la semaine, à lancer chaque lundi matin (cron) :

    0 7 * * 1  cd ~/backendsupply && venv/bin/python manage.py send_weekly_report

Pour chaque établissement : indicateurs de la semaine écoulée, objectifs du mois, meilleurs commerciaux et alertes,
envoyés par WhatsApp (repli SMS) aux comptes de l'établissement qui ont un téléphone, et par e-mail à ceux qui ont
une adresse. --dry-run : affiche les messages sans rien envoyer.
"""
from django.conf import settings
from django.core.mail import send_mail
from django.core.management.base import BaseCommand
from django.utils import timezone

from api.models import MobileVendor, PointOfSale
from lanfia.models import Client, SalesTarget
from lanfia.services import messaging, performance as perf, reporting


class Command(BaseCommand):
    help = "Envoie le rapport commercial de la semaine aux comptes de chaque établissement."

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true')
        parser.add_argument('--establishment', type=int, help="Un seul établissement (id)")

    def handle(self, *args, dry_run=False, establishment=None, **options):
        clients = Client.objects.filter(distributors__isnull=False).distinct()
        if establishment:
            clients = clients.filter(pk=establishment)
        month = timezone.localdate().replace(day=1)
        sent = 0
        for client in clients:
            dists = list(PointOfSale.objects.filter(establishment=client, nature__in=('distributeur_principal', 'distributeur_secondaire'))
                         .values_list('id', flat=True))
            vendors = list(MobileVendor.objects.filter(point_of_sale_id__in=dists).values_list('id', flat=True))
            target = SalesTarget(establishment=client)
            scope = perf.scope_of_target(target)
            report = reporting.weekly(scope, dists, vendors, client.name,
                                      targets=SalesTarget.objects.filter(establishment=client, month=month))
            text = reporting.as_text(report)
            recipients = [u for u in client.users.filter(is_active=True) if getattr(u, 'profile', None)]
            if dry_run:
                self.stdout.write(self.style.WARNING(f"── {client.name} → {len(recipients)} destinataire(s)"))
                self.stdout.write(text + "\n")
                continue
            for user in recipients:
                phone = user.profile.phone
                if phone:
                    try:
                        messaging.send(phone, text, channel='whatsapp')
                    except Exception:  # canal WhatsApp indisponible : SMS
                        messaging.send(phone, text, channel='sms')
                    sent += 1
                if user.email:
                    send_mail(f"LanfiaLink · rapport de la semaine · {client.name}", text,
                              getattr(settings, 'DEFAULT_FROM_EMAIL', None), [user.email], fail_silently=True)
                    sent += 1
        if not dry_run:
            self.stdout.write(self.style.SUCCESS(f"{sent} message(s) envoyé(s)."))
