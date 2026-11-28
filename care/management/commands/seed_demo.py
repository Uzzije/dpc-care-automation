"""Create a demo practice, a DPC login and a team login for trying the flow locally.
Never run this against a database with real patients."""
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand

from care.models import Practice, StaffProfile


class Command(BaseCommand):
    help = "Create a demo practice with logins 'doctor' and 'ops' (password from --password)."

    def add_arguments(self, parser):
        parser.add_argument("--password", default="demo-password-123")

    def handle(self, password, **opts):
        User = get_user_model()
        practice, _ = Practice.objects.get_or_create(
            name="Demo Direct Primary Care",
            defaults={"physician_name": "Dr. Demo", "phone": "(718) 555-0100", "fax": "(718) 555-0101",
                      "email": "office@demo-dpc.example"},
        )
        doctor, created = User.objects.get_or_create(username="doctor", defaults={"first_name": "Demo"})
        doctor.set_password(password)
        doctor.save()
        StaffProfile.objects.get_or_create(user=doctor, defaults={"practice": practice})
        ops, _ = User.objects.get_or_create(username="ops", defaults={"is_staff": True})
        ops.is_staff = True
        ops.is_superuser = True
        ops.set_password(password)
        ops.save()
        self.stdout.write(self.style.SUCCESS(f"Demo practice ready. Logins: doctor / ops, password {password!r}"))
