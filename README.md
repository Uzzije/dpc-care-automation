# DPC cash-care requests: MVP

A direct primary care (DPC) practice requests an appointment for a patient at a
cash price. The platform ranks cash options, drafts a request that cites the
provider's own published price, and tracks it until the provider confirms a
slot with a written Good Faith Estimate. Then the patient gets a text.

Built so far: the request flow, price options, the team's ops console, real
sending by email and fax, inbound replies matched to their requests, and an
AI agent that reads replies and pre-fills the ops form for a person to confirm.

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
| Review and edit the drafted request, then **Send now** (or mark it sent by hand) | Team | `/ops/` |
| Reply arrives by email or fax, is matched to the request, and the agent reads it | Platform | `/hooks/inbound/...` |
| Confirm the pre-filled slot and estimate, or mark the provider declined | Team | `/ops/requests/<id>/` |
| No reply within 24 hours: one reminder email (optional) and a call job | Platform, team | `send_followups` |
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
python manage.py load_provider_contacts            # estimate lines, faxes and emails for those hospitals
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

## Sending and replies

Requests go out through swappable backends (`care/channels.py`):

- **Email** uses Django's email settings, so any SMTP or API provider works.
  Each request goes from your address, shows the practice's name, and asks for
  replies at `req-<id>-<token>@INBOUND_EMAIL_DOMAIN`.
- **Fax and text** log to the console until you add an adapter for your vendor:
  a class with one `send(msg) -> vendor_id` method, set in `FAX_CHANNEL_BACKEND`
  or `SMS_CHANNEL_BACKEND`.

Your email and fax vendors' inbound hooks post JSON to `/hooks/inbound/email/`
or `/hooks/inbound/fax/`. The JSON has `from`, `to`, `subject` and `text`, plus
an optional `attachments: [{filename, content_b64}]`. Each post is signed with an
`X-Signature` header: the hex HMAC-SHA256 of the raw body using
`INBOUND_WEBHOOK_SECRET`. Most vendors need a small relay to put their payload
into this shape.

Replies are matched by reply address, then by the `[REQ-<id>]` tag, then (for
faxes) by the sender's number. Anything unmatched becomes a job to match by hand.

Run `python manage.py send_followups` hourly (cron or a scheduler). With
`AUTO_FOLLOW_UP=1` it sends one reminder email to providers that haven't replied.

## The AI agent

`care/agents.py` uses PydanticAI. The agent only proposes: a person confirms
before any request changes.

- **Reading replies:** turns a reply into outcome, slot, estimate, whether it's
  in writing, other providers who will bill, and what they asked for, which
  pre-fills the ops form. It needs `LLM_MODEL` and `LLM_PHI_ALLOWED=1`. Replies
  contain patient data, so turn that on only once your model provider has
  signed a BAA.
- **Matching services:** when keyword matching finds nothing, the agent picks
  from the service list. It needs `LLM_MODEL` only.

If the model fails, the error is saved and the team reads the reply
themselves. The tests use PydanticAI's fake models, so no API key is needed.

## Settings

| Variable | Default | Notes |
| --- | --- | --- |
| `DATABASE_URL` | SQLite file | Use Postgres in production |
| `DJANGO_SECRET_KEY` | dev key | Required in production |
| `DJANGO_DEBUG` | `1` | Set `0` in production; turns on secure cookies |
| `DJANGO_ALLOWED_HOSTS` | `localhost,127.0.0.1` | Comma-separated |
| `FOLLOW_UP_AFTER_HOURS` | `24` | When the call job and reminder are due |
| `EMAIL_BACKEND`, `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD` | console | Django email settings for sending |
| `DEFAULT_FROM_EMAIL` | `requests@localhost` | The address requests are sent from |
| `INBOUND_EMAIL_DOMAIN` | blank | Domain for per-request reply addresses |
| `INBOUND_WEBHOOK_SECRET` | blank | Webhooks are refused until this is set |
| `FAX_CHANNEL_BACKEND`, `SMS_CHANNEL_BACKEND` | console | Dotted paths to your vendor adapters |
| `AUTO_FOLLOW_UP` | `0` | `1` sends one reminder email |
| `LLM_MODEL` | blank | For example `anthropic:claude-sonnet-5-5`, with `ANTHROPIC_API_KEY` |
| `LLM_PHI_ALLOWED` | `0` | `1` lets the agent read replies. Only with a BAA |

## Not built yet

- Fax numbers and emails for most hospitals. `care/data/nyc_hospital_contacts.csv`
  has a published estimate line for all 27 hospitals, each with its source
  page, but only Mount Sinai publishes faxes and only Montefiore an email.
  For the others, the team calls the estimate line, asks where to send
  requests, and saves the answer in the admin.
- Fax and SMS vendor adapters, and a relay from your email vendor's inbound
  hook. Choose vendors that sign a BAA.
- Reading text from faxed images (OCR) before the agent sees them.
- Sign-in by emailed link with a second step, cancellations and moved
  appointments, bill checking, payments, and Hint or Atlas.md integration.

## Deploy on Vercel (free Hobby plan)

1. In Vercel, **Add New → Project** and import `Uzzije/dpc-care-automation`. It detects Django; leave the defaults.
2. Before the first deploy, open **Storage → Create → Neon (Postgres)** and connect it to the project. That sets `DATABASE_URL`.
3. Under **Settings → Environment Variables** add:
   - `DJANGO_SECRET_KEY` — a long random string (`python -c "import secrets; print(secrets.token_urlsafe(50))"`)
   - `CRON_SECRET` — another random string
   - `ADMIN_USERNAME`, `ADMIN_PASSWORD`, optionally `ADMIN_EMAIL`
   - `DEMO_PRACTICE_NAME` — e.g. `Demo DPC`, so the admin login can create requests
4. Deploy. The build runs `python manage.py bootstrap`: migrations, the NYC price data (first deploy only), contacts and the admin login.

What's different on Vercel:
- Uploads (orders, estimates, faxes) are kept in Postgres and served at `/files/...` only to the owning practice and the care team.
- Follow-up reminders run once a day via Vercel Cron (`vercel.json`); Hobby allows daily crons only.
- Outbound email uses `EMAIL_*` settings; fax/SMS still print to the logs until a vendor is wired up.
- **No real patient data yet.** Vercel's BAA is a paid add-on; use demo patients only.
