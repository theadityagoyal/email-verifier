# EmailVerifier Pro

An organization-based email verification service with an internal analytics dashboard **and** an external developer API. Verifies emails through a multi-step pipeline (syntax → DNS → MX → SMTP → disposable/role-based/catch-all detection → scoring), supports single and bulk (CSV/Excel) verification, and ships with in-app notifications, cooperative bulk-job cancellation, and API-key-based external access.

---

## Local verification

Use the existing [development app](http://localhost:8080/) and sign in to organization ID `qa` for local UI, API and bulk verification tests. Reuse this workspace and keep test records within it. Use synthetic data and controlled recipients. SMTP settings apply to all organizations on this backend.

Run unit tests with mocked providers. Keep `TEST_TENANTS=1` migration and tenant-creation tests in CI on disposable MySQL. They create extra workspaces and must not target the shared development database.

## Mail providers and delivery feedback

Email List shows the provider identified from the responding MX or the saved mail route. A gateway can hide the mailbox host. Unknown means that the available evidence did not identify a supported provider. No extra SMTP check runs when opening the list.

Expand a completed address as a workspace admin and select Delivered, Hard bounce, Soft bounce, Complaint or Reported spam trap using evidence from your sending system. This installation accepts manual reports through the UI or authenticated POST /api/v1/emails/feedback. Optional automatic SES ingestion is described below. Send email, the exact verified_at from the current list row, and outcome (delivered, hard_bounce, soft_bounce, complaint, trap_report or clear). A stale report returns HTTP 409. Reporting the same cached check again corrects the existing sample. Clearing feedback keeps a manual marker for that check. It is excluded from history, metrics and guidance, and prevents delayed SES events from restoring a report. A new manual outcome can replace it. Deleting an address deletes its reports.

Delivery by provider uses workspace reports recorded in the past 30 days. Agreement counts Safe with Delivered and Unsafe with Hard bounce, divided by reports with these two verdicts and these two delivery outcomes. It excludes soft bounces and ambiguous verdicts. This is a selected sample. A bounce can also reflect a sender policy. A previous delivery never upgrades a catch-all to Safe. History informs sending guidance separately from the SMTP score.

### Delivery guidance and reporting

The verification API returns an additional `assessment` object. The original score and mailbox verdict continue to describe the check. Use `assessment.action` for sending guidance. A hold flag is advisory. This app does not block sends in your ESP. Keep permanent complaint suppression in the sending system. The evidence window is 30 days. Trap reports require explicit evidence from a workspace admin. There is no live trap list.

The delivery score is a rules-based index. An inconclusive or blocked check has no score. A catch-all with previous delivery is capped at 70, other catch-alls at 50. A gateway-only Safe result requires confirmation. At least 10 delivered or hard-bounce reports with at least half hard bounces cap the domain at 60. Temporary failures cap the score at 50. Disposable addresses, complaints, reported traps and the latest hard bounce trigger a hold. These thresholds are starting assumptions. Review them against actual outcomes. Dashboard alerts and agreement counts refresh every minute while the page is open.

### Optional SES feedback

1. Create a dedicated SES configuration set with Delivery, Bounce and Complaint events published to an SNS topic. Attach the set to outgoing mail for exactly one workspace. Use the [SES event format](https://docs.aws.amazon.com/ses/latest/dg/event-publishing-retrieving-sns-contents.html).
2. Subscribe a dedicated standard SQS queue in the same AWS account and region. Keep raw delivery off. Allow only the expected topic to send messages using the [AWS policy example](https://docs.aws.amazon.com/sns/latest/dg/sns-access-policy-use-cases.html). Restrict other writers and publishers. The queue policy is the trust boundary. Configure a dead-letter queue for malformed events. Grant the backend role sqs:ReceiveMessage and sqs:DeleteMessage on this queue.
3. Configure `SES_QUEUE_URL`, `SES_TOPIC_ARN` and the numeric `SES_ORGANIZATION_ID` together in the backend environment. Leave all three unset to disable ingestion. Use a standard regional queue URL and boto3 credentials from the runtime. Recreate the backend and check Settings > SMTP health in the configured workspace.
4. Validate with a controlled recipient already verified before the message was sent. A notification is acknowledged after the transaction commits. Unknown addresses and events sent before the current check are skipped. One outcome is kept per verification. Duplicate events are ignored, complaints take precedence over delivery, and manual corrections override automated updates. Review queue depth and dead-letter messages in AWS.

### Bulk recovery

Run Alembic to head (currently `14a082e738c5`) before starting this release. The Docker entrypoint does this automatically. One application worker owns startup recovery. Uploads interrupted by a restart resume once from their original file. A second interruption requires manual retry. Completed checkpoints are skipped. Saved upload results are immutable, including their original Unknown verdicts. Follow-up verification updates the Email List. Deleting an upload removes its snapshots. Older uploads use the legacy fallback because missing historical results cannot be reconstructed.

### SMTP incident controls

Fresh SMTP checks default to paused (SMTP_CHECKS_PAUSED=true). The service continues DNS and syntax checks. Fresh mailbox results during a pause are Unknown and can replace earlier results for the same address. Avoid bulk rechecks during an incident. When paused the retry worker stays stopped. Existing cached verdicts may still appear. Only resume after verifying sender authorization, resolving abuse concerns and checking the official reputation listing. Set SMTP_CHECKS_PAUSED=false in the backend environment and recreate the backend to resume.

Settings > SMTP health shows DNS checks for workspace admins. Only platform admins see process-wide provider policy counters. This page does not query a public blocklist. Forward and reverse checks compare the configured HELO name with its own A and PTR records. Confirm the actual egress IP separately. A single SPF record does not prove sender authorization.

An explicit Spamhaus or IP reputation reply pauses the affected provider immediately. Three policy blocks within a minute also pause its checks. The default cooldown is 1800 seconds (SMTP_POLICY_COOLDOWN). The process saves active cooldowns in upload storage on graceful shutdown and restores them on startup. Unknown MX hosts share bounded groups. A local provider pause can defer a first check without spending a retry attempt. A global SMTP pause stops the scheduler. Only public MX destinations are eligible for connections. Reports use fixed diagnostic categories without raw SMTP text.

### SMTP scheduling

The single backend process shares provider limits across list jobs, direct checks and background retries. Defaults allow four concurrent sessions and four starts per second per known provider. Unrecognized MX hosts share 64 bounded groups. Configure SMTP_PROVIDER_CONCURRENCY, SMTP_PROVIDER_STARTS_PER_SECOND and SMTP_PROVIDER_WAIT (10 seconds by default). Saturation defers the check. Timeouts start at SMTP_TIMEOUT and adapt to observed provider latency between SMTP_TIMEOUT_TRUSTED and SMTP_ADAPTIVE_MAX_TIMEOUT (12 seconds by default). Measurements reset on restart.

Bulk uploads take turns by workspace on the shared verification pool. Fresh checks skip previously stored results. With reuse enabled, workers in the same fresh upload can share a new DNS response for up to 60 seconds. Each address still needs its own mailbox evidence.

Background checks use a separate pool of `SMTP_RETRY_WORKERS` (default 4, range 1 to 16). The scheduler rotates among workspaces with due work and wakes when a worker finishes. All sources share the same provider budget. After a 421 rate limit, the provider pauses for 5 to 60 minutes. Recovery starts at one check per 30 seconds and the interval halves after every five conclusive replies within a penalty level. Twenty conclusive replies remove one level. A fresh limit stops checks again. Temporary recipient errors do not trigger this provider-wide pause.

The pending queue stores attempt zero for addresses waiting for their first mailbox check. The first actual transient failure schedules attempt one. Earlier pending jobs are recognized from the saved queue-stage evidence without re-uploading. Use **Marketing review** in the job card to see current eligible addresses, then **Export matches**. First-pass totals are frozen. Unknown addresses stay excluded even if the background queue has finished.

After a provider pause, due single checks get the first turn within a workspace and provider. When both queues stay busy, the scheduler alternates priority between single and bulk checks. The visible Verify Email report reads pending status every 15 seconds through the authenticated `POST /api/v1/verify-email/status` endpoint. These status reads do not start a verification or consume a credit. The cooldown timer shows when a provider may resume, without promising a result at that time.

Run `python -m scripts.bulk_queue_benchmark` from backend against the disposable migrated MySQL instance on 127.0.0.1 port 33679 with database `verifier_ci`, retries and reuse enabled. It measures a 10,000-address first pass with simulated DNS and SMTP, including 6,500 deferrals. It cannot predict live provider capacity or deliverability.

With delayed retries enabled, a network failure can try the next MX before scheduling backoff. SMTP_RETRIES applies to immediate same-host retries only when delayed retries are disabled. Temporary failures use the existing queue with up to four delayed attempts by default. Explicit policy blocks and definitive recipient rejections do not trigger delayed retries. The Docker entrypoint runs the delivery_feedback migration before starting the API.

## Organization signup and login

One application and MySQL database serve all organizations. Open /signup to create an organization with a unique ID, display name, work email and password. Signup creates the organization and its first administrator in one transaction. An existing ID returns 409. A new signup cannot join an existing organization or claim its records.

Admins can add members under Settings > Team members and manage API keys. Members share the organization's verification data, uploads, reports and notifications, including editing and deletion. Sign in at /login with the organization ID, email and password. Public signup does not verify ownership of the email address or company domain.

The API derives organization_id from a bearer session or an external API key. Do not accept ownership or roles from dashboard input. Run one ASGI worker for the in-memory sessions and background jobs. Sign-out revokes the session. Authenticated requests recheck membership, role and password salt. Sessions also expire after 12 hours or a backend restart.

### Password recovery

Set RESET_APP_URL to the frontend's public HTTPS origin (HTTP is accepted on localhost), RESET_MAIL_FROM to the approved sender in backend/.env. For the SES API, set RESET_SES_REGION to the sender identity region and supply RESET_SES_ACCESS_KEY_ID and RESET_SES_SECRET_ACCESS_KEY with ses:SendEmail permission. These settings are separate from storage credentials. For SMTP instead, leave RESET_SES_REGION empty and set RESET_SMTP_HOST to the outgoing relay. For SMTP, set RESET_SMTP_PORT to 587 for STARTTLS or 465 for implicit TLS. Supply RESET_SMTP_USER and RESET_SMTP_PASSWORD for authenticated delivery. After editing backend/.env, recreate the Compose backend with `docker compose up -d --force-recreate backend` when no jobs are active. For a manual installation restart Uvicorn. No database migration is required.

Choose **Forgot password?** on the login page and enter the organization ID and work email. A link works once within 15 minutes. A replacement link invalidates it once the mail provider accepts the replacement. A backend restart invalidates all links. Recovery uses the same single-worker deployment as dashboard sessions. Changing the password signs that account out of all sessions for the selected organization.

### One-time migration from a pre-tenant installation

Back up MySQL and uploads first. Stop all old workers after active jobs finish. The migration assigns every historical row to one organization. Only pre-tenant installations need a temporary backend/.env.accounts seed. The first listed account becomes admin. If no file exists, prepare one with `python backend/accounts.py north owner@example.org` using the real historical owner. Mount it at /app/.env.accounts. Set LEGACY_ORGANIZATION to the matching ID for the migration only. Run `alembic upgrade head` from backend with the configured database. After migration the database is authoritative. Remove the temporary seed after verifying the migration. Never run an older backend against the new schema. Restore the backup for a rollback.

An empty database needs no seed file. Use /signup after applying migrations. For an isolated integration test, point DATABASE_URL at a disposable migrated MySQL database and run `TEST_TENANTS=1 python -m pytest` from backend. This creates test workspaces.

[API guide with curl examples](frontend/public/api-guide.html) is available at /api-guide.html and under Help > API Documentation. For dashboard access send JSON with organization, email and password to POST /api/v1/auth/login. Pass the returned token as `Authorization: Bearer <token>` on subsequent dashboard requests. GET /api/v1/auth/me checks identity and POST /api/v1/auth/logout revokes the session.

## Features

- **Single Email Verification** — real-time, full validation pipeline with a live "scanning" UI
- **Bulk Email Verification** — upload CSV/Excel, background-processed with progress %, ETA, and graceful cancellation
- **External Developer API** — `X-API-Key` auth, per-key rate limits (verify: per-minute, bulk: per-hour), usage logging
- **Admin Panel** — organization admin API key management (create/revoke/activate) with a usage chart
- **In-App Notifications** — bulk job lifecycle, API key events, surfaced via a polling header bell
- **Dashboard Analytics** — trust score, safe/risky/unsafe breakdown, daily volume chart, flagged-email feed, domain risk leaderboard
- **Domain Analytics** — per-domain reputation, risk %, MX status, 7-day trend, flags (disposable/catch-all/role-based)
- **Comprehensive Validation**: syntax, domain DNS existence, MX records, live SMTP probe, disposable-domain detection (auto-updating list), role-based detection, catch-all detection, username-quality heuristics, trusted-domain fast path

## Tech Stack

**Backend**
- FastAPI (Python 3.12), async SQLAlchemy (FastAPI request handlers) + sync SQLAlchemy (background workers)
- MySQL 8.x, Alembic migrations
- `ThreadPoolExecutor` for background/bulk processing — **no Celery, no Redis**
- `structlog` for structured logging
- `pandas` for CSV/Excel parsing
- `dnspython`, `email-validator`, raw `smtplib` for the SMTP probe

**Frontend**
- React 18 + Vite
- TanStack Query (React Query) for server state + polling
- Tailwind CSS (CSS-variable-driven theming, light/dark)
- Framer Motion for animation
- Recharts for charts
- React Router v6, React Hot Toast, Lucide icons

**Infrastructure**
- Docker & Docker Compose
- Nginx (frontend static serving + `/api/` reverse proxy)
- Uploaded files live under `backend/uploads_data/`. Older S3 uploads require storage credentials.

---

## Architecture Overview

```text
Client (Browser)
      │
      ▼
┌─────────────┐        ┌──────────────────────────────┐
│  Frontend   │◄──────►│         Backend (FastAPI)     │
│ React/Vite  │  /api  │                                │
│ (Nginx)     │        │  /api/v1/*          — internal │
└─────────────┘        │  /api/external/v1/* — external │
                        └───────────┬────────────────────┘
                                    │
                    ┌───────────────┼────────────────────┐
                    ▼               ▼                    ▼
              MySQL 8.x    ThreadPoolExecutor      Local uploads
           (async + sync)   (bulk verification,   or legacy S3
                              SMTP probes)
```

Two parallel API surfaces share the same underlying services:
- **`/api/v1`** — used by the React dashboard, workspace bearer token required
- **`/api/external/v1`** — used by external developers, `X-API-Key` header required

---

## Getting Started (Windows / PowerShell)

### Configuration files

Keep two private configuration files. Git ignores both. For a fresh checkout create `backend/.env` with the following settings, substituting your database connection details. Keep existing installations on their configured database.

```dotenv
DATABASE_URL=mysql+pymysql://user:password@host:3306/email_verifier
CORS_ORIGINS='["http://localhost:3000","http://localhost:8080"]'
RESET_APP_URL=http://localhost:8080
```

Configure outgoing mail as described under Password recovery. Use port 3000 for RESET_APP_URL when running Vite directly. Create `frontend/.env` with `VITE_API_URL=` for the default same-origin proxy. Keep credentials on the backend.

### Authentication throttling

Compose sets AUTH_PROXY_HOST to the frontend service. Auth throttling accepts X-Real-IP only from that peer, where Nginx overwrites it with the connecting address. A lookup failure falls back to the connection address. Leave AUTH_PROXY_HOST empty for direct installations. Do not trust arbitrary forwarded headers. A load balancer in front of Nginx requires its own trusted client IP configuration.

### Platform administrators

Compose loads `backend/.env` directly. Set `PLATFORM_ADMINS='[["north","owner@example.org"]]'` using only existing trusted accounts. Each entry requires the exact organization slug and a workspace admin email (trimmed and case-insensitive). An empty list disables manual refresh. Recreate the backend when idle to apply changes.

Manual disposable refresh shares a process-wide interval of `DISPOSABLE_REFRESH_COOLDOWN=3600` seconds between starts, including failures. Requests during the interval return 429 with Retry-After. Restarting resets this timer. Keep one backend instance and one worker. Automatic refresh and workspace-admin list health remain available.

### Prerequisites
- Docker Desktop **or** Python 3.12+ and Node.js 22.12+ with a local/remote MySQL 8.x instance

Compose runs the frontend and backend. Supply a separate MySQL server. For Docker Desktop, use `host.docker.internal` to reach MySQL on your computer. For manual setup, use your MySQL hostname or `localhost`. The backend runs migrations at startup. Use a dedicated development database.

### Option 1 — Docker Compose (recommended)

```powershell
git clone --branch development https://github.com/theadityagoyal/email-verifier.git
cd email-verifier


docker compose up -d --build
```

- Frontend: http://localhost:8080
- Backend API: http://localhost:8000
- Swagger docs: http://localhost:8000/docs
- Health check: http://localhost:8000/health

### Option 2 — Manual (local dev)

**Backend:**
```powershell
cd backend
python -m venv venv
.\venv\Scripts\activate
pip install -r requirements-dev.txt


alembic upgrade head
uvicorn main:app --reload --host 0.0.0.0 --port 8000
```

**Frontend (separate PowerShell window):**
```powershell
cd frontend
npm ci
npm run dev
```
Vite dev server runs on `http://localhost:3000` and proxies `/api` → `http://localhost:8000` (see `vite.config.js`).

---

## Environment Variables (`backend/.env`)

| Variable | Required | Default | Description |
|---|---|---|---|
| `DATABASE_URL` | Yes | — | `mysql+pymysql://user:pass@host:3306/dbname` |
| `DB_POOL_SIZE` / `DB_MAX_OVERFLOW` / `DB_POOL_TIMEOUT` / `DB_POOL_RECYCLE` | No | 10 / 20 / 30 / 1800 | SQLAlchemy connection pool tuning |
| `DEBUG` | No | `false` | Enables human-readable logs; keep `false` in prod |
| `LOG_LEVEL` | No | `INFO` | |
| `CORS_ORIGINS` | Yes (prod) | `["http://localhost:3000"]` | JSON array — must match your real frontend domain in prod |
| `SMTP_TIMEOUT` / `SMTP_RETRIES` / `SMTP_MAX_WORKERS` / `SMTP_MAX_MX_TO_TRY` | No | 6 / 0 / 20 / 2 | Live SMTP probe tuning |
| `SMTP_SENDER_EMAIL` / `SMTP_HELO_DOMAIN` | No | placeholder | Used as the FROM/HELO for SMTP probes — set to your real domain |
| `DISPOSABLE_CACHE_TTL` | No | 86400 (24h) | Refresh interval for the live disposable-domain list |
| `DISPOSABLE_SOURCES` | No | 2 GitHub lists | JSON array of URLs to fetch disposable domains from |
| `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` / `AWS_REGION` / `S3_BUCKET_NAME` | No | — | Only needed to read older uploads stored in S3 |

**Frontend (optional for local Vite development)**

Docker uses the same-origin `/api` proxy. Local environment files and uploaded sheets are excluded from Git and Docker builds. Back up `backend/uploads_data/` separately.

| Variable | Default | Description |
|---|---|---|
| `VITE_API_URL` | `/api/v1` | Override if the backend isn't proxied at `/api` |

---

## API Reference

### Internal Dashboard API (`/api/v1`) — workspace bearer token required

| Endpoint | Method | Purpose |
|---|---|---|
| `/verify-email` | POST | Verify a single email |
| `/bulk-preview` | POST | Preview complete multi-address cells without creating a verification job |
| `/bulk-upload` | POST | Upload CSV/Excel. Optional `split_multiple=true` stores a split CSV and repeats the associated columns for each address. |
| `/jobs` | GET | List all bulk jobs |
| `/jobs/{job_id}` | GET | Poll job status/progress |
| `/jobs/{job_id}/activity` | GET | Inspect running and finished checks |
| `/jobs/{job_id}/retry` | POST | Retry a bulk job |
| `/jobs/{job_id}/retries` | GET | Retry progress, eligibility and provider cooldowns. Estimates use the last 15 minutes of queue exits. |
| `/jobs/{job_id}/export?latest=true` | GET | Use the latest available results for this upload's addresses. The default export retains the original results. |
| `/jobs/{job_id}/original` | POST | Restore a missing original upload |
| `/jobs/{job_id}/cancel` | POST | Request graceful cancellation |
| `/jobs/{job_id}` | DELETE | Delete a job + its emails + uploaded file |
| `/jobs/{job_id}/export` | GET | Download job results as CSV |
| `/dashboard/overview` | GET | Get verification totals and active job |
| `/dashboard/summary` | GET | Read trust score, volume and processing time |
| `/config/status-mapping` | GET | Map verification results to dashboard categories |
| `/dashboard/stats` | GET | Full dashboard payload (trust score, breakdowns, trends) |
| `/dashboard/activity` | GET | Verification activity by day |
| `/dashboard/domains/new-per-day` | GET | New-domain sparkline data |
| `/emails` | GET | Paginated/filterable/sortable email list |
| `/emails/rows` | GET | Fetch email result rows |
| `/emails/insights` | GET | Get filtered result counts and breakdowns |
| `/emails/export` | GET | Export filtered emails as CSV |
| `/emails/{email}` | DELETE | Delete a single email record |
| `/domains` | GET | Paginated/filterable/sortable domain list |
| `/domains/overview` | GET | Aggregate domain stats |
| `/domains/report` | GET | Filter or download the domain report |
| `/domains/details` | GET | Inspect a domain's verification results |
| `/domains/export` | GET | Export filtered domains as CSV |
| `/domains/delete` | POST | Bulk-delete domains (+ their emails) |
| `/notifications` | GET | Paginated notifications + unread count |
| `/notifications/unread-count` | GET | Just the unread count |
| `/notifications/read-all` | POST | Mark all as read |
| `/notifications/{notification_id}/read` | POST | Mark one as read |
| `/notifications/{notification_id}` | DELETE | Delete one notification |
| `/notifications/clear-all` | DELETE | Delete all notifications |
| `/auth/forgot-password` | POST | Request a reset email for an organization and work email |
| `/auth/reset-password` | POST | Set a new password using a single-use token |
| `/auth/me` | GET | Read the signed-in user, organization and role |
| `/auth/logout` | POST | Revoke the current session |
| `/auth/signup` | POST | Register organization and first admin |
| `/auth/login` | POST | Sign in with organization ID, email and password |
| `/auth/members` | GET / POST | List or create members (admin) |
| `/admin/disposable-list-health` | GET | Check disposable-domain list health (admin) |
| `/admin/disposable-list/refresh` | POST | Refresh the disposable-domain list (platform admin) |
| `/admin/api-keys` | GET / POST | List / create external API keys *(admin)* |
| `/admin/api-keys/{prefix}/activate` | POST | Reactivate a revoked key *(admin)* |
| `/admin/api-keys/{prefix}/revoke` | POST | Revoke a key *(admin)* |
| `/admin/api-keys/{prefix}/usage` | GET | Daily usage chart data *(admin)* |

### External Developer API (`/api/external/v1`) — requires `X-API-Key`

```bash
POST /api/external/v1/verify
Headers: X-API-Key: evp_xxxxxxxxxxxx
Body:    {"email": "user@example.com"}
```

```bash
POST /api/external/v1/bulk
Headers: X-API-Key: evp_xxxxxxxxxxxx
Body:    multipart/form-data (file)
```

```bash
GET /api/external/v1/jobs/{job_id}
GET /api/external/v1/jobs/{job_id}/export
Headers: X-API-Key: evp_xxxxxxxxxxxx
```

Rate limits are per-key (`rate_limit_per_min` for `/verify`, `bulk_limit_per_hour` for `/bulk`), configurable when the key is created (via `/admin/api-keys` or the CLI below).

Job status and export have separate per-key minute limits. Set API_JOB_STATUS_PER_MIN (120) and API_JOB_EXPORT_PER_MIN (10) in backend/.env to override them. A 429 response includes Retry-After. Last used means the key passed authentication and quota checks, even if the job is missing or incomplete. The usage chart shows verification and upload calls only.

**Managing API keys via CLI** (before or alongside the admin UI):
```powershell
docker compose exec backend python scripts/manage_api_keys.py --organization north create --name "Acme Corp"
docker compose exec backend python scripts/manage_api_keys.py --organization north list
docker compose exec backend python scripts/manage_api_keys.py --organization north revoke --prefix evp_a1b2c3d4e5f6
```

---

## Verification Pipeline

1. **Syntax validation** — RFC-style rules + emoji/space/consecutive-dot checks (`email-validator` + custom rules)
2. **Role-based detection** — checks against a large list of generic prefixes (admin@, support@, etc.)
3. **Disposable-domain check** — hardcoded fallback + a live-fetched list (refreshed every 24h in the background)
4. **DNS** checks domain existence, MX priority and explicit null MX. If no MX is published, the verifier checks for an A record.
5. **Provider detection** matches the connected MX hostname. Cached SMTP evidence must match the rule version and the current DNS snapshot. A fresh check bypasses both caches.
6. **Recipient checks** interpret SMTP replies by stage. Only explicit missing-recipient evidence counts as a negative control. Sender failures, throttling and disabled accounts cannot prove a missing recipient.
7. **Scoring** keeps role and username flags separate. Inconclusive checks return `result=unknown`, `status=uncertain` and a null score. Even a confirmed SMTP recipient can bounce later.

### Provider rules

- Microsoft 365 and Outlook.com use separate envelopes. Only the Exchange Online route receives the [directory rejection rule](https://learn.microsoft.com/en-us/troubleshoot/exchange/email-delivery/ndr/fix-error-code-550-5-4-1).
- [Google](https://support.google.com/mail/answer/3726730?hl=en) can report both inactivity and rate limits under 5.2.1. [Yahoo](https://senders.yahooinc.com/smtp-error-codes/) can return permanent errors for multiple reasons. Interpret the status and the reply together.
- [Zoho](https://www.zoho.com/campaigns/help/emailapi/events/bounce.html), [Proton Mail](https://proton.me/support/smtp-errors), [iCloud](https://support.apple.com/en-by/102322) and [GoDaddy](https://www.godaddy.com/help/fix-rejected-email-with-a-bounce-error-40685) share conservative rules requiring explicit enhanced recipient codes for missing mailboxes.
- For [Mimecast](https://mimecastsupport.zendesk.com/hc/en-us/articles/34000709564691-Policies-Mimecast-SMTP-Error-Codes), [Proofpoint](https://www.proofpoint.com/us/support-services/ip-blocked-faq) and [Amazon SES](https://docs.aws.amazon.com/ses/latest/dg/receiving-email-concepts.html), this application treats acceptance as gateway evidence only. It skips further control checks and returns `smtp_gateway_accepted`. This is a conservative application choice.
- Unknown MX routes retain generic SMTP checks. Provider names describe the mail route and may differ from the company selling the mailbox.

## Background Processing

Bulk jobs run in one application process with a shared worker pool.

1. Both upload APIs validate the source and deduplicate canonical addresses. The file is saved before taking the workspace plan lock. The debit and job commit together.
2. The API returns HTTP 202. The background worker uses the prepared addresses. Recovery and retries read the saved file and skip completed checkpoints.
3. Bulk and retry workers reuse a bounded event loop and connection pool per thread.
4. At intervals of 1–10 completions based on job size, the worker checks `Job.cancel_requested` (fresh DB session, avoids stale reads) — if cancelled, remaining un-started futures are cancelled and in-flight ones are allowed to finish
5. Job counters (`processed`, `verified`, `invalid`, `risky`), `progress_percent`, `current_stage`, and `estimated_time_remaining` update after every email
6. A notification fires on start, completion, cancellation, and failure

---

## Security

- **External API**: `X-API-Key` → SHA-256 hash lookup → per-key rate limiting
- **API keys**: stored only as SHA-256 hashes; the plaintext key is shown exactly once at creation
- **Admin access** requires the admin role in the logged-in organization.
- **SQL injection**: fully parameterized via SQLAlchemy; all `sort_by`/`sort_order` query params are whitelisted
- **CORS** uses an explicit origin list.
- **File uploads**: extension whitelist (`.csv`, `.xlsx`, `.xls`), 50 MB size cap, filenames sanitized before touching the filesystem

---

## Testing

Use a fresh Python 3.12 virtual environment. From the repository root, use a disposable database URL and disable live provider calls. The runtime image excludes test packages and test sources.

~~~powershell
python -m pip install -r backend/requirements-dev.txt
$env:SMTP_CHECKS_PAUSED = 'true'
$env:DISPOSABLE_SOURCES = '[]'
python -m pytest -q backend/tests
Set-Location backend
python -m scripts.upload_benchmark
Set-Location ..
Set-Location frontend
npm.cmd ci
npm.cmd test
npm.cmd run build
npm.cmd audit
~~~

To include MySQL integration tests, set `DATABASE_URL` to a disposable MySQL 8 database and run `python -m alembic upgrade head` from `backend` before setting `TEST_TENANTS=1`. These tests create organizations, users, plans, keys, jobs and email records. The synthetic 100,000-address benchmark runs with `python -m scripts.load_benchmark` from `backend` and requires the isolated `verifier_ci` database on local port 33679. Never point integration checks at live data.

Runtime and development locks are exported from `requirements.in` and `requirements-dev.in` in `backend`. Compile the runtime lock first with `uv pip compile --universal --python-version 3.12 --no-annotate --no-header requirements.in -o requirements.txt`. Compile the development lock with the same flags and `-c requirements.txt requirements-dev.in -o requirements-dev.txt`. Recheck dependency compatibility and advisories before adopting a new lock.

## Upload and resolver limits

CSV and spreadsheet inputs are limited to 50 MiB, 1,048,576 rows including the header, 4,096 columns and 10 million cells. Compressed workbooks also have a 256 MiB expanded size limit and a 10,000-entry limit. A process admits two simultaneous preview, restoration or upload requests to the parser. A busy response uses HTTP 503 with `Retry-After`. Verification runs separately. Downloaded CSV text that could trigger spreadsheet formulas receives a leading apostrophe.

`DNS_SERVERS` takes a JSON array of resolver IP addresses. `DNS_TIMEOUT` defaults to 1.5 seconds. `API_DOCS_ENABLED` defaults to true for compatibility and controls Swagger, ReDoc and the schema endpoint.

## Deployment

Use `docker-compose.yml` with a writable MySQL database such as a dedicated RDS instance. Check the target database before starting the backend. Its entrypoint runs Alembic automatically. See [the migration steps](#one-time-migration-from-a-pre-tenant-installation) before upgrading historical installations.

Keep a single backend worker. Wait for bulk jobs to finish before recreating containers. Back up both MySQL and `backend/uploads_data/`. For public access, serve the frontend over HTTPS, restrict direct backend access, and set `CORS_ORIGINS` and `RESET_APP_URL` to match the deployed frontend. A localhost reset link only works on the host running the app.

Verify database readiness at [GET /ready](http://localhost:8000/ready), then check [sign in](http://localhost:8080/login), [password recovery](http://localhost:8080/forgot-password) and the [API guide](http://localhost:8080/api-guide.html).

### Optional restricted Compose profile

Review `docker compose -f docker-compose.yml -f compose.hardened.yml config --quiet` before using the two files together. The overlay keeps the backend private, publishes the frontend on loopback port 8080 for a host TLS proxy, disables API docs and SQL debugging, and runs the backend with a read-only filesystem. It keeps the existing `backend/uploads_data` bind mount as the writable application directory. Check that the configured numeric `EV_UID` and `EV_GID` (both default to 10001) already have access to that directory. Do not use this profile for the historical seed migration without providing the separately documented seed mount. Stable public files revalidate while fingerprinted bundles are cached. The original Compose and Nginx configuration files remain available.

## Project Structure

- `backend/api/` contains the dashboard and external API routes.
- `backend/services/`, `backend/tasks/` and `backend/validators/` handle verification and background jobs.
- `backend/models/` and `backend/migrations/` define the database schema and its updates.
- `frontend/src/pages/`, `frontend/src/components/` and `frontend/src/services/` contain the screens, shared controls and API client.
- `backend/tests/` and `frontend/tests/` contain the automated tests.
