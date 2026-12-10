# Shared payments and notifications

Approved planning decision: three independent Serverless Framework deployments
in this repository. This document supersedes earlier single-stack ownership and
eight-Lambda/three-table totals. The shared Payments deployment now has a local
contract/state-machine implementation; AWS resources and production provider
configuration and managed deployment evidence remain outside this local review.

## Deployment and data ownership

| Deployment entry point | Owns |
|---|---|
| `sportpass/serverless.yml` | Identity, events, inventory, orders, registrations, fee policies, refund eligibility, product accounting, tickets and dashboards |
| `payment_service/serverless.yml` | Payment intents/attempts, provider credentials, verified receipts, refund execution, reconciliation, payment event outbox |
| `notification_service/serverless.yml` | Email (SES or Resend)/WhatsApp adapters, versioned templates, delivery attempts/status, suppression, dispatch quotas and delivery event outbox |

The latter two paths are repository-root siblings. Payments has the initial
provider/state-machine implementation, and `notification_service/serverless.yml`
has the initial delivery implementation. Each service has its
own roles, tables, queues, DLQs, logs and stage configuration. SportPass retains
Identity/Core/Operations; plan one additional on-demand table for each shared
service, with indexes finalized from access patterns before implementation.
Products never directly read or write another service's tables or secrets.
Core payment/refund rows are product references and accounting projections;
provider truth belongs to Payments. Operations delivery rows become references
and projections; delivery truth belongs to Notifications. Provider webhook
receipts move to the service owning that provider.

## Service contracts

Use versioned commands through authenticated backend interfaces. Start with
IAM-authorized SQS command ingress and EventBridge result events routed to
per-product SQS queues. Payment checkout-session retrieval uses a scoped,
authenticated backend status interface; browsers use their product backend.
Bind permitted product/tenant/account scope to authenticated producer identity;
a supplied productId or merchantAccountId never grants authority. Restrict bus
publishers and queue policies. Do not accept arbitrary callback URLs.

Every envelope includes schemaVersion, commandId/eventId, productId, tenantId,
correlationId, causationId and timestamp. Mutations include an idempotency key
and canonical payload digest, scoped by product, tenant and operation. Changed
payloads with the same key fail. Consumers persist deduplication and business
effects together; duplicate or out-of-order events cannot regress terminal state.

Payment commands: CreatePayment, RequestRefund and RecordManualRefund. Status
queries: GetPayment, GetRefund. CreatePayment carries productOrderId, integer
amountPaise, currency and an authorized merchant binding. Payments validates
these against its saved intent and provider evidence; SportPass remains
responsible for correct pricing. In the deployed default, Core publishes
RecordManualRefund only after an admin has completed the Cashfree Dashboard
refund and supplied its successful Refund ID; Payments never calls Cashfree for
that command. Results include PaymentSessionReady, PaymentCaptured,
PaymentSessionFailed, RefundConfirmed and RefundFailed, with aggregate version,
IDs, amount, currency and account/environment binding. Checkout-session failure
codes are restricted to sanitized provider/configuration values. Core exposes
session `pending`/`ready`/`failed` state through account and guest status reads;
resume requests are ownership/credential checked and write a Core outbox retry
using the canonical order amount and stable `payment-{orderId}` key. The retry
has a 15-second order cooldown and five-attempt ten-minute window. Pending or
ambiguous states remain queryable and never imply a completed refund.

Notification commands: SendNotification, SuppressRecipient, CancelNotification.
SendNotification carries a product-scoped template ID/version, channel, locale,
recipient reference, validated template variables, purpose, expiry and dedupe
key. Email commands may also carry an allowlisted primary and optional
secondary provider (`ses` or `resend`); the secondary is attempted only after a
definite primary failure, never after an ambiguous provider outcome. Use
minimized private payload storage when contact details are necessary; do not
broadcast recipient data on the shared event bus. Templates and senders are
allowlisted per product. Products own audience selection and consent capture;
Notifications enforces current preferences, suppression and consent evidence.
Return an accepted message ID; accepted, sent, delivered, read, failed and
unknown are distinct channel-dependent states, not a delivery guarantee.

Notification policy may choose email, WhatsApp, or both using product-admin
settings, purpose, consent, contact availability, provider readiness and cost or
quota rules. For the current phase, the SportPass admin owns a separate
product-level policy for each notification purpose, such as registration,
payment, refund, ticket and announcement; event-level overrides are a later
extension. The public
`SendNotification` contract remains single-channel: a `both` decision creates
two independently idempotent commands/jobs, with separate retries, quotas,
delivery states and failure reasons. Cross-channel fallback is never implicit.
Each channel owns its own worker/process and provider fallback chain. A provider
fallback stays inside that channel, requires a definite failure classification,
and preserves the same notification intent with a provider-specific idempotency
key; an ambiguous result must be reconciled instead of being sent to another
provider. The initial email chain is AWS SES first and Resend second; the admin
policy may change that order later. WhatsApp initially uses only the Meta
WhatsApp Cloud API; a WhatsApp fallback provider requires a later approval and
provider-acceptance test. Ambiguous provider outcomes are marked `unknown` and
shown in the admin notification review screen; only an explicit, reasoned admin
action can reconcile the original or queue one new send.

### Event deletion boundary

An archived-event deletion command is authorized by the admin surface and
enumerates only Core event partitions and event-owned projections. Core cancels
queued notification intents and sends a Notifications `CancelNotification`
tombstone for dispatched work before removing the Core intent. It does not delete payment
service provider orders, receipts, refunds, reconciliation evidence, or
notification-provider delivery history; unresolved payment, refund, settlement,
or provider work blocks deletion. Shared orders and account/organization
identities are never treated as event-owned. Sent email/WhatsApp messages,
provider inboxes, and backups follow their configured retention boundaries.

## End-to-end and failure boundaries

1. SportPass atomically reserves stock and saves order/pricing plus payment intent
   in its outbox. Free orders bypass Payments.
2. Payments durably accepts the command and creates/reconciles the provider order
   using a stable merchant reference. It publishes the checkout-session result;
   permanent provider/configuration failures publish `PaymentSessionFailed`
   without changing captured-payment state.
3. Payments verifies raw webhook signature, amount, currency, merchant account,
   environment and order binding, persists receipt before ACK, then atomically
   records captured funds and an outgoing event.
4. SportPass consumes PaymentCaptured, validates the saved order binding, and
   atomically records the effect, confirms inventory, posts its journal and
   creates ticket/notification work. The current slice creates ticket intents
   for free confirmation and paid capture, then creates confirmation
   notification intents only after the private ticket is ready; cancellation
   and refund outcomes create their own notification intents. Late capture after expiry enters financial
   review/refund recovery; it cannot silently resurrect released inventory.
5. SportPass generates the private ticket and sends a notification command after
   the ticket is ready. The command carries only a bounded reference to the
   private ticket object, so Notifications can attach the PDF without owning
   ticket truth or making the bucket public. Email CTAs use an opaque,
   expiring access token in a URL fragment; the public ticket endpoint stores
   only its hash, validates registration/ticket state, and returns a five-minute
   presigned URL. The PDF remains the offline fallback. Notifications queues email/WhatsApp
   delivery and records provider results independently. The current implementation covers the command,
   job, attempt, suppression, cancellation, durable hourly quotas, retry/DLQ,
   result outbox and Core result reconciliation; SES/Resend provider delivery
   webhooks and bounce/complaint reconciliation remain release work.
   For confirmation email templates (`registration.confirmed` and
   `payment.receipt`), the Core registration projection mirrors the
   notification intent lifecycle as `QUEUED`, `SENT`, `FAILED`, `NEEDS_REVIEW`,
   or `SUPPRESSED`. A result consumer updates that projection only when its
   intent ID is still current, so a resend cannot be overwritten by an older
   result; legacy intents can be reconciled with the dev-only dry-run utility.
6. Organizer/admin check-in validates a signed QR locator or manual registration
   ID against canonical Core records. A conditional registration-version update
   and unique checkpoint item make admission one-time and retry-safe; it does not
   call Payments or Notifications synchronously.

There is no transaction spanning services. Each boundary uses durable outbox and
inbox records, bounded retries, DLQs and reconciliation. If publication fails
after commit, recover from the producer outbox. If a response is lost, retry the
same command or query its status. Never create a replacement charge or refund
merely because a request timed out.

For a registration session that is still pending or has a permanent preparation
failure, Core's account resume route or confirmation-token-protected guest resume
route can create one bounded retry `JOB_INTENT`. The job publisher reconstructs
the command from the frozen order and participant snapshot; it never accepts a
browser-supplied amount and never creates a second payment order.

SportPass approves cancellation and reserves refundable line/fee allocations.
Payments independently enforces captured minus completed/in-flight refunds for
the payment. Both use the same stable refund ID. In the deployed manual path,
the admin completes the provider refund in Cashfree Dashboard and Payments
records the successful provider Refund ID exactly once; uncertainty remains
queryable until signed evidence or an explicit review resolves it. The guarded
automatic path retains the same stable ID and reservation rules if fixed egress
is explicitly enabled later. Refund confirmation updates the product journal
through an idempotent consumer.

Payment capture alone must not trigger a registration-confirmed notification:
only SportPass knows whether inventory confirmation succeeded. Business state
and ticket access remain valid when notification delivery fails.

## Notifications and operational requirements

One notification deployment supports both channels. The V2 admin communication
surface stores provider order and the test recipient in the SportPass Core
settings record. The complete V1-compatible WhatsApp provider configuration,
including connection, template and webhook fields, is written through the admin
API into the retained WhatsApp Secrets Manager document owned by the Notifications
deployment. Admin email tests and WhatsApp tests enter the same authenticated
command queue as transactional sends. Separate transactional and bulk
concurrency budgets prevent announcements from delaying tickets; the current
slice additionally applies bounded Lambda concurrency and a durable per-tenant
hourly message budget.
Validate current provider rules during adapter implementation, including
WhatsApp opt-in, template approval and service-window eligibility. Track email
bounces/complaints and suppress invalid recipients. Ambiguous sends require
provider reconciliation or explicit review rather than unlimited resending.
Private attachments use authorized object references and bounded access; never
fetch arbitrary user URLs. Privacy erasure propagates to pending jobs, attempts
and projections while retaining only required minimized audit evidence.

Enforce per-product/tenant/channel quotas, bounded fan-out and retries. Measure
cost including tables/backups, events, queues, logs, secrets and providers;
separate deployments do not guarantee zero idle cost or a hard spending cap.
Track stuck payments/refunds, outbox age, queue age, DLQs and delivery failures.
Restore/replay procedures reconcile existing provider effects before resuming.

## Build and acceptance sequence

1. Freeze schemas, producer authorization, status transitions and access patterns.
2. Scaffold the two independent stacks and contract tests with provider fakes.
   The Payments stack, provider-neutral contract tests, atomic CreatePayment
   builder, retry-safe checkout worker, Cashfree adapter and signed webhook
   intake are now started. The webhook consumer, receipt persistence and
   PaymentCaptured/refund outbox records, the initial cross-service command/result
   publishers, guarded RequestRefund reservation/submission handling, manual
   refund-evidence recording and the initial
   participant cancellation/refund producer are now implemented; cross-stack
   authorization configuration and sandbox acceptance remain.
3. Connect SportPass outbox to Payments, then implement sandbox capture/refund
   and product consumers, including expiry/cancellation races.
4. Connect ticket-ready notifications, provider adapters, delivery webhooks,
   suppression and transactional/bulk queues. The initial transactional
   notification stack and Core producers are now implemented; delivery webhooks,
   bounce/complaint reconciliation and bulk isolation remain.
5. Verify cross-product/tenant rejection, duplicate commands/events, publication
   failure, ambiguous provider outcomes, concurrent refunds, suppression races,
   DLQ recovery, independent deployments and compatible schema upgrades.

Existing registration scaffolding does not establish production readiness.
Authorizer wiring, SDK request validation, eligibility/consent enforcement,
concurrency integration tests and operational controls remain release gates.
No stacks, providers or production data are changed by this specification.
