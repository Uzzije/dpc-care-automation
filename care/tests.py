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
