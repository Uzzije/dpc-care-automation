"""JSON API for the DPC app (Django Ninja). Every endpoint is scoped to the
signed-in user's practice; another practice's data returns 404."""
from datetime import date, datetime
from decimal import Decimal

from django.shortcuts import get_object_or_404
from ninja import NinjaAPI, Schema
from ninja.errors import HttpError
from ninja.security import django_auth

from . import workflow
from .models import Patient, Price, Request, Service
from .rates import import_rates

api = NinjaAPI(title="DPC appointment requests", auth=django_auth)


def practice_of(request):
    staff = getattr(request.user, "staff", None)
    if staff is None:
        raise HttpError(403, "This login is not linked to a practice.")
    return staff.practice


def own_request(request, request_id: int) -> Request:
    return get_object_or_404(Request, pk=request_id, practice=practice_of(request))


@api.exception_handler(workflow.WorkflowError)
def workflow_error(request, exc):
    return api.create_response(request, {"detail": str(exc)}, status=409)


# ---------- Schemas ----------

class ServiceOut(Schema):
    code: str
    name: str
    category: str
    includes: str


class PatientIn(Schema):
    first_name: str
    last_name: str
    date_of_birth: date
    phone: str = ""
    email: str = ""


class PatientOut(PatientIn):
    id: int


class RequestIn(Schema):
    patient_id: int
    service_code: str
    clinical_notes: str = ""
    availability: str = ""
    boroughs: list[str] = []


class OptionOut(Schema):
    rank: int
    price_id: int
    provider: str
    kind: str
    borough: str
    neighborhood: str
    amount: Decimal
    list_price: Decimal | None
    source: str
    note: str
    looks_unusual: bool


class EventOut(Schema):
    channel: str
    direction: str
    to: str
    subject: str
    body: str
    created_at: datetime


class EstimateOut(Schema):
    amount: Decimal
    appointment_at: datetime | None
    in_writing: bool
    over_quote: Decimal
    notes: str


class RequestOut(Schema):
    id: int
    status: str
    status_label: str
    patient: str
    service_code: str
    service_name: str
    provider: str | None
    quoted_amount: Decimal | None
    created_at: datetime
    updated_at: datetime


class RequestDetail(RequestOut):
    events: list[EventOut]
    estimates: list[EstimateOut]


class PickIn(Schema):
    price_id: int


class EstimateIn(Schema):
    amount: Decimal
    appointment_at: datetime | None = None
    in_writing: bool = True
    notes: str = ""


class RejectIn(Schema):
    reason: str = "Price too high"


class RatesIn(Schema):
    csv: str


def request_out(r: Request) -> dict:
    return {
        "id": r.pk, "status": r.status, "status_label": r.get_status_display(),
        "patient": str(r.patient), "service_code": r.service.code, "service_name": r.service.name,
        "provider": r.chosen_price.provider.name if r.chosen_price else None,
        "quoted_amount": r.quoted_amount, "created_at": r.created_at, "updated_at": r.updated_at,
    }


def request_detail(r: Request) -> dict:
    return {
        **request_out(r),
        "events": list(r.events.all()),
        "estimates": [
            {"amount": e.amount, "appointment_at": e.appointment_at, "in_writing": e.in_writing,
             "over_quote": e.over_quote, "notes": e.notes}
            for e in r.estimates.all()
        ],
    }


# ---------- Endpoints ----------

@api.get("/services", response=list[ServiceOut])
def search_services(request, q: str = ""):
    """Plain words in, matching services out. Empty query lists everything."""
    return workflow.match_services(q) if q else list(Service.objects.all())


@api.post("/patients", response={201: PatientOut})
def create_patient(request, data: PatientIn):
    return 201, Patient.objects.create(practice=practice_of(request), **data.dict())


@api.get("/patients", response=list[PatientOut])
def list_patients(request):
    return Patient.objects.filter(practice=practice_of(request)).order_by("last_name")


@api.post("/requests", response={201: RequestDetail})
def create_request(request, data: RequestIn):
    practice = practice_of(request)
    patient = get_object_or_404(Patient, pk=data.patient_id, practice=practice)
    service = get_object_or_404(Service, code=data.service_code)
    r = workflow.create_request(
        practice=practice, user=request.user, patient=patient, service=service,
        clinical_notes=data.clinical_notes, availability=data.availability, boroughs=",".join(data.boroughs),
    )
    return 201, request_detail(r)


@api.get("/requests", response=list[RequestOut])
def list_requests(request, status: str | None = None):
    qs = Request.objects.filter(practice=practice_of(request)).select_related("patient", "service", "chosen_price__provider")
    if status:
        qs = qs.filter(status=status)
    return [request_out(r) for r in qs]


@api.get("/requests/{request_id}", response=RequestDetail)
def get_request(request, request_id: int):
    return request_detail(own_request(request, request_id))


@api.get("/requests/{request_id}/options", response=list[OptionOut])
def get_options(request, request_id: int):
    r = own_request(request, request_id)
    return [
        {"rank": o.rank, "price_id": o.price.pk, "provider": o.price.provider.name,
         "kind": o.price.provider.get_kind_display(), "borough": o.price.provider.borough,
         "neighborhood": o.price.provider.neighborhood, "amount": o.price.amount, "list_price": o.price.list_price,
         "source": o.price.source, "note": o.note, "looks_unusual": o.price.looks_unusual}
        for o in workflow.rank_options(r)
    ]


@api.post("/requests/{request_id}/choose", response=RequestDetail)
def choose(request, request_id: int, data: PickIn):
    r = own_request(request, request_id)
    price = get_object_or_404(Price, pk=data.price_id)
    workflow.choose_provider(r, price, request.user)
    return request_detail(r)


@api.post("/requests/{request_id}/approve", response=RequestDetail)
def approve(request, request_id: int):
    r = own_request(request, request_id)
    workflow.approve(r, request.user)
    return request_detail(r)


@api.post("/requests/{request_id}/reject", response=RequestDetail)
def reject(request, request_id: int, data: RejectIn):
    r = own_request(request, request_id)
    workflow.reject_estimate(r, request.user, data.reason)
    return request_detail(r)


@api.post("/rates", response=dict)
def upload_rates(request, data: RatesIn):
    """The practice's negotiated cash rates, as CSV text: provider,service_code,amount[,borough,kind]."""
    return import_rates(practice_of(request), data.csv)


# ---------- Team (ops) endpoints: staff accounts only ----------

def require_team(request):
    if not request.user.is_staff:
        raise HttpError(403, "Team members only.")


@api.post("/ops/requests/{request_id}/sent", response=RequestDetail)
def ops_mark_sent(request, request_id: int, channel: str | None = None, to: str = ""):
    require_team(request)
    r = get_object_or_404(Request, pk=request_id)
    workflow.mark_sent(r, request.user, channel=channel, to=to)
    return request_detail(r)


@api.post("/ops/requests/{request_id}/estimate", response=RequestDetail)
def ops_log_estimate(request, request_id: int, data: EstimateIn):
    require_team(request)
    r = get_object_or_404(Request, pk=request_id)
    workflow.log_estimate(r, request.user, **data.dict())
    return request_detail(r)
