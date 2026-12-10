# Full parity, migration and release gates

P0/P1/P2 describe implementation order. Full completion includes all implemented
v1 capabilities, not just P0. This document is a model-family mapping; a field-level
mapping and executable migration manifest are required before importing data.

| Current PostgreSQL model family | DynamoDB destination / behavior to preserve |
|---|---|
| User, AuthSession, PasswordResetToken, OrganizationMember | Identity + organization membership; verified account linking and revoked/expired tokens |
| OrganizerApplication, Organization, verification submissions/documents, payment destinations | Organization/application aggregates, review indexes; private files in S3 |
| Event, EventCategory, Ticket, EventDocument, DiscountCode | Event aggregate, conditional inventory/discounts, private media pointers |
| Participant, Registration, RegistrationParticipant, GuardianConsent | Registration/member/consent records and participant history projections |
| Order, OrderItem, Payment, CheckoutPayment, CheckoutReceipt | Order/line/payment aggregate, provider unique mapping and immutable receipts |
| CashfreeWebhookDelivery, CashfreePaymentResolution, ManagedRegistrationCollection | Webhook inbox, resolution history and financial records |
| Refund | Refund lifecycle, line/order caps, manual-refund classification and audit |
| WaitlistEntry | FIFO queue, unique event/email, offers and reservation ownership |
| Checkin, EventCheckpoint, AllocationHistory | Unique admission/checkpoint records, allocations and history |
| Court, TournamentRound, BadmintonCategoryScoring, TeamMatchScoring, Match, MatchBout, RaceResult | Versioned sport aggregates and published projections |
| EventAnnouncement, EmailLog, PushSubscription, CommunicationConfig, WhatsAppMessage | Campaign/announcement, subscription, provider config reference and durable delivery history |
| PricingPlan, FoundingProgram, FoundingProgramOrganization, PlatformFeeConfig | Platform definitions + organization assignments and frozen fee versions |
| OrganizerEventBilling, OrganizerPlatformFeeBilling, AdminBill | Bill aggregates, exact monetary snapshots, status indexes |
| OrganizerCreditAccount, CreditTransaction, CreditTopupRequest, CreditPaymentSettings | Credit account/transactions and verified funding workflow |
| ProductListing, ProductImage, ProductOrder | Product/variant/stock/shop-order aggregates, media in S3 |
| MerchandiseSettlement, OrganizerSettlement, OrganizerPayableAdjustment | Distinct settlement types, journal allocations and adjustments |
| AuditLog, TrafficEvent, PrivacyRequest, RateLimitBucket, AiInferenceGuard, AiInferenceLease | Operations records with purpose-specific retention; logs may use CloudWatch/S3 |

All model classes observed in `backend/models.py` are covered above. Review
JSON fields, enums, constraints, API filters and service behavior as well as table
names; outdated model comments do not override current provider service behavior.
The existing feature inventory supplies route/service/test evidence. Provider
credentials and live tokens must not be copied into general migration exports.

## Implemented V2 parity adapters

The V2 compatibility surface now reuses the V1 frontend screens while mapping
their state to V2 contracts. In particular:

- Archived-event recovery requires an archived state and an admin confirmation
  containing the exact event name plus `DELETE`. PostgreSQL and V2 delete only
  event-owned participant/registration/operational records and exact event
  media. Shared accounts, organizations, security/audit history and required
  payment/refund/settlement evidence are retained; unresolved provider work
  blocks deletion. V2 enumerates event partitions and sparse indexes rather
  than a table-wide scan, persists retry/failure state in an event-independent
  deletion marker, cancels queued Core notification jobs and sends provider
  cancellation tombstones for dispatched notifications, and removes all
  versioned objects under the
  event media and ticket prefixes. Organization, merchandise and verification
  buckets are outside this operation.
- Organizer verification documents are stored in a retained, encrypted, private
  S3 bucket and exposed to the organizer/admin screens only through short-lived
  presigned reads.
- Organizer profile logos use a separate retained, encrypted, private S3 bucket.
  The authenticated organization route validates image content, stores only a
  durable object key in CoreTable, and returns short-lived presigned reads;
  replacement cleanup is best-effort after the profile reference is updated.
- Admin MFA setup and participant password recovery use Cognito's native
  software-token and forgot-password flows rather than V1-only HTTP endpoints.
- Participant export, deletion preview and account deletion are scoped to the
  authenticated Cognito subject. Registrations remain only as required financial
  or audit records after participant PII is de-identified.
- Merchandise Cashfree checkout now uses the same shared payment service as event
  registration: the storefront sends an idempotent command, polls the existing
  order contract while the provider session is prepared, and applies only
  signed/normalized payment events to the merchandise order. A capture never
  creates a race ticket.
- The organizer event workspace keeps the V1 availability and description-rewrite
  contracts. Cashfree availability reflects deployed payment configuration, while
  description rewrite safely returns the organizer's authored copy when no V2 AI
  provider is configured.
- Organizer bib management now has an explicit lifecycle: rule-based assignment
  preserves existing numbers, can be scoped to the visible registration set,
  reconciliation reports unassigned/duplicate/out-of-range records, and batch
  changes are all-or-nothing. Checked-in participants cannot be cleared or
  renumbered; a published no-show retires its old number from automatic reuse.
  Organizer exports include a spreadsheet-safe CSV and a print-to-PDF start list;
  both include event name/date/location metadata and SportPass branding;
  the organizer roster defaults to assigned bib-number order and also supports
  participant, category, registration-date, and allocation-status sorting;
  the same operations area now maintains a separate category-grouped start-list
  draft with deterministic multi-factor ordering, drag/manual reordering,
  versioned publish, public sharing, and branded CSV/print output; bib numbers
  remain stable identifiers and are never used as start positions;
  the public number list remains limited to published, non-withdrawn assignments.
  New events persist these two operational snapshots outside event metadata,
  scoped by organization and event with optimistic versions and bounded history;
  the supported workload target is up to 1,000 active participants per event
  (typically 100–200); older events use the compatibility fallback until an
  explicit migration.
  Every number/status change appends an actor/time/reason history record. Local
  tests cover ordering, range exhaustion, scoped assignment, retired-number
  safety, reconciliation conflicts, route normalization and printable output;
  deployed notification delivery and managed DynamoDB concurrency remain release
  gates.
- Organizer signup and application status use the V1 form contract while storing
  only a password verifier and private proof metadata. Admin approval activates
  the V2 organization and creates the Cognito organizer membership.
- Organizer application approval, rejection and correction decisions now require
  verified email plus a linked Cognito user, update the application and durable
  notification intent in one transaction, and use the shared Notifications
  service for decision emails. Paid-verification document replacement keeps one
  current document per type and cleans up superseded private S3 objects.
- Admin-approved Cashfree refunds are held as a manual-action queue. An admin
  completes the successful refund in the Cashfree Dashboard, then records its
  provider Refund ID (and optional UTR); Core publishes `RecordManualRefund`,
  Payments validates the order/amount/currency and rejects duplicate provider
  IDs atomically, and the admin screen reads the durable webhook-backed refund
  state.
- Cashfree capture-review actions are now admin-resolvable in V2: fulfillment
  reuses the canonical capture transaction, while full refund releases the
  held registration inventory and creates the canonical refund job before the
  payment service contacts Cashfree.
- V2 individual guest checkout now uses separate public registration, status and
  ticket routes. Confirmation and claim secrets are derived from a deployment
  secret, returned only at creation, and stored only as hashes with expiry
  metadata on the direct lookup item, outside the registration GSIs.
  Authenticated claim atomically adds the participant history index;
  guest privacy preview/erasure validates the same confirmation credential.
- V2 Cashfree registration status exposes durable session preparation state for
  account and guest owners. Account resume and confirmation-token-protected guest
  resume reconstruct a bounded Core outbox retry from canonical order data;
  permanent preparation failures remain separate from captured-payment failure
  and do not release the registration hold.
- Registration displays use a compact deterministic reference while DynamoDB,
  authorization, signed ticket credentials, idempotency and logs retain the
  canonical registration ID. New registrations persist a unique reference
  alias so guest claim and event-day manual check-in can resolve the display
  reference without using it as a security credential.
  Legacy records retain their usable original reference until the explicit,
  conditional reference backfill runs. Regression checks cover alias ownership,
  lowercase input, guest claim/erasure, event projections, ticket/email agreement,
  idempotency, and collision-only retries. Managed IAM/transaction evaluation and
  live backfill remain deployment acceptance checks; local tests do not prove them.
- V2 ticket issuance now renders a V1-compatible branded admission PDF from the
  frozen event, organizer, participant, ticket, order and QR snapshot. Only the
  PDF is persisted in private S3 under an organization/event-scoped key that
  carries its event-end-plus-90-day retention deadline; the signed QR
  credential is regenerated into an in-memory data URI for the participant
  confirmation view. The private short-lived PDF download boundary is
  unchanged, and the PDF worker includes the event panel, attendee/payment
  details, selected extras, organizer support and event instructions. A daily
  retention worker deletes due PDFs and legacy standalone QR PNGs; S3 lifecycle
  rules clean noncurrent versions and incomplete uploads.

Payment-provider, email/WhatsApp delivery, edge-observability and tournament
capabilities remain explicitly bounded by the provider/service contracts; the
frontend must show those states rather than fabricate successful side effects.

## Static V2 wiring review — 2026-12-05

The no-deploy review now checks all three Serverless stacks together. Core queue
URLs match the Payments and Notifications queue names, Core/Payments/Notifications
DynamoDB streams are connected to their publishers, SQS consumers report partial
batch failures, queue redrive policies are present, and the IAM actions required
by the integration handlers are covered. The review also covers the manual-review
notification recovery path; unknown provider outcomes remain reviewable rather
than being automatically resent.

This is source-level evidence only. It does not prove the deployed API Gateway
routes, IAM policy evaluation, DynamoDB stream delivery, queue redrive, backups,
provider credentials, or real cost. Those require the existing dev environment,
synthetic fixtures, and an explicitly authorized cloud smoke/load run.

## Acceptance gates

1. Access-pattern review: every existing route/screen/filter/export is assigned a
   supported key/query path, authorization rule and consistency requirement.
2. Core correctness: last-seat contention, mixed team/participant limits, duplicate
   orders, payment-versus-expiry/cancel, concurrent partial refunds, check-in races,
   direct UPI review, refund/settlement reconciliation and fee bearer snapshots.
3. Full feature parity: waitlist FIFO/claim/waiver, approval mode, team checkout,
   add-ons/discount limits, transfers, announcements, sports isolation/scoring,
   merchandise, credits, billing, privacy and communication recovery.
4. Security: cross-tenant IDs, guest claim abuse, revoked sessions, CSRF, admin MFA,
   webhook replay/binding, private files/exports and PII suppression.
5. Fault injection: crash before/after provider call, queue-send-before-marker,
   expired worker lease, out-of-order stream events, exhausted retries and DLQ replay.
6. Workload: 500 simultaneous checkout attempts, last-ticket contention, check-ins,
   public-page burst and exports concurrently. Bib/start-list fixtures must also
   cover 1,000 participants, repeated reorder/publish cycles, withdrawals, and
   concurrent organizer edits. Proposed API target: p95 under two seconds
   excluding external provider latency and async export; record cold starts
   separately. Zero financial/inventory invariant violations is mandatory.
7. Operations/cost: quiet-period measurement, event simulation, backup restore,
   recovery drills, alarming and cost accounting including GSIs, transactions,
   retries, backups, logs, media delivery and provider calls.

DynamoDB Local/unit tests validate application logic but do not establish managed
service throttling, IAM, stream behavior or real costs. Use an isolated AWS staging
environment for those checks when deployment is authorized. Preserve valuable v1
test scenarios while replacing SQL-specific mechanics.

## Cost model, not a promised bill

For each use case count items read/written, item sizes, transaction multiplier,
GSI/projection writes, outbox/delivery work and retry allowance. Multiply by expected
traffic and actual chosen-region prices, then add storage/PITR/S3/email/logging.
Do not count one registration as one database write. Example measurement workload:
500 bookings × 30 API requests = 15,000 calls before browsing, retries and check-in;
this is an assumption to replace with observations, not a forecast.

Initial targets remain <$5 quiet and <$10 small-event month with documented
exclusions. Apply table/index throughput limits and API/Lambda concurrency limits
after load tests; tight limits trade availability for cost protection. Budget
notifications are not an absolute bill cap. Retain payment recovery capacity when
disabling optional campaigns/analytics during an incident.

## Migration and retirement

Export to encrypted private staging storage with schema/version/checksum manifests.
Preserve source IDs and provider identifiers. Transform decimals to paise using
explicit rounding/validation; quarantine inconsistencies instead of guessing.
Rebuild indexes/projections and unique sentinels, then reconcile counts by tenant,
event and state, participant/team cardinality, inventory, collected/refunded money,
fees, organizer payable, credits, bills and settlement allocations.

Decide session invalidation explicitly; never import raw session/reset tokens.
Transfer private files with checksums and authorization metadata. Import delivered
email/webhook records as historical/terminal; migration must not resend them.
Retain unresolved payments/refunds and run provider reconciliation before opening
sales. Keep old webhook intake capable of durably forwarding/deduplicating late
events during cutover; changing a URL does not remove in-flight deliveries.

Rehearse a controlled write pause and final delta import. Rollback after new
payments requires reverse reconciliation/replay, not merely pointing DNS at v1.
Require full-parity sign-off and restored-backup verification before retiring
PostgreSQL; retain historical evidence according to the agreed retention policy.

## Remaining implementation decisions

- Per-checkout participant/action limits and oversized group workflow.
- Exact inventory semantics for legacy over-capacity transfers and event closure.
- Full filter/search matrix and projection byte/write budget.
- Financial journal account mapping and settlement/provider funding model.
- Selected region, measured service prices, RPO/RTO and recovery permissions.
- Provider-specific idempotency/retry contracts and email delivery ambiguity policy.

These are explicit design tasks, not reasons to leave any existing feature out of
the final product. Resolve them before implementing the affected workflows.
