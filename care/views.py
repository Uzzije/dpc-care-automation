"""Server-rendered screens: the DPC's request pages and the team's ops console."""
from datetime import datetime
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import workflow
from .models import OutreachEvent, Patient, Price, Provider, Request, Service, Task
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
    tasks = Task.objects.filter(done_at__isnull=True).select_related("request__patient", "request__service", "request__practice").order_by("due_at")
    return render(request, "care/ops_queue.html", {"tasks": tasks, "now": timezone.now()})


@staff_member_required
def ops_request(request, pk):
    r = get_object_or_404(Request.objects.select_related("practice", "patient", "service", "chosen_price__provider"), pk=pk)
    if request.method == "POST":
        try:
            if request.POST.get("action") == "sent":
                workflow.mark_sent(r, request.user, channel=request.POST.get("channel"), to=request.POST.get("to", ""))
                messages.success(request, "Marked sent. A follow-up call is scheduled if there's no reply.")
            elif request.POST.get("action") == "estimate":
                when = request.POST.get("appointment_at")
                appt = timezone.make_aware(datetime.strptime(when, "%Y-%m-%dT%H:%M")) if when else None
                workflow.log_estimate(
                    r, request.user, amount=Decimal(request.POST["amount"]), appointment_at=appt,
                    in_writing=request.POST.get("in_writing") == "on", notes=request.POST.get("notes", ""),
                    document=request.FILES.get("document"),
                )
                messages.success(request, "Estimate logged. The practice can now approve it.")
            elif request.POST.get("action") == "call_note":
                OutreachEvent.objects.create(
                    request=r, channel=OutreachEvent.Channel.PHONE, direction=OutreachEvent.Direction.OUT,
                    body=request.POST.get("note", ""), created_by=request.user,
                )
                messages.success(request, "Call logged.")
        except (workflow.WorkflowError, InvalidOperation, KeyError, ValueError) as e:
            messages.error(request, f"Not saved: {e}")
        return redirect("ops_request", r.pk)
    return render(request, "care/ops_request.html", {
        "r": r, "draft": r.events.filter(direction=OutreachEvent.Direction.DRAFT).last(),
        "events": r.events.exclude(direction=OutreachEvent.Direction.DRAFT), "tasks": r.tasks.all(),
        "estimate": r.estimates.first(), "channels": OutreachEvent.Channel.choices,
    })
