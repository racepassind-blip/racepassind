# SportPass architecture and flows

Proposed architecture, not deployed infrastructure. The product stack and the
shared Payments and Notifications stacks are independent Serverless Framework
deployments in the same repository. All current implemented capabilities remain
in scope. See [shared services design](shared-services-design.md) for ownership
and cross-service recovery.

## Complete system

```mermaid
flowchart TB
    Users[Participants • Organizers • Admins] --> CF[CloudFront / HTTPS]
    CF --> Assets[Private S3 origin: React assets and approved public files]
    CF --> Public[Cached sanitized public event / result responses]
    CF --> Gateway[API Gateway HTTP API: stage and route throttling]
    Gateway --> Auth[L1 Identity API: sessions, recovery, MFA]
    Gateway --> API[L2 Application API: validation, role and resource authorization]
    Gateway --> Hooks[L3 Product webhook/status boundary]
    Gateway --> PaymentCommand[Authenticated payment command]
    PaymentCommand --> PaySvc[Payments deployment]
    Provider[Configured payment provider] --> PaySvc
    PaySvc --> PayStore[(Payments table)]
    PaySvc --> PayEvents[Verified payment/refund events]
    PayEvents --> API

    Auth --> Identity[(Identity table)]
    API --> Identity
    API --> Domains[Domain modules]
    Domains --> Booking[Organizations • Events • Categories • Registration • Inventory]
    Domains --> Money[Orders • Cancellation • Refund eligibility • Product ledger]
    Domains --> Sports[Check-in • Bibs • Results • Teams • Tournaments]
    Domains --> Extra[Announcements • Merchandise • Credits • Billing • Privacy]
    Booking --> Core[(Core table)]
    Money --> Core
    Sports --> Core
    Extra --> Core
    Domains --> Ops[(Operations table)]
    Hooks --> Ops
    Hooks --> Core

    Core --> Outbox[Committed outbox intents]
    Outbox --> Stream[DynamoDB Stream: filtered job records]
    Stream --> Dispatch[L4 Outbox dispatcher]
    Dispatch --> FQ[SQS financial queue + DLQ]
    Dispatch --> CQ[SQS communication queue + DLQ]
    Dispatch --> DQ[SQS document/report queue + DLQ]
    Dispatch --> LQ[SQS lifecycle queue + DLQ]
    FQ --> Finance[L5 Financial worker]
    CQ --> Comms[L6 Communication worker]
    DQ --> Docs[L7 Document/report worker]
    LQ --> Life[L8 Lifecycle worker]
    Finance --> PaySvc
    Finance --> Core
    Comms --> NotifyCommand[Notification command]
    NotifyCommand --> NotifySvc[Notifications deployment]
    NotifySvc --> NotifyStore[(Notifications table)]
    NotifySvc --> Mail[Email providers / SES or Resend]
    NotifySvc --> WhatsApp[WhatsApp provider]
    NotifySvc --> Ops
    Docs --> Files[Private S3: PDFs, exports, uploads]
    Docs --> Core
    Life --> Core
    Life --> Ops
    Scheduler[EventBridge Scheduler: expiry / recovery / scheduled work] --> LQ
    Life --> Outbox
    API --> Signed[Authorize short-lived file access]
    Signed --> Files

    Core -.-> IX[OwnerIndex • EventIndex • WorkIndex]
    Ops -.-> OX[DueWorkIndex]
    Runtime[All functions and ingress] -.-> CW[CloudWatch: sanitized logs, metrics, alarms]
    Controls[IAM • Secrets • Encryption • Backups • IaC • Cost alerts] -.-> Runtime
```

Private API responses bypass shared caching. Public caches never decide capacity,
price, permission or payment success. Public API cache misses invoke the API;
static/public projection objects can instead be served directly from S3.
All workers reauthorize applicable resource context and read canonical state;
arrows omit repeated table reads for readability. Document completion creates a
durable email intent rather than sending email through an untracked function call.
Webhook receipt and dispatch intent must be committed durably together (a
cross-table transaction when using Operations + Core) before acknowledging receipt.

## Registration through admission

```mermaid
flowchart TD
    A[Open cached event page] --> B[Choose category / individual or team entry]
    B --> C[Guest or authenticated participant details]
    C --> D[Validate eligibility, required fields, waiver and guardian consent]
    D --> E[Server calculates price and validates event window]
    E --> F{Atomic reservation succeeds?}
    F -->|No capacity| W[Sold out / eligible waitlist]
    F -->|Invalid input| Fix[Explain error and retain safe form state]
    F -->|Yes| G[Order + registration + capacity hold + durable command result]
    G --> H{Checkout type}
    H -->|Free instant| Confirm[Atomic registration confirmation]
    H -->|Free approval| Review[Organizer reviews held entry]
    Review -->|Approve| Confirm
    Review -->|Reject| Release[Release capacity once; notify]
    H -->|Managed payment| Attempt[Persist payment attempt and stable merchant reference]
    Attempt --> PaymentCommand[Send CreatePayment command]
    PaymentCommand --> PaymentService[Payments creates/reconciles provider session]
    PaymentService -->|Ready| SessionReady[Persist session ready]
    PaymentService -->|Permanent provider/config error| SessionFailed[Persist session failed; keep hold and payment pending]
    SessionFailed --> Resume[Owner/guest credential resume with bounded retry]
    Resume --> PaymentCommand
    SessionReady --> Pay[Participant completes hosted payment]
    Pay --> Pending[Show pending; bounded status checks]
    Pay --> Verified[Payments verifies signed webhook or reconciliation]
    Verified --> Valid{Amount, order, account and state valid?}
    Valid -->|Active reservation / success| Confirm
    Valid -->|Mismatch or late success| Exception[Record collected money; review/refund recovery]
    Valid -->|Definitive failure / expiry| Release
    H -->|Direct UPI parity phase| UPI[Submit reference; authorized evidence review]
    UPI -->|Verified| Confirm
    UPI -->|Unresolved| UReview[Pending review; timer alone cannot prove no payment]
    Confirm --> Atomic[Commit financial effects if paid + ticket job intent]
    Atomic --> PDF[Document worker creates private ticket PDF / QR]
    PDF --> Email[Durable email job and delivery tracking]
    Email --> History[Participant history / authorized guest ticket retrieval]
    PDF --> History
    History --> Scan[Organizer QR scan or manual lookup]
    Scan --> Admit{Confirmed, active and not already checked in?}
    Admit -->|Yes| Checkin[Conditional check-in record]
    Admit -->|No| Reject[Duplicate / invalid / cancelled admission response]
```

All payment effects are idempotent. Email failure does not undo registration.
Expiry competes with confirmation using canonical state/version conditions.
Team capacity units and batch transaction budgets follow the transaction design.

## Cancellation and refund

```mermaid
flowchart TD
    Request[Participant request / organizer cancellation / event cancellation] --> Authz[Authorize actor, ownership and applicable policy]
    Authz --> Decision{Decision}
    Decision -->|Denied| Reason[Record decision and explain]
    Decision -->|Accepted| Cancel[Atomic cancellation: revoke admission, release inventory once, audit]
    Cancel --> RefundDue{Refund due?}
    RefundDue -->|No| Notice[Queue cancellation notice]
    RefundDue -->|Yes| Reserve[Conditionally reserve refundable balance at order and line level]
    Reserve --> RF[Persist refund reference and durable refund job]
    RF --> OrganizerReview[Organizer reviews request and amount]
    OrganizerReview -->|Reject| Release[Release refund reservation once; record rejection and notify]
    OrganizerReview -->|Approve / reduce| ManualQueue[Hold approved refund as manual_required]
    ManualQueue --> Dashboard[Admin completes successful refund in Cashfree Dashboard]
    Dashboard --> Evidence[Admin records provider Refund ID]
    Evidence --> PaymentRefund[Send RecordManualRefund to Payments]
    PaymentRefund --> Worker[Payments validates evidence; no provider call]
    Worker --> Outcome{Authoritative outcome}
    Outcome -->|Confirmed| Ledger[Atomic refunded balance + ledger + notification intent]
    Outcome -->|Pending / unknown / unbound| Recon[Keep refund in needs_review; await signed webhook or admin evidence]
    Recon --> Outcome
    Outcome -->|Definitively rejected| Failure[Release refund reservation once; record failure/review]
    Ledger --> Views[Participant, organizer and admin see current refund state]
    Failure --> Views
    Notice --> Views
    EventCancel[Event-wide cancellation] --> Block[Block new sales]
    Block --> Batch[Resumable per-registration cancellation/refund jobs]
    Batch --> Authz
```

Cancellation is not proof of refund completion. Concurrent partial refunds include
in-flight reservations in the maximum refundable balance. The participant can see
requested, approved, rejected, processing, needs-review and refunded states;
organizer approval is required before an admin may execute a Cashfree refund.
Participant and organizer outcome notifications are durable intents, while the
Cashfree webhook or validated provider Refund ID remains the financial authority.
Manual off-platform refunds use a separate evidence/review path and accounting
classification.

## Full product modules and roles

```mermaid
flowchart LR
    P[Participant] --> P1[Discover / register / pay / view tickets]
    P --> P2[Cancellation and refund requests / privacy / announcements]
    O[Organizer] --> O1[Organization / event / category setup]
    O --> O2[Registrations / manual entries / review / exports]
    O --> O3[Check-in / bibs / race results / tournaments]
    O --> O4[Announcements / merchandise / finance]
    A[Admin] --> A1[Organizer verification / access / payment destinations]
    A --> A2[Payment exceptions / refunds / reconciliation]
    A --> A3[Fees / credits / bills / settlements / event recovery]
    A --> A4[Privacy / audit / operational investigation]
    O3 --> Adapter[Versioned SportAdapter capabilities]
    Adapter --> Race[Running/cycling race metrics]
    Adapter --> Games[Racquet tournaments and existing team policies]
    Adapter --> Generic[Generic operational sports; no invented scoring]
```

## Storage and index boundaries

| Store | Canonical content | Initial GSIs |
|---|---|---|
| Identity | Accounts, sessions, reset tokens, membership references | None |
| Core | Organizations, event configuration, inventory, entries, product money, sports, shop, job intent | OwnerIndex, EventIndex, WorkIndex |
| Operations | Webhook inbox, deliveries, audit, privacy and guards | DueWorkIndex |
| Payments | Provider-bound payment intents, receipts, refunds, reconciliation and payment events | OrderIndex, WorkIndex |
| Notifications | Delivery attempts/status, templates, suppression and notification events | Product/tenant delivery indexes as validated |
| S3 | Frontend assets, private media, tickets and generated exports | Not applicable |

Keys partition Core by tenant and aggregate, not all records under one organization
key. GSI lists are eventually consistent; sensitive decisions use canonical items.
Table sharing is not automatic tenant isolation. See `design-validation-plan.md`
for hot-key risks, table extraction criteria and index validation gates.

## Build and launch gates

```mermaid
flowchart LR
    Scope[Full feature/access-pattern inventory] --> Keys[Keys, indexes and transaction budgets]
    Keys --> Slice[Complete registration/payment/ticket/refund flow]
    Slice --> Safety[Concurrency, authorization and failure tests]
    Safety --> Load[500-person simulation and cost measurement]
    Load --> Parity[Remaining multisport/product parity]
    Parity --> Rehearse[Data migration and backup restore rehearsal]
    Rehearse --> Approval[Explicit production cutover approval]
    Approval --> Cutover[Reconciled migration and monitoring]
    Cutover --> Retire[Retire v1 only after parity and recovery sign-off]
```

Current status: product registration and payment-domain scaffolding have local
contract tests. The Payments deployment now includes a Cashfree adapter,
checkout worker, signed webhook consumer and initial SportPass command/result
bridge, guarded automatic-refund path, manual provider-evidence path and the
initial participant cancellation/refund producer with organizer approval. Notifications and identity wiring are
also implemented in separate service definitions. Organizer/event-wide
cancellation, managed AWS verification and security acceptance controls remain
release work; the current identity slice adds the Cognito pool, edge JWT
validation, MFA-claim checks and defense-in-depth claim/membership helpers.

## Cost and reuse toolkit

`toolkit/` is the shared source boundary for provider-neutral cache policies,
safe public ETags, redacted structured logs, bounded retries, cost estimation,
and no-deploy Serverless audits. The first runtime adoption covers public event
list/detail reads. The browser and React Query cache public projections for
bounded freshness, while private participant/organizer/payment/ticket and
mutation calls remain no-store. The cost estimator consumes explicit workload
and regional-rate inputs; it does not claim a hard AWS bill cap. A CloudFront
API distribution remains a gated follow-up until the custom origin and direct
origin behavior are externally verified.
# Shared-service architecture amendment

The approved [shared services design](shared-services-design.md) governs the
three independent deployments: SportPass, Payments and Notifications. It
supersedes earlier single-stack service ownership and platform-wide Lambda/table
counts in this document. Payment provider state and notification delivery state
belong to their respective services; SportPass retains product policy, inventory,
accounting and scoped projections. Cross-service effects use durable commands,
events and reconciliation, never a shared database transaction. This is a
planning amendment; the separate service stacks are not deployed or production-ready yet.

