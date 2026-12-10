# DynamoDB design for the full SportPass product

Status: design baseline, researched 2026-11-16. Serverless infrastructure
definitions and handlers exist for the V2 dev rebuild, but managed-environment
deployment, performance, and cost claims have not been verified here. Read the
transaction and parity documents together with this design.

## Decisions

See [design validation gates](design-validation-plan.md) for the shared-table
risk assessment and the evidence required before freezing keys/indexes. Table
sharing does not eliminate inventory hot keys or provide automatic tenant isolation.

Use one AWS Region initially, on-demand DynamoDB, Lambda, HTTP API, private S3,
CloudFront, SQS and EventBridge Scheduler. Keep Python domain services and React
UI boundaries. The SportPass product stack uses grouped Lambda entry points;
shared Payments and Notifications have independent Serverless deployments and
own their provider-bound state, queues and delivery workers.

Use three tables per SportPass product environment: `Identity`, `Core`,
`Operations`. Shared Payments and Notifications each own one additional table
per environment after their access patterns are validated. This is a deliberate
hybrid model: related product aggregates share Core for atomic operations while
identity, operations, provider and delivery boundaries remain separate. Do not
create a table per event, tenant or PostgreSQL model. Separate tables do not by
themselves establish security: every request still authorizes ownership.

Core holds SportPass business truth and product accounting projections. Payments
holds provider-bound intents, receipts, refunds and reconciliation state.
Notifications holds delivery attempts, suppression and provider message state. S3
holds PDFs/media and generated reports. Public projections contain only approved
fields. No Redis, DAX, OpenSearch, global tables, Aurora, EC2 or always-running
application workers initially. Add a service only after a measured need.
Domain/provider interfaces preserve a future replacement path even though
DynamoDB persistence is intentionally AWS-specific.

## Key conventions

All tables use string `PK` and `SK`; records include `entityType`, `schemaVersion`,
`version`, UTC timestamps and applicable `orgId`, `eventId`, owner IDs. Preserve
existing UUIDs on migration. Keys below use `O`, `E`, `R`, `U` as organization,
event, registration and user identifiers. Prefix tenant-owned aggregates with
`ORG#O`; never accept the tenant prefix as authorization from the browser.

| Table / aggregate | PK | SK examples | Contents |
|---|---|---|---|
| Identity user | `USER#U` | `PROFILE`, `MEMBER#O` | Profile and memberships |
| Identity login uniqueness | `EMAIL#<keyed-hash>` | `UNIQUE` | Normalized email owner; conditional creation |
| Identity session | `SESSION#<token-hash>` | `META` | User, expiry, revocation; no raw token |
| Identity reset | `RESET#<token-hash>` | `META` | Single-use reset, expiry |
| Core organization | `ORG#O` | `PROFILE`, `MEMBER#U`, `DEST#id`, `VERIFY#id`, `PLAN` | Membership reverse edge, verification, approved collection destination |
| Core event | `ORG#O#EVENT#E` | `META`, `CATEGORY#id`, `TICKET#id`, `INVENTORY#EVENT`, `INVENTORY#TICKET#id`, `DISCOUNT#code`, `CHECKPOINT#id` | Versioned configuration and inventory |
| Core registration | `ORG#O#REG#R` | `META`, `PERSON#id`, `CONSENT#id`, `CHECKIN#checkpoint`, `HISTORY#time#id` | Booking, participant snapshots, consents, admission |
| Core checkout order | `ORG#O#ORDER#id` | `META`, `LINE#id`, `PAYMENT#id`, `REFUND#id`, `RECEIPT#id` | Product order, frozen pricing/refund-policy snapshot, payment/refund references and product accounting projections |
| Core waitlist | `ORG#O#EVENT#E#WAITLIST` | `COUNTER`, `ENTRY#<padded-position>#id`, `HEAD` | FIFO queue, durable invitation/reservation |
| Core numbers | `ORG#O#EVENT#E` | `OPERATIONS#ALLOCATIONS#STATE`, `OPERATIONS#ALLOCATIONS#HISTORY` | Organization- and event-scoped bib snapshot and bounded audit history; never a global number pool |
| Core start list | `ORG#O#EVENT#E` | `OPERATIONS#START_LIST#STATE`, `OPERATIONS#START_LIST#HISTORY` | Category-grouped draft/published positions and bounded audit history; never replaces bib ownership |
| Core sport operations | `ORG#O#EVENT#E#SPORT` | `COURT#id`, `ROUND#id`, `MATCH#id`, `BOUT#id`, `RESULT#R`, `CONFIG#version` | Adapter-owned sport state |
| Core communication | `ORG#O#EVENT#E#COMMS` | `ANNOUNCEMENT#id`, `CAMPAIGN#id` | Draft/publish/schedule and campaign snapshot |
| Core merchandise | `ORG#O#PRODUCT#id` | `META`, `VARIANT#id`, `STOCK#variant`, `MEDIA#id` | Distinct stock and fulfilment domain |
| Core merchandise order | `ORG#O#SHOPORDER#id` | `META`, `LINE#id` | Buyer access/fulfilment; references payment aggregate |
| Core finance | `ORG#O#FINANCE#period` | `JOURNAL#time#id`, `BILL#id`, `SETTLEMENT#id`, `ADJUST#id` | Immutable entries plus workflow records |
| Core credit account | `ORG#O#CREDIT` | `BALANCE`, `TX#time#id`, `TOPUP#id` | Conditional balance and immutable transactions |
| Core platform | `PLATFORM#CONFIG` | `FEE#version`, `PLAN#id`, `FOUNDING#id` | Admin-owned fee/plan definitions |
| Core uniqueness | `UNIQUE#namespace#scope#value` | `OWNER` | Provider IDs, slugs, waitlist email, other business uniqueness |
| Core command | `ORG#O#COMMAND#caller#keyhash` | `META` | Payload digest, outcome pointers; durable idempotency |
| Core job intent | `ORG#O#OUTBOX#id` | `META` | Type, aggregate/version, due time, dispatch status |
| Operations delivery | `ORG#O#DELIVERY#id` | `META`, `ATTEMPT#id` | Email/WhatsApp delivery and safe error codes |
| Operations webhook | `PROVIDER#account#environment#event-id` | `META` | Verified receipt/digest, processing state; no raw secrets |
| Operations audit | `ORG#O#AUDIT#YYYYMM` | `time#id` | Actor/resource/action references |
| Operations privacy | `PRIVACY#id` | `META`, `STEP#id` | Erasure/export workflow and progress |
| Operations guards | `GUARD#scope#bucket` | `META` | Rate limits, AI leases; timestamp-authoritative expiry |

Registration identifiers have two deliberate layers. The canonical UUID-derived
`registrationId` remains in tenant keys, routes, signed ticket payloads,
idempotency results and audit/log correlation. Each new registration also stores
the deterministic display value `registrationReference` (for example
`SP-7K4M-92QX`) on its lookup, registration, order and command records, plus a
conditional `UNIQUE#REGISTRATION_REFERENCE#<reference>` alias item. The alias is
resolved to the canonical ID before authorization or mutation. Legacy records
without the alias retain their original, resolvable ID for display. Never show a
generated short reference for an existing record until its alias is persisted.
Clients continue using the canonical ID for security-sensitive URLs and QR
credentials. New-registration alias collisions retry the entire failed atomic
transaction with fresh IDs, at most three attempts; other conditional failures
are not retried by this mechanism. Reference lookup accepts trimmed/lowercase
input and checks that the canonical lookup agrees with the alias.

Existing registrations can be migrated explicitly with
`python -m backend.persistence.reference_backfill --table <CoreTable> --registration-id <id>`
from `sportpass/`. This defaults to a read-only preview. After reviewing the
target IDs, `--apply` atomically claims the alias and updates the canonical
lookup, registration and order using ownership/reference conditions. Repeating
IDs is safe; conflicting mappings fail closed. The command uses direct keys,
does not scan, and needs only CoreTable GetItem/PutItem/UpdateItem transaction
permissions. It does not alter inventory, payments, tokens or send messages.
Existing command replay reads the saved lookup when its historical command has
no reference. Historical PDFs and already queued emails are not rewritten;
their original canonical IDs remain accepted. No cloud backfill is implicit in
deployment or an API read.

Payments and Notifications use service-owned keys. Their exact access-pattern
fixtures are maintained with their service stacks; they must not reuse a
SportPass tenant key as an authorization shortcut. Product references remain
scoped projections and cannot mutate provider or delivery truth.

The Payments table currently uses sparse `OrderIndex` and `WorkIndex` access
patterns plus `ProviderOrderIndex(G3PK,G3SK)`. Manual Cashfree evidence also
creates a keyed `PROVIDER_REFUND#<digest>` claim item, so the same provider
Refund ID cannot be attached to two local refunds in concurrent commands. The
provider-order partition key
is a keyed digest of merchant account, environment and provider order ID; the
payment item is projected only after the provider checkout is durably attached.
This lets signed webhooks resolve a payment without scanning or trusting a
tenant/product value from the provider payload.

Bound item sizes; do not embed all attendees, journal history, tournament matches
or campaign recipients in a single item. Keep large payloads in private S3 with
checksums and ownership metadata. Model each participant separately from an entry:
one team entry can consume one team slot but several participant-capacity units.

Bib allocation and start-list state use separate event-owned snapshot items for
new events. The current product target is up to 1,000 active participants in a
single event (normally 100–200), and the key includes both the organization and
event so an organizer can own many races without sharing numbers or list state
between them. Snapshot updates use an optimistic version condition and retain
at most 300 KiB of state and 200 audit entries in the current HTTP path. The
previous compatibility JSON shape remains a read fallback for older events; it
is not the canonical writer for new events. If a future workload exceeds the
bounded snapshot budget, move entries into per-group records or a versioned S3
export before raising the limit. Never silently grow the event `META` item.
Allocation and check-in transactions share the event-scoped allocation
snapshot version, coordinating bib changes with atomic check-in updates.
Start-list writes condition on that allocation snapshot version, and each
allocation item has its own monotonic version for stale organizer-tab checks.

## Indexes and access patterns

Core has three initially proposed sparse GSIs:

- `OwnerIndex(G1PK,G1SK)`: organizer event/product lists and participant registrations.
- `EventIndex(G2PK,G2SK)`: event registration/payment/refund, category, and
  event-owned job-intent lists.
- `WorkIndex(G3PK,G3SK)`: due jobs and review queues, using time buckets and a
  small deterministic shard count; never one permanent global `PENDING` partition.

An admin permanent-deletion workflow marker uses the exact key
`EVENT_DELETE#E / STATE`, outside the event partition. It records only bounded
workflow state, tenant/event identity, phase, failure code, and deletion counts;
it is retained after completion so a retry cannot mistake a partially removed
event for an event that was never deleted. The marker blocks new ticket,
notification, and payment work while deletion is in progress or awaiting retry.

An item has one key pair per GSI. When an object needs multiple independent list
entries, create small explicit projection items, rather than pretending it can
appear under several GSI partition keys. Projection records never authorize writes.
Operations may use a corresponding sparse due-work index; Identity starts without
GSIs because sessions, email owner and memberships have direct keys.

| Access pattern | Read path | Consistency / write rule |
|---|---|---|
| Login/session/member authorization | Identity direct key; Core membership as needed | Strong read for revocation/privileged decisions; expiry checked in code |
| Organizer events | G1PK `ORG#O#EVENTS`, G1SK `date#E` | Eventual list, strong detail before mutations |
| Public discovery by date/sport/location | Dedicated public projection partitions `PUBLIC#facet#month` | Cacheable/eventual; canonical event checked on checkout |
| Event/category details | Query event PK and selected SKs | Strong before reservation; public projection for browsing |
| Participant history | G1PK `USER#U#REGS`, G1SK `event-date#R` on registration META | Eventual list; strong authorized detail |
| Event attendee list | G2PK `ORG#O#EVENT#E#REGS`, G2SK `created#R` | Paginated, eventual; mutation uses canonical registration |
| Event-owned work intents | G2PK `ORG#O#EVENT#E#JOBS`, G2SK `created#job` | Cancel queued notification/ticket work before archived-event deletion |
| Status/category filter | Explicit list projections with G2PK suffix `STATUS#s` or `CATEGORY#id` | Define supported combinations; recheck status before decisions |
| Exact registration/reference/payment lookup | Direct keys or unique lookup mapping | Strong; public ID possession is not access permission |
| Attendee name/email search | Event-scoped normalized search projection; keyed email hash for exact lookup | Existing substring semantics preserved by bounded event-roster search initially |
| Organizer payment/refund date lists | Small projection items per organization/event/status/date | Eventual UI; strong detail and canonical financial export |
| Waiting list | Query WAITLIST PK ordered ENTRY SK | Strong head/version validation during promotion |
| Bib/checkpoint lookup | Direct allocation/check-in key | Conditional unique allocation/check-in |
| Matches/results/standings | Query sport partition; published result projection | Versioned canonical scores; public standings eventually updated |
| Announcements | Query communication partition; public published projection | Scheduled publication validates current version |
| Products and buyer orders | G1 owner/list projections; direct authorized order | Stock/price checks use canonical records |
| Credits, bills, settlements | Direct balance, period finance query; status projection | Strong balance/refund limits; immutable journal authority |
| Admin applications/privacy/review queues | Scoped dated projection partitions | Admin-only, bounded paging, audit decisions |
| Due work/reconciliation | WorkIndex by bucket/shard and due timestamp | Eventual discovery; conditional claim and strong state check |
| Exports and reports | Queued paginated traversal into private S3 | Version/cutoff documented; reconcile money from journal |

Every API filter/sort combination must be captured before that feature is built.
Use opaque scoped cursors, not SQL-style unbounded offsets. A FilterExpression
does not make reads cheaper. At the 500-person scale a bounded event-roster query
can preserve substring search without another service; enforce a read budget and
paginate all source pages. Larger search/export requests become asynchronous.
Do not silently change name substring search to prefix-only search for parity.
Global cross-event substring queries require a separate indexed design before
implementation, not an unrestricted table Scan in an HTTP handler.

## Multisport boundary

Keep the existing SportAdapter approach. Version the event's capability/config
snapshot so later rule changes cannot change existing entries retroactively.
Ticketing, consent, payment, refunds, admission and communication are shared.
Distances, participant cardinality, bib scope, race metrics and match policies
belong to adapters. Running/cycling results and racquet-sport scoring remain
distinct; do not invent cricket scoring or specialized results for generic sports.

Teams use separate member records and a roster version. Category changes must
validate membership size, eligibility, inventory units and price/refund differences.
Tournament results use match versions and deterministic advancement command IDs;
corrections explicitly invalidate/recompute affected downstream state.

## Security and operations

Preserve backend sessions with hashed tokens, CSRF for cookie-authenticated writes,
expiry/revocation and privileged MFA unless a separate auth migration is designed.
Never authorize a participant merely because submitted email matches a booking.
Guest claim requires verified ownership and short-lived scoped credentials.
Derive tenant scope on the server, validate it on every aggregate and export, and
keep admin access explicit. IAM roles restrict service/table/index access; shared
Lambda IAM does not replace application tenant authorization.

Private S3 reads are short-lived and scoped. Validate size/type before upload and
completion. Avoid PII in queue payloads, logs and public indexes. Keyed hashes are
still personal-data-derived identifiers and need retention treatment. Erasure
tracks every canonical/projection/delivery location and suppresses queued messages;
retain required financial evidence with minimized personal data.

Enable backup/restore protection and deletion safeguards for business tables.
Coordinate cross-table restore through a shared recovery cutoff and reconciliation;
do not assume independently restored tables form an atomic snapshot. Restored
jobs must not automatically resend historical payments, refunds or email.

## Sources and application

- [AWS data-model building blocks](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/data-modeling-blocks.html): composite keys, sparse indexes and tenant-oriented collections inform this design.
- [AWS GSI behavior](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/GSI.html): indexes are eventual and non-unique; correctness uses canonical keys and conditional writes.
- [AWS transaction constraints](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/Constraints.html): bounded transactions and item sizes require separate participants and bounded checkout batches.

These are our proposed application decisions based on AWS primitives, not an AWS
reference architecture certified for SportPass or evidence of another vendor's
private payment implementation.
# Shared-service architecture amendment

The approved [shared services design](shared-services-design.md) governs the
three independent deployments: SportPass, Payments and Notifications. It
supersedes earlier single-stack service ownership and platform-wide Lambda/table
counts in this document. Payment provider state and notification delivery state
belong to their respective services; SportPass retains product policy, inventory,
accounting and scoped projections. Cross-service effects use durable commands,
events and reconciliation, never a shared database transaction. The separate
Core, Payments, and Notifications stacks are now represented in the live
Serverless definitions; staging verification remains a release gate.

