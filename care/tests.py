import json
from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase

from . import workflow
from .models import AuditLog, OutreachEvent, Patient, Practice, Price, Provider, Request, Service, StaffProfile, Task
from .rates import import_rates


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("load_services", verbosity=0)
        User = get_user_model()
        cls.practice = Practice.objects.create(name="Bay Ridge DPC", phone="718-555-0100", fax="718-555-0101")
        cls.other = Practice.objects.create(name="Other DPC")
        cls.doctor = User.objects.create_user("doc", password="x-very-long-pass")
        StaffProfile.objects.create(user=cls.doctor, practice=cls.practice)
        cls.outsider = User.objects.create_user("outsider", password="x-very-long-pass")
        StaffProfile.objects.create(user=cls.outsider, practice=cls.other)
        cls.ops = User.objects.create_user("ops", password="x-very-long-pass", is_staff=True)
        cls.mri = Service.objects.get(code="73721")
        cls.h1 = Provider.objects.create(name="Pricey Hospital", kind="hospital", borough="Manhattan", fax="212-555-0199")
        cls.h2 = Provider.objects.create(name="Cheap Hospital", kind="hospital", borough="Brooklyn", email="sched@cheap.example")
        cls.h3 = Provider.objects.create(name="Glitch Hospital", kind="hospital", borough="Brooklyn")
        today = date(2026, 1, 29)
        cls.p1 = Price.objects.create(provider=cls.h1, service=cls.mri, amount=Decimal("2400"), source="hospital_file", as_of=today)
        cls.p2 = Price.objects.create(provider=cls.h2, service=cls.mri, amount=Decimal("510"), source="hospital_file", as_of=today)
        cls.p3 = Price.objects.create(provider=cls.h3, service=cls.mri, amount=Decimal("30"), source="hospital_file", as_of=today, looks_unusual=True)
        cls.patient = Patient.objects.create(practice=cls.practice, first_name="Ana", last_name="Diaz", date_of_birth=date(1985, 4, 2), phone="917-555-0123")

    def new_request(self, **kw):
        return workflow.create_request(practice=self.practice, user=self.doctor, patient=self.patient, service=self.mri, **kw)


class MatchingTests(Base):
    def test_plain_words_find_the_service(self):
        self.assertEqual(workflow.match_services("MRI of my knee")[0].code, "73721")
        self.assertEqual(workflow.match_services("cholesterol blood work")[0].code, "80061")
        self.assertEqual(workflow.match_services("ct belly with contrast")[0].code, "74177")

    def test_nonsense_matches_nothing(self):
        self.assertEqual(workflow.match_services("xyzzy"), [])


class OptionTests(Base):
    def test_cheapest_first_unusual_last(self):
        names = [o.price.provider.name for o in workflow.rank_options(self.new_request())]
        self.assertEqual(names, ["Cheap Hospital", "Pricey Hospital", "Glitch Hospital"])

    def test_borough_filter(self):
        names = [o.price.provider.name for o in workflow.rank_options(self.new_request(boroughs="Manhattan"))]
        self.assertEqual(names, ["Pricey Hospital"])

    def test_practice_rates_are_private(self):
        result = import_rates(self.practice, "provider,service_code,amount,borough,kind\nBrooklyn Open MRI,73721,$425,Brooklyn,imaging")
        self.assertEqual(result, {"imported": 1, "errors": []})
        mine = workflow.rank_options(self.new_request())
        self.assertEqual(mine[0].price.provider.name, "Brooklyn Open MRI")
        self.assertEqual(mine[0].note, "Your negotiated rate")
        other_patient = Patient.objects.create(practice=self.other, first_name="B", last_name="C", date_of_birth=date(1990, 1, 1))
        theirs = workflow.create_request(practice=self.other, user=self.outsider, patient=other_patient, service=self.mri)
        self.assertNotIn("Brooklyn Open MRI", [o.price.provider.name for o in workflow.rank_options(theirs)])

    def test_bad_rate_rows_are_reported(self):
        result = import_rates(self.practice, "provider,service_code,amount\nX,99999,10\nY,73721,abc")
        self.assertEqual(result["imported"], 0)
        self.assertEqual(len(result["errors"]), 2)


class LifecycleTests(Base):
    def test_full_path_to_booking(self):
        r = self.new_request(availability="Weekday mornings")
        draft = workflow.choose_provider(r, self.p2, self.doctor)
        self.assertEqual(r.status, Request.Status.TO_SEND)
        self.assertIn("$510.00", draft.body)
        self.assertIn("Good Faith Estimate", draft.body)
        self.assertIn("Bay Ridge DPC", draft.body)
        self.assertEqual(draft.channel, "email")  # no fax on file, so email
        self.assertTrue(r.tasks.filter(kind=Task.Kind.SEND, done_at__isnull=True).exists())

        workflow.mark_sent(r, self.ops)
        self.assertEqual(r.status, Request.Status.AWAITING_REPLY)
        self.assertTrue(r.tasks.filter(kind=Task.Kind.FOLLOW_UP, done_at__isnull=True).exists())

        workflow.log_estimate(r, self.ops, amount=Decimal("510"))
        self.assertEqual(r.status, Request.Status.ESTIMATE_RECEIVED)
        self.assertFalse(r.tasks.filter(kind=Task.Kind.CHECK_ESTIMATE).exists())

        sms = workflow.approve(r, self.doctor)
        self.assertEqual(r.status, Request.Status.BOOKED)
        self.assertEqual(sms.channel, "sms")
        self.assertIn("$510.00", sms.body)

    def test_estimate_over_quote_needs_a_check_and_can_be_declined(self):
        r = self.new_request()
        workflow.choose_provider(r, self.p2, self.doctor)
        workflow.mark_sent(r, self.ops)
        est = workflow.log_estimate(r, self.ops, amount=Decimal("900"))
        self.assertEqual(est.over_quote, Decimal("390"))
        self.assertTrue(r.tasks.filter(kind=Task.Kind.CHECK_ESTIMATE).exists())
        workflow.reject_estimate(r, self.doctor, "Too high")
        self.assertEqual(r.status, Request.Status.OPTIONS)
        self.assertIsNone(r.chosen_price)
        self.assertFalse(r.tasks.filter(done_at__isnull=True).exists())

    def test_unwritten_estimate_cannot_be_booked(self):
        r = self.new_request()
        workflow.choose_provider(r, self.p1, self.doctor)
        workflow.mark_sent(r, self.ops)
        workflow.log_estimate(r, self.ops, amount=Decimal("2400"), in_writing=False)
        with self.assertRaises(workflow.WorkflowError):
            workflow.approve(r, self.doctor)

    def test_steps_out_of_order_are_refused(self):
        r = self.new_request()
        with self.assertRaises(workflow.WorkflowError):
            workflow.mark_sent(r, self.ops)
        with self.assertRaises(workflow.WorkflowError):
            workflow.approve(r, self.doctor)

    def test_another_practices_rate_cannot_be_chosen(self):
        import_rates(self.other, "provider,service_code,amount\nSecret MRI,73721,100")
        secret = Price.objects.get(provider__name="Secret MRI")
        with self.assertRaises(workflow.WorkflowError):
            workflow.choose_provider(self.new_request(), secret, self.doctor)


class AccessTests(Base):
    def test_api_is_scoped_to_the_practice(self):
        r = self.new_request()
        self.client.force_login(self.outsider)
        self.assertEqual(self.client.get(f"/api/requests/{r.pk}").status_code, 404)
        self.assertEqual(self.client.get(f"/requests/{r.pk}/").status_code, 404)
        self.client.force_login(self.doctor)
        resp = self.client.get(f"/api/requests/{r.pk}/options")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()[0]["provider"], "Cheap Hospital")

    def test_ops_endpoints_need_a_team_login(self):
        r = self.new_request()
        workflow.choose_provider(r, self.p2, self.doctor)
        self.client.force_login(self.doctor)
        self.assertEqual(self.client.post(f"/api/ops/requests/{r.pk}/sent").status_code, 403)
        self.assertEqual(self.client.get("/ops/").status_code, 302)  # redirected to admin login

    def test_views_are_audited(self):
        self.client.force_login(self.doctor)
        self.client.get("/requests/")
        self.assertTrue(AuditLog.objects.filter(user=self.doctor, path="/requests/").exists())

    def test_web_flow_end_to_end(self):
        self.client.force_login(self.doctor)
        resp = self.client.post("/requests/new/", {"need": "knee mri"})
        self.assertContains(resp, "MRI of the knee")
        resp = self.client.post("/requests/new/", {
            "need": "knee mri", "service_code": "73721", "first_name": "Sam", "last_name": "Lee",
            "date_of_birth": "1990-02-03", "phone": "917-555-0000", "boroughs": ["Brooklyn"],
        })
        r = Request.objects.get(patient__last_name="Lee")
        self.assertRedirects(resp, f"/requests/{r.pk}/")
        page = self.client.get(f"/requests/{r.pk}/")
        self.assertContains(page, "Cheap Hospital")
        self.assertNotContains(page, "Pricey Hospital")  # Manhattan filtered out
        self.client.post(f"/requests/{r.pk}/choose/", {"price_id": self.p2.pk})
        r.refresh_from_db()
        self.assertEqual(r.status, Request.Status.TO_SEND)

        self.client.force_login(self.ops)
        self.assertContains(self.client.get("/ops/"), "Review and send the request")
        self.client.post(f"/ops/requests/{r.pk}/", {"action": "sent", "channel": "email", "to": "sched@cheap.example"})
        self.client.post(f"/ops/requests/{r.pk}/", {"action": "estimate", "amount": "510", "appointment_at": "2026-12-03T09:30", "in_writing": "on"})
        r.refresh_from_db()
        self.assertEqual(r.status, Request.Status.ESTIMATE_RECEIVED)

        self.client.force_login(self.doctor)
        self.client.post(f"/requests/{r.pk}/approve/")
        r.refresh_from_db()
        self.assertEqual(r.status, Request.Status.BOOKED)
        self.assertTrue(r.events.filter(channel="sms", direction="out").exists())


# ---------------- Outreach phase: sending, inbound replies, agent ----------------

import base64
import hashlib
import hmac
from datetime import timedelta

from django.core import mail
from django.core.files.base import ContentFile
from django.test import override_settings
from django.utils import timezone
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from . import agents, inbound
from .models import InboundMessage

SECRET = "test-secret"


def fake_model(payload):
    """A PydanticAI model that always answers with `payload` as its structured output."""
    def respond(messages, info: AgentInfo):
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, payload)])
    return FunctionModel(respond)


def sign(body: bytes) -> str:
    return hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()


@override_settings(INBOUND_EMAIL_DOMAIN="in.example.com", INBOUND_WEBHOOK_SECRET=SECRET, DEFAULT_FROM_EMAIL="requests@example.com")
class SendingTests(Base):
    def chosen(self, price=None):
        r = self.new_request()
        r.order_document.save("order.pdf", ContentFile(b"%PDF-1.4 order"), save=True)
        workflow.choose_provider(r, price or self.p2, self.doctor)
        return r

    def test_email_send_carries_tag_reply_address_and_order(self):
        r = self.chosen()
        workflow.send_request(r, self.ops, channel="email", to="sched@cheap.example")
        self.assertEqual(r.status, Request.Status.AWAITING_REPLY)
        self.assertEqual(len(mail.outbox), 1)
        m = mail.outbox[0]
        self.assertIn(f"[REQ-{r.pk}]", m.subject)
        self.assertEqual(m.reply_to, [f"req-{r.pk}-{r.reply_token}@in.example.com"])
        self.assertIn("Bay Ridge DPC", m.from_email)
        self.assertEqual(len(m.attachments), 1)
        sent = r.events.get(purpose=OutreachEvent.Purpose.REQUEST)
        self.assertEqual((sent.direction, sent.delivery), ("out", "sent"))
        self.assertTrue(r.tasks.filter(kind=Task.Kind.FOLLOW_UP, done_at__isnull=True).exists())

    def test_edited_draft_is_what_gets_sent(self):
        r = self.chosen()
        workflow.send_request(r, self.ops, channel="email", to="sched@cheap.example", subject="Custom", body="Edited body")
        self.assertTrue(mail.outbox[0].subject.startswith(f"[REQ-{r.pk}]"))
        self.assertEqual(mail.outbox[0].body, "Edited body")

    def test_failed_send_keeps_request_waiting_to_send(self):
        r = self.chosen()
        with self.assertRaises(workflow.WorkflowError):
            workflow.send_request(r, self.ops, channel="email", to="not-an-address")
        r.refresh_from_db()
        self.assertEqual(r.status, Request.Status.TO_SEND)
        draft = r.events.get(direction="draft")
        self.assertEqual(draft.delivery, "failed")
        self.assertTrue(draft.error)

    def test_fax_send(self):
        r = self.chosen(self.p1)
        workflow.send_request(r, self.ops, channel="fax", to="212-555-0199")
        self.assertEqual(r.status, Request.Status.AWAITING_REPLY)
        self.assertTrue(r.events.get(purpose="request").external_id.startswith("console-fax-"))

    @override_settings(AUTO_FOLLOW_UP=True, FOLLOW_UP_AFTER_HOURS=24)
    def test_one_reminder_after_no_reply(self):
        r = self.chosen()
        workflow.send_request(r, self.ops, channel="email", to="sched@cheap.example")
        r.events.filter(purpose="request").update(created_at=timezone.now() - timedelta(hours=30))
        call_command("send_followups", verbosity=0)
        call_command("send_followups", verbosity=0)
        self.assertEqual(r.events.filter(purpose="follow_up").count(), 1)
        self.assertEqual(len(mail.outbox), 2)
        self.assertTrue(mail.outbox[1].subject.startswith("Re: "))

    def test_failed_patient_text_still_books_and_queues_a_job(self):
        self.patient.phone = ""
        self.patient.save()
        r = self.chosen()
        workflow.send_request(r, self.ops, channel="email", to="sched@cheap.example")
        workflow.log_estimate(r, self.ops, amount=Decimal("510"))
        event = workflow.approve(r, self.doctor)
        self.assertEqual(r.status, Request.Status.BOOKED)
        self.assertEqual(event.delivery, "failed")
        self.assertTrue(r.tasks.filter(kind=Task.Kind.REACH_PATIENT).exists())

    def test_provider_declined_returns_to_options(self):
        r = self.chosen()
        workflow.send_request(r, self.ops, channel="email", to="sched@cheap.example")
        workflow.provider_declined(r, self.ops, "Won't honor the file price")
        self.assertEqual(r.status, Request.Status.OPTIONS)
        self.assertIsNone(r.chosen_price)
        self.assertFalse(r.tasks.filter(done_at__isnull=True).exists())


@override_settings(INBOUND_EMAIL_DOMAIN="in.example.com", INBOUND_WEBHOOK_SECRET=SECRET, LLM_MODEL="", LLM_PHI_ALLOWED=False)
class InboundTests(Base):
    def waiting(self, price=None):
        r = self.new_request()
        workflow.choose_provider(r, price or self.p2, self.doctor)
        workflow.send_request(r, self.ops, channel="email", to="sched@cheap.example")
        return r

    def post(self, path, payload, signature=None):
        body = json.dumps(payload).encode()
        return self.client.post(path, body, content_type="application/json",
                                HTTP_X_SIGNATURE=signature if signature is not None else sign(body))

    def test_webhook_rejects_bad_signature(self):
        resp = self.post("/hooks/inbound/email/", {"from": "x@y.z"}, signature="nope")
        self.assertEqual(resp.status_code, 403)
        self.assertFalse(InboundMessage.objects.exists())

    def test_reply_address_match_creates_event_and_check_job(self):
        r = self.waiting()
        resp = self.post("/hooks/inbound/email/", {
            "from": "sched@cheap.example", "to": r.reply_address(), "subject": "Re: your request",
            "text": "We can see her Dec 3 at 9:30am. Estimate attached: $510.",
            "attachments": [{"filename": "gfe.pdf", "content_b64": base64.b64encode(b"%PDF gfe").decode()}],
        })
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.json()["matched_by"], "reply address")
        msg = InboundMessage.objects.get()
        self.assertEqual(msg.request, r)
        self.assertTrue(msg.attachment)
        self.assertIsNone(msg.reading)  # agent off by default
        self.assertTrue(r.events.filter(purpose="reply", direction="in").exists())
        self.assertTrue(r.tasks.filter(kind=Task.Kind.CHECK_REPLY, done_at__isnull=True).exists())

    def test_wrong_token_does_not_match(self):
        r = self.waiting()
        msg = inbound.receive(channel="email", recipient=f"req-{r.pk}-deadbeef@in.example.com", body="hi")
        self.assertIsNone(msg.request)
        self.assertTrue(msg.tasks.filter(kind=Task.Kind.MATCH_REPLY).exists())

    def test_subject_tag_and_fax_number_matching(self):
        r = self.waiting()
        by_tag = inbound.receive(channel="email", subject=f"RE: [REQ-{r.pk}] request", body="ok")
        self.assertEqual((by_tag.request, by_tag.matched_by), (r, "subject tag"))
        r2 = self.new_request()
        workflow.choose_provider(r2, self.p1, self.doctor)
        workflow.send_request(r2, self.ops, channel="fax", to="212-555-0199")
        by_fax = inbound.receive(channel="fax", sender="+1 (212) 555-0199", body="scanned reply")
        self.assertEqual((by_fax.request, by_fax.matched_by), (r2, "sender fax number"))

    def test_unmatched_reply_can_be_assigned(self):
        r = self.waiting()
        msg = inbound.receive(channel="fax", sender="000", body="who is this for?")
        self.assertIsNone(msg.request)
        self.client.force_login(self.ops)
        self.ops.is_staff = True
        resp = self.client.post(f"/ops/inbound/{msg.pk}/", {"request_id": r.pk})
        self.assertRedirects(resp, f"/ops/requests/{r.pk}/", fetch_redirect_response=False)
        msg.refresh_from_db()
        self.assertEqual(msg.request, r)
        self.assertTrue(r.tasks.filter(kind=Task.Kind.CHECK_REPLY).exists())
        self.assertFalse(msg.tasks.filter(kind=Task.Kind.MATCH_REPLY, done_at__isnull=True).exists())

    def test_agent_reading_prefills_the_ops_form(self):
        r = self.waiting()
        model = fake_model({
            "outcome": "confirmed", "appointment_at": "2026-12-03T09:30:00", "estimate_amount": "510.00",
            "estimate_in_writing": True, "other_billers": ["Radiologist reading, $85"], "summary": "Booked Dec 3, $510 in writing.",
        })
        msg = inbound.receive(channel="email", recipient=r.reply_address(), subject="Re", body="Dec 3 9:30, GFE $510 attached", model=model)
        self.assertEqual(msg.reading["outcome"], "confirmed")
        self.assertEqual(msg.reading["estimate_amount"], "510.00")
        self.client.force_login(self.ops)
        page = self.client.get(f"/ops/requests/{r.pk}/")
        self.assertContains(page, "AI reading: Confirmed")
        self.assertContains(page, 'value="510.00"')
        self.assertContains(page, 'value="2026-12-03T09:30"')
        self.assertContains(page, "Radiologist reading, $85")
        # Nothing changes until a person saves it.
        r.refresh_from_db()
        self.assertEqual(r.status, Request.Status.AWAITING_REPLY)

    def test_agent_failure_falls_back_to_a_person(self):
        r = self.waiting()
        def broken(messages, info):
            raise RuntimeError("model down")
        msg = inbound.receive(channel="email", recipient=r.reply_address(), body="text", model=FunctionModel(broken))
        self.assertIsNone(msg.reading)
        self.assertIn("model down", msg.reading_error)
        self.assertTrue(r.tasks.filter(kind=Task.Kind.CHECK_REPLY).exists())

    @override_settings(LLM_MODEL="anthropic:claude-sonnet-5-5", LLM_PHI_ALLOWED=False)
    def test_agent_never_reads_patient_data_without_phi_permission(self):
        self.assertFalse(agents.reply_reading_enabled())
        r = self.waiting()
        msg = inbound.receive(channel="email", recipient=r.reply_address(), body="Patient Ana Diaz, $510")
        self.assertIsNone(msg.reading)
        self.assertEqual(msg.reading_error, "")


class ServiceAgentTests(Base):
    def test_ai_suggestions_are_limited_to_known_codes(self):
        model = fake_model({"codes": ["99999", "73721", "70551"]})
        codes = agents.suggest_services("my knee keeps locking up", [("73721", "MRI of the knee"), ("70551", "MRI of the brain")], model=model)
        self.assertEqual(codes, ["73721", "70551"])

    @override_settings(LLM_MODEL="")
    def test_no_model_means_no_ai_fallback(self):
        self.assertEqual(workflow.match_services("zzqx"), [])


class ProviderContactTests(TestCase):
    def test_bundled_contacts_load_by_ccn_without_erasing_hand_entries(self):
        Provider.objects.create(name="Mount Sinai Hospital", kind="hospital", ccn="330024")
        p = Provider.objects.create(name="The Brooklyn Hospital Center", kind="hospital", ccn="330056", fax="718-555-0199")
        call_command("load_provider_contacts", verbosity=0, stderr=open("/dev/null", "w"))
        ms = Provider.objects.get(ccn="330024")
        self.assertEqual((ms.estimate_phone, ms.fax), ("212-824-7274", "212-876-7775"))
        self.assertTrue(ms.contact_source_url.startswith("https://www.mountsinai.org/"))
        self.assertIsNotNone(ms.contacts_checked_on)
        p.refresh_from_db()
        self.assertEqual(p.estimate_phone, "718-250-8080")
        self.assertEqual(p.fax, "718-555-0199")  # blank CSV cell doesn't wipe a hand-entered fax

    def test_every_row_has_a_phone_and_an_https_source(self):
        import csv
        from pathlib import Path
        rows = list(csv.DictReader((Path(__file__).parent / "data" / "nyc_hospital_contacts.csv").open()))
        self.assertEqual(len(rows), 27)
        for row in rows:
            self.assertRegex(row["estimate_phone"], r"^\d{3}-\d{3}-\d{4}$", row["hospital"])
            self.assertTrue(row["source_url"].startswith("https://"), row["hospital"])
            self.assertIn(row["line_type"], dict(Provider.LINE_TYPES), row["hospital"])


from django.core.files.base import ContentFile  # noqa: E402
from django.test import override_settings  # noqa: E402

from .models import StoredFile  # noqa: E402
from .storage import DatabaseStorage  # noqa: E402


class DatabaseFileTests(Base):
    """Uploads stored in the database are only served to people allowed to see them."""

    def setUp(self):
        storage = DatabaseStorage()
        self.req = workflow.create_request(practice=self.practice, user=self.doctor, patient=self.patient, service=self.mri)
        self.req.order_document.storage = storage
        self.req.order_document.save("order.pdf", ContentFile(b"%PDF-1.4 order", name="order.pdf"))
        self.name = self.req.order_document.name
        self.url = storage.url(self.name)

    def get_as(self, user):
        self.client.force_login(user)
        return self.client.get(self.url)

    def test_saved_in_database(self):
        row = StoredFile.objects.get(name=self.name)
        self.assertEqual(bytes(row.content), b"%PDF-1.4 order")
        self.assertEqual(row.content_type, "application/pdf")

    def test_own_practice_and_care_team_can_open(self):
        for user in (self.doctor, self.ops):
            r = self.get_as(user)
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.content, b"%PDF-1.4 order")
            self.assertIn("no-store", r["Cache-Control"])

    def test_other_practice_and_anonymous_cannot(self):
        self.assertEqual(self.get_as(self.outsider).status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)  # to login

    def test_orphan_file_not_served(self):
        DatabaseStorage().save("orders/stray.pdf", ContentFile(b"x"))
        self.client.force_login(self.ops)
        self.assertEqual(self.client.get("/files/orders/stray.pdf").status_code, 404)


class CronTests(Base):
    @override_settings(CRON_SECRET="s3cret", AUTO_FOLLOW_UP=False)
    def test_needs_secret(self):
        self.assertEqual(self.client.get("/cron/followups/").status_code, 403)
        self.assertEqual(self.client.get("/cron/followups/", HTTP_AUTHORIZATION="Bearer nope").status_code, 403)
        r = self.client.get("/cron/followups/", HTTP_AUTHORIZATION="Bearer s3cret")
        self.assertEqual(r.status_code, 200)
        self.assertIn("AUTO_FOLLOW_UP is off", r.json()["result"])

    @override_settings(CRON_SECRET="")
    def test_disabled_without_secret(self):
        self.assertEqual(self.client.get("/cron/followups/", HTTP_AUTHORIZATION="Bearer ").status_code, 403)
