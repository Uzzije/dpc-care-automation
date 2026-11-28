"""Import a practice's own negotiated cash rates from CSV.

Columns: provider, service_code, amount, and optionally borough and kind
(hospital, imaging, surgery, lab, clinic). These rates are private to the
practice that uploads them.
"""
import csv
import io
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

from .models import Practice, Price, Provider, Service


@transaction.atomic
def import_rates(practice: Practice, text: str) -> dict:
    reader = csv.DictReader(io.StringIO(text.strip()))
    required = {"provider", "service_code", "amount"}
    if not reader.fieldnames or not required <= {f.strip() for f in reader.fieldnames}:
        return {"imported": 0, "errors": [f"Header must include: {', '.join(sorted(required))}"]}
    imported, errors = 0, []
    today = timezone.localdate()
    for line, row in enumerate(reader, start=2):
        row = {k.strip(): (v or "").strip() for k, v in row.items() if k}
        service = Service.objects.filter(code=row["service_code"]).first()
        if service is None:
            errors.append(f"Line {line}: unknown service code {row['service_code']!r}")
            continue
        try:
            amount = Decimal(row["amount"].replace("$", "").replace(",", ""))
        except InvalidOperation:
            errors.append(f"Line {line}: amount {row['amount']!r} is not a number")
            continue
        kind = row.get("kind") or Provider.Kind.CLINIC
        if kind not in Provider.Kind.values:
            errors.append(f"Line {line}: kind must be one of {', '.join(Provider.Kind.values)}")
            continue
        provider, _ = Provider.objects.get_or_create(
            name=row["provider"], defaults={"kind": kind, "borough": row.get("borough", "")}
        )
        Price.objects.update_or_create(
            provider=provider, service=service, source=Price.Source.DPC_RATE, practice=practice,
            defaults={"amount": amount, "as_of": today},
        )
        imported += 1
    return {"imported": imported, "errors": errors}
