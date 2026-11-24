# SportPass Notifications service

This is the third independent Serverless Framework deployment. It owns
transactional email/WhatsApp delivery state and provider credentials; it does
not own registration, payment, refund or ticket truth.

## Implemented boundary

- `SendNotification` accepts a versioned, allowlisted template command.
- `SuppressRecipient` records tenant/product-scoped suppression hashes.
- `CancelNotification` writes a cancellation tombstone before delivery.
- DynamoDB job acceptance is deduplicated by product, tenant and dedupe key.
- SQS command and delivery queues have bounded concurrency and DLQs.
- Result reconciliation also has a bounded queue and DLQ; Core updates the
  originating intent only after it receives the notification result.
- A durable DynamoDB hourly quota limits each product/tenant/channel. The dev
  default is 100 accepted messages per hour. In dev, function-level reserved
  concurrency is intentionally unset so the account can retain Lambda's
  required unreserved-concurrency floor; the command and delivery SQS event
  sources still cap concurrency at 2 and 5, respectively.
- Delivery attempts use leases, bounded exponential retry, ambiguous-outcome
  `unknown` state and result outbox events.
- SES and Resend are supported email adapters; Meta WhatsApp Cloud API is an
  optional adapter. Email commands may select a primary and secondary provider;
  fallback is used only after a definite failure, never after an ambiguous
  provider outcome.
- A scheduled recovery worker requeues due jobs when stream-to-SQS publication
  or a delivery enqueue is lost.

SportPass writes notification intents in the same Core transaction as free
confirmation, cancellation and the product-side application of paid capture or
refund results. The Core stream publisher sends only versioned commands; no
provider call occurs in a Core transaction and notification delivery never
confirms money or registration state.

## Provider configuration

The V2 admin communication page provisions and writes three retained Secrets
Manager documents on the first save: `sportpass/<stage>/notifications/config`,
`sportpass/<stage>/notifications/resend`, and
`sportpass/<stage>/notifications/whatsapp`. It writes validated sender, Resend
and WhatsApp values through the Core admin API;
the browser receives readiness flags only, never secret values. The notification
workers are the only runtime readers of those secrets. Legacy environment
fallbacks remain supported for migration, but are not required for the UI flow.

Set the provider order in the V2 admin communication settings page. `ses` uses
the SES sender fields in the config secret; `resend` uses both
`RESEND_API_KEY` and `RESEND_FROM_EMAIL` from the separate Resend secret.
`RESEND_FROM_EMAIL` may use V1-compatible display-name syntax such as
`SportPass <notifications@sportpassindia.com>`. Leave the provider unset (or
set it to `ses`) to use SES.
When Resend is selected, it receives the notification job's deterministic
idempotency key so retries do not create duplicate sends. The worker does not
silently fail over after an ambiguous provider response.

Admin email and WhatsApp tests enter the same command queue as transactional
notifications. Configure the WhatsApp access token, phone-number ID, Graph
version and approved template names/languages in the same UI before enabling
WhatsApp commands. Enabling a selected provider is rejected until its required
secret fields are configured, which prevents accidental queues of guaranteed
failures. Provider acceptance is recorded separately from later
delivery/read evidence; provider webhooks, bounce/complaint suppression and
sandbox acceptance remain release gates until the provider endpoints are
activated.

Run focused tests from `sportpass/`:

```text
PYTHONPATH=. python3 -m pytest -q notification_service/tests
```

Package this deployment from `notification_service/`, because its handlers and
package patterns are service-local:

```text
npx serverless package --stage staging
```

No deployment or provider write is performed by the local test suite.
