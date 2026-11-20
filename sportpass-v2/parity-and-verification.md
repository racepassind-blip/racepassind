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
   public-page burst and exports concurrently. Proposed API target: p95 under two
   seconds excluding external provider latency and async export; record cold starts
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

Rehearse a controlled write pause and final delta import. Rollback after new v2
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
