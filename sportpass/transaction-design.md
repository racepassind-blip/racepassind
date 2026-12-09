# Transaction and recovery design

## Rules shared by all commands

Each mutation supplies a caller-scoped idempotency key and canonical payload hash.
Persist the result pointer with the transaction. A mismatch is rejected. Retain
financial deduplication records for their business retention period; DynamoDB's
client token alone is insufficient (its idempotency window is ten minutes).
Use version conditions for read-modify-write decisions and bounded jittered retries
for conflicts. Do not retry invalid input, sold-out conditions or permission failures.

Transactions target at most 100 distinct items and 4 MB. Combine conditions and
updates on the same item into one action. Compute the action/byte budget before
accepting a batch, including participants, consents, projections, audit and outbox.
Oversized group bookings require a separately designed workflow; never split an
advertised atomic purchase into unrelated writes. BatchWriteItem is not atomic.

## Reserve capacity

Event inventory stores capacity, available, held and confirmed participant units.
Ticket inventory tracks entry units; the adapter defines units consumed by a team.
Maintain `available + held + confirmed = capacity` for capped inventory, with
explicit audited capacity adjustments. Unlimited capacity is an explicit mode.

In one transaction: condition-check event publication/window/config version;
decrement available/increment held on event and relevant ticket/extra stock rows
with sufficient-availability conditions; create order, registrations, participant
and consent snapshots, command result and expiry intent. Guard discount limits
with conditional usage/reservation records when applicable. Free instant entries
can move directly to confirmed; approval entries hold capacity pending review.

Event configuration edits and closure change the version checked by checkout.
Server time and the saved deadline govern expiry. TTL only cleans up records later;
it must never release stock or validate a session by itself.

## Create payment and apply verified success

1. SportPass commits its order, frozen amount, currency, merchant binding and
   payment command intent in its own transaction. Payments accepts the command
   through an authenticated queue/interface and creates its provider-bound intent.
2. Payments calls the provider outside its database transaction. On ambiguous
   timeout, query the same provider order; do not create an unrelated replacement
   charge.
   If the checkout session is still missing, an account-owned resume request or
   confirmation-token-protected guest resume request may append a bounded Core
   `CREATE_PAYMENT_SESSION` job. The retry reads the canonical frozen order,
   keeps the `payment-{orderId}` idempotency key, enforces a 15-second per-order
   cooldown and at most five retries per ten minutes, and never releases held
   inventory. Durable session state is `pending`, `ready`, or `failed`.
   The checkout UI polls for 30 seconds, performs one automatic safe resume,
   and then shows a bounded recovery state. A scheduled Core worker recovers
   stale outbox jobs even when the browser is closed. If a duplicate command
   finds an existing provider session, Payments re-emits a ready result; if
   temporary provider failures exhaust queue retries, Payments emits the
   sanitized `provider_unavailable` failure result.
   Each retry stores its Core outbox ID as the session attempt ID. Payments
   emits a distinct durable failure event for each attempt while preserving
   the original payment idempotency key. Core ignores failures for superseded
   attempts and ready sessions, and session events cannot reopen closed orders.
   DynamoDB request-shape tests validate numeric timestamps and typed keys
   against the SDK model; managed concurrency and IAM remain cloud gates.
   The provider return URL is a stable frontend `/checkout` route. The browser
   resolves it through the saved event-scoped checkout pointer, navigates to the
   event checkout with a `cashfree_return` marker, and rechecks the existing
   registration/order. If the pointer is unavailable, the UI gives recovery
   guidance and does not create another registration or payment session.
   A browser return or explicit status check also queues a bounded
   `ReconcilePayment` command for the existing payment ID. Payments queries
   Cashfree's server API for the saved provider order and accepts only a
   normalized, amount/currency/account/environment-bound `SUCCESS` capture;
   the browser return itself is never evidence. Cashfree webhook delivery is
   configured to the Payments `/webhooks/cashfree` endpoint, while the status
   query remains the recovery path for delayed or missed webhook delivery.
3. Payments verifies webhook raw signature and binding; durably records receipt
   before ACK. Queue processing. Webhook receipt deduplication is distinct from
   payment-effect deduplication because providers may emit several events for one
   payment.
4. Payments publishes a verified PaymentCaptured event. SportPass transactionally
   conditions its order and held registrations, records the payment effect, moves
   held units to confirmed, creates immutable journal/receipt, command/effect
   marker and confirmation outbox. An already applied success returns its saved
   outcome.

Expiry and success compete on the same order version/state. If expiry wins and
inventory was released, a late verified payment is recorded as collected-but-needs-
resolution, with a financial liability and review/refund path. Do not ignore the
money or silently reconfirm a sold-out booking. Direct UPI/manual-reference entries
need their own review policy; a timer is not proof that money was never transferred.

## Cancellation and refund

Cancellation transaction: verify policy/actor and registration version, revoke
admission, release inventory once if applicable, store cancellation reason/actor,
record any refund obligation and notification intent. Registration cancellation
and provider refund execution remain separate states.

Organizer-approval policies create a requested refund up to the saved refundable
amount for organizer review. Cashfree completion is admin-only; organizer
mark-sent is restricted to Direct UPI. Core reconciles against the approved
amount and resolves notification intents to the configured Core table.
Manual evidence is an admin attestation after checking SUCCESS, order and amount
in Cashfree Dashboard; it does not independently query the provider.

Order money summary stores captured, refunded and refund-reserved paise. The
cancellation transaction reserves the requested amount only if
`captured - refunded - refundReserved >= requested` using a version-checked
computed balance (DynamoDB condition expressions must be built with supported
operands, not copied from this mathematical notation). Organizer approval may
reduce that amount; the difference is released conditionally, and rejection
releases the full reservation. Include registration/line-level caps so one
entry cannot consume another's refundable share.

Commit refund ID, allocation, amount and a durable refund job in SportPass.
The deployed default is manual provider execution: Core marks the job
`manual_required`, an admin completes the refund in the Cashfree Dashboard, and
the admin records the successful Cashfree Refund ID (with optional UTR) in
SportPass. Payments validates the saved payment/order, amount and currency,
claims the provider Refund ID uniquely, debits its captured refundable balance
exactly once and emits the existing `RefundConfirmed` event. Signed provider
webhooks remain authoritative when they arrive; pending, unknown or unbound
evidence remains `needs_review` and never completes the product refund.
On confirmed success SportPass atomically decreases reserved, increases refunded
and appends balanced journal entries plus notification intent. The previous
automatic `RequestRefund` reservation/submission path remains available only as
an explicit future configuration with fixed provider egress; it is not the
default startup path.

The initial Core vertical slice accepts participant-owned cancellation for an
individual registration. It reads the event's saved refund policy and frozen
order allocation (including a snapshot of the refund policy), then one
transaction revokes admission, releases held or confirmed inventory, records
the cancellation, reserves the refundable amount in the order summary, and
writes a `REQUEST_REFUND` outbox job. The job publisher holds that job in
`manual_required` mode and does not publish `RequestRefund`. The organizer then
reviews the participant's refund request, approves/reduces it or rejects it;
only an approved request can reach the admin's Cashfree Dashboard step. After
an admin records successful Dashboard evidence, Core publishes the
provider-neutral `RecordManualRefund` command; no Lambda or Core transaction
calls Cashfree. Event-wide cancellation remains a separate workflow.

The current Payments implementation represents the provider-side ceiling as
`refundAvailablePaise` on the payment item. `RecordManualRefund` atomically
claims the command and unique provider Refund ID, conditionally decrements that
balance, writes a confirmed refund item and emits the result outbox event. It
does not call Cashfree. Signed webhook evidence is applied through the same
idempotent store; a webhook without a local reservation is retained as
`needs_review` rather than authorizing a new refund. The automatic
`RequestRefund`/`RefundWorker` path remains guarded and is only enabled by an
explicit configuration change.

Proposed states: requested → approved → manual_required → pending → confirmed;
alternatives rejected, definitively-failed or needs-review. Record full/partial
amounts and fee treatment explicitly. Manual off-platform refunds retain their
separate classification and must not inflate platform revenue/refund totals.

Event-wide cancellation first blocks new sales, then executes resumable per-entry
commands with progress/cursors. It is not one giant transaction. Existing charges
and pending payment attempts remain subject to reconciliation. Never equate an
archived event with cancelled registrations or completed refunds.

## Other transaction boundaries

| Command | Atomic boundary and recovery |
|---|---|
| Check-in | Condition active confirmed registration/version and event admission policy; create unique registration/checkpoint item. Cancellation changes the guarded registration version. |
| Category transfer | Old/new stock updates, participant eligibility/config guards, registration snapshot/version and financial adjustment intent. Explicit legacy over-capacity exceptions require authorization and audit. |
| Waitlist join | Event/email uniqueness sentinel, versioned queue counter, entry and notification intent. |
| Waitlist promote | Strongly discover first waiting entry, then condition queue-head/version and entry state while reserving stock and writing invitation. Invitation claim transfers the same reservation; never reserves twice. |
| Bib assignment | Unique number sentinel plus registration assignment/history; reassignment releases only the expected previous owner. |
| Match approval | Versioned score/roster checks, approved result and deterministic advancement intent. Downstream correction is a tracked workflow. |
| Merchandise checkout | Variant stock + shop order + payment aggregate; never reuse registration inventory. |
| Credit spend/top-up | Conditional balance, immutable credit transaction, verified funding effect and idempotency marker. |
| Settlement | Frozen eligible journal cutoff and allocation claims prevent paying the same collection twice; provider payout/reconciliation separate. |
| Membership/email change | Update both membership edges or email uniqueness owner atomically; reauthorize privileged commands. |
| Publish result/announcement | Validate approved version and create sanitized projection/update intent; old scheduled jobs cannot republish superseded content. |

Financial journal proposals use balanced integer-paise postings per business
transaction. Define account mapping for provider clearing, organizer payable,
platform revenue, refund liabilities and adjustments before implementation.
Dashboard totals are projections; they never authorize refunds/payouts. Migrate
historical balances with reconciled opening entries instead of inventing past flows.

## Durable jobs and external effects

Write outbox intent with the business transaction. A filtered DynamoDB Stream
consumer dispatches to SQS. Mark dispatched only after queue acceptance. A crash
between send and mark can duplicate delivery; the worker claims a deterministic
job/effect ID and validates canonical state/version. Do not assume all stream
records of a database transaction arrive together or in order.

Use bounded retries, partial batch responses, DLQs and alarms. Due-work index
reconciliation recovers undispatched/stuck records beyond stream retention; lease
expiry permits recovery but never proves an external effect did not happen.
Preserve payload pointers and progress until terminal resolution. Schedule future
expiry work only through persisted intent so failed schedule creation is recoverable.

Email/WhatsApp external acceptance cannot be made exactly-once by a database lock.
Use provider idempotency where supported, persisted attempt IDs and conservative
handling of ambiguous responses. Fetch current consent/erasure state before send.
Do not blindly retry financial calls or repeated notification fan-out.

Payment reconciliation is also a delivery-repair boundary: an already-captured
Payments aggregate may emit a uniquely keyed `PaymentCaptured` replay event when
the original event was lost or dead-lettered. The replay carries only the
persisted, provider-verified capture evidence, never a browser assertion or a
new provider charge, and Core processes it idempotently.

The V2/Core registration contract supports a bounded batch of up to 15
individual entries. The batch transaction creates one child registration per
ticket, aggregates event and per-ticket inventory holds, and writes one order,
payment-session outbox and hold-expiry job. Provider capture confirms every
child and creates one ticket intent per child only after the authoritative
amount is verified. The browser preserves each participant's form data and
credential. Organizer `max_per_user` remains authoritative when configured;
otherwise the platform batch bound applies. Partial cancellation/refund of a
shared batch order is deliberately rejected until its accounting contract is
implemented.

## Sources

- [Transactions and idempotency](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/transaction-apis.html)
- [Transactional outbox](https://docs.aws.amazon.com/prescriptive-guidance/latest/cloud-design-patterns/transactional-outbox.html)
- [TTL deletion timing](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/TTL.html)
- [Lambda/SQS duplicate delivery](https://docs.aws.amazon.com/lambda/latest/dg/with-sqs.html)
- [Partial batch failure handling](https://docs.aws.amazon.com/lambda/latest/dg/services-sqs-errorhandling.html)
# Shared-service architecture amendment

The approved [shared services design](shared-services-design.md) governs the
three independent deployments: SportPass, Payments and Notifications. It
supersedes earlier single-stack service ownership and platform-wide Lambda/table
counts in this document. Payment provider state and notification delivery state
belong to their respective services; SportPass retains product policy, inventory,
accounting and scoped projections. Cross-service effects use durable commands,
events and reconciliation, never a shared database transaction. The Core,
Payments, and Notifications service definitions and handlers now implement this
boundary as separate Serverless stacks. Managed-environment deployment,
permissions, and end-to-end delivery still require staging verification.


### Cashfree browser return recovery

Account checkout recovery waits for authentication initialization and preserves the
saved registration and return destination when sign-in is required. Guest recovery
continues using its scoped confirmation credential. Status lookup failures are
shown separately from a verified pending result. Manual checks read Core status
even if requesting reconciliation fails and restart bounded polling; provider
returns never automatically launch another checkout. Confirmation navigation still
requires authoritative Core capture/confirmation. Local regression coverage does
not establish deployed provider or queue health.
