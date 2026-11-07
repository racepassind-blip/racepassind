# SportPass deployment runbook

This runbook is intentionally provider-neutral. SportPass needs four replaceable infrastructure contracts: a Git-connected static frontend host, a Docker-compatible backend runtime, standard PostgreSQL, and private S3-compatible object storage. A concrete provider may be used as an operational example, but it is not part of the application architecture and can be replaced when the same inputs are available.

## 1. What is deployed

- **Frontend:** the Vite/React `dist/` directory from `frontend`.
- **Backend:** the stateless image built from `backend/Dockerfile`, exposing the platform-provided `PORT`.
- **Database:** standard PostgreSQL through `DATABASE_URL`.
- **Private files:** S3-compatible storage through the `STORAGE_*` variables. The production container must not depend on local disk uploads.

The backend exposes:

- `GET /health` — cheap process liveness check; it does not require the database.
- `GET /ready` — database readiness check; returns HTTP 503 when PostgreSQL is unavailable.
- `/api/v1/...` — application API routes.

## 2. Required inputs

### Backend secrets and configuration

Start from `backend/.env.example`, but replace every placeholder through the deployment platform's secret/configuration UI. Do not commit a real `.env` file.

Required production values:

```text
ENVIRONMENT=production
AUTO_MIGRATE=false
DATABASE_URL=postgresql+psycopg://USER:PASSWORD@HOST:5432/DATABASE?sslmode=require
FRONTEND_ORIGINS=https://your-frontend-origin.example
TRUSTED_PROXY_CIDRS=<Cloudflare proxy CIDRs, comma-separated>
SESSION_SECRET=<random secret>
CSRF_SECRET=<different random secret>
TICKET_SIGNING_SECRET=<different random secret>
# Fernet key for stored communication credentials (generate, then keep stable)
COMMUNICATION_ENCRYPTION_KEY=<Fernet.generate_key() output>
STORAGE_MODE=s3
STORAGE_ENDPOINT=https://your-s3-compatible-endpoint.example
STORAGE_BUCKET=<private bucket>
STORAGE_REGION=<region or auto>
STORAGE_ACCESS_KEY=<secret-managed access key>
STORAGE_SECRET_KEY=<secret-managed secret key>

# WhatsApp Cloud API
WHATSAPP_WEBHOOK_VERIFY_TOKEN=<random webhook verification token>
WHATSAPP_APP_SECRET=<Meta app secret>
WHATSAPP_ACCESS_TOKEN=<secret-managed Meta access token>
WHATSAPP_PHONE_NUMBER_ID=<Meta WhatsApp phone-number ID>
WHATSAPP_GRAPH_API_VERSION=v23.0
WHATSAPP_DEFAULT_COUNTRY_CODE=91
WHATSAPP_TICKET_TEMPLATE_NAME=sportpass_ticket
WHATSAPP_TICKET_TEMPLATE_LANGUAGE=en_US
WHATSAPP_TICKET_TEMPLATE_VARIABLE_NAME=registration_reference
```

The ticket template must be approved in Meta before the backend is enabled. Create
the utility template with the name and language configured above, a document
header, and exactly one named body variable for the registration reference, for
example: `Your SportPass India ticket is attached for registration
{{registration_reference}}. Please keep it ready for event day.`.

In Meta App Dashboard → WhatsApp → Configuration, set the callback URL to
`https://<backend-origin>/api/v1/whatsapp/webhook`, use the exact
`WHATSAPP_WEBHOOK_VERIFY_TOKEN`, and subscribe the app to the `messages` field.
The send endpoint's HTTP 200 response means Meta accepted the message for
processing; delivery is only established by a subsequent signed webhook status
(`sent`, `delivered`, `read`, or `failed`).

Google sign-in also requires `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, and `GOOGLE_REDIRECT_URI`. Email/password sign-in can be used as the initial preview flow if Google OAuth has not been configured; do not advertise Google sign-in until its callback and credentials are configured.

Generate the communication-encryption key once and store it only in the deployment
platform's secret manager:

```sh
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Set the resulting value as `COMMUNICATION_ENCRYPTION_KEY` on the backend service before
the first production deploy. Keep this key stable: it decrypts existing encrypted Gmail
app passwords. If it may have been exposed, rotate the Gmail app password and perform a
planned key migration rather than replacing the key without re-encrypting stored values.

`PORT` is supplied by the backend host. The container defaults to `8000` for local use.

### Frontend configuration

Copy `frontend/.env.example` into the static host's build environment:

```text
VITE_API_URL=https://your-backend-origin.example
```

This value is public and must contain only the API origin, without `/api/v1`. Never put database passwords, storage keys, OAuth client secrets, or signing secrets in `VITE_*` variables.

## 3. Local no-domain preview

The following is for local preview only. It uses SQLite and local private storage; it is not a production deployment.

Backend terminal:

```sh
cd backend
export ENVIRONMENT=development
export AUTO_MIGRATE=true
./.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Frontend terminal:

```sh
cd frontend
printf 'VITE_API_URL=http://127.0.0.1:8000\n' > .env.local
npm ci
npm run dev -- --host 127.0.0.1
```

Open the Vite URL shown in the terminal. For a no-domain public preview, use the preview URLs supplied by the chosen static and container hosts, set the exact frontend preview origin in `FRONTEND_ORIGINS`, and use HTTPS. No application code may assume a particular host or domain.

## 4. Build and release sequence

Run migrations before starting a new backend image. The migration command is explicit and must run once per release against the target PostgreSQL database:

```sh
cd backend
set -a
. /path/to/production.env
set +a
sh scripts/migrate.sh
alembic current
```

The expected current head is the latest migration in the repository (`0096_query_support_indexes` at the time of writing). Keep `AUTO_MIGRATE=false` in production. Application startup must not run migrations, create demo data, or create a default admin account.

Build the backend image from the repository root:

```sh
docker build -t sportpass-api:local backend
```

Run a local image smoke test only with development-safe configuration:

```sh
docker run --rm --name sportpass-api-smoke \
  -e ENVIRONMENT=development \
  -e AUTO_MIGRATE=true \
  -e PORT=8000 \
  -p 8000:8000 \
  sportpass-api:local
```

Then check:

```sh
curl -fsS http://127.0.0.1:8000/health
curl -fsS http://127.0.0.1:8000/ready
```

For production, run the image with secret-managed environment variables, no required filesystem volume, and the platform's externally supplied `PORT`. Prefer a read-only root filesystem with a temporary `/tmp` mount when the host supports it. S3-compatible storage is required so QR image uploads do not depend on the container filesystem.

To enable event announcement push notifications, configure `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY`, and `VAPID_SUBJECT` in the backend secret environment. The public key is returned to the frontend; never expose the private key in `VITE_*` variables.

Build the frontend from `frontend`:

```sh
npm ci
VITE_API_URL=https://your-backend-origin.example npm run build
```

Publish `dist/` through the static host. Configure SPA fallback so unknown frontend routes serve `index.html`. Configure the backend CORS origin to exactly match the deployed frontend origin.

## 5. Optional Ollama connectivity diagnostic

The opt-in diagnostic is `backend/scripts/test_ai_connection.py`. It is not
imported by the application, startup command, migration command, or health
checks. Run locally with the four secret-managed variables set:

```sh
cd backend
python3 scripts/test_ai_connection.py
```

The current Render blueprint uses the paid `starter` web-service plan. Run it
from Render Dashboard Shell or an ephemeral shell using the latest image:

```sh
render ssh <service-id> --ephemeral
python scripts/test_ai_connection.py
```

Alternatively, create a Render one-off job for the backend service with start
command `python scripts/test_ai_connection.py`, then review its logs. Do not add
a public diagnostic route. If the service is changed to Render Free, shell
access and one-off jobs are unavailable; use a paid service/ephemeral shell or
run locally from a network path that can reach Cloudflare Access. Never paste
token values into commands or logs.

## 6. Provider replacement checklist

A provider is replaceable when it supplies these equivalent inputs:

- Static host: Git-connected build, `npm ci`, `npm run build`, `dist/` output, HTTPS, and SPA fallback.
- Backend host: Docker image execution, externally supplied `PORT`, environment secrets, `/health` liveness, and `/ready` readiness checks.
- PostgreSQL host: standard PostgreSQL connection URL, backups, TLS, restore access, and migration execution access.
- Object storage host: S3-compatible endpoint, private bucket, access key, secret key, region, and presigned GET support.
- Google: OAuth client ID/secret and an exact HTTPS callback URL supplied through environment variables.

Names such as Vercel, Render, Supabase, Railway, Neon, and Cloudflare are only replaceable operational examples. No business logic imports their SDKs or depends on their hostnames.

## 7. Operations and security

- Keep HTTPS enabled for frontend, backend, database connections, and OAuth callbacks.
- Keep the backend origin private behind the reverse proxy. Configure `TRUSTED_PROXY_CIDRS` with the proxy's published CIDRs; the application ignores `CF-Connecting-IP` from untrusted peers.
- Treat the API as internet-facing at the edge: public event/catalog and registration routes are intentional, while account, organizer, admin, payment, export, and storage routes require authentication, role checks, tenant checks, CSRF protection where cookie-authenticated writes are used, or a signed short-lived object URL. CORS is not a firewall; restrict direct origin access with the provider firewall/Cloudflare Access/WAF and allow only the frontend origin.
- Configure edge request-size, bot, login, password-reset, webhook, and rate-limit rules. The application limit is a second layer, not a replacement for the edge WAF.
- Rotate session, CSRF, ticket-signing, database, OAuth, and storage secrets through the platform secret manager.
- Keep the object-storage bucket private; the application issues short-lived signed reads.
- Back up PostgreSQL before migrations and retain tested restore points. Back up the object-storage bucket according to its retention policy.
- Roll back application code first only when the previous image is schema-compatible. For a migration rollback, stop writes, take a backup, review the specific Alembic downgrade, run it explicitly, and then deploy the compatible image. Never rely on application startup to downgrade or repair a database.
- Review structured logs for request ID, route, status, duration, and security events such as `login_failed`; do not add credentials, cookies, tokens, UTR values, participant payloads, or raw URLs to logs. The production API returns generic 500 responses while retaining the exception server-side for diagnosis.
- Alert on `/health` failures, `/ready` failures, 5xx rate, p95/p99 latency, database connection/lock errors, migration failures, storage/signature failures, repeated `login_failed` or 429 spikes, webhook verification failures, and worker crash/restart loops. Keep logs and audit records access-controlled and define retention before launch.
- Check rate-limit bucket growth and prune expired buckets during routine maintenance; the `updated_at` index supports that cleanup without scanning the full table.
- Run `npm audit --omit=dev` and `pip-audit -r backend/requirements.lock` during releases; block releases on unresolved high or critical findings.
- Test cross-organization access, payment/webhook replay, refund bounds, reset-token reuse, upload limits, and export privacy in staging before each public release.
- Use a managed background-job mechanism later for exports, emails, and verification work; do not make the container filesystem a queue.

## 8. Launch checks

Before calling the POC publicly launch-ready, complete T025's non-sensitive end-to-end flow and confirm:

- PostgreSQL migrations and concurrency tests pass.
- Production `AUTO_MIGRATE=false` is enforced.
- No demo credentials or secrets are present in source or build artifacts.
- CORS, CSRF, secure cookies, rate limits, and authorization checks pass.
- Database and object-storage backup/restore procedures are documented and tested.
- The deployed frontend can reach the backend through the configured `VITE_API_URL`.
- A participant can register, submit UPI reference, receive organizer approval, view a ticket, and be checked in once.
- Cross-organizer and cross-participant access remains denied.
# Admin MFA

Admin accounts use time-based one-time-password (TOTP) multi-factor authentication. After the migration, an admin signs in with their password, scans the setup QR code at `/admin/mfa`, and confirms a six-digit authenticator code. Privileged admin APIs remain unavailable until enrollment is complete. The encrypted TOTP secret uses the same `COMMUNICATION_ENCRYPTION_KEY` configuration used for other application secrets; keep that key stable and rotate it only with a planned secret migration.

MFA enforcement is currently disabled while the rollout is paused. Set `ADMIN_MFA_ENABLED=true` to enforce enrollment and code verification for admin accounts.
