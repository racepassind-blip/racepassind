---
inclusion: always
---

# SportPass India architecture and product rules

This repository is the SportPass India event platform. These rules describe the
current implemented boundaries and apply to new features, refactors, and
infrastructure changes. Treat the code and database migrations as the source of
truth; do not reintroduce assumptions from the original RacePass POC.

## Product boundary

SportPass has four authenticated roles:

- `participant`/`user`: discover events, register as an individual or team,
  complete payment, manage registrations, view tickets, receive announcements,
  and request privacy actions.
- `organizer`: manage organizations, events, categories, registrations,
  participants, payments, refunds, check-in, communications, products, and
  sport-specific operations for organizations they belong to.
- `admin`: review organizer applications and verification, manage platform
  pricing and fees, recover/archive events, inspect payments and settlements,
  manage credits and bills, review privacy requests, and view security and
  traffic observability.
- `user` is a legacy participant-compatible role and must continue to receive
  participant behavior unless a migration explicitly removes it.

Public capabilities include event discovery/search, event detail, checkout,
confirmation/ticket retrieval, public announcements, public number lists, race
results, tournament standings, and the merchandise storefront. Public routes
must not expose private participant, organizer, admin, payment, or storage data.
The public web origin is canonically `https://sportpassindia.com`; public SEO
signals and sitemap entries use that origin, while HTTP and `www` variants are
edge redirects and are not expected to be indexed.

The `/workflows` and FFS surfaces are a separate product/workflow prototype.
Their demo registration, submissions, comments, and messages are intentionally
session-storage-backed through `workflowDemoStore.ts`; do not treat them as
production event registration data or silently connect them to the core API.

## System shape

### Separately scoped SportPass rebuild

The current rebuild uses three independent Serverless Framework deployments in the same
repository: SportPass, shared Payments and shared Notifications (email/WhatsApp).
`sportpass/shared-services-design.md` defines ownership and versioned contracts.
Each service owns its persistence and provider credentials; products communicate
through authorized commands/events with durable outbox/inbox recovery. SportPass
retains inventory, fee policy, cancellation eligibility and product accounting.
This approved specification does not claim the shared deployments are deployed or
production-ready. The Payments scaffold now contains provider-neutral payment
contracts, a Cashfree adapter, signed webhook queue ingress, receipt consumption,
checkout/refund workers and initial cross-service command/result publishers;
the initial participant cancellation/refund producer and Cognito-backed HTTP API
JWT authorizer scaffold are also implemented; privileged helpers require an MFA
claim when enabled by deployment configuration. The frontend now has a
dependency-light Cognito signup, verification, MFA challenge, recovery,
in-memory access/ID tokens with tab-scoped refresh recovery and `/me` profile shell. User
MFA enrollment is implemented in that shell, and server-owned admin organization
creation plus organizer membership provisioning now write Identity/Core records
transactionally with Cognito group assignment as a non-authoritative hint. Event
setup now has organizer-scoped draft creation/listing, conditional publication,
a published public projection/discovery index with server-owned fee defaults.
Role resolution uses verified JWT claims and falls back to a server-side Cognito
group lookup when API Gateway omits group claims; organization membership remains
server-owned and is checked separately.
Organizer onboarding keeps Cognito as the identity and email-verification
authority, CoreTable as the application/status store, IdentityTable as the
organizer profile store, and private S3 as the verification-document boundary;
confirmation/resend is recoverable from status lookup and admin approval must
require a verified Cognito email.
Dashboard parity now also has the participant checkout shell, atomic free checkout,
participant-owned status reads and a Cashfree session-token handoff; signed
payment events remain authoritative for paid confirmation. The separate
Notifications deployment now has versioned command contracts, an on-demand job
table, transactional email/WhatsApp adapters, bounded delivery queues, DLQs,
suppression/cancellation records, scheduled recovery and result outbox events.
SportPass notification intents cover free confirmation, paid capture receipt,
cancellation and refund outcomes; delivery does not determine financial or
registration state. Cashfree-managed checkout presents a bounded preparation
handoff before launching the provider and a confirmation state after provider
return; the browser navigates to the QR confirmation only after Core reports a
verified capture. These transitions use a minimal full-screen status with no
checkout summary or payment actions. Delayed verification exposes recovery
guidance without automatically retrying session creation after provider return.
The service stacks remain undeployed and provider sandbox,
IAM, delivery-webhook and recovery acceptance gates remain pending.
The V2 individual-entry checkout also supports unauthenticated guest creation
for free and Cashfree-managed registrations. Guest status and ticket access use
short-lived confirmation credentials whose hashes and expiry metadata are stored
in CoreTable; a one-time claim code atomically transfers ownership to a signed-in
participant and creates the account history index. Guest privacy preview/erasure
uses the same verified credential and retains payment records where required.
Confirmed registrations now also create durable ticket-issuance work. The
confirmation page shows ticket preparation progress, checks quickly at first and
then every ten seconds for a bounded period, and offers manual retry afterward.
Ticket queue consumption uses single-message batches with no batching window.
ticket worker renders the signed QR inside a PDF and stores only that PDF in
private encrypted S3 under an organization/event-scoped key. The participant
ticket route returns a short-lived PDF download URL plus an in-memory QR data
URI only after ownership and confirmed-state checks; cancellation blocks
retrieval. A daily private-bucket cleanup removes ticket PDFs 90 days after
the event end, while S3 lifecycle rules clean up noncurrent versions and
incomplete uploads. Organizer/admin
event-day check-in now accepts a signed QR token or manual registration ID and
atomically creates one registration/checkpoint admission record while guarding
the registration version. Duplicate scans are safe and cancelled/unconfirmed,
expired or cross-organization entries are rejected. Offline compatibility
packaging now validates all three stacks and their handler/IAM/resource shapes;
Linux/Docker dependency packaging under the canonical Serverless v4 config,
provider sandbox acceptance and camera capture remain release gates. The
organizer slice also has a paginated event-scoped registration roster: status,
payment and check-in fields come from the EventIndex projection while participant
contact details are fetched from private snapshot keys, so PII is not copied
into the roster index. Attendee filters and export remain release work. Bib
management extends this organizer boundary with event-scoped allocation plans,
safe auto-assignment of only unassigned confirmed registrations (optionally scoped
to the visible registration set), reconciliation of duplicates/range conflicts,
all-or-nothing assignment and bulk-unassignment changes, explicit no-show/restore transitions, actor/timestamp/
reason history, spreadsheet-safe CSV export, and a printable start-list path with
event metadata and SportPass branding in both spreadsheet and print outputs. The
organizer roster defaults to assigned bib-number order (unassigned entries last)
and provides participant, category, registration-date, and allocation-status
sorts without changing allocation state. Start lists use a separate event-scoped
draft/published document with category groups and positions, so reordering a
start list never mutates a bib assignment; public output exposes only the last
published version and a changed bib requires republishing the start list.
New events store bib allocation and start-list snapshots in separate,
organization-and-event-scoped Core operation records with optimistic versions
and bounded audit history. The supported event-operations target is up to 1,000
active participants per event (typically 100–200). The compatibility JSON
representation remains a read-only fallback for older events. The HTTP path rejects an oversized
operation snapshot before writing it, so operational state cannot silently
inflate the event metadata item; large exports belong in private S3.
Allocation and check-in transactions share the event-scoped allocation
snapshot version, so a check-in cannot race an unassignment or renumbering,
while start-list writes condition on that same allocation version. Each
allocation carries a monotonic per-registration version that lets stale
organizer tabs receive a conflict instead of clearing a newer assignment.
Existing draft/published assignments are preserved by reruns; checked-in
registrations cannot be cleared or renumbered, and a published no-show's number is
retired from automatic reuse. Public number lists continue to expose only published
assignments, and notification delivery is a separate release-gated integration
rather than a reason to claim email success.

The approved dev execution path is cloud-only: GitHub Actions uses a Linux
runner and GitHub OIDC to package and deploy the three dev Serverless stacks,
then runs read-only API health checks. Local Docker Desktop is not required for
this path. Provider credentials and the ticket-signing secret are loaded at
Lambda runtime from AWS Secrets Manager; non-secret deployment configuration
remains environment configuration. The workflow is manually dispatched while
the dev OIDC role, secret records and provider gates are being established;
this does not authorize staging, production or cutover deployment. The
static frontend is hosted independently on Cloudflare Pages at a stable HTTPS
custom domain; its Vite build variables contain only public Cognito/API
configuration, while AWS remains the backend, data and secret boundary.

The user-approved rebuild planning area is `sportpass/` inside this repository;
do not create a nested/separate repository for this phase. Its agreed requirements
are in `sportpass/product-specification.md`, with mandatory implementation
guidance in `sportpass/engineering-standard.md`. The rebuild targets Lambda and DynamoDB
on-demand with private S3, durable queued jobs and full eventual feature/dashboard
parity. The PostgreSQL requirement below continues to govern the legacy architecture;
the rebuild persistence
is an explicit separate replacement design, not a change to current production.
Preserve tenant isolation, consent, provider boundaries and all payment, fee,
cancellation, refund and accounting invariants. The default Payments deployment
is fail-closed manual-refund mode: Core holds refund jobs as `manual_required`,
an admin executes the refund in the Cashfree Dashboard, and Payments accepts
only the successful provider Refund ID as durable evidence before emitting the
normal `RefundConfirmed` result. Signed Cashfree refund webhooks remain enabled;
pending or unbound evidence never completes a refund. The legacy
`RequestRefund` reservation/submission path remains an explicit, separately
configured future mode and is guarded at both Core and Payments boundaries.
SportPass still owns cancellation eligibility, line/fee policy and the
authenticated command producer. Build order is not permission to drop existing
features. Database design, workload/cost tests and migration/parity gates must
pass before retirement; deployment/cutover requires explicit approval.

The V2 static frontend now reuses the V1 presentation layer as its compatibility
shell: public pages, participant, organizer, admin, and merchandise routes use
the existing V1 components, layouts, styling, assets, and route contracts. Its
auth/API boundary is being adapted to Cognito and the V2 Core API incrementally;
this UI reuse does not by itself claim that every V1 feature endpoint has been
migrated or that cutover parity has been signed off.

- `frontend/` is a Vite + React + TypeScript single-page application.
- `backend/` is a FastAPI application served by `uvicorn`.
- SQLAlchemy models live in `backend/models.py`; request/response schemas live
  in `backend/app/schemas/` and the compatibility schemas module.
- API routers live in `backend/app/api/v1/` and are mounted under
  `/api/v1`. Keep route handlers thin; put domain behavior in services.
- Reusable business logic belongs in `backend/app/services/`. Services may use
  SQLAlchemy models and protocol abstractions, but must not become frontend
  concerns or provider-specific route implementations.
- Sport behavior belongs in `backend/app/sports/`. The registry is the only
  place that imports named sports; generic event, registration, and tournament
  code must depend on the `SportAdapter` contract rather than `if sport == ...`
  branches.
- `backend/migrations/` contains Alembic migrations. Every schema change needs
  a forward migration and appropriate migration/concurrency coverage.
- `backend/app/infrastructure/` contains replaceable infrastructure adapters,
  currently including local and S3-compatible object storage.

The backend is stateless between requests. Persistent business state belongs in
PostgreSQL or configured object storage. The container filesystem may only be
used for development-local storage and ephemeral work files.

## Domain capabilities already implemented

Keep these capabilities compatible when changing shared models or APIs:

### Events and registration

- Organization onboarding, organizer applications, approval/rejection/change
  requests, organization profiles, admin-correctable primary organizer email
  and phone contact details, verification documents, payment-method
  requests, and paid-verification review/suspension.
- Event creation/editing, publication, archival/recovery, multi-day schedules,
  location and map data, rules, banners, WhatsApp links, registration windows,
  capacity, waitlists, categories, age/gender constraints, individual/team
  entries, configurable registration fields, participant-facing merchandise
  labels (with stable field ids and size options), add-ons, discount codes,
  waivers, and event feature gating.
- Permanent event deletion is a separate admin-only, archive-only operation. It
  requires the exact event name plus `DELETE`, removes event-owned operational
  records and event media, and preserves shared identities, organizations,
  security/audit history, and required payment/refund/settlement evidence.
  Pending or ambiguous provider work and unresolved accounting state block the
  operation. Provider inboxes, sent messages, and backups remain subject to
  their configured retention boundaries.
- Public event locations expose a directions action built from the organizer's
  exact map coordinates when available, with the saved venue/address as a
  fallback. Location display must not expose private organizer data.
- Public availability is authoritative across the event page, checkout, waitlist,
  and registration APIs. After the final event date, the UI clearly reports
  `Event ended`; manual closure reports `Registration closed`; capacity reports
  `Sold out` or `Waitlist open`. Old checkout links must not create new entries.
- Age-constrained categories use inclusive age-at-event bounds. Organizer setup
  shows the equivalent inclusive date-of-birth window, and public checkout may
  recommend matching categories after DOB entry. DOB guidance is advisory UI,
  while the backend remains authoritative and rejects missing or ineligible DOB
  values for a selected age-constrained category.
- A public, mobile-friendly DOB helper appears before ticket selection when
  age rules exist. It lists all matching age categories without automatically
  selecting tickets or asserting gender/other eligibility. DOB stays in local
  component state. Future DOBs are invalid. Maximum age is inclusive: a strict
  Under 18 category must use maximum age 17.
- When an event has more than six registration categories, the public picker
  uses a compact category selector and shows ticket tiers for one category at a
  time. The selector preserves category order and does not remove or alter
  ticket quantities already selected in the cart.
- Paid-event tooling is feature-gated from event pricing and payment readiness;
  an admin can explicitly override event feature access. An override must not
  silently change ticket prices, payment methods, organizer verification, or
  registration eligibility.
- Guest and authenticated checkout, batch/team registration, resume/claim
  flows, manual organizer-created registrations, payment references, approval
  or rejection, optional free-event organizer-approval registration mode,
  category transfer, confirmation emails, PDF ticket bundles,
  signed ticket access, and participant registration history.
- In the current V2 slice, guest checkout is intentionally limited to one
  individual entry per request. Public guest status/ticket routes require the
  short-lived confirmation credential, while account registration remains
  JWT-only.
- V2 registration references are separate from canonical identifiers. New entries
  atomically save a short `SP-XXXX-XXXX` reference plus a unique lookup alias;
  routes, QR credentials, accounting and tenant keys keep the canonical ID.
  Displays, emails and PDFs use the saved reference, and reference-based actions
  resolve it before ownership checks. Legacy entries keep their original usable
  reference until an explicit conditional backfill; never generate an unresolvable
  short reference only for display. Backfill does not run during API reads or
  deployment and does not rewrite historical tickets or financial records.
- Organizer category and ticket-tier order is explicit, persisted, and used for
  the participant-facing checkout list. Reordering must not change category or
  ticket identity, inventory, registrations, payments, or ticket references.
- Approval-based registration is event-scoped. Public submissions are stored as
  `pending_approval` while holding the reserved inventory; organizer approval
  confirms the free entry and sends an approved email with the PDF ticket.
  Enabling or disabling approval applies to new submissions only; existing
  confirmed tickets and pending review requests retain their lifecycle.
  Approval requests require email. Delayed pending notices are suppressed
  once review finishes. Paid-event
  payment/review flows remain unchanged until approval mode is explicitly
  enabled for paid events. Rejection releases the reservation. It must not bypass minor/guardian
  validation, payment-provider verification, tenant isolation, or inventory
  locking.
- Pending and approved email intents are saved in EmailLog in the same
  transaction as the approval lifecycle transition. Immediate delivery and
  the elected recovery worker share locked delivery; safe failures retry after
  five minutes, while ambiguous provider attempts require manual review.
  Stale pending notices and notices whose recipient was erased are suppressed.
- Under-18 registration requires the configured guardian consent/declaration
  flow. Do not weaken consent requirements when adding new registration paths.
- Capacity and allocation changes must remain race-safe. Enforce uniqueness and
  ownership in the database as well as in service validation.
  Registration order idempotency keys are bound to a canonical request digest,
  flow, and caller; mismatched or pre-digest legacy keys are rejected. Batch
  replay lookup runs after acquiring the event inventory lock. Payment review
  and category transfers lock the event before the registration, without locking
  joined organization rows; check-in locks only its registration. Inventory
  counters are non-negative in the database, but intentional sold-out category
  transfers remain allowed. Apply migration 0103 before deploying this code.
  Cashfree event reconciliation, expiry and payment review acquire the event
  gate before the order, and lock/refetch batch registrations before decisions.
  Manual reference submission uses the same event-first gate. Refresh inventory
  at lifecycle entry, not after local unflushed mutations; cancellation must
  preserve sales made since an authorization query cached the event or ticket.

### Waiting lists

Waiting lists are a complete persisted queue, not a frontend-only interest
form:

- An organizer enables the waitlist per event and sets a hard participant
  capacity. The public list opens only for a published, non-archived event with
  open registration where the event or selected ticket is full.
- Waiting-list entries are currently single-participant entries for eligible
  individual tickets. The event/email pair is unique, queue positions are
  positive and unique per event, and duplicate joins return the existing entry.
  Team-ticket waitlists must not be inferred from the individual flow.
- The organizer waitlist view supports queue-order management, search by name,
  email, or position, status filtering, pagination, 30-second refresh, email
  delivery state, invite/resend/remove actions, and a waiting/invited summary.
  Only the first waiting entry may be promoted.
- Promotion reserves one ticket and creates a private signed invitation. The
  configured claim window is 30 minutes, 60 minutes, or until registration
  close. The organizer may explicitly waive the ticket and selected extras;
  otherwise the normal checkout price applies. A free ticket must not show a
  payment-waiver decision; its invitation explains that the registration link
  still collects required details but the ticket itself has no payment.
- The invitation reuses normal checkout validation, participant fields,
  waivers, minor/guardian requirements, add-ons, and payment verification. It is
  bound to the event, ticket, recipient email, and one participant. The private
  link must not be exposed in logs or public APIs.
- States include waiting, offered, redeeming, booked, confirmed, expired, and
  cancelled. The reservation is transferred atomically into the normal
  registration/payment lifecycle. Direct UPI places are not released solely by
  a timer because money may already have been transferred; Cashfree recovery is
  authoritative for managed payment attempts.
- Joined/invitation emails have persisted sent flags and five-minute retry
  scheduling. A successful public waitlist join wakes the existing sender
  immediately after commit; delivery does not block the HTTP response. The
  in-process recovery worker also runs every 30 seconds and uses a
  PostgreSQL advisory lock so multiple replicas do not issue duplicate offers.
  Correctness must remain recoverable from persisted state after a restart.

### Sport adapters and event operations

The organizer creation selector currently offers running, cycling, badminton,
table tennis, triathlon/duathlon, open-water/mass swimming, trekking,
motorcycle events, obstacle-course races, walkathons/charity walks, cricket,
and `other`. Tennis and squash remain supported for existing/configured events
and tournament behavior even though they are not current creation-selector
options. `hiking` remains a legacy alias for `trekking`.

The backend registry additionally keeps compatibility entries for
`triathlon`, `swimming`, `obstacle_course`, and `walkathon`, plus unknown/legacy
fallback behavior. Those compatibility entries use the shared default adapter
unless a dedicated adapter is added; do not describe them as having race
results, sport-specific scoring, or a dedicated frontend module.

Current capability intent is:

- Running: individual distance/race-time events, bib allocation, pace results,
  check-in, communications, waivers, and pickup points.
- Cycling: individual distance/race-time events, bib allocation, speed results,
  check-in, communications, waivers, and pickup points.
- Badminton: match-score tournaments, courts/rounds/brackets, singles/doubles
  player selection, team-member numbers, check-in, communications, waivers,
  and pickup points.
- Table tennis: match-score tournaments with its own 11-point default policy,
  player IDs, check-in, communications, waivers, and pickup points.
- Tennis and squash: the existing simplified match-score tournament policy;
  preserve stored scoring and do not invent full sport rule engines.
- Cricket: team tournament setup with cricket-specific format, ball type, overs,
  and player-count configuration; result scoring remains generic/not enabled.
- Trekking: one shared event route with generic registration, check-in,
  communications, waivers, and pickup points; no category distance, bibs,
  tournament, or race-time results.
- Motorcycle: operational rider events with optional distance, meeting points,
  check-in, communications, waivers, and motorcycle make/model/registration
  fields; no bib allocation, tournament, or competitive results.
- `other`: generic individual activity events with check-in, communications,
  waivers, and pickup points; no sport-specific distance, bib, or result
  workflow by default. Shared team categories may explicitly enable the common
  team/tournament tooling through the capability contract; do not infer a
  sport-specific tournament rule for `other`.

Sport capability flags, not display labels or substring checks, control which
organizer and public tools are visible. New sports need an independent backend
adapter, frontend config, selector entry, and contract/regression tests.

- Race results support running pace and cycling speed calculations, organizer
  entry/publish/unpublish, and public result views.
- Game/tournament operations support courts, rounds, brackets, matches, bouts,
  game scores, configurable scoring, singles/doubles player selection, result
  approval, winner advancement, and standings where the adapter permits them.
- Check-in supports QR/manual scanning, one-time check-in, checkpoints,
  pickup/meeting-point summaries, matrices, and participant timelines.
- Motorcycle and trekking remain intentionally narrower operational flows and
  must not inherit tournament or race-result behavior without an explicit
  adapter decision.

### Payments, refunds, and finance

- Direct UPI collection is represented by validated UPI settings, QR/deep-link
  details, payment references, and organizer/admin review.
- Cashfree integration is an optional server-side adapter. It supports
  registration and merchandise checkout, provider-bound orders, verified
  receipts, signed webhooks, payment review, recovery/backoff, expiry, and
  provider-confirmed refunds. The deployed refund default is manual Dashboard
  execution with an admin-recorded successful Refund ID; Core and Payments both
  fail closed against stale automatic refund commands. Provider error codes are
  retained in bounded diagnostics; `ip_not_whitelisted` is a retryable
  deployment-configuration block and must not release a reserved refund balance.
  Never mark a payment successful from browser state alone.
- Registration checkout sessions have durable `pending`, `ready`, and `failed`
  states separate from captured-payment state. Account and guest status reads
  expose the session state; the authenticated resume endpoint and the
  confirmation-token-protected guest resume endpoint may requeue the original
  Core payment job after a 15-second per-order cooldown, capped at five manual
  retries per ten minutes. Requeue reconstruction uses the canonical frozen
  order amount and stable payment idempotency key, so it cannot create a second
  payment order. The browser polls for a bounded 30-second preparation window,
  performs at most one automatic safe resume, and then shows an actionable
  recovery state. A scheduled Core worker also requeues stale payment-session
  outbox jobs, so closing the browser does not stop recovery. Payments replays
  a ready-session result when a duplicate command finds an existing provider
  session, repairing a missed result delivery without creating another provider
  order. Permanent provider/configuration errors and exhausted temporary
  provider failures publish a sanitized session-failed event; they do not
  release inventory or imply a failed capture.
  Failure events are deduplicated per session attempt, with the Core job ID
  carried across the service boundary. Old failures cannot overwrite a ready
  session or a newer retry. Malformed or inaccessible secret configuration is
  a configuration failure; transient secret-service outages remain retryable.
  After a hosted payment session exists, Cashfree `FAILED`, `USER_DROPPED`,
  and equivalent terminal attempt results are persisted separately from
  captured-payment state. They keep the registration and inventory reserved,
  expose a retryable failed-attempt state, and may reopen the existing bound
  Cashfree session without creating another registration or provider order.
  A later success is still accepted only through the normal server-side
  amount/order/provider binding and capture transaction; capture clears the
  failed-attempt marker. Pending or mixed provider attempts remain unknown and
  are never converted into a failure merely because the browser returned.
  Paid registration holds also carry a durable expiry job in the Core
  WorkIndex. A scheduled worker releases expired pending-payment holds and
  returns their event/ticket inventory atomically only when the order and
  registration are still pending. A concurrent capture or cancellation wins
  the same version/status race; a late provider result cannot issue a ticket
  from released inventory and is routed to payment review. Expired checkout
  state is terminal and requires a new registration rather than reusing the
  old payment session.
  Cashfree may return to the stable frontend `/checkout` path rather than an
  event-specific route. The frontend keeps the event-scoped saved checkout
  pointer, resolves that return to `/checkout/<eventId>?cashfree_return=1`, and
  then performs the normal authoritative status check. A missing browser
  pointer shows recovery guidance and never starts a new registration or
  payment order.
  A browser return or explicit status check may also enqueue one bounded
  `ReconcilePayment` command for the existing payment ID. Payments queries
  Cashfree's server API with the saved provider order, amount, currency,
  merchant account and environment; only normalized `SUCCESS` evidence enters
  the existing capture state machine. A browser return, Cashfree SDK result, or
  provider dashboard result is never treated as capture evidence. The Payments
  stack must set Cashfree's signed webhook notify URL to its
  `/webhooks/cashfree` endpoint; reconciliation remains the recovery path for
  delayed or missed webhook delivery.
- Payment amounts are integer paise with INR currency at the domain boundary.
  Preserve exact amount, order, provider account/environment, and payment ID
  bindings across checkout, reconciliation, and refunds.
- Platform fees, organizer fees, fee bearer rules, pricing plans, founding
  program discounts, organizer credits, credit top-ups, admin bills, payable
  adjustments, settlement ledgers, and merchandise settlements are distinct
  accounting concepts. Do not collapse them into a single balance or infer
  settlement from a UI status.
- Refunds distinguish participant requests, organizer/manual refunds,
  Cashfree-managed refunds, approval, manual-required, sent/confirmed/refunded/
  issue states, and audit history. Organizers may explicitly raise a
  Cashfree-managed request outside a published refund policy; this exception is
  still reviewed by the organizer before an admin can execute the provider
  refund, and must be recorded in audit metadata. Participant and organizer
  projections expose the approval and outcome states; notifications are durable
  intents, not financial evidence. Refunds must be bounded by the verified
  collected amount and must be idempotent.
- Organizer event reports expose registration counts, organizer registration
  revenue, refunds, and net organizer amount. They use the frozen registration
  amount and do not expose participant-paid totals or SportPass fees in the
  organizer-facing report/export. Admin settlement views retain provider and
  platform accounting detail.

### Merchandise

Organizer product listings support variants/sizes, private product and size
media, inventory, quotes, orders, order tokens, direct UPI or Cashfree payment,
payment references, order review/cancellation, buyer order retrieval, and
merchandise finance/settlement reporting. Merchandise orders must not be
treated as event registrations even when they use the same payment provider.
Buyer order access and Cashfree reconciliation refresh the locked order after
acquiring the listing lock, so cached pre-cancellation state cannot resurrect
an order. Verified late payments for cancelled orders require payment review.

### Communication and notifications

- Registration, payment, refund, organizer, and event communication flows use
  centralized email/content services and email logs.
- Organizer event announcements support draft/published/scheduled/pinned
  states, public display, recipient targeting, and optional Web Push delivery.
- Confirmed V1 registrations attempt an approved WhatsApp ticket template first
  using one serialized automatic attempt per registration, including grouped
  bookings. The existing recovery worker queues individual ticket emails on
  failure or after ten minutes without delivery confirmation. Ambiguous WhatsApp
  submissions are not retried; late delivery can overlap the fallback email.
  Disabled email configuration and capacity limits retain pending fallback work
  until configuration/capacity permits delivery. Provider-ambiguous email attempts
  remain subject to the existing manual-review policy.
  Core projects confirmation-email state on the registration (`QUEUED`, `SENT`,
  `FAILED`, `NEEDS_REVIEW`, or `SUPPRESSED`) and guards terminal reconciliation
  by notification intent ID so resend attempts remain ordered.
  when a valid participant phone and WhatsApp provider configuration exist. If
  WhatsApp cannot accept the message, the confirmation falls back to email;
  Resend is used whenever its V1 credentials are configured, with Gmail retained
  as the compatibility fallback for environments that have not configured Resend.
- Resend is the primary email provider when `RESEND_API_KEY` and a verified
  `RESEND_FROM_EMAIL` are configured; Gmail remains an explicit fallback for
  deployments that have not migrated. Provider credentials, tokens, cookies,
  payment references, and participant payloads must never be logged.
- Background work may be lightweight/in-process for selected non-critical work,
  but Cashfree payment-session recovery is persisted and scheduled through the
  Core outbox/WorkIndex path. Do not make correctness depend on an in-memory
  queue; use persisted state and idempotent recovery when adding asynchronous
  work.
- Organizer and participant support includes WhatsApp CTAs and prefilled
  event/registration messages. Phone normalization and message construction
  remain boundary concerns; WhatsApp is a support/communication channel, not an
  authorization or payment-verification channel. The Cloud API integration
  verifies webhook subscriptions/signatures and supports a protected organizer
  action for sending a confirmed ticket PDF as a document. Access tokens,
  phone-number IDs, and app secrets remain server-side; webhook payloads and
  provider responses must not be logged wholesale. Production sends must honor
  WhatsApp opt-in, the active customer-service window, and approved templates
  where a template is required. Ticket templates use named variables (Meta
  names must be lowercase letters, numbers, or underscores and at most 20
  characters), and the provider payload must preserve the configured variable
  name when substituting the registration reference.
- A temporary protected organizer/admin diagnostic may send a configured
  text-only template to a confirmed registration's saved participant phone;
  it is not the ticket-delivery product flow and must remain separately
  configured and removable after provider acceptance testing.
- Outbound WhatsApp attempts are persisted in `whatsapp_messages` before the
  provider call. Provider acceptance and signed webhook status updates advance
  the same record idempotently through accepted/sent/delivered/read or failed;
  admin usage reports must be derived from this durable log, not process memory.
  Status handlers lock and refresh the message row before advancing it. Unknown
  provider IDs receive a retryable response instead of a successful ACK, covering
  notifications racing the send-response commit (provider retries are required).
  Accepted totals count `accepted_at`, independent of the current delivery state.
  Registration erasure redacts copied WhatsApp recipients and error text while
  retaining aggregate delivery evidence. No raw provider error text is persisted.
- Organizer payment links and registration confirmation links are short-lived,
  server-issued, and tied to the intended registration/order. Preserve saved
  registration details and idempotent retry behavior when resending them.

### Organizer assistance and event content

- Organizer event descriptions and add-on/fulfilment briefs may use the
  controlled AI assistance flow. AI suggestions are advisory, bounded,
  concurrency-guarded, and must not invent or silently change event facts,
  prices, capacity, payment settings, eligibility, or fulfilment data.
- AI connectivity/load diagnostics may exist as protected admin-only operational
  endpoints and scripts. They must never be public, and startup/health checks
  must not depend on an external model.
- Event documents, organization logos, banners, verification files, payment QR
  media, product media, and ticket PDFs use the private media/storage boundary.
  Ticket QR codes are embedded in the PDF and generated on demand for the
  participant confirmation view; standalone ticket QR image objects are not
  persisted. Ticket PDFs are retained until 90 days after the event ends and
  then removed by the scheduled retention worker.
  Generated PDFs must preserve the registration/payment data snapshot used to
  create them.

### Privacy, audit, and observability

- Account deletion/privacy requests include authenticated requests, guest
  preview/erase paths, admin resolution, retention handling, and suppression of
  queued communication after erasure.
- Audit logs record security-sensitive changes and payment/refund/admin
  decisions. Preserve actor, resource, action, and relevant immutable
  references without storing secrets.
- Request middleware provides request IDs, structured timing/status signals,
  security headers, body limits, trusted-proxy IP handling, rate limiting, and
  generic production 5xx responses. Container Uvicorn must disable proxy-header
  rewriting so client-IP validation sees the actual socket peer. Production
  middleware uses the canonical HTTPS scheme for redirects behind TLS ingress. Trusted proxy
  CIDRs require a verified, header-sanitizing ingress chain; never infer trust
  from the presence of Cloudflare headers. Admin observability exposes application
  signals and an optional read-only edge-security feed; edge-provider data is
  not a replacement for application telemetry.

## Authorization and security invariants

- Authentication uses server-side sessions in the `racepass_session` cookie.
  Session tokens are stored hashed, expire, can be revoked, and must not be
  moved into localStorage or URL parameters.
- Mutating cookie-authenticated requests use the double-submit
  `racepass_csrf`/`X-CSRF-Token` pattern. Preserve the frontend's CSRF refresh
  and one-time retry behavior.
- Use `require_roles(...)` for role checks and organization/event ownership
  helpers for tenant isolation. A valid role is not sufficient to access an
  arbitrary organization, event, registration, order, document, export, or
  refund.
- Organizer application recovery, organization membership, paid-verification
  status, payment-destination review, and event feature overrides are separate
  authorization decisions. Approval of one must not imply the others.
- Admin MFA is available and is enforced when `ADMIN_MFA_ENABLED=true`.
  Privileged admin endpoints must remain unavailable to unenrolled admins when
  enforcement is enabled.
- Private media is accessed through the storage service and short-lived signed
  reads. Do not return raw bucket URLs or make the production bucket public.
- Ticket and confirmation links are signed, short-lived, and bound to the
  intended registration/participant context. Do not put secrets in filenames,
  query strings, logs, or client bundles.
- Validate and normalize emails, phone numbers, UPI IDs, payment references,
  uploaded media, CSV/export parameters, and provider responses at boundaries.
  Enforce upload size/dimension/content checks before storage.
- Webhooks must verify the raw signed body, reject stale/replayed deliveries,
  bind provider identifiers and amounts to local records, persist delivery or
  resolution state, and acknowledge safely without performing unbounded work.

## Infrastructure and portability

1. PostgreSQL is the production database and must remain standard PostgreSQL.
   Use `DATABASE_URL` and SQL/Alembic features that have a documented portable
   equivalent. SQLite is test/development-only and is not a production fallback.
2. Storage code must depend on the storage service contract. The local adapter
   is for development/tests; production uses private S3-compatible storage with
   `STORAGE_*` configuration and signed reads.
3. Cashfree, Gmail, optional Cloudflare analytics, optional future Google OAuth,
   and push delivery are infrastructure integrations. Keep their SDK/HTTP
   details in dedicated adapters/services and keep registration, authorization,
   accounting, and participant rules provider-neutral. The active auth flow is
   backend-owned email/password sessions; OAuth configuration alone does not
   make Google login available.
4. Configuration comes from environment variables through `app/config.py`.
   Never hard-code credentials, deployment URLs, bucket names, callback URLs, or
   provider assumptions in domain logic. `VITE_*` variables are public and may
   contain only browser-safe configuration such as the API origin.
5. The backend must remain Docker-compatible and run with the platform-provided
   `PORT`. Production migrations run as an explicit release step with
   `AUTO_MIGRATE=false`; application startup must not create demo data, default
   admins, or silently repair/downgrade the database.
   The current repository migration head is `0106_order_event_categories_and_tickets`;
   migration references in feature specs are historical feature revisions unless
   they explicitly identify the current head.
6. Health and readiness semantics are stable: `/health` is a cheap process
   liveness check; `/ready` verifies database readiness; `/api/v1/...` is the
   application API.
7. Provider names such as Render, Neon, Cloudflare, or Cashfree may appear in
   deployment configuration and adapter names, but replacing a provider must
   not require changes to core event, registration, payment-domain, or
   authorization rules.

## Frontend rules

- Checkout details show participant completion and remaining required configured
  fields. Attempting to continue reveals inline missing-field messages and guides
  focus to incomplete details. Draft participant details remain in component state;
  do not claim durable autosave without implementing persisted draft storage.

- Mobile discovery and registration use the SportPass orange/navy theme,
  compact headers, safe-area-aware bottom actions, and accessible pricing
  drawers. Individual and team detail actions remain visible while scrolling;
  checkout hides the marketing footer on mobile. Preserve consent and field
  validation when adjusting these actions. Price previews must remain distinct
  from server-confirmed payment amounts.

- Use the existing React Router route structure and `ProtectedRoute` role
  boundaries. Add a route only with a matching authorization decision in the
  backend.
- Use the shared API client for credentials, CSRF, request IDs, timeouts,
  loading state, unauthorized-session handling, and safe error messages. Do not
  call `fetch` directly for authenticated mutations.
- Use React Query for server state and preserve the public/private cache
  separation in `AuthContext`.
- The reusable serverless toolkit lives under `sportpass/toolkit/`. Public
  event list/detail projections may opt into the toolkit's bounded browser/edge
  TTL and ETag policy only after sanitization; the API client defaults all other
  requests to `private, no-store` and does not attach bearer tokens to public
  reads. ETags reduce payload transfer but do not prevent Lambda invocation.
- Run `python -m toolkit audit`, `python -m toolkit check-cache`, and
  `python -m toolkit check-package` before changing or packaging the three
  Serverless stacks. Cost estimates require explicit, dated rate inputs and
  are not billing guarantees.
- Keep provider-specific payment UI isolated to the checkout integration
  boundary. The server remains authoritative for order creation, status,
  fulfillment, and refunds.
- Keep shared UI, mobile behavior, loading/error states, and accessibility
  consistent with the existing component system. Do not replace working mobile
  flows with desktop-only controls.
- Never place secrets, database URLs, storage credentials, signing keys, or
  private provider tokens in frontend source or build-time public variables.

## Verification expectations

Before considering a change complete:

- Add or update focused backend tests for authorization, tenant isolation,
  state transitions, idempotency, provider-bound payment/refund behavior, and
  migration compatibility where relevant.
- Add frontend unit/integration coverage for changed user flows and keep mobile
  Playwright coverage current when navigation, layout, checkout, registration,
  or organizer operations change.
- Run the relevant backend pytest subset and frontend lint/build/tests. Do not
  rely on a successful TypeScript build as proof of API authorization or
  payment correctness.
- Check migration upgrade behavior and database constraints for new persisted
  state. Avoid destructive migrations; document any required backfill and
  rollback/recovery path.
- Recheck that logs and API errors do not leak secrets or personal/payment data,
  and that public routes still work when no session exists.
- For waitlist changes, test FIFO promotion, duplicate joins, ticket/event
  capacity, invitation expiry/resend, waiver and normal-price checkout,
  required fields/guardian consent, Direct UPI and Cashfree paths, cancellation,
  email retry, advisory-lock recovery, and cross-organization access. Display
  the server-provided `paymentDueAt`/registration-close deadline; never
  hardcode a 30-minute label when an event is configured for another window.

When a proposed feature conflicts with these rules, update the architecture
and its replacement path explicitly before adding provider-specific behavior or
weakening an existing security/accounting invariant.

## Admin investigation tools

The traffic/security page includes admin-only runtime health and paginated event
history endpoints. Proxy configuration is explicitly unverified; origin ingress
protection remains unknown until externally checked. Last stored telemetry does
not establish uninterrupted collection. Refresh requests both application and
sampled edge data (the edge adapter retains its 60-second cache).

Migration `0105_observability_request_id` adds a nullable, indexed request ID to
traffic events. Apply it before deploying this code; historical records have no
backfill. Request IDs correlate with structured server logs and are not identity
or authorization evidence. History queries use bounded periods, filters, stable
ordering and a fixed upper time boundary while paging (maximum offset 10,000).
The browser diagnostic export includes only the current page, health status and
coverage limitations; it excludes paths, search text, raw IPs, headers and bodies.
External origin verification, alert delivery, incident state tracking and expanded
business-security detections are not implemented by this investigation UI.

### Cashfree browser return recovery

Account checkout recovery waits for authentication initialization and preserves the
saved registration and return destination when sign-in is required. Guest recovery
continues using its scoped confirmation credential. Status lookup failures are
shown separately from a verified pending result. Manual checks read Core status
even if requesting reconciliation fails and restart bounded polling; provider
returns never automatically launch another checkout. Confirmation navigation still
requires authoritative Core capture/confirmation. Local regression coverage does
not establish deployed provider or queue health.

When reconciliation finds that Payments already committed a capture, it must
create a uniquely keyed `PaymentCaptured` replay outbox event. This repairs
delivery after a stream, consumer, or dead-letter failure without contacting
Cashfree again; Core remains idempotent and opens tickets only after its own
authoritative transaction succeeds.

The V2 event flow supports a bounded batch checkout of up to 15 individual
entries. Each entry retains its own participant snapshot, registration reference
and ticket, while one atomic Core order owns the aggregate payment and inventory
reservation. Organizer `max_per_user` is preserved as the per-ticket checkout
limit; when it is absent the bounded platform maximum applies. Batch capture and
hold expiry settle every child registration atomically. Individual cancellation
of a shared batch order is rejected until a batch refund policy is implemented.
After authoritative confirmation, the completed browser checkout session is
cleared so a later visit to the event cannot reuse the prior booking or skip the
participant form.
