"""Load NYC hospital cash prices from the open hospital-price-transparency
dataset (github.com/nathansutton/hospital-price-transparency, MIT license).

Usage:
    python manage.py load_hospital_prices /path/to/hospital-price-transparency

Reads data/NY/<ccn>.jsonl for each NYC hospital in care/data/nyc_hospitals.json
and dim/urls/ny.json for each hospital's source page. Only services already
in the Service table are loaded.
"""
import json
import statistics
from collections import defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from care.models import Price, Provider, Service

HOSPITALS = Path(__file__).resolve().parents[2] / "data" / "nyc_hospitals.json"
UNUSUAL_HIGH = 15  # times the median
UNUSUAL_LOW = 8  # median divided by


class Command(BaseCommand):
    help = "Load NYC hospital cash prices from the open hospital price dataset."

    def add_arguments(self, parser):
        parser.add_argument("dataset_dir", type=Path)
        parser.add_argument("--as-of", default="2026-01-29", help="Date the dataset was collected (YYYY-MM-DD).")

    @transaction.atomic
    def handle(self, dataset_dir: Path, as_of: str, **opts):
        data_dir = dataset_dir / "data" / "NY"
        if not data_dir.is_dir():
            raise CommandError(f"{data_dir} not found. Point this at a checkout of hospital-price-transparency.")
        as_of_date = date.fromisoformat(as_of)
        codes = {s.code: s for s in Service.objects.all()}
        if not codes:
            raise CommandError("No services loaded. Run load_services first.")
        sources = {}
        urls_file = dataset_dir / "dim" / "urls" / "ny.json"
        if urls_file.exists():
            for u in json.loads(urls_file.read_text()):
                sources.setdefault(u["ccn"], u.get("transparency_page") or u.get("file_url") or "")

        by_service = defaultdict(list)  # code -> [(provider, cash, gross)]
        for h in json.loads(HOSPITALS.read_text()):
            path = data_dir / f"{h['ccn']}.jsonl"
            if not path.exists():
                self.stderr.write(f"Skipping {h['name']}: no data file")
                continue
            provider, _ = Provider.objects.update_or_create(
                ccn=h["ccn"],
                defaults={"name": h["name"], "kind": Provider.Kind.HOSPITAL, "borough": h["borough"],
                          "neighborhood": h["neighborhood"], "price_source_url": sources.get(h["ccn"], "")[:500]},
            )
            cash, gross = defaultdict(list), defaultdict(list)
            with path.open() as fh:
                for line in fh:
                    r = json.loads(line)
                    if r.get("cpt") in codes and r.get("price", 0) > 0:
                        if r["type"] == "cash":
                            cash[r["cpt"]].append(r["price"])
                        elif r["type"] == "gross":
                            gross[r["cpt"]].append(r["price"])
            for code, values in cash.items():
                amount = min(values)
                g = min(gross[code]) if gross.get(code) else None
                by_service[code].append((provider, amount, g if g and g > amount * 1.01 else None))

        loaded = 0
        for code, rows in by_service.items():
            median = statistics.median(a for _, a, _ in rows)
            for provider, amount, g in rows:
                Price.objects.update_or_create(
                    provider=provider, service=codes[code], source=Price.Source.HOSPITAL_FILE, practice=None,
                    defaults={
                        "amount": Decimal(str(round(amount, 2))),
                        "list_price": Decimal(str(round(g, 2))) if g else None,
                        "as_of": as_of_date,
                        "looks_unusual": amount > UNUSUAL_HIGH * median or amount < median / UNUSUAL_LOW,
                    },
                )
                loaded += 1
        self.stdout.write(self.style.SUCCESS(f"{loaded} hospital cash prices loaded across {len(by_service)} services"))
