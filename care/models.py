"""Data model for price-locked appointment requests from DPC practices."""
import secrets
from decimal import Decimal

from django.conf import settings
from django.db import models


class Practice(models.Model):
    """A direct primary care practice. Requests are sent in its name."""

    name = models.CharField(max_length=200)
    physician_name = models.CharField(max_length=200, blank=True)
    npi = models.CharField("NPI", max_length=20, blank=True)
    phone = models.CharField(max_length=40, blank=True)
    fax = models.CharField(max_length=40, blank=True)
    email = models.EmailField(blank=True)
    address = models.CharField(max_length=300, blank=True)

    def __str__(self):
        return self.name


class StaffProfile(models.Model):
    """Links a login to the practice it works for."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="staff")
    practice = models.ForeignKey(Practice, on_delete=models.CASCADE, related_name="staff")

    def __str__(self):
        return f"{self.user} @ {self.practice}"


class Patient(models.Model):
    """Only the details booking needs."""

    practice = models.ForeignKey(Practice, on_delete=models.CASCADE, related_name="patients")
    first_name = models.CharField(max_length=100)
    last_name = models.CharField(max_length=100)
    date_of_birth = models.DateField()
    phone = models.CharField(max_length=40, blank=True)
    email = models.EmailField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.first_name} {self.last_name}"


class Service(models.Model):
    """A shoppable service, identified by its billing code."""

    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=200)
    keywords = models.TextField(blank=True)
    category = models.CharField(max_length=60, blank=True)
    includes = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["category", "name"]

    def __str__(self):
        return f"{self.name} ({self.code})"


class Provider(models.Model):
    class Kind(models.TextChoices):
        HOSPITAL = "hospital", "Hospital"
        IMAGING = "imaging", "Imaging center"
        SURGERY = "surgery", "Surgery center"
        LAB = "lab", "Lab"
        CLINIC = "clinic", "Clinic or specialist"

    name = models.CharField(max_length=200)
    kind = models.CharField(max_length=20, choices=Kind.choices)
    borough = models.CharField(max_length=40, blank=True)
    neighborhood = models.CharField(max_length=120, blank=True)
    address = models.CharField(max_length=300, blank=True)
    ccn = models.CharField("Medicare ID (CCN)", max_length=20, blank=True, db_index=True)
    npi = models.CharField("NPI", max_length=20, blank=True)
    scheduling_phone = models.CharField(max_length=40, blank=True)
    fax = models.CharField(max_length=40, blank=True)
    email = models.EmailField(blank=True)
    price_source_url = models.URLField(max_length=500, blank=True)
    # Where to ask for a self-pay estimate (often financial counseling, not scheduling).
    estimate_phone = models.CharField(max_length=40, blank=True)
    LINE_TYPES = [
        ("estimate", "Price estimates"),
        ("estimate_uninsured", "Estimates for uninsured patients"),
        ("good_faith_estimate", "Good Faith Estimate requests"),
        ("financial_counseling", "Financial counseling"),
        ("financial_services", "Financial services"),
        ("financial_advisory", "Financial advisory"),
        ("financial_assistance", "Financial assistance"),
        ("charges_questions", "Questions about charges"),
        ("billing", "Patient billing"),
        ("admitting", "Admitting"),
    ]
    contact_line_type = models.CharField(max_length=40, blank=True, choices=LINE_TYPES)
    contact_notes = models.TextField(blank=True)
    contact_source_url = models.URLField(max_length=500, blank=True)
    contacts_checked_on = models.DateField(null=True, blank=True)

    def __str__(self):
        return self.name


class Price(models.Model):
    class Source(models.TextChoices):
        HOSPITAL_FILE = "hospital_file", "Hospital price file"
        DPC_RATE = "dpc_rate", "Practice's negotiated rate"
        CASH_CENTER = "cash_center", "Posted cash price"
        QUOTE = "quote", "Written quote"

    provider = models.ForeignKey(Provider, on_delete=models.CASCADE, related_name="prices")
    service = models.ForeignKey(Service, on_delete=models.CASCADE, related_name="prices")
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    list_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    source = models.CharField(max_length=20, choices=Source.choices)
    # Set only for a practice's private negotiated rates; those are visible to that practice alone.
    practice = models.ForeignKey(Practice, on_delete=models.CASCADE, null=True, blank=True, related_name="rates")
    as_of = models.DateField()
    looks_unusual = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["provider", "service", "source", "practice"], name="one_price_per_source"
            )
        ]

    def __str__(self):
        return f"{self.provider} · {self.service.code} · ${self.amount}"


def new_reply_token() -> str:
    return secrets.token_hex(4)


class Request(models.Model):
    class Status(models.TextChoices):
        OPTIONS = "options", "Choosing a provider"
        TO_SEND = "to_send", "Request being sent"
        AWAITING_REPLY = "awaiting_reply", "Waiting for provider"
        ESTIMATE_RECEIVED = "estimate_received", "Estimate received"
        BOOKED = "booked", "Booked"
        CANCELLED = "cancelled", "Cancelled"

    practice = models.ForeignKey(Practice, on_delete=models.CASCADE, related_name="requests")
    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="requests")
    service = models.ForeignKey(Service, on_delete=models.PROTECT, related_name="requests")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)
    order_document = models.FileField(upload_to="orders/", blank=True)
    clinical_notes = models.TextField(blank=True, help_text="Anything the provider needs from the order.")
    availability = models.CharField(max_length=300, blank=True)
    boroughs = models.CharField(max_length=200, blank=True, help_text="Comma-separated; blank means anywhere.")
    status = models.CharField(max_length=30, choices=Status.choices, default=Status.OPTIONS)
    chosen_price = models.ForeignKey(Price, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    quoted_amount = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    reply_token = models.CharField(max_length=16, default=new_reply_token, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]

    @property
    def tag(self) -> str:
        """Put in every outbound subject so replies can be matched."""
        return f"[REQ-{self.pk}]"

    def reply_address(self) -> str:
        domain = getattr(settings, "INBOUND_EMAIL_DOMAIN", "")
        return f"req-{self.pk}-{self.reply_token}@{domain}" if domain else ""

    def __str__(self):
        return f"#{self.pk} {self.service.name} for {self.patient}"

    def borough_list(self):
        return [b.strip() for b in self.boroughs.split(",") if b.strip()]


class OutreachEvent(models.Model):
    class Channel(models.TextChoices):
        EMAIL = "email", "Email"
        FAX = "fax", "Fax"
        PHONE = "phone", "Phone"
        SMS = "sms", "Text message"
        NOTE = "note", "Internal note"

    class Direction(models.TextChoices):
        OUT = "out", "Outbound"
        IN = "in", "Inbound"
        DRAFT = "draft", "Draft, not sent"

    class Purpose(models.TextChoices):
        REQUEST = "request", "Appointment request"
        FOLLOW_UP = "follow_up", "Follow-up"
        REPLY = "reply", "Provider reply"
        PATIENT_TEXT = "patient_text", "Text to patient"
        NOTE = "note", "Note"

    class Delivery(models.TextChoices):
        NONE = "", "Not sent by the platform"
        SENT = "sent", "Sent"
        FAILED = "failed", "Failed"

    request = models.ForeignKey(Request, on_delete=models.CASCADE, related_name="events")
    channel = models.CharField(max_length=10, choices=Channel.choices)
    direction = models.CharField(max_length=10, choices=Direction.choices)
    to = models.CharField(max_length=200, blank=True)
    subject = models.CharField(max_length=300, blank=True)
    body = models.TextField()
    purpose = models.CharField(max_length=20, choices=Purpose.choices, default=Purpose.NOTE)
    delivery = models.CharField(max_length=10, choices=Delivery.choices, default="", blank=True)
    external_id = models.CharField(max_length=200, blank=True)
    error = models.TextField(blank=True)
    attachment = models.FileField(upload_to="messages/", blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]


class Estimate(models.Model):
    """The provider's written Good Faith Estimate: what makes the price enforceable."""

    request = models.ForeignKey(Request, on_delete=models.CASCADE, related_name="estimates")
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    appointment_at = models.DateTimeField(null=True, blank=True)
    document = models.FileField(upload_to="estimates/", blank=True)
    in_writing = models.BooleanField(default=True)
    notes = models.TextField(blank=True)
    received_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-received_at"]

    @property
    def over_quote(self) -> Decimal:
        quoted = self.request.quoted_amount or Decimal("0")
        return max(Decimal("0"), self.amount - quoted)


class Task(models.Model):
    """Work for a person on the team: the human half of the agent."""

    class Kind(models.TextChoices):
        SEND = "send", "Review and send the request"
        FOLLOW_UP = "follow_up", "Call the provider"
        CHECK_ESTIMATE = "check_estimate", "Check the estimate"
        CHECK_REPLY = "check_reply", "Confirm what the provider replied"
        MATCH_REPLY = "match_reply", "Match an unmatched reply"
        REACH_PATIENT = "reach_patient", "Booking text failed: reach the patient"

    request = models.ForeignKey(Request, on_delete=models.CASCADE, related_name="tasks", null=True, blank=True)
    inbound = models.ForeignKey("InboundMessage", on_delete=models.CASCADE, null=True, blank=True, related_name="tasks")
    kind = models.CharField(max_length=20, choices=Kind.choices)
    due_at = models.DateTimeField()
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    done_at = models.DateTimeField(null=True, blank=True)
    outcome = models.TextField(blank=True)

    class Meta:
        ordering = ["done_at", "due_at"]

    def __str__(self):
        return f"{self.get_kind_display()} · request #{self.request_id}"


class AuditLog(models.Model):
    """Who looked at or changed patient data, and when."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)
    method = models.CharField(max_length=10)
    path = models.CharField(max_length=500)
    status_code = models.PositiveSmallIntegerField()
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-at"]


class InboundMessage(models.Model):
    """Every email or fax that arrives, matched to a request when possible.
    `reading` holds the AI's structured reading of it, for a person to confirm."""

    channel = models.CharField(max_length=10, choices=OutreachEvent.Channel.choices)
    request = models.ForeignKey(Request, on_delete=models.SET_NULL, null=True, blank=True, related_name="inbound")
    sender = models.CharField(max_length=200, blank=True)
    recipient = models.CharField(max_length=200, blank=True)
    subject = models.CharField(max_length=300, blank=True)
    body = models.TextField(blank=True)
    attachment = models.FileField(upload_to="inbound/", blank=True)
    matched_by = models.CharField(max_length=40, blank=True)
    reading = models.JSONField(null=True, blank=True)
    reading_error = models.TextField(blank=True)
    received_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-received_at"]

    def __str__(self):
        return f"{self.get_channel_display()} from {self.sender} at {self.received_at:%b %d %H:%M}"


class StoredFile(models.Model):
    """An uploaded file kept in the database (used on hosts without a lasting disk)."""

    name = models.CharField(max_length=300, unique=True)
    content = models.BinaryField()
    content_type = models.CharField(max_length=100, blank=True)
    size = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name
