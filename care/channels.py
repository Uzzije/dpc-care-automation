"""Outbound delivery for email, fax and text messages.

Each channel has a backend chosen in settings.CHANNEL_BACKENDS, so the pilot
can start with console backends and switch to vendors that sign a BAA without
touching the workflow. A backend sends one message and returns the vendor's
message id, or raises DeliveryError.

    CHANNEL_BACKENDS = {
        "email": "care.channels.EmailBackend",       # Django email, so any SMTP or API provider
        "fax": "care.channels.ConsoleFaxBackend",    # replace with your fax vendor's adapter
        "sms": "care.channels.ConsoleSmsBackend",    # replace with your SMS vendor's adapter
    }
"""
import logging
import uuid
from dataclasses import dataclass, field

from django.conf import settings
from django.core.mail import EmailMessage
from django.utils.module_loading import import_string

log = logging.getLogger(__name__)


class DeliveryError(Exception):
    pass


@dataclass
class Outbound:
    to: str
    body: str
    subject: str = ""
    reply_to: str = ""
    from_name: str = ""
    attachments: list = field(default_factory=list)  # Django FieldFile objects


class Backend:
    def send(self, msg: Outbound) -> str:
        raise NotImplementedError


class EmailBackend(Backend):
    """Sends through Django's configured EMAIL_BACKEND. In production point it
    at an email provider that will sign a BAA."""

    def send(self, msg: Outbound) -> str:
        if "@" not in msg.to:
            raise DeliveryError(f"{msg.to!r} is not an email address.")
        from_email = settings.DEFAULT_FROM_EMAIL
        if msg.from_name:
            from_email = f'"{msg.from_name} via Cash Care Requests" <{settings.DEFAULT_FROM_EMAIL}>'
        email = EmailMessage(
            subject=msg.subject, body=msg.body, from_email=from_email, to=[msg.to],
            reply_to=[msg.reply_to] if msg.reply_to else None,
            headers={"Message-ID": f"<{uuid.uuid4()}@{settings.DEFAULT_FROM_EMAIL.split('@')[-1]}>"},
        )
        for f in msg.attachments:
            if f:
                f.open("rb")
                email.attach(f.name.rsplit("/", 1)[-1], f.read())
                f.close()
        try:
            email.send(fail_silently=False)
        except Exception as e:  # noqa: BLE001 - surface any transport error to the ops console
            raise DeliveryError(str(e)) from e
        return email.extra_headers["Message-ID"]


class ConsoleFaxBackend(Backend):
    """Logs instead of faxing. Write an adapter with the same `send` for your fax vendor."""

    def send(self, msg: Outbound) -> str:
        digits = "".join(c for c in msg.to if c.isdigit())
        if len(digits) < 10:
            raise DeliveryError(f"{msg.to!r} is not a fax number.")
        log.info("FAX to %s: %s (%d attachments)", msg.to, msg.subject, len(msg.attachments))
        return f"console-fax-{uuid.uuid4().hex[:12]}"


class ConsoleSmsBackend(Backend):
    """Logs instead of texting. Write an adapter with the same `send` for your SMS vendor."""

    def send(self, msg: Outbound) -> str:
        digits = "".join(c for c in msg.to if c.isdigit())
        if len(digits) < 10:
            raise DeliveryError(f"{msg.to!r} is not a phone number.")
        log.info("SMS to %s: %s", msg.to, msg.body)
        return f"console-sms-{uuid.uuid4().hex[:12]}"


def backend_for(channel: str) -> Backend:
    path = settings.CHANNEL_BACKENDS.get(channel)
    if not path:
        raise DeliveryError(f"No backend configured for {channel}.")
    return import_string(path)()


def deliver(channel: str, msg: Outbound) -> str:
    return backend_for(channel).send(msg)
