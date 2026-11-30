"""AI agents (PydanticAI). Each one only proposes; a person confirms before
anything changes a request.

- read_reply: turns a provider's email or fax into a structured reading
  (slot, estimate, declined, what's missing) that pre-fills the ops form.
- suggest_services: picks billing codes when keyword matching finds nothing.

Both are off unless settings.LLM_MODEL is set. read_reply also needs
settings.LLM_PHI_ALLOWED, because replies contain patient data and must only
go to a model provider that has signed a BAA.
"""
from datetime import datetime
from decimal import Decimal
from typing import Literal

from django.conf import settings
from pydantic import BaseModel, Field
from pydantic_ai import Agent


class ReplyReading(BaseModel):
    """What the provider's reply says, in the terms the ops form needs."""

    outcome: Literal["confirmed", "estimate_only", "slot_only", "declined", "needs_info", "other"] = Field(
        description="confirmed = slot and estimate both given; estimate_only / slot_only = one of them; "
        "declined = won't book at this price or at all; needs_info = asks us for something; other = none of these."
    )
    appointment_at: datetime | None = Field(None, description="Appointment date and time, local New York time, if given.")
    estimate_amount: Decimal | None = Field(None, description="Total Good Faith Estimate in dollars for this provider, if given.")
    estimate_in_writing: bool = Field(False, description="True only if the estimate itself is written in or attached to this message.")
    other_billers: list[str] = Field(default_factory=list, description="Other providers who will bill separately, with amounts if stated.")
    requested_from_us: list[str] = Field(default_factory=list, description="Anything the provider asks us to send or do.")
    decline_reason: str = Field("", description="Why they declined, if they did.")
    summary: str = Field(description="One or two plain sentences for the team.")


REPLY_INSTRUCTIONS = """You read replies from hospitals, imaging centers and clinics to a
self-pay appointment request sent by a primary care practice. Extract only what the
message actually says. Never guess an amount or a date. If the price differs from the
quoted price, report the amount they gave. A price only counts as an estimate if it is
for this patient and this service. Quote nothing you weren't given."""


def _model():
    return settings.LLM_MODEL or None


reply_agent = Agent(None, output_type=ReplyReading, instructions=REPLY_INSTRUCTIONS, retries=2)


def reply_reading_enabled() -> bool:
    return bool(settings.LLM_MODEL) and settings.LLM_PHI_ALLOWED


def read_reply(*, service_name: str, service_code: str, quoted_amount: Decimal | None, provider: str,
               subject: str, body: str, model=None) -> ReplyReading:
    """`model` overrides settings (tests pass a fake model)."""
    prompt = (
        f"Our request: {service_name} (CPT {service_code}) at {provider}, quoted cash price "
        f"{'$' + format(quoted_amount, ',.2f') if quoted_amount else 'unknown'}.\n\n"
        f"Their reply:\nSubject: {subject}\n\n{body[:20000]}"
    )
    return reply_agent.run_sync(prompt, model=model or _model()).output


class ServiceSuggestion(BaseModel):
    codes: list[str] = Field(description="Up to 3 billing codes from the list, best first. Empty if none fit.")


service_agent = Agent(
    None, output_type=ServiceSuggestion, retries=1,
    instructions="Match a doctor's or patient's plain description of needed care to services from the list given. "
    "Return only codes that appear in the list.",
)


def suggest_services(query: str, catalog: list[tuple[str, str]], model=None) -> list[str]:
    """catalog = [(code, name)]. Returns codes from the catalog only."""
    if not (model or settings.LLM_MODEL):
        return []
    listing = "\n".join(f"{code}: {name}" for code, name in catalog)
    out = service_agent.run_sync(f"Services:\n{listing}\n\nNeeded: {query[:500]}", model=model or _model()).output
    known = {c for c, _ in catalog}
    return [c for c in out.codes if c in known][:3]
