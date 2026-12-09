# SportPass planning

Status: implementation started with a dependency-free Python health handler,
pricing/inventory/registration domain contracts, a tested DynamoDB transaction
adapter, and Serverless Framework v4 configuration for the three tables. Dev-stage
resources are defined in the three service stacks; managed state is not verified
in this local review. The separate Payments deployment now has provider-neutral
contracts, a Cashfree checkout adapter, checkout worker, signed webhook ingress,
receipt persistence, capture/refund webhook consumers and the initial
SportPass↔Payments command/result bridge. The Payments deployment defaults to
manual Cashfree refund evidence: Core queues a `manual_required` task, an admin
completes the Dashboard refund, and Payments records the provider Refund ID
atomically. The guarded durable RequestRefund reservation/submission path
remains available only by explicit configuration, while SportPass
now has the participant cancellation/refund producer path and a Cognito-backed
HTTP API JWT authorizer scaffold; privileged admin helpers require an MFA claim.
The frontend now contains a dependency-light React/Cognito signup, email
verification, login, MFA challenge/enrollment, recovery, in-memory access/ID
tokens with tab-scoped refresh recovery,
profile and organization-access shell. SportPass now has server-owned admin
organization creation and organizer membership provisioning with Cognito group
assignment. The separate Notifications deployment now has versioned
SendNotification/SuppressRecipient/CancelNotification commands, an on-demand
DynamoDB job store, email/WhatsApp adapters, bounded SQS workers, delivery
attempts, DLQs, scheduled recovery and result events. Core notification intents
cover free confirmation, paid capture receipt, cancellation and refund outcomes.
Full product parity remains. The next event vertical slice now includes organizer-scoped event
draft creation/listing, conditional publish, fee-aware pricing snapshots and a
published public event projection for checkout discovery. The participant
checkout slice now covers public event reads, phone/consent capture, atomic free
registration, unauthenticated individual guest checkout, short-lived credentialed
status/ticket access, one-time authenticated claim, Cashfree payment-session
polling and participant-owned status reads. Guest privacy preview/erasure is
credential-checked and retains required payment records. The service stacks have
dev-stage definitions and a manual deployment workflow; provider sandbox
acceptance is still pending.

The ticket slice now issues confirmed registrations through a Core outbox and
worker, renders a signed QR/PDF into a private encrypted S3 bucket, exposes an
owner-scoped ticket download route, and makes the notification command wait for
ticket readiness. Cancelled registrations cannot retrieve a ticket.
The event-day slice now adds an organizer/admin-only check-in endpoint accepting
either a signed QR token or a registration ID. It validates the canonical event,
ticket, order and registration state, then atomically records one admission per
registration/checkpoint; duplicate scans return a safe duplicate result. The
frontend workspace includes the corresponding manual/QR-token form. Camera
capture and attendee search/export remain follow-up work.
The organizer slice also exposes a paginated event-scoped registration roster,
fetching participant snapshots through private keys and showing payment/check-in
state in the workspace without placing PII in the event GSI projection.
See `infra/README.md` and `payment_service/README.md` for current limits.

The V2 product scope is the complete SportPass platform: event registration,
payments, notifications, participant and organizer access, admin login and
operations, tickets, cancellations and refunds, check-in, merchandise, and the
remaining documented product capabilities. Delivery can still be staged, but
the feature boundaries must preserve the full SportPass behavior. Financial
correctness, privacy, authorization, and recovery are release blockers. See the
confirmed mandatory scope in [launch requirements](launch-requirements.md).

The initial scale target is an event of approximately 1,500 participants.
Serverless is suitable for that size, but release verification must separately
test the peak burst: simultaneous registration, last-seat contention, payment
polling, ticket generation, notifications, and event-day check-ins.

This folder separates the essential event business from optional product features.
The intended direction is AWS Lambda + DynamoDB on-demand, with S3, queued jobs,
transactional email and WhatsApp provider adapters. Database access patterns and transaction designs must
be validated before implementation. This is not a promise of a fixed AWS bill.

## Read in order

Read the [agreed product specification](product-specification.md) first. It records
the latest decisions: build inside this repository, full eventual feature/dashboard
parity, SportPass fee accounting, no artificial registration cap, and 1,500-client
burst verification. It supersedes earlier proposals to start a separate repository.

Start with the [complete architecture and flow diagrams](architecture-flows.md)
for a visual overview of the full system and its critical journeys.

1. [Current capabilities and priorities](feature-inventory.md)
2. [Launch requirements and acceptance criteria](launch-requirements.md)
3. [Build sequence](build-plan.md)
4. [DynamoDB architecture and access patterns](dynamodb-design.md)
5. [Transactions and failure recovery](transaction-design.md)
6. [Full product parity and verification](parity-and-verification.md)
7. [Serverless engineering and security standard](engineering-standard.md) — mandatory for SportPass implementation; local `AGENTS.md` makes this required reading.
8. [Design validation and shared-table decision](design-validation-plan.md) — remaining engineering gates, contention/isolation controls and repository/build sequence.

The user confirmed full parity as the final destination: migrate all current
implemented product capabilities and persistent business records. P0/P1/P2 are
delivery order, not permanent exclusions. Files move to S3; their metadata and
ownership remain in DynamoDB. Prototype-only surfaces remain separately scoped.

The FFS India workflow is a separate V1 project and is intentionally outside
the current SportPass V2 serverless rebuild. Do not migrate, remove, or treat
its demo pages as V2 launch scope. Revisit the migration only after the FFS
order is confirmed.

## Priority definitions

- **Must / P0:** needed to safely publish an event, accept registrations and money,
  issue tickets, manage attendees, and operate event day.
- **Good to have / P1:** useful event operations that do not block basic ticketing.
- **Later / P2:** additional products, sports engines, automation and growth tools.
- **Excluded:** prototypes or placeholder screens, not functioning core features.

These are proposed rebuild priorities, not claims that existing capabilities should be
removed from v1. The initial launch assumes individual-entry events, including a
500-person running event, with free checkout and one managed payment provider.
Team tournaments and additional payment methods remain explicitly deferred.
If the existing event requires a deferred feature, either promote it before
cutover or finish that event on v1.

## Relationship to the existing specification

The current [.kiro architecture specification](../.kiro/steering/architecture-and-portability.md)
continues to govern v1, including its PostgreSQL requirement. This folder is a
separately scoped rebuild, explicitly recorded in the canonical specification's
rebuild section. Preserve its security, privacy, payment and inventory invariants when
changing storage and phasing delivery; full product parity remains required.

The inventory is based on static inspection of the current specification,
frontend routes, API handlers, service files, migrations and test inventory.
Existing tests were not executed, and live deployments/provider configuration
were not inspected. Code presence does not establish production readiness.
# Shared-service architecture amendment

The approved [shared services design](shared-services-design.md) governs the
three independent deployments: SportPass, Payments and Notifications. It
supersedes earlier single-stack service ownership and platform-wide Lambda/table
counts in this document. Payment provider state and notification delivery state
belong to their respective services; SportPass retains product policy, inventory,
accounting and scoped projections. Cross-service effects use durable commands,
events and reconciliation, never a shared database transaction. The separate
service stacks are implemented in the repository; managed deployment and
end-to-end cloud verification remain release gates.

