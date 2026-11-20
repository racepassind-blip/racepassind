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
- Delivery attempts use leases, bounded exponential retry, ambiguous-outcome
  `unknown` state and result outbox events.
- SES is the email adapter; Meta WhatsApp Cloud API is an optional adapter.
- A scheduled recovery worker requeues due jobs when stream-to-SQS publication
  or a delivery enqueue is lost.

SportPass writes notification intents in the same Core transaction as free
confirmation, cancellation and the product-side application of paid capture or
refund results. The Core stream publisher sends only versioned commands; no
provider call occurs in a Core transaction and notification delivery never
confirms money or registration state.

## Provider configuration

Set `NOTIFICATION_FROM_EMAIL` to a verified SES identity, such as
`notification@sportpassindia.com`. Configure
`WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID` and the approved template
names/languages before enabling WhatsApp commands. Provider acceptance,
delivery webhooks, bounce/complaint suppression and sandbox tests remain
deployment gates.

Run focused tests from `sportpass-v2/`:

```text
PYTHONPATH=. python3 -m pytest -q notification_service/tests
```

Package this deployment from `notification_service/`, because its handlers and
package patterns are service-local:

```text
npx serverless package --stage staging
```

No deployment or provider write is performed by the local test suite.
