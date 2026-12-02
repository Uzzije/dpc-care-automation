"""Load estimate contacts (phone, fax, email, notes, source) for providers,
matched by Medicare ID (CCN).

    python manage.py load_provider_contacts                      # bundled NYC file
    python manage.py load_provider_contacts path/to/contacts.csv --checked-on 2026-12-02

Blank cells never overwrite a value someone entered by hand.
"""
import csv
from datetime import date
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from care.models import Provider

DEFAULT = Path(__file__).resolve().parents[2] / "data" / "nyc_hospital_contacts.csv"
FIELDS = {  # csv column -> Provider field
    "estimate_phone": "estimate_phone",
    "fax": "fax",
    "email": "email",
    "line_type": "contact_line_type",
    "notes": "contact_notes",
    "source_url": "contact_source_url",
}


class Command(BaseCommand):
    help = "Load provider estimate contacts from a CSV keyed by CCN."

    def add_arguments(self, parser):
        parser.add_argument("path", nargs="?", type=Path, default=DEFAULT)
        parser.add_argument("--checked-on", default="2026-12-02", help="Date the contacts were checked (YYYY-MM-DD).")

    @transaction.atomic
    def handle(self, path: Path, checked_on: str, **opts):
        if not path.exists():
            raise CommandError(f"{path} not found")
        checked = date.fromisoformat(checked_on)
        updated, missing = 0, []
        with path.open(newline="") as fh:
            for row in csv.DictReader(fh):
                provider = Provider.objects.filter(ccn=row["ccn"].strip()).first()
                if provider is None:
                    missing.append(f"{row['ccn']} {row.get('hospital', '')}")
                    continue
                for col, field in FIELDS.items():
                    value = (row.get(col) or "").strip()
                    if value:
                        setattr(provider, field, value[:500] if field == "contact_source_url" else value)
                provider.contacts_checked_on = checked
                provider.save()
                updated += 1
        self.stdout.write(self.style.SUCCESS(f"{updated} providers updated"))
        for m in missing:
            self.stderr.write(f"No provider with CCN {m}; load hospital prices first")
