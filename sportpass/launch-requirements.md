# Launch requirements

## Confirmed mandatory scope

The user confirmed that all basic event registration features, participant login,
organizer login, admin login, payments, refunds and cancellation are mandatory.
These are release blockers, not optional follow-up work. P1/P2 features must not
delay or substitute for completing these core journeys.

### Access for every role

- Participant: sign up, log in/out, recover access, view only their registrations,
  retrieve tickets, and request cancellation/refund under the applicable policy.
- Organizer: log in/out, recover access, manage only authorized organizations and
  events, view registrations, review cancellations/refunds and inspect payment state.
- Admin: log in/out with privileged MFA, manage organizer access and investigate
  payment/refund exceptions through audited actions. Admin access must not permit
  marking a provider payment/refund successful without authoritative evidence.
- Test expired/revoked sessions, failed login, recovery, role boundaries and
  cross-organization access. Hiding a frontend screen is not authorization.

### Payment, cancellation and refund release blockers

- Successful, failed, abandoned and pending payments have explicit visible states.
  Network failure after a provider accepts money must recover without charging twice.
- Duplicate/out-of-order webhooks and reconciliation converge on the same verified
  payment outcome. Late payment after expiry/cancellation enters review and cannot
  silently resurrect a cancelled entry or oversell inventory.
- Participant cancellation requests and organizer cancellation decisions are
  authorized and audited. Define policy, eligibility and any review step explicitly.
- Free-entry cancellation releases capacity once. Paid-entry cancellation records
  the registration decision separately from any refund obligation and execution.
- Refunds support the required full/partial amounts, approval, manual provider
  execution, pending, confirmed and failed/review states. A successful Cashfree
  Dashboard refund is recorded by its provider Refund ID; pending or uncertain
  evidence must reconcile before the product refund is completed or another
  transfer is arranged.
- A participant refund request is visible to the organizer, and only an
  organizer-approved request may reach the admin Cashfree execution step.
  Rejections and partial approvals release the unused reservation exactly once;
  participant and organizer outcome notifications are durable, non-financial
  intents.
- Concurrent partial refunds cannot exceed the verified refundable balance after
  accounting for completed and in-flight refunds. Ledger entries remain consistent.
- Payment-versus-cancellation, refund-versus-retry and cancellation-versus-check-in
  races have defined outcomes and integration tests.
- Cancelled tickets become invalid for admission. Participant, organizer and admin
  views agree on registration, payment and refund state; notifications reflect
  confirmed transitions without treating email delivery as financial completion.
- Event cancellation has an explicit affected-registration/refund workflow with
  per-registration progress and retry. Archiving an event does not cancel it or
  refund money. Never report a bulk refund as complete while individual cases fail.
- Every failure has an operator-visible recovery path and immutable audit history.

Launch requires passing end-to-end free and paid registration, participant access,
organizer management, admin recovery, cancellation and refund scenarios using the
payment provider sandbox, plus concurrency tests of the monetary invariants.

The current implementation has the first basic check-in slice: an authorized
organizer/admin can submit a signed QR token or registration ID, and Core records
one conditional admission with duplicate detection. This is not yet the complete
organizer search/export experience; the initial paginated event roster is now
available, while filters/export, camera scanning and event-day load verification
remain release work.

## Participant journey

Discover/open event → select category → enter participant details and consent →
review server-calculated price → reserve capacity → free confirmation or payment →
verified confirmation → ticket email → view/download ticket → event check-in.

Payment, registration and email delivery have separate states. An email failure
must not revoke a paid registration. A browser success page must not confirm money.

## Acceptance checklist

- [ ] Organizer can create/publish/close an event with category prices, capacity,
  registration window, location, rules and contact details.
- [ ] Closed, ended, unpublished or full events reject checkout on the server.
- [ ] Required fields, category eligibility, waiver and guardian consent are
  validated consistently for guest, account and manual entry.
- [ ] Price/fees are calculated server-side, frozen on the order and stored in
  integer paise. Organizer and platform financial views retain their boundaries.
- [ ] Competing requests for the final place never oversell. Expired reservation
  checks use timestamps and conditional transitions, not DynamoDB TTL deletion.
- [ ] Repeated submissions with the same idempotency key return the same result;
  altered payloads cannot reuse that key.
- [ ] Verified payment amount, currency, order and provider account/environment
  match before confirmation. Duplicate/out-of-order webhooks are safe.
- [ ] Timeouts, missed webhooks and late payments enter recoverable states.
  External provider calls are reconciled rather than treated as DB-atomic.
- [ ] Confirmed participants can securely retrieve their ticket even if email fails.
- [ ] Ticket emails have durable jobs, attempt records, bounded retries and manual
  resend. Ambiguous sends are handled without an uncontrolled resend loop.
- [ ] Participant registration history and guest retrieval reveal only owned records.
- [ ] Organizer can search/filter registrations, inspect payment/email/check-in
  status and export an authorized roster without platform-private accounting data.
- [ ] Cancellation/refund actions are audited, cannot exceed captured funds and
  cannot duplicate refunds. In the default Cashfree path, Core creates a
  `manual_required` queue item; an admin must complete the provider refund in
  Cashfree Dashboard and record successful provider evidence before SportPass
  marks the refund completed. Cancellation does not falsely imply a completed
  refund. Organizer approval is a hard gate before provider execution, and
  participant/organizer/admin views agree on the resulting status.
- [ ] Basic QR/manual check-in accepts valid confirmed entries and detects repeats.
- [ ] Tenant isolation, session/CSRF protections, privileged MFA, private storage,
  safe logging and privacy retention/deletion are verified.
- [ ] Backups restore successfully and money/registration counts reconcile.

## 500-person event verification

Also require the 1,500-registration and synchronized 1,500-client burst profiles
in `product-specification.md`. These are test targets, not platform registration caps.

Test both normal traffic and bursts; 500 attendees is not 500 requests/second.
Use synthetic data and payment sandbox integrations.

- 500 simultaneous registration attempts against constrained capacity.
- Concurrent duplicate payment deliveries and retries during worker restarts.
- 500 attendee check-ins over 30 minutes, including duplicate scans.
- 500 concurrent ticket/result-page readers; results are only tested if enabled.
- Organizer search/export while registrations/check-ins occur.

Record latency, errors, throttling, transaction conflicts, job delay and cost.
Set latency targets before execution; do not claim success just because there
were no crashes. Correctness failures block launch regardless of latency.

## Cost and operations acceptance

Planning targets: under $5 for a quiet month and under $10 for a small event month,
excluding taxes, domain, payment fees, SMS/WhatsApp and unusually large downloads.
These are targets to measure, not quotes or guaranteed spending caps.

Measure storage/backups, API, database, queue, email, logs and file delivery.
Avoid dependence on temporary signup credits. Run an idle observation and event
simulation; document assumptions and regional rates before approving deployment.
Configure concurrency/request limits, bounded retries, log retention, alarms and
a recovery procedure. Queue delivery is retryable; consumers must be idempotent.

## Decisions to close before implementation

- Confirm required fields, extras and payment method for the existing event.
- Confirm who receives funds and whether organizer settlement is required at launch.
- Confirm guest/account access and authentication implementation.
- Define each DynamoDB access pattern, uniqueness rule, transaction boundary and
  reporting index; do not use table scans as the default organizer listing design.
- Decide whether the existing event finishes on v1 or is migrated with reconciled
  registrations, payments, refunds, consents and outstanding communications.
