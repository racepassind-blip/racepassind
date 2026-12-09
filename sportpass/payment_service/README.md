# Shared payment service

Product domains own order allocations, fee/refund policy and cancellation
eligibility. Payments owns the captured balance and enforces concurrent refund
reservations with a conditional DynamoDB transaction. Manual/off-platform
refunds remain a separate review and accounting path; they must never masquerade
as provider-confirmed capture.

`payment_domain.providers.PaymentProvider` is the provider boundary. Adapters must
return normalized evidence, verify the original signed webhook bytes, preserve
the saved merchant/refund reference on retries, and never treat a browser redirect
as capture evidence. `payment_providers.cashfree.CashfreeProvider` is the first
adapter; it returns Cashfree's `payment_session_id` as a generic checkout token
instead of inventing a checkout URL.

`payment_persistence` builds the four-write CreatePayment transaction:
idempotency command, product-order claim, payment aggregate and provider-checkout
outbox. Due work is bucketed and sharded rather than written to one hot pending
partition. `commandWorker` now executes `CheckoutWorker` after the intent
transaction and atomically marks the checkout job complete while creating a
`PaymentSessionReady` outbox event. A DynamoDB Streams publisher sends durable
result events to the configured SportPass queue. The deployed default is
manual-refund mode: `RecordManualRefund` atomically claims the command and
provider Refund ID, debits the captured balance once, persists the confirmed
refund and emits `RefundConfirmed` without calling Cashfree. `RequestRefund` is
retained only as an explicitly enabled future automatic mode.

`payment_worker.CheckoutWorker` executes the provider call after the transaction,
conditioned on the saved payment version. It reuses the same provider key after
temporary errors and returns an existing checkout without calling the provider
again. A duplicate CreatePayment command with an existing ready session emits a
deduplicated `PaymentSessionReady` replay event so a lost result delivery can be
repaired. After the queue's bounded temporary-error retries, Payments records a
sanitized `provider_unavailable` failure event instead of leaving Core pending
forever. The DynamoDB store and command SQS event-source handler are connected
for CreatePayment, ReconcilePayment and RequestRefund. Reconciliation queries
Cashfree's server API for the saved provider order and feeds only normalized
success evidence through the same capture state machine used by signed
webhooks.

The SQS `commandWorker` and `DynamoPaymentStore` are now connected. Malformed
commands leave the retry loop, unexpected storage/provider failures request a
partial-batch retry, and duplicate commands are re-read by idempotency key before
another transaction is attempted. Signed refund webhooks remain enabled and
can confirm a local refund or place unbound evidence in `needs_review`.
`RefundWorker` and automatic provider submission remain guarded for a future
fixed-egress deployment. The `webhookIngress` API verifies Cashfree's
raw-body signature and queues only normalized capture/refund evidence; it never
stores or logs the raw payload. A hashed provider event receipt is persisted
before the 200 response so queue-send retries remain safe.

Core owns a scheduled stale-session recovery worker that scans the sharded
payment outbox and reconstructs the same idempotent command from the frozen
order. Both Core and Payments expose CloudWatch queue-age and DLQ alarms for
the payment command/result path; deployments must connect those alarms to the
environment's alert destination.

This is the independent Serverless Framework deployment for payment
intents, provider verification, manual refund evidence and reconciliation used by SportPass
and future products.

The current implementation contains provider-neutral contracts, pure state
transitions, the Cashfree adapter, checkout/refund/reconciliation workers,
signed webhook ingress and webhook consumer. Provider adapters bind
amount/currency/account/environment/order to the saved intent and reconcile
ambiguous outcomes. Deployment acceptance still requires cross-stack
authorization configuration, organizer/event-wide cancellation workflows,
identity integration and sandbox acceptance testing.

The service receives trusted backend commands through an authenticated queue or
service interface. Browsers never supply the authoritative amount, merchant
account, provider environment or refund balance.
