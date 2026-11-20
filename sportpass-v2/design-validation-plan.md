# Design validation and shared Core table decision

Status: implementation planning; no new repository or AWS resources created.
Full parity remains the destination. These gates must produce executable evidence,
not only documents, before their affected features are released.

## Shared Core table decision

Retain the proposed three tables and four initial GSIs. One Core table is a
logical container distributed by DynamoDB across physical partitions. It is not
one document, one event partition, or one server. Distinct aggregate keys such as
`ORG#A#REG#R1`, `ORG#A#REG#R2`, `ORG#B#ORDER#O1` distribute access; related category
configuration can still share an event collection. Logical keys do not guarantee
separate physical partitions or resource isolation.

Do not group all organization records under `PK=ORG#A`. Do not embed an entire
event roster in an item. Avoid table scans for tenant isolation. Keep records
small and authorize each direct lookup, query, projection and export.

AWS describes this tenant-plus-aggregate partition-key approach in its
[multitenant modeling example](https://aws.amazon.com/blogs/database/amazon-dynamodb-data-modeling-for-multi-tenancy-part-2/).
Adaptive capacity helps uneven traffic, but does not remove hot-key/partition
limits or transaction contention. [AWS partition guidance](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/bp-partition-key-design.html).

## Risks and controls

| Risk | Control and validation |
|---|---|
| One event receives a booking burst | Event inventory counter is intentionally contended for correctness; load-test transaction conflicts and bound retry admission. Multiple tables would not remove contention on that counter. |
| Noisy organizer affects others | Per-tenant expensive-job quotas, bounded fan-out, function concurrency budgets; test two tenants, one under load. Shared table/index throughput caps remain shared. |
| GSI concentrates writes or backpressures Core | Inspect throttling by table/index/key, use narrow sparse projections and time buckets; test status/index transitions under bursts. |
| Tenant data leakage | Server-derived tenant scope and resource authorization; application IAM role is shared, so tenant-prefix strings alone do not enforce isolation. Test direct IDs, cursors, caches and exports. |
| Operational mistake affects all tenants | Least-privilege roles, deployment review, deletion protection, backup/restore drill. Table sharing creates a common operational blast radius. |
| Different retention/recovery requirements | Identity and Operations already separate; minimize PII copies and map erasure. Extract finance or a tenant only if a concrete requirement warrants it. |
| Overcomplicated shared-table code | Typed repositories per aggregate, central key builders, versioned item schemas and contract tests; never scatter raw key formatting through handlers. |

Do not naïvely shard inventory counters: summing eventual shard balances can
oversell. If the single event gate becomes a measured bottleneck, design escrow
capacity allocation or controlled admission with explicit capacity conservation
and rebalancing tests. First validate the 500-person workload without this complexity.

Extract a domain/table when independent IAM, retention, restore, throughput or
deployment ownership provides a measured benefit. Transactions can span DynamoDB
tables within one account/Region, so keeping everything in Core is not required
for atomicity. Keep repositories adaptable; do not promise there will always be
exactly three tables and four indexes.

## Gate 1 — Route and query contract

Create an access-pattern manifest from every v1 route and frontend filter with:
actor, tenant/resource authorization, input filters, sort, page size, freshness,
PK/SK/index path, projections, maximum items/bytes read and output fields.
Include name/email/reference search, multi-filter attendee lists, participant
history, admin cross-tenant finance, sports standings and all exports.

Deliverable: exact key examples and fixtures for two organizations and multiple
events. Resolve combined filters and cursor binding. Document bounded roster
search versus asynchronous search explicitly. Gate passes when every existing
feature has a query path and no interactive path requires an unrestricted Scan.
Only then freeze index definitions and projections in infrastructure code.

## Gate 2 — Transaction size and inventory semantics

Build a transaction planner that counts distinct item actions and serialized
bytes before executing a command. Test individual, group, team, add-on and
guardian-consent cases against DynamoDB's limits, including audit/outbox overhead.
Select the supported checkout size from evidence; do not choose an arbitrary
participant limit that drops an existing supported team size.

Specify entry versus participant capacity, cancellation releases, waitlist transfer,
free-approval holds, Direct UPI pending states and legacy over-capacity transfers.
If oversized checkout is needed, design durable grouped reservations and a
completion/compensation workflow before advertising atomic group checkout.

Gate passes when concurrent last-seat, category-transfer and expired/late-payment
tests preserve inventory and no supported checkout exceeds transaction limits.

## Gate 3 — Financial and provider contracts

Create a posting matrix for collection, platform/organizer fees, partial/full refund,
manual off-platform refund, credit top-up/spend, settlement and adjustments.
Record account owner, currency, amount source, provider IDs, reversal behavior and
who may authorize each action. Preserve organizer versus admin reporting boundaries.

Read the current provider contracts and implementation before choosing retry
behavior: merchant-order uniqueness, refund idempotency, webhook verification,
status polling, delayed success, limits and payment-destination rules. Do the same
for email acceptance ambiguity, SES account readiness and WhatsApp requirements.

Gate passes when sandbox tests show no duplicate financial effects after simulated
timeouts, repeated callbacks and concurrent refunds; totals reconcile to provider
evidence, not merely dashboard projections.

## Gate 4 — Cache, security and deployment contracts

Create route-level cache/auth/rate-limit settings and infrastructure assertions.
Define execution roles and separate financial-worker capacity from optional jobs.
Choose region and runtime; implement the engineering standard's CI gates.
Test cross-tenant access and two-user cache isolation on real staging ingress.
Validate origin-bypass protection if relying on WAF at CloudFront.

## Gate 5 — Measured workload and cost

Run 500 concurrent booking attempts, normal check-in, public readers and organizer
exports, plus a noisy-tenant scenario. Measure p95/p99 latency, conflict/retry rates,
throttles, queue age and cost per successful booking/refund. Include GSI writes,
failed work, backups, logs and file delivery. Compare against quiet/event-month
targets without temporary credits. Tune admission/concurrency before adding shards.

## Gate 6 — Migration and disaster recovery

Produce field-level mappings and encrypted manifests for every model family in
the parity document. Rehearse counts, money/credit/settlement balance checks and
media checksums. Set explicit RPO/RTO from tested restore results and business need.
Test cross-table recovery cutoffs, late webhooks, erasure records and replay
suppression. Define rollback after new payments, not only DNS rollback.

## Repository and build sequence

Confirmed destination: `sportpass-v2/` inside this existing repository, containing
frontend, backend, infra and tests when scaffolded. Keep current planning documents
at this folder's root. Do not initialize a nested Git repository or create/publish
a new repository. See `product-specification.md` for the latest agreed requirements.

1. Copy planning/instructions; scaffold tooling and CI without production access.
2. Complete Gates 1–3 for the core flows; prototype persistence and concurrency.
3. Build event → registration → sandbox payment → ticket email → view → check-in
   → cancellation/refund. Implement Gate 4 alongside this vertical flow.
4. Run Gate 5, then expand through all existing capabilities and repeat relevant
   gates per domain. No architecture rewrite solely to add a sport label.
5. Complete full-parity acceptance and Gate 6 before PostgreSQL retirement.

Initial deployment grouping remains eight Lambdas: Identity API, Application API,
Webhook Intake, Outbox Dispatcher, Financial Worker, Communication Worker,
Document/Report Worker and Lifecycle Worker. Validate permissions and capacity
boundaries before freezing this count; modules remain separate within the codebase.
