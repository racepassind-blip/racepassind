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
result events to the configured SportPass queue. RequestRefund uses a second
four-write transaction to claim the refund command, reserve captured balance,
persist the refund and enqueue provider submission work.

`payment_worker.CheckoutWorker` executes the provider call after the transaction,
conditioned on the saved payment version. It reuses the same provider key after
temporary errors and returns an existing checkout without calling the provider
again. The DynamoDB store and command SQS event-source handler are connected for
both CreatePayment and RequestRefund; provider reconciliation and operational
tooling remain.

The SQS `commandWorker` and `DynamoPaymentStore` are now connected. Malformed
commands leave the retry loop, unexpected storage/provider failures request a
partial-batch retry, and duplicate commands are re-read by idempotency key before
another transaction is attempted. `RefundWorker` uses the stable refund key,
retries ambiguous provider calls, and releases a reserved balance on a definitive
provider rejection. The `webhookIngress` API verifies Cashfree's
raw-body signature and queues only normalized capture/refund evidence; it never
stores or logs the raw payload. A hashed provider event receipt is persisted
before the 200 response so queue-send retries remain safe.

This is the independent Serverless Framework deployment for payment
intents, provider verification, refunds and reconciliation used by SportPass
and future products.

The current implementation contains provider-neutral contracts, pure state
transitions, the Cashfree adapter, checkout/refund workers, signed webhook
ingress and webhook consumer. It has not been deployed and is not production
ready: remaining milestones are provider reconciliation, cross-stack
authorization configuration, organizer/event-wide cancellation workflows,
identity integration and sandbox acceptance testing. Provider adapters must bind
amount/currency/account/environment/order to the saved intent and reconcile
ambiguous outcomes.

The service receives trusted backend commands through an authenticated queue or
service interface. Browsers never supply the authoritative amount, merchant
account, provider environment or refund balance.
