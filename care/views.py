"""Server-rendered screens: the DPC's request pages and the team's ops console."""
import hmac
import io
import json
from datetime import datetime
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth.decorators import login_required
from django.core.management import call_command
from django.http import Http404, HttpResponse, HttpResponseBadRequest, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from . import inbound, workflow
from .models import Estimate, InboundMessage, OutreachEvent, Patient, Price, Provider, Request, Service, StoredFile, Task
from .rates import import_rates

BOROUGHS = ["Bronx", "Brooklyn", "Manhattan", "Queens", "Staten Island"]


def practice_or_none(user):
    staff = getattr(user, "staff", None)
    return staff.practice if staff else None


def practice_required(view):
    @login_required
    def wrapped(request, *args, **kwargs):
        practice = practice_or_none(request.user)
        if practice is None:
            return HttpResponseForbidden("This login is not linked to a practice.")
        request.practice = practice
        return view(request, *args, **kwargs)

    wrapped.__name__ = view.__name__
    return wrapped


@practice_required
def request_list(request):
    reqs = Request.objects.filter(practice=request.practice).select_related("patient", "service", "chosen_price__provider")
    return render(request, "care/request_list.html", {"requests": reqs})


@practice_required
def request_new(request):
    patients = Patient.objects.filter(practice=request.practice).order_by("last_name")
    ctx = {"patients": patients, "boroughs": BOROUGHS, "form": request.POST, "matches": None}
    if request.method == "POST":
        need = request.POST.get("need", "").strip()
        code = request.POST.get("service_code")
        if not code:
            ctx["matches"] = workflow.match_services(need) if need else []
            if not ctx["matches"]:
                messages.warning(request, "No service matched. Try simpler words, like “knee MRI”.")
            return render(request, "care/request_new.html", ctx)
        service = get_object_or_404(Service, code=code)
        if request.POST.get("patient_id"):
            patient = get_object_or_404(Patient, pk=request.POST["patient_id"], practice=request.practice)
        else:
            try:
                dob = datetime.strptime(request.POST.get("date_of_birth", ""), "%Y-%m-%d").date()
            except ValueError:
                messages.error(request, "Enter the patient's date of birth.")
                ctx["matches"] = [service]
                return render(request, "care/request_new.html", ctx)
            patient = Patient.objects.create(
                practice=request.practice, first_name=request.POST.get("first_name", "").strip(),
                last_name=request.POST.get("last_name", "").strip(), date_of_birth=dob,
                phone=request.POST.get("phone", "").strip(), email=request.POST.get("email", "").strip(),
            )
        r = workflow.create_request(
            practice=request.practice, user=request.user, patient=patient, service=service,
            clinical_notes=request.POST.get("clinical_notes", ""), availability=request.POST.get("availability", ""),
            boroughs=",".join(request.POST.getlist("boroughs")),
            **({"order_document": request.FILES["order_document"]} if "order_document" in request.FILES else {}),
        )
        return redirect("request_detail", r.pk)
    return render(request, "care/request_new.html", ctx)


@practice_required
def request_detail(request, pk):
    r = get_object_or_404(Request.objects.select_related("patient", "service", "chosen_price__provider"), pk=pk, practice=request.practice)
    options = workflow.rank_options(r) if r.status == Request.Status.OPTIONS else []
    median = None
    if options:
        amounts = sorted(o.price.amount for o in options)
        median = amounts[len(amounts) // 2]
    return render(request, "care/request_detail.html", {
        "r": r, "options": options, "median": median,
        "estimate": r.estimates.first(), "events": r.events.exclude(direction=OutreachEvent.Direction.DRAFT),
    })


def _run(request, pk, step):
    r = get_object_or_404(Request, pk=pk, practice=request.practice)
    try:
        step(r)
    except workflow.WorkflowError as e:
        messages.error(request, str(e))
    return redirect("request_detail", r.pk)


@require_POST
@practice_required
def request_choose(request, pk):
    price = get_object_or_404(Price, pk=request.POST.get("price_id"))
    return _run(request, pk, lambda r: workflow.choose_provider(r, price, request.user))


@require_POST
@practice_required
def request_approve(request, pk):
    return _run(request, pk, lambda r: workflow.approve(r, request.user))


@require_POST
@practice_required
def request_reject(request, pk):
    reason = request.POST.get("reason") or "Price too high"
    return _run(request, pk, lambda r: workflow.reject_estimate(r, request.user, reason))


@practice_required
def rates(request):
    result = None
    if request.method == "POST":
        text = request.POST.get("csv", "")
        if "file" in request.FILES:
            text = request.FILES["file"].read().decode("utf-8-sig")
        result = import_rates(request.practice, text)
    own = Price.objects.filter(practice=request.practice).select_related("provider", "service").order_by("service__name")
    return render(request, "care/rates.html", {"result": result, "rates": own, "kinds": Provider.Kind.values})


# ---------- Ops console (team members) ----------

@staff_member_required
def ops_queue(request):
    tasks = Task.objects.filter(done_at__isnull=True).select_related("request__patient", "request__service", "request__practice", "inbound").order_by("due_at")
    return render(request, "care/ops_queue.html", {"tasks": tasks, "now": timezone.now()})


def _estimate_prefill(reading: dict | None) -> dict:
    if not reading:
        return {}
    appt = reading.get("appointment_at") or ""
    notes = []
    if reading.get("other_billers"):
        notes.append("Others billing separately: " + "; ".join(reading["other_billers"]))
    if reading.get("requested_from_us"):
        notes.append("They asked for: " + "; ".join(reading["requested_from_us"]))
    return {
        "amount": reading.get("estimate_amount") or "",
        "appointment_at": appt[:16],
        "in_writing": reading.get("estimate_in_writing", False),
        "notes": " ".join(notes),
    }


@staff_member_required
def ops_request(request, pk):
    r = get_object_or_404(Request.objects.select_related("practice", "patient", "service", "chosen_price__provider"), pk=pk)
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "send":
                workflow.send_request(
                    r, request.user, channel=request.POST.get("channel", ""), to=request.POST.get("to", ""),
                    subject=request.POST.get("subject"), body=request.POST.get("body"),
                )
                messages.success(request, "Sent. A follow-up job is scheduled if there's no reply.")
            elif action == "sent":
                workflow.mark_sent(r, request.user, channel=request.POST.get("channel"), to=request.POST.get("to", ""))
                messages.success(request, "Marked sent. A follow-up job is scheduled if there's no reply.")
            elif action == "estimate":
                when = request.POST.get("appointment_at")
                appt = timezone.make_aware(datetime.strptime(when, "%Y-%m-%dT%H:%M")) if when else None
                workflow.log_estimate(
                    r, request.user, amount=Decimal(request.POST["amount"]), appointment_at=appt,
                    in_writing=request.POST.get("in_writing") == "on", notes=request.POST.get("notes", ""),
                    document=request.FILES.get("document"),
                )
                messages.success(request, "Estimate logged. The practice can now approve it.")
            elif action == "declined":
                workflow.provider_declined(r, request.user, request.POST.get("reason") or "No reason given")
                messages.success(request, "Marked declined. The practice will pick another provider.")
            elif action == "call_note":
                OutreachEvent.objects.create(
                    request=r, channel=OutreachEvent.Channel.PHONE, direction=OutreachEvent.Direction.OUT,
                    body=request.POST.get("note", ""), created_by=request.user,
                )
                messages.success(request, "Call logged.")
        except (workflow.WorkflowError, InvalidOperation, KeyError, ValueError) as e:
            messages.error(request, str(e) if isinstance(e, workflow.WorkflowError) else f"Not saved: {e}")
        return redirect("ops_request", r.pk)
    latest = r.inbound.first()
    return render(request, "care/ops_request.html", {
        "r": r, "draft": r.events.filter(direction=OutreachEvent.Direction.DRAFT).last(),
        "events": r.events.exclude(direction=OutreachEvent.Direction.DRAFT), "tasks": r.tasks.all(),
        "estimate": r.estimates.first(), "latest": latest,
        "reading": latest.reading if latest else None, "prefill": _estimate_prefill(latest.reading if latest else None),
    })


@staff_member_required
def ops_inbound(request, pk):
    msg = get_object_or_404(InboundMessage, pk=pk)
    if request.method == "POST":
        target = Request.objects.filter(pk=request.POST.get("request_id") or 0).first()
        if target is None:
            messages.error(request, "No request with that number.")
        else:
            inbound.assign(msg, target, request.user)
            messages.success(request, f"Matched to request #{target.pk}.")
            return redirect("ops_request", target.pk)
    waiting = Request.objects.filter(status=Request.Status.AWAITING_REPLY).select_related("patient", "service", "chosen_price__provider")
    return render(request, "care/ops_inbound.html", {"msg": msg, "waiting": waiting})


# ---------- Inbound webhooks ----------

def _inbound_hook(request, channel):
    if request.method != "POST":
        return HttpResponseBadRequest("POST only")
    if not inbound.valid_signature(request.body, request.headers.get("X-Signature", "")):
        return HttpResponseForbidden("Bad signature")
    try:
        data = json.loads(request.body)
    except ValueError:
        return HttpResponseBadRequest("Body must be JSON")
    att = (data.get("attachments") or [{}])[0]
    msg = inbound.receive(
        channel=channel, sender=str(data.get("from", "")), recipient=str(data.get("to", "")),
        subject=str(data.get("subject", "")), body=str(data.get("text", "")),
        attachment_name=str(att.get("filename", "")), attachment_b64=str(att.get("content_b64", "")),
    )
    return JsonResponse({"id": msg.pk, "request": msg.request_id, "matched_by": msg.matched_by}, status=201)


@csrf_exempt
def inbound_email(request):
    return _inbound_hook(request, OutreachEvent.Channel.EMAIL)


@csrf_exempt
def inbound_fax(request):
    return _inbound_hook(request, OutreachEvent.Channel.FAX)


def _file_owner_practice_id(name):
    """Return (found, practice_id) for the record that owns an uploaded file."""
    for model, field, practice_path in (
        (Request, "order_document", "practice_id"),
        (OutreachEvent, "attachment", "request__practice_id"),
        (Estimate, "document", "request__practice_id"),
        (InboundMessage, "attachment", "request__practice_id"),
    ):
        row = model.objects.filter(**{field: name}).values_list(practice_path, flat=True).first()
        if row is not None or model.objects.filter(**{field: name}).exists():
            return True, row
    return False, None


@login_required
def stored_file(request, name):
    """Serve a database-stored upload to signed-in users allowed to see it.

    The care team (is_staff) sees everything; practice staff only see files on
    their own practice's requests. Unmatched inbound faxes are care-team only."""
    found, practice_id = _file_owner_practice_id(name)
    if not found:
        raise Http404
    if not request.user.is_staff:
        practice = practice_or_none(request.user)
        if practice is None or practice.id != practice_id:
            raise Http404
    row = get_object_or_404(StoredFile, name=name)
    response = HttpResponse(bytes(row.content), content_type=row.content_type or "application/octet-stream")
    response["Content-Disposition"] = f'inline; filename="{name.rsplit("/", 1)[-1]}"'
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


def cron_followups(request):
    """Called by Vercel Cron with "Authorization: Bearer <CRON_SECRET>"."""
    secret = settings.CRON_SECRET
    if not secret or not hmac.compare_digest(request.headers.get("Authorization", ""), f"Bearer {secret}"):
        return HttpResponseForbidden("bad cron secret")
    out = io.StringIO()
    call_command("send_followups", stdout=out)
    return JsonResponse({"ok": True, "result": out.getvalue().strip()})
