# Shared payments and notifications

Approved planning decision: three independent Serverless Framework deployments
in this repository. This document supersedes earlier single-stack ownership and
eight-Lambda/three-table totals. The shared Payments deployment now has a local
contract/state-machine implementation; AWS resources and production provider
configuration remain undeployed.

## Deployment and data ownership

| Deployment entry point | Owns |
|---|---|
| `sportpass/serverless.yml` | Identity, events, inventory, orders, registrations, fee policies, refund eligibility, product accounting, tickets and dashboards |
| `payment_service/serverless.yml` | Payment intents/attempts, provider credentials, verified receipts, refund execution, reconciliation, payment event outbox |
| `notification_service/serverless.yml` | Email (SES or Resend)/WhatsApp adapters, versioned templates, delivery attempts/status, suppression, dispatch quotas and delivery event outbox |

The latter two paths are repository-root siblings. Payments has the initial
provider/state-machine scaffold, and `notification_service/serverless.yml` now
has the initial delivery implementation; neither stack is deployed. Each service has its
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

Payment commands: CreatePayment, RequestRefund. Status queries: GetPayment,
GetRefund. CreatePayment carries productOrderId, integer amountPaise, currency
and an authorized merchant binding. Payments validates these against its saved
intent and provider evidence; SportPass remains responsible for correct pricing.
Results include PaymentSessionReady, PaymentCaptured, PaymentFailed,
RefundConfirmed and RefundFailed, with aggregate version, IDs, amount, currency
and account/environment binding. Pending/ambiguous states remain queryable.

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

## End-to-end and failure boundaries

1. SportPass atomically reserves stock and saves order/pricing plus payment intent
   in its outbox. Free orders bypass Payments.
2. Payments durably accepts the command and creates/reconciles the provider order
   using a stable merchant reference. It publishes the checkout-session result.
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
   ticket truth or making the bucket public. Notifications queues email/WhatsApp
   delivery and records provider results independently. The current implementation covers the command,
   job, attempt, suppression, cancellation, durable hourly quotas, retry/DLQ,
   result outbox and Core result reconciliation; SES/Resend provider delivery
   webhooks and bounce/complaint reconciliation remain release work.
6. Organizer/admin check-in validates a signed QR locator or manual registration
   ID against canonical Core records. A conditional registration-version update
   and unique checkpoint item make admission one-time and retry-safe; it does not
   call Payments or Notifications synchronously.

There is no transaction spanning services. Each boundary uses durable outbox and
inbox records, bounded retries, DLQs and reconciliation. If publication fails
after commit, recover from the producer outbox. If a response is lost, retry the
same command or query its status. Never create a replacement charge or refund
merely because a request timed out.

SportPass approves cancellation and reserves refundable line/fee allocations.
Payments independently enforces captured minus completed/in-flight refunds for
the payment. Both use the same stable refund ID. Definitive rejection releases
reservations once; uncertainty retains them until reconciliation. Refund
confirmation updates the product journal through an idempotent consumer.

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
   publishers, RequestRefund reservation/submission handling and the initial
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
