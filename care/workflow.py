"""The request lifecycle: match a service, rank cash options, send, confirm, book.

Every state change goes through a function here so the web pages, the API and
the ops console all follow the same rules.
"""
import re
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import Estimate, OutreachEvent, Patient, Practice, Price, Request, Service, Task

STOP_WORDS = {"my", "the", "of", "for", "and", "with", "a", "an", "test", "get", "need", "scan", "to", "on", "in"}


class WorkflowError(Exception):
    """A step was attempted from the wrong state or with bad input."""


# ---------- Service matching ----------

def match_services(query: str, limit: int = 5) -> list[Service]:
    """Rank services against plain words such as 'MRI of my knee'.

    Keyword scoring for now; an AI matcher can replace this behind the same
    signature once requests show where keywords fall short.
    """
    raw = query.lower()
    words = [w for w in re.sub(r"[^a-z0-9 ]", " ", raw).split() if len(w) > 1 and w not in STOP_WORDS]
    if not words:
        return []
    scored = []
    for service in Service.objects.all():
        hay = f"{service.name} {service.keywords} {service.code}".lower()
        score = 0.0
        for w in words:
            if re.search(r"\b" + re.escape(w), hay):
                score += 2 if len(w) > 3 else 1
        if score <= 0:
            continue
        for qualifier in ("contrast", "biopsy"):
            if (qualifier in raw) != (qualifier in service.name.lower()):
                score -= 0.5
        scored.append((score, service.name, service))
    scored.sort(key=lambda t: (-t[0], t[1]))
    return [s for _, _, s in scored[:limit]]


# ---------- Options ----------

@dataclass
class Option:
    price: Price
    rank: int
    note: str


def rank_options(request: Request) -> list[Option]:
    """Cash options for the request's service, cheapest first.

    Includes public prices plus this practice's own negotiated rates (never
    another practice's). Prices flagged as unusual sort after the rest so a
    likely data error is never the top pick.
    """
    qs = (
        Price.objects.filter(service=request.service)
        .filter(practice__isnull=True) | Price.objects.filter(service=request.service, practice=request.practice)
    )
    qs = qs.select_related("provider", "service")
    boroughs = request.borough_list()
    if boroughs:
        qs = qs.filter(provider__borough__in=boroughs)
    prices = sorted(qs, key=lambda p: (p.looks_unusual, p.amount, p.source != Price.Source.DPC_RATE))
    options = []
    for i, p in enumerate(prices, start=1):
        if p.source == Price.Source.DPC_RATE:
            note = "Your negotiated rate"
        elif p.looks_unusual:
            note = "Unusual price; confirm before choosing"
        else:
            note = p.get_source_display()
        options.append(Option(price=p, rank=i, note=note))
    return options


# ---------- Creating a request ----------

@transaction.atomic
def create_request(*, practice: Practice, user, patient: Patient, service: Service, **fields) -> Request:
    if patient.practice_id != practice.id:
        raise WorkflowError("Patient belongs to another practice.")
    return Request.objects.create(practice=practice, patient=patient, service=service, created_by=user, **fields)


# ---------- Choosing a provider and drafting the request ----------

def draft_request_letter(request: Request, price: Price) -> tuple[str, str]:
    """The message the DPC sends. It cites the provider's own published price
    and asks for a slot and a written Good Faith Estimate."""
    practice, patient, service, provider = request.practice, request.patient, request.service, price.provider
    subject = f"Self-pay appointment request: {service.name} (CPT {service.code}) for {patient.first_name} {patient.last_name}"
    if price.source == Price.Source.HOSPITAL_FILE:
        price_line = (
            f"Your published standard charges file lists a discounted cash price of ${price.amount:,.2f} "
            f"for CPT {service.code} (data as of {price.as_of:%B %Y}). We are requesting the appointment at that price."
        )
    elif price.source == Price.Source.DPC_RATE:
        price_line = f"We are requesting the appointment at our agreed rate of ${price.amount:,.2f} for CPT {service.code}."
    else:
        price_line = f"We are requesting the appointment at your posted cash price of ${price.amount:,.2f} for CPT {service.code}."
    body = "\n".join([
        f"To: {provider.name} scheduling",
        "",
        f"{practice.name} is referring a self-pay patient for {service.name} (CPT {service.code}).",
        "",
        f"Patient: {patient.first_name} {patient.last_name}, date of birth {patient.date_of_birth:%m/%d/%Y}",
        f"Patient phone: {patient.phone or 'via our office'}",
        f"Availability: {request.availability or 'flexible'}",
        f"Clinical notes: {request.clinical_notes or 'see attached order'}",
        "",
        price_line,
        "",
        "The patient is paying cash and will not bill insurance. Please reply with:",
        "1. An appointment date and time",
        "2. A written Good Faith Estimate, as required for self-pay patients under the No Surprises Act",
        "3. Estimates from any other provider who will bill separately (for example the radiologist, anesthesia or surgeon)",
        "",
        "The signed order is attached.",
        "",
        f"{practice.physician_name or practice.name}",
        f"{practice.name}",
        " · ".join(x for x in [practice.phone, f"fax {practice.fax}" if practice.fax else "", practice.email] if x),
    ])
    return subject, body


@transaction.atomic
def choose_provider(request: Request, price: Price, user) -> OutreachEvent:
    """The DPC picks an option. Draft the request and queue it for a person to send."""
    if request.status != Request.Status.OPTIONS:
        raise WorkflowError("A provider can only be chosen while the request is choosing a provider.")
    if price.service_id != request.service_id or (price.practice_id and price.practice_id != request.practice_id):
        raise WorkflowError("That price is not an option for this request.")
    request.chosen_price = price
    request.quoted_amount = price.amount
    request.status = Request.Status.TO_SEND
    request.save()
    subject, body = draft_request_letter(request, price)
    provider = price.provider
    channel = OutreachEvent.Channel.FAX if provider.fax else OutreachEvent.Channel.EMAIL
    draft = OutreachEvent.objects.create(
        request=request, channel=channel, direction=OutreachEvent.Direction.DRAFT,
        to=provider.fax or provider.email or provider.scheduling_phone, subject=subject, body=body, created_by=user,
    )
    Task.objects.create(request=request, kind=Task.Kind.SEND, due_at=timezone.now() + timedelta(hours=2))
    return draft


@transaction.atomic
def mark_sent(request: Request, user, channel: str | None = None, to: str = "") -> None:
    """A person has sent the drafted request. Start the reply clock."""
    if request.status != Request.Status.TO_SEND:
        raise WorkflowError("Only a request waiting to be sent can be marked sent.")
    draft = request.events.filter(direction=OutreachEvent.Direction.DRAFT).last()
    if draft is None:
        raise WorkflowError("There is no drafted request to send.")
    draft.direction = OutreachEvent.Direction.OUT
    if channel:
        draft.channel = channel
    if to:
        draft.to = to
    draft.save()
    now = timezone.now()
    request.tasks.filter(kind=Task.Kind.SEND, done_at__isnull=True).update(done_at=now, outcome="Sent", owner=user)
    Task.objects.create(
        request=request, kind=Task.Kind.FOLLOW_UP,
        due_at=now + timedelta(hours=settings.FOLLOW_UP_AFTER_HOURS),
    )
    request.status = Request.Status.AWAITING_REPLY
    request.save()


@transaction.atomic
def log_estimate(request: Request, user, *, amount: Decimal, appointment_at=None, in_writing=True, notes="", document=None) -> Estimate:
    """Record the provider's reply: the slot and the estimate."""
    if request.status != Request.Status.AWAITING_REPLY:
        raise WorkflowError("An estimate can only be logged while waiting for the provider.")
    estimate = Estimate.objects.create(
        request=request, amount=amount, appointment_at=appointment_at, in_writing=in_writing, notes=notes,
        **({"document": document} if document else {}),
    )
    now = timezone.now()
    request.tasks.filter(kind=Task.Kind.FOLLOW_UP, done_at__isnull=True).update(done_at=now, outcome="Reply received", owner=user)
    if estimate.over_quote > 0 or not in_writing:
        Task.objects.create(request=request, kind=Task.Kind.CHECK_ESTIMATE, due_at=now + timedelta(hours=4))
    request.status = Request.Status.ESTIMATE_RECEIVED
    request.save()
    OutreachEvent.objects.create(
        request=request, channel=OutreachEvent.Channel.NOTE, direction=OutreachEvent.Direction.IN,
        body=f"Estimate logged: ${amount:,.2f}" + (f", appointment {appointment_at:%b %d at %I:%M %p}" if appointment_at else ""),
        created_by=user,
    )
    return estimate


def patient_text(request: Request, estimate: Estimate) -> str:
    provider = request.chosen_price.provider
    when = f" on {timezone.localtime(estimate.appointment_at):%a %b %d at %I:%M %p}" if estimate.appointment_at else ""
    return (
        f"{request.practice.name}: your {request.service.name} is booked at {provider.name}{when}. "
        f"Cash price: ${estimate.amount:,.2f}, confirmed in writing. Pay the provider directly. "
        f"Questions? Call {request.practice.phone or 'our office'}."
    )


@transaction.atomic
def approve(request: Request, user) -> OutreachEvent:
    """The DPC accepts the estimate. Booked, and the patient gets a text."""
    if request.status != Request.Status.ESTIMATE_RECEIVED:
        raise WorkflowError("Only a request with an estimate can be approved.")
    estimate = request.estimates.first()
    if not estimate.in_writing:
        raise WorkflowError("The estimate must be in writing before booking.")
    request.status = Request.Status.BOOKED
    request.save()
    return OutreachEvent.objects.create(
        request=request, channel=OutreachEvent.Channel.SMS, direction=OutreachEvent.Direction.OUT,
        to=request.patient.phone, body=patient_text(request, estimate), created_by=user,
    )


@transaction.atomic
def reject_estimate(request: Request, user, reason: str = "Price too high") -> None:
    """Back to the options so the DPC can pick another provider."""
    if request.status != Request.Status.ESTIMATE_RECEIVED:
        raise WorkflowError("Only a request with an estimate can be sent back to options.")
    OutreachEvent.objects.create(
        request=request, channel=OutreachEvent.Channel.NOTE, direction=OutreachEvent.Direction.IN,
        body=f"Estimate declined by the practice: {reason}", created_by=user,
    )
    request.tasks.filter(done_at__isnull=True).update(done_at=timezone.now(), outcome="Closed: estimate declined")
    request.chosen_price = None
    request.quoted_amount = None
    request.status = Request.Status.OPTIONS
    request.save()
