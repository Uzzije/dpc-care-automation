import json
from pathlib import Path

from django.core.management.base import BaseCommand

from care.models import Service

DATA = Path(__file__).resolve().parents[2] / "data" / "services.json"


class Command(BaseCommand):
    help = "Load or update the list of shoppable services (billing code, plain name, keywords)."

    def handle(self, *args, **opts):
        rows = json.loads(DATA.read_text())
        for row in rows:
            Service.objects.update_or_create(
                code=row["code"],
                defaults={"name": row["n"], "keywords": row["k"], "category": row["cat"], "includes": row["inc"]},
            )
        if opts.get("verbosity", 1):
            self.stdout.write(self.style.SUCCESS(f"{len(rows)} services loaded"))
