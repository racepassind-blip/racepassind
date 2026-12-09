# SportPass serverless engineering and security standard

Researched 2026-11-16. Scope: the complete multisport ticketing rebuild, including
participants, organizers, admins, money, admission, merchandise and communications.
MUST indicates a project requirement. Suggested numeric defaults are starting
points to validate, not AWS recommendations or proven production settings.
This document specifies controls; it does not claim they are implemented today.

## 1. Architecture and Lambda execution

- MUST keep transport handlers thin: parse/authenticate/authorize → domain command
  → repository/provider adapters → typed response. Sport policies remain adapters.
- MUST initialize reusable SDK clients outside handlers, but never cache mutable
  request identity, personal data or authorization decisions across invocations.
- MUST treat execution memory and `/tmp` as disposable; persist work before
  returning success. No background thread/fire-and-forget task after HTTP response.
- MUST set explicit timeouts, memory, concurrency and dependency timeouts through
  infrastructure as code. Leave time for error recording before Lambda termination.
- MUST avoid recursive invocation/stream loops. Filter event types and distinguish
  job creation from delivery-status updates. Add retry limits and loop alarms.
- Prefer small dependency sets and benchmark memory/CPU/architecture choices.
  Do not enable provisioned concurrency solely to hide unmeasured cold starts.
- Avoid a chain of synchronous Lambdas for one transaction. Use direct domain
  calls within a function; queued workflows for independent deferred operations.
- Keep external calls outside database transactions; recover ambiguous outcomes.

## 2. Caching and request discipline

| Surface | Starting policy | Mandatory safeguards |
|---|---|---|
| Fingerprinted JS/CSS/images | Long immutable cache, versioned object keys | No secrets or participant information in assets |
| HTML application shell | Short cache/revalidation | Old shell must not pin incompatible assets |
| Public event details/list | Edge TTL 60 seconds initially | Sanitized public projection; invalidate on publish/close; checkout rechecks authority |
| Published announcements/results | Edge TTL 30–60 seconds initially | Publish/version invalidation; no unpublished/private fields |
| Participant/organizer lists | Browser query freshness 15–30 seconds initially | User/tenant-scoped keys, clear on logout/account switch; edge caching disabled |
| Payment/refund/ticket/session responses | `Cache-Control: private, no-store` | CloudFront caching-disabled behavior, minimum/default/maximum TTL zero |
| Mutations/check-in | No cache | Fresh authorization and canonical conditional state changes |

MUST separate public API behaviors from private API behaviors. A positive
CloudFront minimum TTL can override private/no-store headers [S4]. Test deployed
cache keys, error responses, cookies and authorization forwarding with two users.
Never cache Set-Cookie or user-specific output under a shared public URL.
Allowlist query parameters that actually vary public content; reject/ignore
unknown parameters consistently so attackers cannot cheaply explode cache keys.
Validate host/origin routing and avoid cache-poisoning via reflected headers.

Use React Query request deduplication and explicit stale/refetch policies. Local
tabs/accordions do not fetch again without a data need. Debounce search (initially
300 ms), cancel stale requests and paginate. Mutation success invalidates affected
keys. Do not persist sensitive query caches to localStorage by default.

Payment polling runs only while pending and visible, with bounded exponential
backoff/jitter, a displayed timeout and a manual refresh option. Stop on terminal
states/unmount; backend reconciliation continues independently. Do not poll every
dashboard automatically every few seconds. ETags can reduce payload transfer but
an origin-generated 304 still invokes Lambda; caching inside Lambda also does not
avoid invocation. Public projection generation can avoid repeated API reads.

## 3. API Gateway, throttling and abuse

MUST define stage and per-route rate/burst targets in infrastructure as code,
then test legitimate event bursts. HTTP API throttles are aggregate targets, not
per-user quotas or guaranteed financial caps [S2]. Do not confuse a burst token
bucket with Lambda concurrent executions.

| Route class | Additional application control |
|---|---|
| Login/reset/guest claim | Combined account + trusted-client/IP limits, neutral errors, bounded attempts |
| Checkout/payment session | Per actor/order limits, durable idempotency, capacity checks |
| Cancellation/refund/admin actions | Per actor/resource limits plus fresh authorization and audit |
| Ticket/email resend | Per registration/recipient cooldown and daily cap |
| Export/campaign/AI | Per organization job quota, active-job cap, bounded fan-out |
| Payment webhook | Separate capacity/retry budget; signature verification and durable receipt |
| Event check-in | Account/device-aware allowance sized for shared venue networks |

Do not trust arbitrary X-Forwarded-For values. Document the verified ingress chain
and trusted request-context source. IP-only bans can block a venue sharing Wi-Fi.
Return safe 429 responses with Retry-After where meaningful. Retry mutations only
with the same idempotency key; do not create client retry storms.

Application limiters MUST use durable conditional counters/windows; process-local
counters cannot enforce fleet-wide limits. TTL is cleanup only. Specify outage
behavior: expensive/privileged actions fail closed; webhook intake must not ACK
unpersisted work. A limiter invoked in Lambda does not prevent invocation costs.

HTTP API is the initial cost-oriented choice. AWS documents direct WAF association,
usage plans/API keys and built-in request validation as REST API features [S3].
Do not write infrastructure that assumes these exist on HTTP API. If WAF is
required, explicitly compare REST API direct protection with CloudFront WAF in
front of HTTP API, including fixed cost and verified origin-bypass prevention.
Disabling an execute-api endpoint alone does not protect an exposed alternate
custom-domain origin. Do not claim edge-only protection without testing direct
origin access. API keys are not authentication [S9].

Use separate worker concurrency budgets for critical money recovery and optional
campaigns/exports. Tune SQS maximum concurrency against function reserved capacity
and provider quotas. Budget alerts are delayed signals, not hard spending caps.

## 4. Input validation and injection prevention

URL query parameters are input, not SQL injection protection. SQL bind parameters
are a separate mechanism. DynamoDB does not use traditional SQL queries, but
untrusted expressions, keys, operators and authorization scopes remain dangerous.

- MUST validate path/query/body inputs with explicit schemas: types, enums, length,
  list sizes, amount bounds, dates, IDs and supported filter/sort fields. Reject
  unexpected mutation fields to prevent mass assignment of role/status/price.
- MUST use strict numeric/boolean validation for money and security fields. HTTP
  query values are strings: parse explicitly into validated types rather than
  accidentally rejecting all query inputs under blanket strict mode [S7].
- MUST construct DynamoDB expressions from server-owned templates and bind values
  through ExpressionAttributeValues; alias names with ExpressionAttributeNames.
  Allowlist dynamic field names; never accept client-authored expressions, table
  names, index names or PK/SK authorization scope.
- Prefer DynamoDB native operations. If PartiQL is introduced, parameterize values
  and constrain statement templates/permissions. Do not interpolate untrusted SQL.
- Any v1 SQL/migration tooling MUST use driver/SQLAlchemy bound parameters for
  values. Dynamic identifiers/order clauses require an allowlist, not value binds.
- MUST cap pagination/search/export ranges and validate cursor tenant/filter
  binding. Do not accept arbitrary raw LastEvaluatedKey objects from clients.

Illustrative native DynamoDB shape (not a complete authorization/transaction):

```python
table.query(
    KeyConditionExpression="#pk = :pk AND begins_with(#sk, :prefix)",
    ExpressionAttributeNames={"#pk": "PK", "#sk": "SK"},
    ExpressionAttributeValues={
        ":pk": authorized_event_key,
        ":prefix": "CATEGORY#",
    },
    Limit=50,
)
```

The `authorized_event_key` must be derived after tenant authorization. Bound
values do not protect against reading another tenant when the key is wrong.

Also MUST prevent other injection classes: escape HTML/email templates, sanitize
allowed rich text, prohibit untrusted eval/exec/pickle/unsafe YAML, avoid shell=True
and shell interpolation, constrain file paths, and neutralize spreadsheet-formula
cells in CSV exports. Do not fetch arbitrary supplied URLs: allowlist provider
destinations and prevent redirects to private/metadata addresses. PDF/image
renderers must not fetch attacker-selected local files or network resources.
Reference: OWASP SQL, NoSQL and REST security guidance [S5, S6, S8].

## 5. Identity, authorization and private data

- MUST authenticate and authorize every private request at resource level; role
  alone is insufficient. A registration/payment/event ID is never proof of access.
- MUST preserve hashed, expiring, revocable session tokens; secure HttpOnly cookies,
  explicit SameSite policy and CSRF checks for cookie-authenticated mutations.
  Passwords use a maintained adaptive password-hashing library, never encryption
  or a plain fast hash. Use cryptographic randomness for tokens and verify reset
  tokens once with expiry/rate limits. Do not store login secrets in localStorage.
- MUST enforce privileged MFA, session revocation and audit for admin operations.
  Keep guest ticket/claim links scoped and short-lived; redact URLs/tokens in logs
  and referrers. Verify ownership rather than trusting submitted email.
- MUST allowlist CORS origins/methods; CORS is not authorization or CSRF protection.
- MUST grant each execution role only necessary tables/indexes/buckets/actions.
  No browser AWS credentials for unrestricted table access. Prefer short-lived CI
  federation over permanent AWS keys; never ship secrets in VITE variables.
- MUST keep S3 buckets private, use scoped short-lived access, validate upload
  size/content and resource ownership. Presigned URLs are bearer credentials;
  issuance must be authorized and uploaded objects validated before publication.
- MUST keep raw participant/payment payloads, secrets and authentication headers
  out of logs. Apply erasure to projections/delivery copies and suppress queued
  notifications. Retention for financial evidence is explicitly documented.

## 6. Money, inventory and asynchronous safety

MUST follow `transaction-design.md`. Non-negotiable: integer paise, frozen price
and consent snapshots, conditional inventory, durable command digests, verified
provider/account/amount binding, bounded refund reservations and immutable audit.
Cached availability is advisory. Neither GSI results nor client state authorize
inventory/payment/refund transitions. A cancellation does not mean money returned.

Webhook handlers MUST verify the original raw signed body before trusting parsed
values. Apply provider-specific replay/timestamp rules and durable deduplication;
do not reject legitimate delayed provider retries using an invented timeout.
Persist verified work before ACK; unknown IDs and ordering races have documented
retry/reconciliation behavior. Never log complete webhook/provider responses.

MUST use transactional outbox for business state plus job intent. SQS/streams are
at-least-once: idempotent consumers, partial batch failures, DLQs, bounded backoff,
visibility timeout sized to execution, recovery leases and monitored stuck work.
Persist financial effect identifiers beyond short transport deduplication windows.
Do not assume “exactly once” payment/email delivery from a queue or lock.

## 7. Python implementation standard

Project choices, informed by PEP 8 and AWS Lambda guidance [S1, S10]:

- Use a currently supported Lambda Python runtime and pinned reproducible
  dependencies. Record upgrades; do not assume runtime-bundled SDK versions match.
- Adopt Ruff lint/format, one type checker (mypy), pytest and dependency auditing.
  Configure these in pyproject/CI when the code scaffold exists; do not claim CI
  gates are active just because this document lists them.
- Follow PEP 8 naming/structure; choose a consistent formatter line length (88
  proposed). Type public functions, domain models, repository/provider interfaces
  and return values. Limit Any to validated boundaries.
- Validate configuration once with typed settings; fail safely on missing required
  settings. Do not make startup create infrastructure, demo users or schema changes.
- Use explicit domain exceptions mapped to stable HTTP error codes; no bare
  except/pass. Unexpected errors return generic messages plus correlation IDs.
  Logs must not include validation payloads containing PII by default.
- Use timezone-aware UTC for instants, date-only types for DOB and explicit event
  timezone for scheduling. Inclusive age rules require event-date tests.
- Money uses integer paise; Decimal for validated decimal conversion. No float
  currency calculations, mutable default arguments or security checks via assert.
- Inject clocks/ID generators/provider interfaces for deterministic tests. Avoid
  giant service modules and business rules embedded in serializers or routers.
- Use context managers and explicit HTTP connect/read timeouts. Avoid blocking
  boto3/network calls directly inside async handlers; use a coherent synchronous
  model or bounded thread offloading. Async syntax alone does not improve scaling.
- Bound parallel calls and SDK retries; nested retry layers must share a total
  attempt/deadline budget. Handle pagination and unprocessed batch items explicitly.
- Security tokens use secrets, signatures use vetted libraries and constant-time
  verification where applicable. Never implement custom cryptography.

## 8. Observability, deployment and recovery

MUST use structured sanitized logs with request/command/job IDs, bounded retention
and sampling. Do not put user IDs/registration IDs into high-cardinality metric
dimensions. Track API errors/latency/429s, Lambda errors/throttles/concurrency,
database conflicts/throttles, oldest queue age/DLQ depth, pending payments/refunds,
email failures and inventory/ledger reconciliation failures.

MUST define alarm destinations and test delivery. Cheap health checks do not call
the database or payment provider. Scheduled checks are intentional and costed.
Enable appropriate backups/deletion protection and rehearse restore. Restored
outbox records must not replay settled money or historical emails automatically.

Use separate staging/production resources and least-privilege deployment roles.
Build immutable versioned artifacts; review infrastructure/IAM changes, schema
compatibility, rollback and migration manifests. Secrets stay outside source and
build artifacts. Dependency/secret/IaC checks run in CI when implemented.
Production deployment/cutover remains explicitly user-authorized.

## 9. Required review and verification

Every feature change MUST identify its access patterns, tenant authorization,
validation schema, cache policy, transaction/idempotency boundary, failure/retry
behavior, maximum work per request, observable signals and relevant tests.
Update design documentation when those change; record intentional deviations with
reason and compensating controls, not silent exceptions.

Before release verify:

- Cross-tenant and participant ownership attacks, revoked sessions, CSRF and MFA.
- SQL/NoSQL/operator-injection payloads, unexpected mutation fields, forged
  pagination cursors, HTML/CSV injection and oversized/malformed inputs.
- Two-user edge/browser cache isolation, logout clearing, publication invalidation
  and authoritative checkout checks despite stale public availability.
- Login/checkout/export/resend throttling, shared venue networks and recovery under
  429s. Direct-origin bypass if relying on edge WAF.
- Last-seat contention, webhook duplicates/order changes, provider timeouts,
  concurrent refunds, cancellation/check-in races and outbox replay.
- Failed SQS batch handling, exhausted retries, DLQ replay and restoration.
- Python lint/format/type checks, domain/integration tests and actual AWS staging
  checks for IAM/cache/throttling behavior. Local mocks do not prove these controls.

## Primary sources

- S1: [AWS Lambda best practices](https://docs.aws.amazon.com/lambda/latest/dg/best-practices.html)
- S2: [HTTP API throttling](https://docs.aws.amazon.com/apigateway/latest/developerguide/http-api-throttling.html)
- S3: [HTTP API versus REST API](https://docs.aws.amazon.com/apigateway/latest/developerguide/http-api-vs-rest.html)
- S4: [CloudFront cache policies](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/cache-key-understand-cache-policy.html)
- S5: [OWASP SQL injection prevention](https://cheatsheetseries.owasp.org/cheatsheets/SQL_Injection_Prevention_Cheat_Sheet.html)
- S6: [OWASP NoSQL security](https://cheatsheetseries.owasp.org/cheatsheets/NoSQL_Security_Cheat_Sheet.html)
- S7: [Pydantic strict validation](https://docs.pydantic.dev/latest/concepts/strict_mode/)
- S8: [OWASP REST security](https://cheatsheetseries.owasp.org/cheatsheets/REST_Security_Cheat_Sheet.html)
- S9: [API keys and usage-plan limitations](https://docs.aws.amazon.com/apigateway/latest/developerguide/api-gateway-api-usage-plans.html)
- S10: [Python PEP 8](https://peps.python.org/pep-0008/)
- S11: [AWS idempotent application design](https://docs.aws.amazon.com/lambda/latest/dg/concepts-application-design.html)
- S12: [Lambda SQS handling](https://docs.aws.amazon.com/lambda/latest/dg/with-sqs.html)

Recheck changing service limits, runtime support and pricing during infrastructure
implementation. This is use-case-specific guidance, not a claim to cover every
possible attack or every AWS service feature.

## Toolkit implementation note

The repository includes a no-deploy toolkit under `toolkit/` and a project skill
under `.cursor/skills/sportpass-serverless-toolkit/`. The toolkit provides
explicit cache policies, sanitized ETag responses, redacted structured logs,
bounded retry primitives, deterministic operation-based cost estimates, and
static Serverless audits. The initial runtime integration covers only the
sanitized public event list/detail projection; private, payment, ticket, and
mutation routes remain `private, no-store`. Managed AWS cache behavior, IAM,
throttling, backup/restore, and real pricing remain staging verification gates.
# Shared-service architecture amendment

The approved [shared services design](shared-services-design.md) governs the
three independent deployments: SportPass, Payments and Notifications. It
supersedes earlier single-stack service ownership and platform-wide Lambda/table
counts in this document. Payment provider state and notification delivery state
belong to their respective services; SportPass retains product policy, inventory,
accounting and scoped projections. Cross-service effects use durable commands,
events and reconciliation, never a shared database transaction. The separate
service stacks are implemented in the repository, while managed deployment and
end-to-end cloud verification remain release gates.

