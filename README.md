# DPC cash-care requests: MVP

A direct primary care (DPC) practice requests an appointment for a patient at a
cash price. The platform ranks cash options, drafts a request that cites the
provider's own published price, and tracks it until the provider confirms a
slot with a written Good Faith Estimate. Then the patient gets a text.

This is the first slice of the MVP build plan: request flow, price options,
team ops console. AI drafting and parsing, real fax, email and SMS sending,
and payments come later.

## How a request moves

```
options → to_send → awaiting_reply → estimate_received → booked
   ↑                                        │
   └──────── DPC declines the estimate ─────┘
```

| Step | Who | Where |
| --- | --- | --- |
| Describe the need, pick the matching service, enter the patient | DPC | `/requests/new/` |
| Compare cash options, cheapest first, and choose one | DPC | `/requests/<id>/` |
| Review the drafted request, send it by fax or email, mark it sent | Team | `/ops/` |
| No reply within 24 hours: call the provider (job appears in the queue) | Team | `/ops/` |
| Log the slot and the estimate | Team | `/ops/requests/<id>/` |
| Approve, which texts the patient, or decline and pick another | DPC | `/requests/<id>/` |

The rules for each step are in `care/workflow.py`. The web pages, the API and
the ops console all go through it.

## Run it locally

```bash
pip install -r requirements.txt
python manage.py migrate
python manage.py load_services
git clone --depth 1 https://github.com/nathansutton/hospital-price-transparency ../hpt
python manage.py load_hospital_prices ../hpt      # 1,244 cash prices at 27 NYC hospitals
python manage.py seed_demo                         # logins: doctor / ops
python manage.py runserver
```

Sign in as `doctor` for the DPC screens and as `ops` for the ops queue and
Django admin. The demo password is `demo-password-123`, so change it with
`--password`. Never seed demo logins into a database with real patients.

Run the tests with `python manage.py test care`.

## What's in the box

- **Price index:** hospital prices from the open dataset (MIT license), each
  flagged when it's over 15× or under 1/8 of the NYC median. Also the practice's
  own negotiated rates, imported from CSV at `/rates/` and visible only to that
  practice.
- **Service matcher:** keyword scoring over 51 shoppable services
  (`care/data/services.json`). `match_services()` is where an AI matcher goes.
- **Request letter:** sent in the DPC's name. It cites the published price and
  asks for a slot, a written Good Faith Estimate, and estimates from anyone who
  bills separately.
- **Safeguards:** a booking needs an estimate in writing, and an estimate over
  the quote creates a check job. Each practice sees only its own data, and every
  view of patient data is written to `AuditLog`.
- **API:** Django Ninja at `/api/docs`. Session login; ops endpoints need a team
  account.

## Settings

| Variable | Default | Notes |
| --- | --- | --- |
| `DATABASE_URL` | SQLite file | Use Postgres in production |
| `DJANGO_SECRET_KEY` | dev key | Required in production |
| `DJANGO_DEBUG` | `1` | Set `0` in production; turns on secure cookies |
| `DJANGO_ALLOWED_HOSTS` | `localhost,127.0.0.1` | Comma-separated |
| `FOLLOW_UP_AFTER_HOURS` | `24` | When the call-the-provider job is due |

## Not built yet

- Hospital scheduling contacts. The price files have no fax numbers or emails,
  so the team enters the recipient when sending. A contacts list for the 27
  hospitals is a one-time research job.
- Sending for real. Fax, email and SMS are recorded but not delivered; add
  providers that sign a BAA before using real patient data.
- An AI agent to draft letters and read replies (PydanticAI, behind
  `draft_request_letter` and `log_estimate`).
- Sign-in by emailed link with a second step, cancellations and moved
  appointments, bill checking, payments, and Hint or Atlas.md integration.
