# Build sequence

This is a planning backlog, not authorization to deploy or change production data.
Build under `sportpass/` in the current repository. The agreed
`product-specification.md` governs scope and the latest scale/fee/dashboard decisions.

## 1. Finalize the smallest product

Review P0 in the feature inventory against the existing event. Promote only the
P1 features that event actually requires. Preserve existing financial obligations
even when their management UI is deferred.

Deliverables: accepted scope, data ownership model, participant/organizer flows,
and explicit rebuild amendment to the canonical architecture specification.

## 2. Prove the data and money model

Design DynamoDB keys/indexes for event discovery, category inventory, checkout,
participant history, organizer filters/exports, payments, refunds, ledger and jobs.
Define atomic conditional transitions and durable idempotency for each operation.
Persist job intent alongside business changes and deliver through a recoverable
outbox/stream mechanism. Do not rely on an in-memory task queue.

Deliverables: access-pattern matrix, cross-service state transitions, representative
transaction prototypes, and last-ticket/payment-replay/refund concurrency tests.
The Payments deployment scaffold, provider-neutral state-machine tests, first
Cashfree adapter, provider-order checkout wiring, webhook consumer and the first
SportPass↔Payments command/result bridge are now started. The default refund
path is manual Dashboard execution with durable provider-evidence recording;
the guarded RequestRefund reservation/submission path remains a future fixed-
egress option. The participant cancellation/refund producer path is started;
organizer/event-wide cancellation, notifications and broader product consumers
remain.

## 3. Build one complete vertical flow

Event creation → guest registration → Payments sandbox flow → confirmation →
PDF/QR → Notifications email/WhatsApp → organizer registration view → check-in.

Keep provider SDKs behind adapters. Reuse working frontend components and tested
business rules where useful; rebuilding storage does not require discarding them.

## 4. Complete launch operations

Participant, organizer and admin login, payments, cancellation and refunds are
user-confirmed P0 requirements. Complete their happy paths, failure recovery and
concurrency tests before optional feature work. Include event-wide cancellation
and per-registration refund progress, not only individual cancellation actions.

Add participant history/recovery, organizer search/export/manual entry, cancellation,
refund/reconciliation, audit, privacy, security controls and basic operational alarms.
Use infrastructure as code for staging/production, with cost limits and retention
settings reviewed together with service configuration.

## 5. Verify and rehearse migration

Complete the launch checklist, 500-person operational tests and 1,500-client
registration burst tests. Measure idle/event
costs, restore backups, rehearse import and reconcile financial totals. Obtain
explicit deployment/cutover authorization. Keep v1 active while V2 is built and
until the migration is verified; preserve v1 data and a recovery path, and do not
reset real money records as demo data.

## 6. Complete remaining parity capabilities in useful groups

1. Announcements and targeted event communication.
2. Bib allocation and race results.
3. Waitlists, approval-based free registration, group checkout and add-ons.
4. Advanced checkpoints, WhatsApp and organizer self-service.
5. Existing tournament engines, merchandise and complex platform billing.

These capabilities are deferred from the first milestone, not excluded from final
parity. Retire PostgreSQL only after full-parity and migration sign-off.

A later capability moves forward only with its own transaction/access-pattern
design and acceptance criteria. Avoid adding services just to mirror v1 modules.
# Shared-service architecture amendment

The approved [shared services design](shared-services-design.md) governs the
three independent deployments: SportPass, Payments and Notifications. It
supersedes earlier single-stack service ownership and platform-wide Lambda/table
counts in this document. Payment provider state and notification delivery state
belong to their respective services; SportPass retains product policy, inventory,
accounting and scoped projections. Cross-service effects use durable commands,
events and reconciliation, never a shared database transaction. This is a
planning amendment; the separate service stacks are not deployed or production-ready yet.

