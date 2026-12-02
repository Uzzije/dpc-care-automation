"""Get a fresh deployment ready: migrate, load the NYC price data, create logins.

Safe to run on every deploy. It only loads prices when there are none, and only
creates the admin login when it doesn't exist yet.

Env vars it reads (all optional):
  ADMIN_USERNAME / ADMIN_EMAIL / ADMIN_PASSWORD  care-team login (is_staff + superuser)
  DEMO_PRACTICE_NAME                              also create a practice and link the admin to it
"""
import os

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.db import connection, transaction

from care.models import Practice, Price, StaffProfile

LOCK_ID = 727274  # any constant; keeps two deploys from bootstrapping at once on Postgres


class Command(BaseCommand):
    help = "Migrate and load starter data. Safe to run repeatedly."

    def handle(self, *args, **opts):
        postgres = connection.vendor == "postgresql"
        if postgres:
            with connection.cursor() as c:
                c.execute("SELECT pg_advisory_lock(%s)", [LOCK_ID])
        try:
            call_command("migrate", interactive=False, verbosity=1)
            self._load_prices()
            self._admin()
        finally:
            if postgres:
                with connection.cursor() as c:
                    c.execute("SELECT pg_advisory_unlock(%s)", [LOCK_ID])

    def _load_prices(self):
        if Price.objects.exists():
            self.stdout.write("Prices already loaded; skipping.")
            return
        with transaction.atomic():
            call_command("loaddata", "nyc_prices.json.gz", verbosity=1)
        call_command("load_provider_contacts", verbosity=1)
        self.stdout.write(self.style.SUCCESS("Loaded NYC services, hospitals, prices and contacts."))

    def _admin(self):
        username = os.environ.get("ADMIN_USERNAME")
        password = os.environ.get("ADMIN_PASSWORD")
        if not (username and password):
            self.stdout.write("ADMIN_USERNAME/ADMIN_PASSWORD not set; no login created.")
            return
        User = get_user_model()
        user, created = User.objects.get_or_create(
            username=username,
            defaults={"email": os.environ.get("ADMIN_EMAIL", ""), "is_staff": True, "is_superuser": True},
        )
        if created:
            user.set_password(password)
            user.save()
            self.stdout.write(self.style.SUCCESS(f"Created login {username}."))
        practice_name = os.environ.get("DEMO_PRACTICE_NAME")
        if practice_name and not hasattr(user, "staff"):
            practice, _ = Practice.objects.get_or_create(name=practice_name)
            StaffProfile.objects.create(user=user, practice=practice)
            self.stdout.write(self.style.SUCCESS(f"Linked {username} to {practice_name}."))
