# SportPass — agreed product specification

Status: requirements baseline from the user discussion. Implementation has begun
with local domain contracts, three Serverless Framework service definitions and
tested registration/payment/notification adapters; managed AWS deployment and
end-to-end cloud verification remain release gates. This document resolves
earlier conversational proposals; technical details remain subject to the
documented validation gates.

## 1. Workspace and product destination

Build inside the existing repository at `sportpass/`. Do not initialize a
nested Git repository or create/publish a separate repository for this phase.
Keep existing `frontend/` and `backend/` as the active v1 product while V2 is
built in parallel. V1 remains in use until V2 reaches full feature parity and
receives explicit migration approval; only then should V1 be retired.

Planned application directories: `frontend/`, `backend/`, `infra/`, `tests/`.
Existing design documents stay at the SportPass root for now; do not duplicate them into
another competing documentation tree. Scaffold code only after its contracts are
specified. Reuse working UI and tested business rules where appropriate.

Full parity with all currently implemented SportPass capabilities is required at
final completion. P0/P1/P2 specify build order, not permanent feature removal.
Session-storage demos and coming-soon placeholders are not implemented core
features. New product behavior must be distinguished from v1 parity.

## 2. Actors and mandatory journeys

| ID | Requirement | Acceptance evidence |
|---|---|---|
| ACCESS-01 | Participant signup/login/logout/recovery, private history and ticket retrieval | Own-record access succeeds; other users and revoked sessions fail |
| ACCESS-02 | Organizer login, organization memberships and event management | Role plus resource ownership checked for every operation |
| ACCESS-03 | Admin login/MFA, organizer approval and audited financial recovery | Privileged endpoints enforce MFA and scoped permissions |
| EVENT-01 | Create/edit/publish/close/archive events with dates, categories, capacity, location, rules and configurable fields | Old checkout links cannot bypass closure or eligibility |
| REG-01 | Guest/account individual checkout, safe resume and verified claim | Idempotent submit, required consent and guardian rules preserved |
| REG-02 | Group/team entries, approval mode, manual entries, transfers, add-ons, discounts and waitlists | Full parity tests before retiring v1; phased implementation allowed |
| PAY-01 | Free checkout and verified managed payment, plus existing manual collection modes in parity phase | Provider bindings, amounts and duplicate/late callbacks verified |
| FEE-01 | SportPass fees, fee bearer, pricing versions and exact financial allocation | Both fee-bearer examples and partial refunds reconcile |
| CANCEL-01 | Authorized cancellation workflow for entry and entire event | Tickets revoked, capacity released once, outstanding money tracked |
| REFUND-01 | Authorized full/partial refunds with organizer approval, manual provider execution, pending, confirmed and failure/review states | Only organizer-approved requests reach admin execution; in-flight plus completed refunds never exceed allowed captured amount; provider evidence is recorded exactly once |
| TICKET-01 | Secure QR/PDF access, email delivery/retry/resend | Paid booking remains accessible when email fails |
| OPS-01 | Basic check-in and organizer roster/search/export | Duplicate scans safe; cancelled entry rejected |
| PARITY-01 | All implemented sports, announcements, results, bibs, merchandise, credits, billing, settlement and privacy workflows | Feature-by-feature parity manifest with test references |

Participant cancellation request behavior may extend the current UI and must be
specified against actual v1 APIs; do not infer a working v1 cancellation endpoint
solely from the presence of refund requests. Preserve policy and audit decisions.

## 3. SportPass fee and financial contract

Amounts are integer paise and currency is explicit. Backend resolves approved
payment destination and applicable plan/organizer/platform fee configuration.
Freeze policy version, fee bearer, ticket/add-on/discount breakdown and participant
payable on the order and attributable lines. Never recalculate old payments after
a pricing update. Multiple fee concepts remain distinct.

Illustrative contract, excluding taxes/gateway charges for clarity:

| Ticket | SportPass fee | Bearer | Participant pays | Organizer entitlement |
|---|---|---|---|---|
| ₹500 | ₹20 | Participant | ₹520 | ₹500 |
| ₹500 | ₹20 | Organizer | ₹500 | ₹480 |

These are examples, not the actual configured fee schedule. Verify current fee
rules before implementation. Gateway charges, taxes and other organizer fees need
their own explicit policy/accounting fields; do not silently absorb them into ₹20.

Required pricing snapshot fields: ticket subtotal, add-on subtotal, discount,
SportPass fee, other applicable components, fee bearer, participant payable,
organizer entitlement, currency and policy IDs/versions. Refund-policy terms are
snapshotted separately. Order lines retain component allocations for partial refunds.

Provider order amount and verified captured amount must match participant payable.
Ledger allocation does not itself transfer funds. Track organizer payable and
actual settlement separately according to the real collection arrangement.

Refunds specify registration/add-on/fee components, authorized policy exception,
total and provider reference. Whether the SportPass fee is refundable is an
explicit saved-policy decision. Concurrent refunds enforce component, line and
order ceilings including in-flight amounts. Cashfree refunds use the default
manual provider path: a participant/organizer request is reviewed by the
organizer first, then an admin executes the provider refund in Dashboard and
records the successful Refund ID; the Payments service validates the saved
order/amount/currency, rejects duplicate provider IDs, and emits the existing
confirmation event exactly once. Participant, organizer and admin projections
must expose the same lifecycle, and outcome notifications must not be treated
as financial evidence. Preserve off-platform manual-refund classification and
distinguish credits, bills and payable adjustments.

## 4. Dashboard parity contract

Preserve working behavior, not only page appearance. Before coding each dashboard,
record every card, field, action, filter combination, sort, pagination mode, export,
permission and freshness rule in its access-pattern manifest.

| Role | Required feature families |
|---|---|
| Participant | Upcoming/past registrations, details, payment/refund status, ticket/PDF access, profile, announcements, privacy |
| Organizer | Event setup/dashboard, registrations/manual entries/reviews/transfers, email/resend, check-in, exports, payments/refunds, bibs/results/tournaments, announcements, products, credits and finance |
| Admin | Organizer applications/verification/access, event recovery/feature controls, pricing/fees, payment exceptions, refunds, credits/bills/settlements, communication/WhatsApp usage, privacy and operational investigation |

Organizer revenue/export continues to use its permitted frozen registration
amounts; do not expose participant-paid totals or SportPass fee detail where v1
intentionally excludes them. Admin reconciliation retains platform/provider detail.
Participant checkout shows the actual payable breakdown before confirmation.

Lists and summary projections may be eventual with explicit refresh behavior.
Sensitive mutations read canonical records and perform conditional writes.
Financial exports must state cutoff/completeness and reconcile to journal evidence;
an eventually consistent dashboard total cannot authorize a payout/refund.

## 5. Architecture and scale requirements

User-selected infrastructure tool: Serverless Framework v4 with `serverless.yml`
at the SportPass root and supporting CloudFormation resources under `infra/`. Pin the
CLI/dependencies before deployment. Dashboard integration is optional; AWS charges
and Framework license eligibility are separate. No competing IaC stack owners.

Intended stack: React, Python domain services on Lambda, API Gateway, DynamoDB
on-demand, private S3/CloudFront, SQS, EventBridge Scheduler and email adapter.
Payments will start with Cashfree. Keep the Payments provider interface and
normalized evidence contract provider-neutral so another gateway can be added
later without changing Core, frontend, or accounting contracts.
Initial design: eight Lambda groups, three tables, four GSIs. Counts are validated
engineering choices, not user-facing constraints or promises of unlimited capacity.

No arbitrary platform registration limit of 500 or 1,500. Organizer-set event
capacity remains authoritative. Transport/batch limits, quotas and abuse controls
remain necessary and adjustable. Do not weaken transaction safety to remove limits.

Required workload profiles:

- Quiet month with no new registrations, preserving data and recoverability.
- Typical one/two small-event month and 500-person event-day activity.
- 1,500 total registrations with realistic browsing, email and check-in traffic.
- 1,500 distinct clients starting registration in a synchronized burst, plus
  last-seat contention. Record actual request arrival rate, latency and retries;
  client count is not requests/second. Use provider sandbox/stubs appropriately.
- Two organizers active concurrently, with one generating heavy exports/campaigns.

Zero overselling, lost verified collections or duplicate financial effects is the
correctness gate. Controlled 429/retry behavior is permitted and must be visible,
bounded and recoverable. Record completion/queue-drain time, not just accepted
requests. Retain the proposed p95 target for accepted synchronous requests from
the validation documents and document overload behavior separately.

## 6. Cost, caching and solo operation

Quiet/small-event targets remain <$5/<$10 monthly infrastructure under documented
assumptions, excluding taxes, domains, payment fees, SMS/WhatsApp and unusually
large media delivery. These are engineering targets, not guaranteed bills; cost
for a 1,500-client burst is measured separately. Do not depend on signup credits.

Serve static assets and approved public content through caches. Use browser query
deduplication and sensible freshness. UI-only clicks do not invoke backend work.
Private sessions/tickets/financial data bypass shared caches. All reservations,
payment/refund transitions and admission checks remain authoritative. Bound pending
payment polling, exports, retries and campaign fan-out. No always-running poll loops.

Infrastructure as code, typed Python, reviewed IAM, secrets handling, validation,
CI checks, alarms, DLQs, backup/restore and recovery runbooks are required by
`engineering-standard.md`. Solo operation reduces infrastructure maintenance;
it does not eliminate patching, support, reconciliation or monitoring.

## 7. Specification completion and implementation gates

Before core implementation: finalize exact P0 API schemas, access-pattern/key
fixtures, transition matrix, transaction budgets and provider-specific contracts.
Document unresolved questions and test them; do not label a blueprint validated.

First vertical slice includes all three role access paths, event setup, guest/account
registration, fee-aware sandbox payment, PDF/email, participant/organizer views,
check-in, cancellation and refund/admin recovery. Then expand to full parity.

The current event's migration is a separate decision: preserve real registration,
payment, refund, consent and settlement obligations. Full PostgreSQL retirement
requires parity sign-off, reconciled import, restore testing and explicit cutover
authorization. This specification does not authorize production writes/deployment.
# Shared-service architecture amendment

The approved [shared services design](shared-services-design.md) governs the
three independent deployments: SportPass, Payments and Notifications. It
supersedes earlier single-stack service ownership and platform-wide Lambda/table
counts in this document. Payment provider state and notification delivery state
belong to their respective services; SportPass retains product policy, inventory,
accounting and scoped projections. Cross-service effects use durable commands,
events and reconciliation, never a shared database transaction. Core, Payments,
and Notifications now have separate service definitions and handlers; managed
deployment, IAM, stream delivery, and provider verification remain release
gates.

