"""Inbound replies: match each email or fax to its request, log it, and have
the agent read it so a person can confirm in one step.

Matching, most reliable first:
1. The reply address req-<id>-<token>@INBOUND_EMAIL_DOMAIN
2. The [REQ-<id>] tag in the subject (or anywhere in a fax's text)
3. For faxes, the sender's number matching the chosen provider's fax on a
   request that is waiting for a reply (only if exactly one matches)

Anything unmatched becomes a job for the team to match by hand.
"""
import base64
import hashlib
import hmac
import logging
import re
from datetime import timedelta

from django.conf import settings
from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone

from . import agents
from .models import InboundMessage, OutreachEvent, Request, Task

log = logging.getLogger(__name__)

ADDRESS_RE = re.compile(r"req-(\d+)-([0-9a-f]{8})@", re.I)
TAG_RE = re.compile(r"\[REQ-(\d+)\]", re.I)


def valid_signature(raw_body: bytes, signature: str) -> bool:
    """HMAC-SHA256 of the raw body with INBOUND_WEBHOOK_SECRET, hex encoded."""
    secret = settings.INBOUND_WEBHOOK_SECRET
    if not secret or not signature:
        return False
    expected = hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature.strip().lower())


def _digits(s: str) -> str:
    d = "".join(c for c in s if c.isdigit())
    return d[-10:]


def match(channel: str, sender: str, recipient: str, subject: str, body: str) -> tuple[Request | None, str]:
    m = ADDRESS_RE.search(recipient or "")
    if m:
        r = Request.objects.filter(pk=int(m.group(1)), reply_token=m.group(2).lower()).first()
        if r:
            return r, "reply address"
    for text, how in ((subject, "subject tag"), (body if channel == "fax" else "", "tag in fax")):
        m = TAG_RE.search(text or "")
        if m:
            r = Request.objects.filter(pk=int(m.group(1))).first()
            if r:
                return r, how
    if channel == "fax" and _digits(sender):
        waiting = [
            r for r in Request.objects.filter(status=Request.Status.AWAITING_REPLY).select_related("chosen_price__provider")
            if r.chosen_price and _digits(r.chosen_price.provider.fax) == _digits(sender)
        ]
        if len(waiting) == 1:
            return waiting[0], "sender fax number"
    return None, ""


def receive(*, channel: str, sender: str = "", recipient: str = "", subject: str = "", body: str = "",
            attachment_name: str = "", attachment_b64: str = "", model=None) -> InboundMessage:
    """Store an inbound message, match it, and queue the right job."""
    with transaction.atomic():
        request, how = match(channel, sender, recipient, subject, body)
        msg = InboundMessage(channel=channel, request=request, sender=sender[:200], recipient=recipient[:200],
                             subject=subject[:300], body=body, matched_by=how)
        if attachment_b64:
            msg.attachment.save(attachment_name or "attachment", ContentFile(base64.b64decode(attachment_b64)), save=False)
        msg.save()
        if request is None:
            Task.objects.create(inbound=msg, kind=Task.Kind.MATCH_REPLY, due_at=timezone.now() + timedelta(hours=2))
            return msg
        OutreachEvent.objects.create(
            request=request, channel=channel, direction=OutreachEvent.Direction.IN, purpose=OutreachEvent.Purpose.REPLY,
            to=sender[:200], subject=subject[:300], body=body or "(attachment only)",
            **({"attachment": msg.attachment.name} if msg.attachment else {}),
        )
    attach_reading(msg, model=model)
    if request.status == Request.Status.AWAITING_REPLY:
        Task.objects.create(request=request, inbound=msg, kind=Task.Kind.CHECK_REPLY, due_at=timezone.now() + timedelta(hours=2))
    return msg


def attach_reading(msg: InboundMessage, model=None) -> None:
    """Ask the agent to read a matched reply. Failures are recorded, never raised:
    the team can always read the message themselves."""
    r = msg.request
    if r is None or not (model or agents.reply_reading_enabled()) or not (msg.body or "").strip():
        return
    try:
        reading = agents.read_reply(
            service_name=r.service.name, service_code=r.service.code, quoted_amount=r.quoted_amount,
            provider=r.chosen_price.provider.name if r.chosen_price else "the provider",
            subject=msg.subject, body=msg.body, model=model,
        )
        msg.reading = reading.model_dump(mode="json")
        msg.reading_error = ""
    except Exception as e:  # noqa: BLE001 - any model failure falls back to a person reading it
        log.warning("Reply reading failed for inbound %s: %s", msg.pk, e)
        msg.reading_error = str(e)[:2000]
    msg.save(update_fields=["reading", "reading_error"])


@transaction.atomic
def assign(msg: InboundMessage, request: Request, user) -> None:
    """A person matched an unmatched reply by hand."""
    msg.request, msg.matched_by = request, f"by {user}"
    msg.save()
    OutreachEvent.objects.create(
        request=request, channel=msg.channel, direction=OutreachEvent.Direction.IN, purpose=OutreachEvent.Purpose.REPLY,
        to=msg.sender, subject=msg.subject, body=msg.body or "(attachment only)", created_by=user,
        **({"attachment": msg.attachment.name} if msg.attachment else {}),
    )
    msg.tasks.filter(kind=Task.Kind.MATCH_REPLY, done_at__isnull=True).update(
        done_at=timezone.now(), owner=user, outcome=f"Matched to request #{request.pk}")
    if request.status == Request.Status.AWAITING_REPLY:
        Task.objects.create(request=request, inbound=msg, kind=Task.Kind.CHECK_REPLY, due_at=timezone.now() + timedelta(hours=2))
    transaction.on_commit(lambda: attach_reading(msg))
