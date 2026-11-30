"""Run every hour (cron or a scheduler): sends one reminder email to providers
that haven't replied within FOLLOW_UP_AFTER_HOURS, when AUTO_FOLLOW_UP is on.
The "call the provider" job is created when the request is sent, either way."""
from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from care import workflow
from care.models import OutreachEvent, Request


class Command(BaseCommand):
    help = "Send one reminder email to providers that haven't replied."

    def handle(self, *args, **opts):
        if not settings.AUTO_FOLLOW_UP:
            self.stdout.write("AUTO_FOLLOW_UP is off; nothing sent.")
            return
        cutoff = timezone.now() - timedelta(hours=settings.FOLLOW_UP_AFTER_HOURS)
        due = Request.objects.filter(
            status=Request.Status.AWAITING_REPLY,
            events__purpose=OutreachEvent.Purpose.REQUEST, events__direction=OutreachEvent.Direction.OUT,
            events__created_at__lte=cutoff,
        ).distinct()
        sent = failed = 0
        for r in due:
            event = workflow.send_follow_up(r)
            if event is None:
                continue
            if event.delivery == OutreachEvent.Delivery.SENT:
                sent += 1
            else:
                failed += 1
        self.stdout.write(self.style.SUCCESS(f"{sent} reminders sent, {failed} failed"))
