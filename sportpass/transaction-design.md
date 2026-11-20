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

Order money summary stores captured, refunded and refund-reserved paise. Approval
reserves amount only if `captured - refunded - refundReserved >= requested` using
a version-checked computed balance (DynamoDB condition expressions must be built
with supported operands, not copied from this mathematical notation). Include
registration/line-level caps so one entry cannot consume another's refundable share.

Commit refund ID, allocation, amount and durable submission intent in SportPass.
Payments enforces its provider-side captured/refunded ceiling and submits using
the same provider reference on retries. On confirmed success SportPass atomically
decreases reserved, increases refunded and appends balanced journal entries plus
notification intent.
On definitive rejection release reservation once. On ambiguous timeout retain the
reservation and reconcile; releasing it could allow a second refund.

The initial Core vertical slice accepts participant-owned cancellation for an
individual registration. It reads the event's saved refund policy and frozen
order allocation (including a snapshot of the refund policy), then one transaction revokes admission, releases held or
confirmed inventory, records the cancellation, reserves the refundable amount in
the order summary, and writes a `REQUEST_REFUND` outbox job. The job publisher
sends the provider-neutral `RequestRefund` command; no Lambda or Core transaction
calls the payment provider directly. Organizer approval and event-wide
cancellation remain separate workflows.

The current Payments implementation represents the provider-side ceiling as
`refundAvailablePaise` on the payment item. `RequestRefund` atomically claims the
command, conditionally decrements that balance, writes a `reserved` refund item,
and writes a deterministic provider-submission outbox item. `RefundWorker` then
calls the provider outside the transaction with the same refund ID/idempotency
key. Confirmed or pending evidence updates the refund item and emits a result
event; definitive failure conditionally restores the balance, marks the refund
failed, and emits `RefundFailed`. A refund webhook without a local reservation is
retained as `needs_review` rather than authorizing a new refund.

Proposed states: requested → approved → submitting → pending → confirmed;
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
events and reconciliation, never a shared database transaction. This is a
planning amendment; the separate service stacks are not implemented yet.

