# Current capabilities → SportPass rebuild priorities

Evidence paths are relative to the repository root. “Present” means represented
in source/specification; delivery depends on configuration and runtime validation.

## Must have / P0

| Capability today | Proposed launch scope | Current evidence |
|---|---|---|
| Participant, organizer and admin access; password recovery; sessions; admin MFA | Secure access, recovery, privileged MFA, organization ownership checks | `backend/app/api/v1/auth.py`, `backend/tests/test_authorization_boundaries.py` |
| Organization onboarding, applications, verification and payment-method review | Admin-assisted organizer onboarding and approved payment destination; defer elaborate self-service workflow | `backend/app/api/v1/organizer.py`, `backend/tests/test_organizer_verification_security.py` |
| Event creation/editing, schedules, banners, publication, registration windows, archive/recovery | Create, edit, publish, close, archive; clear dates/location/rules/contact | `backend/app/api/v1/events.py`, `backend/tests/test_multiday_events.py` |
| Public discovery, event details and availability | Event list and shareable mobile event page with authoritative availability | `frontend/src/App.tsx`, `backend/app/api/v1/public_events.py` |
| Categories, tickets, pricing, event/category capacity, eligibility and configurable participant fields | Individual tickets, exact server prices, capacity, required fields, age/gender eligibility where configured | `backend/app/services/registration_service.py`, `backend/app/services/registration_config_service.py`, `backend/tests/test_registration_guards.py` |
| Waivers and minor/guardian consent | Required consent and recorded agreement; cannot be bypassed through manual registration | `backend/tests/test_event_waiver.py`, `backend/tests/test_child_guardian_consent.py` |
| Guest/authenticated checkout, batch/team entries, resume and claim | Individual guest/account checkout, safe resume and ownership-based retrieval; group/team additions deferred | `backend/app/api/v1/registrations.py`, `backend/tests/test_checkout_resume.py`, `backend/tests/test_registration_claims.py` |
| Free registration, Direct UPI review and optional Cashfree checkout | Free registration plus Cashfree managed payments, subject to account readiness; Direct UPI deferred | `backend/app/api/v1/cashfree.py`, `backend/app/api/v1/registrations.py`, `backend/tests/test_checkout_payments.py` |
| Webhook verification, payment review, recovery, expiry and reconciliation | Durable payment lifecycle, duplicate protection, reconciliation and late-payment exception queue | `backend/app/api/v1/cashfree.py`, `backend/tests/test_cashfree_integration.py`, `backend/tests/test_cashfree_recovery_backoff.py` |
| Confirmation view, signed ticket access, QR/PDF tickets and ticket bundles | Confirmation, secure individual ticket/PDF retrieval and QR; bundles deferred | `backend/app/api/v1/registrations.py`, `backend/app/services/ticket_pdf_service.py`, `backend/tests/test_ticket_service.py` |
| Confirmation email, delivery records, resend and failed-email retry | Durable ticket-email job, delivery status, retry and organizer resend | `backend/app/api/v1/organizer.py`, `backend/app/services/email_service.py`, `backend/app/services/resend_service.py` |
| Participant registration history | View own upcoming/past registrations, payment/refund state and ticket | `frontend/src/pages/ParticipantRegistrations.tsx`, `backend/app/api/v1/registrations.py` |
| Organizer registration list, filters, CSV, manual registration and cancellation | Search/filter/paginate, details, secure export, audited manual entry/cancel and email resend | `backend/app/api/v1/organizer.py`, `backend/tests/test_organizer_registration_management.py` |
| Refund requests, organizer review, manual/provider refunds and history | Authorized refund/reconciliation workflow with exact amounts and audit; complex policy UI can follow | `backend/app/api/v1/refunds.py`, `backend/tests/test_refund_linkage.py`, `backend/tests/test_cashfree_refund_postgres.py` |
| Finance views, ledger, fees, settlements | Immutable monetary snapshots, payment/refund ledger, basic reconciliation/export; settlement tracking required if platform collects for organizers | `backend/app/services/cashfree_ledger_service.py`, `backend/app/services/organizer_settlement_service.py`, `backend/app/api/v1/events.py` |
| QR/manual check-in, duplicate handling | Basic confirmed-ticket check-in, attendee search and duplicate warning | Existing implementation: `backend/app/api/v1/checkins.py`; rebuild slice: `sportpass/backend/api/checkin.py`, `sportpass/backend/persistence/checkin_service.py`, `sportpass/tests/test_checkin_service.py` |
| Privacy requests, account export/deletion, audit and private storage | Supported privacy request handling, retention rules, safe erasure, audit, private files and short-lived access | `backend/app/api/v1/privacy.py`, `backend/app/api/v1/auth.py`, `backend/app/services/storage_service.py`, `backend/tests/test_privacy_workflow.py` |

## Good to have / P1

| Capability today | Rebuild scope / reason to defer | Current evidence |
|---|---|---|
| Announcements: drafts, publish, schedule, pin, target recipients, public page | After launch; mandatory ticket/payment emails remain P0 | `backend/app/api/v1/announcements.py`, `backend/tests/test_announcements.py` |
| Bulk event email and Web Push | Later communication tools; basic emergency contact/export remains available at launch | `backend/app/api/v1/organizer.py`, `backend/app/api/v1/push_notifications.py`, `backend/tests/test_broadcast_email_safety.py` |
| Bib/player-number allocation, batch/manual edit, publish and history | Good to have as requested; use controlled exported roster for initial manual bib assignment | `backend/app/api/v1/allocations.py`, `backend/tests/test_allocation_uniqueness.py` |
| Running/cycling race results, publication, pace/speed | Good to have; event can use external/manual timing initially | `backend/app/api/v1/race_results.py`, `backend/app/services/race_result_service.py` |
| Persisted waitlist, FIFO offers, expiry, invitation email and fee waivers | Add after inventory/payment lifecycle is proven | `backend/app/services/waitlist_service.py`, `backend/app/api/v1/organizer.py`, `backend/tests/test_waitlist.py` |
| Free-event approval/rejection mode and pending/approved emails | Optional registration mode; promote if initial event needs approval | `backend/tests/test_free_approval_flow.py`, `backend/migrations/versions/0104_registration_approval.py` |
| Multi-person/batch checkout and PDF bundles | Bounded V2 batch checkout (up to 15 individual entries) with one atomic payment order and per-entry tickets; combined PDF bundle remains follow-up work | `sportpass/backend/persistence/registration_transaction.py`, `sportpass/backend/integration/payment_event_consumer.py`, `sportpass/frontend/src/pages/Checkout.tsx` |
| Add-ons, discount codes, fulfilment fields and exports | Promote only if the launch event sells extras; otherwise keep checkout simple | `backend/app/services/pricing_service.py`, `backend/tests/test_addon_config.py`, `backend/app/api/v1/organizer.py` |
| Category transfer | Requires atomic inventory/price handling; support later | `backend/app/api/v1/organizer.py`, `backend/tests/test_registration_guards.py` |
| Direct UPI QR/reference review | Separate manual collection lifecycle; do not equate a submitted reference with payment | `backend/app/api/v1/registrations.py`, `backend/app/services/payment_service.py` |
| Checkpoints, pickup points, check-in matrices and timelines | Basic check-in is P0; multi-station operations can follow | `backend/app/api/v1/organizer.py`, `backend/tests/test_pickup_point_summary.py` |
| WhatsApp support links and ticket document sending | Optional channel with opt-in/template/provider constraints; email remains launch channel | `backend/app/api/v1/whatsapp.py`, `backend/tests/test_whatsapp_tracking.py` |
| Self-service organizer applications and verification tooling | Replace assisted onboarding when organizer volume warrants it | `backend/app/api/v1/auth.py`, `backend/app/api/v1/organizer.py` |

## Later / P2

| Capability today | Why outside the initial rebuild | Current evidence |
|---|---|---|
| Teams, courts, rounds, brackets, match scoring, approval and standings | Separate tournament product, not needed for initial individual race registration | `backend/app/api/v1/matches.py`, `backend/app/api/v1/tournament_rounds.py`, `backend/app/api/v1/courts.py`, `backend/tests/test_match_advancement.py` |
| Merchandise storefront, variants, stock, orders, payments and settlements | Separate commerce lifecycle; not event ticket inventory | `backend/app/api/v1/products.py`, `backend/tests/test_product_sales_e2e.py` |
| Credits, top-ups, pricing plans, founding discounts, bills and payable adjustments | Preserve any existing obligations on migration; defer complex commercial automation | `backend/app/services/credit_service.py`, `backend/app/api/v1/admin_bills.py`, `backend/tests/test_admin_fee_configuration.py` |
| AI content assistance and diagnostics | Optional authoring convenience | `backend/app/services/ai_rewrite_service.py`, `backend/app/api/v1/events.py` |
| Advanced admin traffic dashboards, edge feeds and WhatsApp usage dashboards | Basic alarms/audit are P0; custom analytics UI can follow | `frontend/src/pages/AdminObservability.tsx`, `backend/tests/test_observability_investigation.py`, `backend/app/api/v1/admin_whatsapp.py` |

## Sport coverage today

The current creation selector includes running, cycling, badminton, table tennis,
triathlon/duathlon, open-water/mass swimming, trekking, motorcycle events,
obstacle-course races, walkathons/charity walks, cricket and other.
Tennis/squash retain existing tournament compatibility; hiking aliases trekking.
These labels do not imply equal functionality: running/cycling have race results;
racquet sports have tournament tools; cricket setup exists without dedicated
cricket scoring; several other labels use generic registration behavior.
Evidence: `backend/app/sports/` and the canonical architecture specification.

P0 should support generic individual event registration and running categories.
Additional sport labels can reuse generic registration only when their required
fields/consents are supported; do not advertise unbuilt sport scoring.

## Excluded from the core inventory

`/workflows` and FFS screens are session-storage-backed prototypes, not durable
production registration workflows. Federation/association coming-soon screens
are placeholders. Do not count these as implemented backend product capabilities.
Evidence: `frontend/src/App.tsx`, `frontend/src/lib/workflowDemoStore.ts` and the
canonical product boundary.
