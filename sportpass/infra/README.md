# Serverless Framework infrastructure

The user selected Serverless Framework v4. The service entry point is
`../serverless.yml`; use CloudFormation resources/includes here as the stack grows.
Do not add competing CDK/SAM/Terraform ownership for the same resources.

The SportPass service declares the three on-demand tables from `dynamodb-design.md`:
Identity, Core and Operations. They use encryption, point-in-time recovery,
sparse index contracts, and retain-on-replacement protection. They have not been
deployed.

The Core stack optionally creates an account-wide monthly AWS cost budget when
`SPORTPASS_BUDGET_ALERT_EMAIL` is set. The default limit is USD 10 and can be
changed with `SPORTPASS_MONTHLY_BUDGET_USD`. It sends actual-cost alerts at 50%,
80% and 100%. AWS Budgets is an alert, not a hard spending cap, and the budget
tracks the account rather than proving which stack caused a charge; use a
dedicated development account or review other account resources before relying
on the threshold.

Run the cloud deployment preflight before packaging or deploying:

```text
python3 infra/cloud_preflight.py --stage dev
```

It validates only names and safe properties; it never prints secret values.

Run the no-deploy toolkit checks from the `sportpass/` directory before a
package or infrastructure review:

```text
PYTHONPATH=. python3 -m toolkit audit
PYTHONPATH=. python3 -m toolkit check-cache
PYTHONPATH=. python3 -m toolkit check-package
PYTHONPATH=. python3 -m toolkit estimate toolkit/scenarios.json --rates <dated-rates.json>
```

The public event list/detail slice uses bounded browser/edge cache headers and
ETags. All private, payment, ticket, and mutation responses remain
`private, no-store`; ETags reduce transfer size but do not avoid Lambda
invocations. The estimate command reports operation-based assumptions rather
than a guaranteed bill.
The guarded helper also checks that the required Secrets Manager records exist.
See `infra/dev-deploy.env.example` and `infra/cloud-dev-deployment.md` for the
required dev inputs.

For Paseo/AWS verification, use the separate read-only observer role and the
commands in `infra/cloud-operations.md`. Its policy is committed under
`infra/iam/`; it cannot read secret values, invoke Lambda, read DynamoDB items,
receive SQS messages, or mutate resources. Use the separate
`SportPassDevDeployerRole` only for explicitly authorized code-only dev Lambda
releases; keep infrastructure and multi-stack deployment on GitHub Actions.

After the preflight passes, the guarded helper deploys only the disposable dev
stage in dependency order:

```text
SPORTPASS_CONFIRM_DEV_DEPLOY=YES bash infra/deploy-dev.sh
```

The helper requires the pinned Serverless CLI, AWS credentials, Serverless v4
authentication, and Linux-compatible dependency packaging. It does not deploy
staging or production.

For infrastructure, IAM, API Gateway, dependency-packaging, or multi-stack
changes, use the manually dispatched GitHub Actions workflow **Deploy SportPass
dev to AWS**. It runs the pinned CLI on Ubuntu, authenticates to AWS with
GitHub OIDC, loads no secret values from GitHub, deploys Notifications →
Payments → Core, and runs read-only health checks. Docker Desktop is not
required on the developer laptop. See `infra/cloud-dev-deployment.md` for the
Secrets Manager contract, GitHub variables and OIDC role requirements. The
workflow is intentionally manual until the first dev run is reviewed; it does
not authorize staging or production.

Current dev definition: health, account-registration, participant-cancellation,
event, registration, ticket, check-in, admin and integration routes, plus a
Cognito User Pool/client with participant, organizer and admin groups. API
Gateway performs issuer/audience validation and handlers repeat claim, MFA and
membership checks. Queues, DLQs, streams, tables and private buckets are defined
in the three service stacks; managed deployment state, custom-domain setup and
production throttling still require environment verification.
CORS is restricted to the required `SPORTPASS_ALLOWED_ORIGIN` deployment
variable; credentials are disabled and private responses are not cacheable.
For local frontend development, use `http://localhost:5174`; staging and
production must use the real HTTPS frontend origin.

The web shell is under `../frontend/`. It calls Cognito directly over HTTPS
for signup, verification, login, MFA challenge, recovery and global sign-out.
Short-lived access and ID tokens remain in memory; only the Cognito refresh token
is kept in tab-scoped `sessionStorage` so a page reload can recover the session.
The private `GET /me` route synchronizes a server-owned IdentityTable profile
from verified JWT claims. Copy `frontend/.env.example` into a local environment
only after a stage has been deployed and its output values are known.

Organizer onboarding is a compensating multi-service flow: Cognito owns the
identity, password hash and email-confirmation state; CoreTable stores the
application profile, status/history and salted application-password verifier;
IdentityTable stores the organizer profile; and the private VerificationBucket
stores the uploaded proof under the application id. The signup/status UI can
verify or resend the Cognito code after the initial page is closed, and admin
approval requires Cognito `email_verified` before membership activation.
The recovery endpoint checks account state; the browser then requests a new
code through the public Cognito app client. The code is never persisted by
SportPass. Application decision notifications are not configured in this stack,
so applicants must use status lookup for review updates.

The organization API exposes a participant-scoped `GET /organizations` and
MFA-protected admin commands for creating organizations and granting organizer
memberships. Membership records in IdentityTable and the organization reverse
edge in CoreTable are written transactionally; the Cognito `organizer` group is
only a role hint and never replaces the membership check. The shared
`ADMIN_MFA_ENABLED` setting defaults to `true`; only the dev deployment workflow
explicitly sets it to `false` while admin MFA enrollment is being completed.

The event API uses the same membership boundary for draft creation, organization
event listing and publishing. Public `GET /events/{eventId}` only returns a
published projection; checkout still re-reads canonical event, ticket and
inventory records before reserving capacity. Fee and pricing policy defaults are
server environment settings, never accepted from an organizer browser payload.

Registration creation now writes a participant-safe lookup and returns an
authoritative status. Zero-value registrations confirm inventory in the same
transaction without sending a payment command. Paid registrations remain pending
until the signed Payments result consumer confirms capture; the browser only
opens Cashfree with the provider session token and never treats a redirect as
payment proof.

The separate `notification_service/serverless.yml` deployment is now defined
with its own on-demand table, command/delivery/result queues, DLQs, stream
publisher, scheduled recovery worker and scoped worker roles. Core writes
notification intents transactionally for free confirmation, paid capture receipt,
cancellation and refund outcomes; a Core stream publisher sends versioned
commands to Notifications. SES and Resend are supported email adapters and Meta
WhatsApp Cloud API is optional. Email identity verification, WhatsApp template
approval, provider credentials and sandbox acceptance remain release gates; live
managed state was not inspected in this local review.

Confirmed registrations now create an `ISSUE_TICKET` intent. The ticket worker
renders a signed QR/PDF, stores it in the private encrypted `TicketBucket`,
then atomically writes the ready ticket record and confirmation-notification
intent. `GET /registrations/{registrationId}/ticket` checks participant
ownership and confirmed status before returning a five-minute S3 presigned URL.
The ticket worker's pinned ReportLab/qrcode/Pillow dependencies use Serverless
v4's built-in Python requirements packaging. Core keeps those dependencies in
the Lambda artifact (`zip: false`) because the v4 nested requirements ZIP path
has intermittently failed while packaging `.serverless/requirements`; the
current bundle remains well below Lambda's package limits. The pinned
Serverless CLI is recorded in `package.json`/`package-lock.json`.

The event-day route `POST /organizations/{organizationId}/events/{eventId}/check-ins`
is restricted to an authorized organizer or MFA-satisfied admin. It accepts one
signed QR token or a manual registration ID, rechecks canonical Core state, and
atomically writes a unique `CHECKIN#START` item plus the registration's guarded
check-in status. The `CheckInApiRole` only reads Identity/Core and writes Core;
it has no payment, ticket-bucket or notification-provider permissions.

The read-only `GET /organizations/{organizationId}/events/{eventId}/registrations`
route uses the event-scoped `EventIndex` projection with a bounded opaque cursor.
Participant contact details are fetched from private participant snapshot keys via
`BatchGetItem`; they are not copied into the event index. Its dedicated role has
Identity `GetItem` and Core `GetItem`/`Query`/`BatchGetItem` only.

Local offline packaging validation succeeded for all three stacks using the
temporary Serverless v3 CLI: CloudFormation, Lambda handler paths, IAM roles,
queues, tables, the private ticket bucket and ZIP contents were inspected. The
canonical configs remain Serverless v4 with Dockerized Python packaging. A true
v4 package is still blocked until a Serverless access key/license is supplied,
and the Core artifact must be rebuilt on Linux/Docker before deployment; the
local macOS dependency bundle is validation-only.

Repository CI now runs the SportPass Python tests and compilation checks, installs the
pinned Serverless CLI, and verifies the CLI installation. It does not
package or deploy AWS resources on ordinary CI runs; the separate manual
cloud-dev workflow packages and deploys only after AWS OIDC, Serverless
authentication and Secrets Manager metadata are configured. V4 authentication
and Linux dependency packaging remain explicit release steps.

Before deployment, pin the selected Framework CLI release in project dependencies
and commit its lockfile. Check Node/runtime compatibility, Framework authentication
and license eligibility, then package and inspect generated CloudFormation/IAM.
The current CLI was not installed or authenticated as part of this scaffold.
Deployment requires explicit authorization; do not run deploy/remove automatically.

Use dev/staging/prod stages with separate resource names and production protection.
Framework Dashboard is optional; do not configure `app` merely for deployment.
AWS billing is separate from Framework licensing. V4 is currently free for
individuals/organizations under $2M annual revenue; review the applicable terms.

Current Python packaging supports built-in requirements bundling. When introducing
third-party Python dependencies, pin them and activate `custom.pythonRequirements`;
do not automatically install the legacy external plugin. Build native dependencies
for the selected Linux runtime/architecture and verify package contents.

Sources checked 2026-11-16:
- https://www.serverless.com/framework/docs/providers/aws/guide/serverless.yml
- https://www.serverless.com/framework/docs/providers/aws/guide/python
- https://www.serverless.com/pricing

Required before a business API release: route throttling, resource authorization,
scoped execution roles, durable data/job resources, alarms, restore protection,
validated packaging and the engineering-standard release checks.
