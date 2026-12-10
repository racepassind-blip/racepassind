from __future__ import annotations

import datetime as dt
import re
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.api.deps import require_csrf, require_roles
from app.api.v1.admin_bills import router as bills_router
from app.services.admin_dashboard_service import get_admin_dashboard
from app.api.v1.admin_whatsapp import router as whatsapp_router
from app.services.admin_organizers_service import get_admin_organizers_overview
from app.services.audit_service import audit_history, record_audit
from app.services.observability_service import get_observability_snapshot
from app.services.credit_service import CreditValidationError, add_credits, approve_topup, credit_event_discount, event_settlement_summary, get_balance, get_credit_payment_settings, reject_topup, update_credit_payment_settings
from app.services.auth_service import hash_password, normalize_email, normalize_phone, public_user, utc_now, validate_required_phone
from app.services.communication_service import (
    get_communication_settings,
    send_test_email,
    update_email_settings,
)
from app.services.ai_load_test import snapshot as ai_load_test_snapshot, start as start_ai_load_test
from scripts.test_ai_connection import DiagnosticError, load_config, run_diagnostic
from app.services.email_service import get_email_limit_status, retry_pending_emails, send_email, EMAIL_HARD_LIMIT, EMAIL_WARNING_LIMIT, EMAIL_RETRY_ENABLED
from app.services.organization_fee_service import (
    OrganizationFeeValidationError,
    OrganizationNotFoundError,
    serialize_organization_fee,
    update_organization_fee_settings,
)
from app.services.organizer_settlement_service import (
    SettlementValidationError,
    create_adjustment,
    create_settlement,
    list_settlements,
    serialize_settlement,
    settlement_summary,
    update_pending_settlement,
)
from app.services.payment_reconciliation_service import payment_reconciliation, reconciliation_csv
from app.infrastructure.storage.factory import get_storage_service
from app.services.platform_fee_service import (
    PlatformFeeValidationError,
    get_effective_pricing,
    get_config as get_platform_fee_config,
    update_config as update_platform_fee_config,
    update_organizer_pricing,
)
from db import get_db
from app.services.event_archive_service import restore_event_record
from models import CreditTopupRequest, CreditTransaction, Event, OrganizerApplication, Organization, OrganizationMember, OrganizationPaymentDestination, OrganizationVerificationSubmission, ProductListing, Registration, User

router = APIRouter()

router.include_router(bills_router)
router.include_router(whatsapp_router)


@router.get("/transactions")
def admin_transactions(
    search: str = Query(default="", max_length=120),
    organization_id: UUID | None = None, event_id: UUID | None = None,
    date_from: dt.date | None = None, date_to: dt.date | None = None,
    method: Literal["all", "cashfree", "direct_upi", "offline", "free"] = "all",
    kind: Literal["all", "registration", "merchandise"] = "all",
    status: str = Query(default="all", max_length=40),
    page: int = Query(default=1, ge=1), page_size: int = Query(default=25, ge=1, le=100),
    _: User = Depends(require_roles("admin")), db: Session = Depends(get_db),
) -> dict:
    if date_from and date_to and date_from > date_to or date_to == dt.date.max:
        raise HTTPException(status_code=422, detail="Choose a valid date range")
    from app.services.admin_transactions import transactions
    return transactions(db, search=search, organization_id=organization_id, event_id=event_id,
        date_from=date_from, date_to=date_to, method=method, kind=kind, status=status, page=page, page_size=page_size)


@router.get("/transactions/options")
def admin_transaction_options(_: User = Depends(require_roles("admin")), db: Session = Depends(get_db)) -> dict:
    return {
        "organizers": [dict(row) for row in db.execute(select(Organization.id, Organization.name).order_by(Organization.name)).mappings()],
        "events": [dict(row) for row in db.execute(select(Event.id, Event.name, Event.organization_id).order_by(Event.name)).mappings()],
    }


@router.get("/transactions/{kind}/{transaction_id}")
def admin_transaction_detail(kind: Literal["registration", "merchandise"], transaction_id: UUID,
    _: User = Depends(require_roles("admin")), db: Session = Depends(get_db)) -> dict:
    from models import CheckoutPayment, CheckoutReceipt, Payment, ProductOrder, Refund
    history = []
    if kind == "registration":
        item = db.get(Registration, transaction_id)
        if item is None:
            raise HTTPException(404, "Registration not found")
        payment = db.scalar(select(Payment).where(Payment.registration_id == item.id))
        checkout = db.scalar(select(CheckoutPayment).where(CheckoutPayment.event_order_id == payment.order_id)) if payment else None
        if payment:
            for when, label in ((payment.submitted_at, "Payment reference submitted"), (payment.reviewed_at, f"Payment review: {payment.status}")):
                if when:
                    history.append({"date": when, "label": label, "reference": payment.utr_reference or payment.transaction_id, "note": payment.decision_reason})
        for refund in db.scalars(select(Refund).where(Refund.registration_id == item.id)).all():
            history.append({"date": refund.refunded_at or refund.requested_at, "label": f"Refund: {refund.status}", "reference": refund.provider_refund_id, "note": None})
    else:
        item = db.get(ProductOrder, transaction_id)
        if item is None:
            raise HTTPException(404, "Order not found")
        checkout = db.scalar(select(CheckoutPayment).where(CheckoutPayment.product_order_id == item.id))
        for refund in db.scalars(select(Refund).where(Refund.product_order_id == item.id)).all():
            history.append({"date": refund.refunded_at or refund.requested_at, "label": f"Refund: {refund.status}", "reference": refund.provider_refund_id, "note": None})
    if checkout:
        for entry in audit_history(db, resource_type="checkout_payment", resource_id=checkout.id):
            history.append({"date": entry["createdAt"], "label": entry["action"], "reference": None, "note": entry.get("details")})
        for receipt in db.scalars(select(CheckoutReceipt).where(CheckoutReceipt.checkout_payment_id == checkout.id)).all():
            history.append({"date": receipt.created_at, "label": f"Payment receipt: {receipt.disposition}", "reference": receipt.payment_id, "note": None})
    if kind == "merchandise":
        for entry in audit_history(db, resource_type="product_listing", resource_id=item.listing_id):
            history.append({"date": entry["createdAt"], "label": entry["action"], "reference": None,
                            "note": {**entry.get("details", {}), "actor": entry["actor"]}})
        for entry in audit_history(db, resource_type="product_order", resource_id=item.id):
            history.append({"date": entry["createdAt"], "label": entry["action"], "reference": None,
                            "note": {**entry.get("details", {}), "actor": entry["actor"]}})
        for refund in db.scalars(select(Refund).where(Refund.product_order_id == item.id)).all():
            for entry in audit_history(db, resource_type="refund", resource_id=refund.id):
                history.append({"date": entry["createdAt"], "label": entry["action"], "reference": refund.provider_refund_id, "note": entry.get("details")})
    history.sort(key=lambda row: str(row["date"]))
    return {"history": history}


def cashfree_ledger_filters(
    event_id: UUID | None = None,
    date_from: dt.date | None = None,
    date_to: dt.date | None = None,
    status: Literal["all", "successful", "awaiting", "needs_review", "refund_in_progress", "refunded", "partially_refunded", "expired", "failed", "cancelled", "not_required"] = "all",
    environment: Literal["production", "sandbox", "all"] = "production",
    search: str = Query(default="", max_length=120),
) -> dict:
    if date_from and date_to and date_from > date_to:
        raise HTTPException(status_code=422, detail="Start date must be on or before end date")
    if date_to == dt.date.max:
        raise HTTPException(status_code=422, detail="End date is outside the supported range")
    return dict(event_id=event_id, date_from=date_from, date_to=date_to, status=status, environment=environment, search=search)


@router.get("/cashfree-ledger/events")
def cashfree_ledger_events(_: User = Depends(require_roles("admin")), db: Session = Depends(get_db)) -> dict:
    from models import CheckoutPayment, Payment
    rows = db.execute(select(Event.id, Event.name, Organization.name.label("organizer"))
        .join(Organization, Organization.id == Event.organization_id)
        .where(select(Registration.id).join(Payment, Payment.registration_id == Registration.id)
            .join(CheckoutPayment, CheckoutPayment.event_order_id == Payment.order_id)
            .where(Registration.event_id == Event.id, CheckoutPayment.mode.in_(("CASHFREE_PLATFORM", "CASHFREE_SPLIT"))).exists())
        .order_by(Event.name, Event.id)).mappings().all()
    return {"items": [dict(row) for row in rows]}


@router.get("/cashfree-ledger")
def admin_cashfree_ledger(filters: dict = Depends(cashfree_ledger_filters),
    page: int = Query(default=1, ge=1), page_size: int = Query(default=25, ge=1, le=100),
    _: User = Depends(require_roles("admin")), db: Session = Depends(get_db)) -> dict:
    from app.services.cashfree_ledger_service import cashfree_ledger
    return cashfree_ledger(db, page=page, page_size=page_size, **filters)


@router.get("/cashfree-ledger/export")
def export_cashfree_ledger(filters: dict = Depends(cashfree_ledger_filters),
    _: User = Depends(require_roles("admin")), db: Session = Depends(get_db)) -> Response:
    from app.services.cashfree_ledger_service import cashfree_ledger_csv
    return Response("".join(cashfree_ledger_csv(db, **filters)), media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="cashfree-registration-ledger.csv"', "Cache-Control": "no-store"})


@router.get("/payment-reconciliation")
def get_payment_reconciliation(
    search: str = Query(default="", max_length=120),
    payment_status: str = Query(default="all", alias="status", max_length=40),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    _: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> dict:
    return payment_reconciliation(db, search=search, status=payment_status, page=page, page_size=page_size)


@router.get("/payment-reconciliation/export")
def export_payment_reconciliation(
    search: str = Query(default="", max_length=120),
    payment_status: str = Query(default="all", alias="status", max_length=40),
    _: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> Response:
    report = payment_reconciliation(db, search=search, status=payment_status, page=1, page_size=100_000)
    return Response(
        reconciliation_csv(report["items"]), media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="sportpass-payment-reconciliation.csv"'},
    )

class CreditAdjustmentIn(BaseModel):
    organization_id: UUID
    amount_paise: StrictInt = Field(gt=0)
    reason: str = Field(min_length=3, max_length=1000)

class CreditRejectIn(BaseModel):
    rejection_reason: str = Field(min_length=3, max_length=1000)

class CreditSubtractionIn(CreditAdjustmentIn):
    idempotency_key: UUID


@router.post("/credits/subtract")
def subtract_credits_endpoint(payload: CreditSubtractionIn, admin: User = Depends(require_roles("admin")), _: None = Depends(require_csrf), db: Session = Depends(get_db)) -> dict:
    from app.services.credit_service import subtract_admin_credits
    try:
        row = subtract_admin_credits(db, organization_id=payload.organization_id,
            amount_paise=payload.amount_paise, reason=payload.reason, created_by=admin.id,
            request_id=payload.idempotency_key)
        db.commit()
        return {"transactionId": str(row.id), "balanceAfterPaise": row.balance_after_paise}
    except CreditValidationError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc

class CreditPaymentSettingsIn(BaseModel):
    method: Literal["UPI"] = "UPI"
    upi_id: str = Field(min_length=3, max_length=255)
    payee_name: str = Field(default="SportPass India", min_length=2, max_length=160)

class OrganizerPricingIn(BaseModel):
    mode: Literal["DEFAULT", "CUSTOM_PERCENTAGE", "FIXED_PER_PARTICIPANT"]
    percentage_basis_points: StrictInt | None = Field(default=None, ge=0, le=10_000)
    minimum_fee_paise: StrictInt | None = Field(default=None, ge=0)
    maximum_fee_paise: StrictInt | None = Field(default=None, ge=0)
    fixed_fee_paise: StrictInt | None = Field(default=None, ge=0)

class CreditReasonIn(BaseModel):
    reason: str = Field(min_length=3, max_length=1000)
    amount_paise: StrictInt = Field(gt=0)
    idempotency_key: UUID


class OrganizerSettlementIn(BaseModel):
    amount_paise: StrictInt = Field(gt=0)
    method: Literal["BANK_TRANSFER", "UPI", "OTHER"]
    reference_number: str | None = Field(default=None, max_length=160)
    settlement_date: dt.date
    status: Literal["PENDING", "PAID"] = "PAID"
    notes: str | None = Field(default=None, max_length=2000)
    idempotency_key: str = Field(min_length=8, max_length=120)


class OrganizerSettlementUpdateIn(BaseModel):
    event_id: UUID
    expected_version: StrictInt = Field(ge=1)
    amount_paise: StrictInt = Field(gt=0)
    method: Literal["BANK_TRANSFER", "UPI", "OTHER"]
    reference_number: str | None = Field(default=None, max_length=160)
    settlement_date: dt.date
    status: Literal["PENDING", "PAID", "FAILED", "CANCELLED"]
    notes: str | None = Field(default=None, max_length=2000)


class OrganizerPayableAdjustmentIn(BaseModel):
    idempotency_key: str = Field(min_length=8, max_length=120)
    settlement_id: UUID | None = None
    amount_paise: StrictInt
    reason: str = Field(min_length=3, max_length=2000)


@router.get("/settlement-events")
def settlement_events(search: str = Query(default="", max_length=120), page: int = Query(default=1, ge=1),
                      organization_id: UUID | None = None, event_id: UUID | None = None,
                      managed_only: bool = False,
                      _: User = Depends(require_roles("admin")), db: Session = Depends(get_db)) -> dict:
    query = select(Event).join(Organization).where(
        Event.name.ilike(f"%{search}%") | Organization.name.ilike(f"%{search}%"))
    if organization_id:
        query = query.where(Event.organization_id == organization_id)
    if event_id:
        query = query.where(Event.id == event_id)
    if managed_only:
        query = query.where(Event.payment_collection_method == "CASHFREE_MANAGED")
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    events = db.scalars(query.order_by(Event.created_at.desc(), Event.id).offset((page - 1) * 20).limit(20)).all()
    summaries = {e.id: settlement_summary(db, event_id=e.id) for e in sorted(events, key=lambda e: str(e.id))}
    return {"items": [summaries[e.id] for e in events], "total": total, "page": page}


@router.get("/events/{event_id}/settlement-adjustments")
def adjustment_history(event_id: UUID, _: User = Depends(require_roles("admin")), db: Session = Depends(get_db)) -> dict:
    from models import OrganizerPayableAdjustment
    rows = db.scalars(select(OrganizerPayableAdjustment).where(OrganizerPayableAdjustment.event_id == event_id)
                      .order_by(OrganizerPayableAdjustment.created_at.desc())).all()
    names = {u.id: u.name for u in db.scalars(select(User).where(User.id.in_({r.created_by for r in rows}))).all()}
    return {"items": [{"id": str(r.id), "amountPaise": r.amount_paise, "reason": r.reason,
        "kind": r.kind, "settlementId": str(r.settlement_id) if r.settlement_id else None,
        "createdAt": r.created_at.isoformat(), "createdBy": str(r.created_by), "createdByName": names.get(r.created_by)} for r in rows]}


@router.get("/events/{event_id}/settlement-collections")
def collection_history(event_id: UUID, page: int = Query(default=1, ge=1),
                       _: User = Depends(require_roles("admin")), db: Session = Depends(get_db)) -> dict:
    from models import ManagedRegistrationCollection, CheckoutReceipt
    query = select(ManagedRegistrationCollection, CheckoutReceipt.payment_id).join(
        CheckoutReceipt, CheckoutReceipt.id == ManagedRegistrationCollection.receipt_id).where(
        ManagedRegistrationCollection.event_id == event_id)
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.execute(query.order_by(ManagedRegistrationCollection.created_at.desc(), ManagedRegistrationCollection.id)
                      .offset((page - 1) * 50).limit(50)).all()
    return {"total": total, "page": page, "items": [{"id": str(c.id), "registrationId": str(c.registration_id),
        "providerPaymentId": provider_id, "totalPaidPaise": c.total_paid_paise, "platformFeePaise": c.platform_fee_paise,
        "organizerPayablePaise": c.organizer_payable_paise, "createdAt": c.created_at.isoformat()} for c, provider_id in rows]}


@router.get("/dashboard")
def admin_dashboard(
    _: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> dict:
    return get_admin_dashboard(db)


@router.get("/observability")
def admin_observability(
    period: Literal["24h", "7d", "30d"] = Query(default="24h"),
    _: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> dict:
    return get_observability_snapshot(db, period=period)


@router.get("/observability/health")
def admin_security_health(_: User = Depends(require_roles("admin")), db: Session = Depends(get_db)) -> dict:
    from app.services.observability_investigation import security_health
    return security_health(db)


@router.get("/observability/events")
def admin_security_events(
    period: Literal["24h", "7d", "30d"] = Query(default="24h"),
    path: str = Query(default="", max_length=240),
    source: str = Query(default="", max_length=80),
    signal: Literal["", "suspicious_probe", "auth_failure", "access_denied", "rate_limited"] = Query(default=""),
    status: int | None = Query(default=None, ge=100, le=599),
    request_id: UUID | None = Query(default=None),
    before: str | None = Query(default=None, max_length=40),
    offset: int = Query(default=0, ge=0, le=10000),
    limit: int = Query(default=50, ge=1, le=100),
    _: User = Depends(require_roles("admin")), db: Session = Depends(get_db),
) -> dict:
    import datetime as dt
    from app.services.observability_investigation import event_history
    boundary = None
    if before:
        try:
            boundary = dt.datetime.fromisoformat(before.replace("Z", "+00:00"))
            if boundary.tzinfo is None:
                raise ValueError()
        except ValueError:
            raise HTTPException(status_code=422, detail="before must be an ISO timestamp with timezone")
    return event_history(db, period=period, path=path, source=source, signal=signal,
                         status=status, request_id=request_id, before=boundary, offset=offset, limit=limit)


@router.get("/observability/edge")
def admin_edge_observability(_: User = Depends(require_roles("admin"))) -> dict:
    from app.services.edge_security import edge_snapshot
    return edge_snapshot()


@router.get("/events/{event_id}/settlement-summary")
def get_event_settlement_summary(event_id: UUID, _: User = Depends(require_roles("admin")), db: Session = Depends(get_db)) -> dict:
    try:
        return settlement_summary(db, event_id=event_id)
    except SettlementValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/events/{event_id}/settlements")
def get_event_settlements(event_id: UUID, _: User = Depends(require_roles("admin")), db: Session = Depends(get_db)) -> dict:
    try:
        return {"items": list_settlements(db, event_id=event_id)}
    except SettlementValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/events/{event_id}/settlements", status_code=status.HTTP_201_CREATED)
def post_event_settlement(event_id: UUID, payload: OrganizerSettlementIn, admin: User = Depends(require_roles("admin")),
                          _: None = Depends(require_csrf), db: Session = Depends(get_db)) -> dict:
    try:
        row = create_settlement(db, event_id=event_id, actor_user_id=admin.id, **payload.model_dump())
        db.commit()
        db.refresh(row)
        return serialize_settlement(row)
    except SettlementValidationError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Transfer reference or request already exists. Reload the ledger.") from exc


@router.patch("/settlements/{settlement_id}")
def patch_event_settlement(settlement_id: UUID, payload: OrganizerSettlementUpdateIn, admin: User = Depends(require_roles("admin")),
                           _: None = Depends(require_csrf), db: Session = Depends(get_db)) -> dict:
    try:
        row = update_pending_settlement(db, settlement_id=settlement_id, actor_user_id=admin.id, **payload.model_dump())
        db.commit()
        db.refresh(row)
        return serialize_settlement(row)
    except SettlementValidationError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Transfer reference already exists. Reload the ledger.") from exc


@router.post("/events/{event_id}/settlement-adjustments", status_code=status.HTTP_201_CREATED)
def post_event_settlement_adjustment(event_id: UUID, payload: OrganizerPayableAdjustmentIn,
                                     admin: User = Depends(require_roles("admin")), _: None = Depends(require_csrf),
                                     db: Session = Depends(get_db)) -> dict:
    try:
        row = create_adjustment(db, event_id=event_id, actor_user_id=admin.id, **payload.model_dump())
        db.commit()
        return {"id": str(row.id), "amountPaise": row.amount_paise, "reason": row.reason}
    except SettlementValidationError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _serialize_admin_event(event: Event) -> dict:
    return {
        "id": str(event.id),
        "name": event.name,
        "organization": {
            "id": str(event.organization.id),
            "name": event.organization.name,
        },
        "eventDate": event.date,
        "eventEndDate": event.end_date.date().isoformat() if event.end_date else None,
        "status": event.status,
        "registrationStatus": event.registration_status,
        "archivedAt": event.archived_at.isoformat() if event.archived_at else None,
        "isArchived": event.archived_at is not None,
        "participantCount": event.participants,
        "startingPricePaise": min((ticket.price for ticket in event.tickets), default=0),
        "featuresUnlocked": event.features_unlocked,
    }


@router.get("/events")
def list_admin_events(
    archived: bool | None = Query(default=True),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    _: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> dict:
    filters = []
    if archived is True:
        filters.append(Event.archived_at.is_not(None))
    elif archived is False:
        filters.append(Event.archived_at.is_(None))
    query = (
        select(Event)
        .options(selectinload(Event.organization))
        .where(*filters)
        .order_by(Event.archived_at.desc().nullslast(), Event.created_at.desc(), Event.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    total = int(db.scalar(select(func.count()).select_from(Event).where(*filters)) or 0)
    summary = db.execute(
        select(
            func.coalesce(func.sum(Event.participants), 0),
            func.count(func.distinct(Event.organization_id)),
            func.count(Event.id).filter(Event.features_unlocked.is_(True)),
        ).where(*filters)
    ).one()
    return {
        "items": [_serialize_admin_event(event) for event in db.scalars(query).all()],
        "page": page,
        "pageSize": page_size,
        "total": total,
        "summary": {
            "participants": int(summary[0] or 0),
            "organizations": int(summary[1] or 0),
            "featuresUnlocked": int(summary[2] or 0),
        },
    }


@router.get("/organizations/{organization_id}/events")
def list_organization_events(
    organization_id: UUID,
    archived: bool | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
    _: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> dict:
    """Return an admin's complete event view for one organization."""
    organization = db.get(Organization, organization_id)
    if organization is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Organization not found")
    filters = [Event.organization_id == organization_id]
    if archived is True:
        filters.append(Event.archived_at.is_not(None))
    elif archived is False:
        filters.append(Event.archived_at.is_(None))
    base_query = select(Event).where(*filters)
    total = int(db.scalar(select(func.count()).select_from(base_query.subquery())) or 0)
    summary = db.execute(select(
        func.count(Event.id),
        func.coalesce(func.sum(Event.participants), 0),
        func.count(Event.id).filter(Event.registration_status == "open"),
        func.count(Event.id).filter(Event.archived_at.is_not(None)),
    ).where(Event.organization_id == organization_id)).one()
    events = db.scalars(base_query.order_by(Event.created_at.desc(), Event.id.desc()).offset((page - 1) * page_size).limit(page_size)).all()
    return {
        "organization": {"id": str(organization.id), "name": organization.name, "status": organization.status},
        "items": [_serialize_admin_event(event) for event in events],
        "page": page,
        "pageSize": page_size,
        "total": total,
        "summary": {"events": int(summary[0] or 0), "participants": int(summary[1] or 0), "openEvents": int(summary[2] or 0), "archivedEvents": int(summary[3] or 0)},
    }


@router.post("/events/{event_id}/restore")
def restore_admin_event(
    event_id: UUID,
    admin: User = Depends(require_roles("admin")),
    _: None = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict:
    event = db.get(Event, event_id)
    if event is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found")
    if event.archived_at is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Event is not archived")

    restore_event_record(db, event, admin.id)
    db.commit()
    return {
        "id": str(event.id),
        "status": event.status,
        "archivedAt": None,
        "isArchived": False,
    }


class EventFeatureOverrideIn(BaseModel):
    features_unlocked: bool


@router.post("/events/{event_id}/feature-override")
def set_event_feature_override(
    event_id: UUID,
    payload: EventFeatureOverrideIn,
    admin: User = Depends(require_roles("admin")),
    _: None = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict:
    """Admin exception allowing a free event to send organizer announcement emails."""
    event = db.get(Event, event_id)
    if event is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found")
    previous = event.features_unlocked
    if previous != payload.features_unlocked:
        event.features_unlocked = payload.features_unlocked
        record_audit(
            db,
            actor_user_id=admin.id,
            action="event_features_unlocked" if payload.features_unlocked else "event_features_locked",
            resource_type="event",
            resource_id=event.id,
            metadata={"previous": previous, "featuresUnlocked": payload.features_unlocked},
        )
        db.commit()
    return {"id": str(event.id), "featuresUnlocked": event.features_unlocked}


class OrganizerCreateIn(BaseModel):
    organization_name: str = Field(min_length=2, max_length=160)
    name: str = Field(min_length=2, max_length=120)
    email: str = Field(min_length=3, max_length=320)
    # Organizer onboarding requires a contact phone number.
    phone: str = Field(min_length=1, max_length=32)
    temporary_password: str = Field(min_length=8, max_length=256)

    @field_validator("phone")
    @classmethod
    def _require_phone(cls, value: str) -> str:
        return validate_required_phone(value)


class FeeSettingsIn(BaseModel):
    fee_type: Literal["none", "fixed_per_registration", "percentage"]
    fee_value_paise: StrictInt = Field(default=0, ge=0)
    fee_percentage_basis_points: StrictInt = Field(default=0, ge=0, le=10_000)


@router.post("/organizers", status_code=status.HTTP_201_CREATED)
def create_organizer(
    payload: OrganizerCreateIn,
    response: Response,
    admin: User = Depends(require_roles("admin")),
    _: None = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict:
    email = normalize_email(payload.email)
    if db.scalar(select(User).where(User.normalized_email == email)) is not None:
        raise HTTPException(status_code=409, detail="An account with that email already exists")

    organizer = User(
        name=payload.name.strip(),
        email=email,
        normalized_email=email,
        phone=payload.phone.strip() if payload.phone else None,
        normalized_phone=normalize_phone(payload.phone),
        password_hash=hash_password(payload.temporary_password),
        role="organizer",
        is_active=True,
    )
    organization = Organization(
        name=payload.organization_name.strip(),
        created_by=admin.id,
        status="active",
        fee_type="none",
        fee_value_paise=0,
        fee_percentage_basis_points=0,
    )
    db.add_all([organizer, organization])
    try:
        db.flush()
        db.add(OrganizationMember(organization_id=organization.id, user_id=organizer.id, member_role="organizer"))
        record_audit(
            db,
            actor_user_id=admin.id,
            action="organizer_created",
            resource_type="organization",
            resource_id=organization.id,
            metadata={"organization_status": organization.status},
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Organizer could not be created") from exc

    return {
        "organizer": public_user(organizer),
        "organization": {"id": str(organization.id), "name": organization.name, "status": organization.status},
    }


class OrganizerApplicationDecisionIn(BaseModel):
    reason: str | None = Field(default=None, max_length=2000)


def _serialize_organizer_application(application: OrganizerApplication) -> dict:
    return {
        "id": str(application.id),
        "organizationName": application.organization_name,
        "applicantName": application.applicant_name,
        "email": application.email,
        "phone": application.phone,
        "message": application.message,
        "organizationType": application.organization_type,
        "address": application.address,
        "city": application.city,
        "state": application.state,
        "pincode": application.pincode,
        "eventHistory": application.event_history,
        "discoverySource": application.discovery_source,
        "paymentPreference": application.payment_preference,
        "paymentDetails": application.payment_details or {},
        "idProofType": application.id_proof_type,
        "idProofFilename": application.id_proof_filename,
        "idProofContentType": application.id_proof_content_type,
        "idProofSizeBytes": application.id_proof_size_bytes,
        "idProofUrl": None,
        "hasIdProof": bool(application.id_proof_object_key),
        "privacyPolicyAccepted": application.privacy_policy_accepted_at is not None,
        "status": application.status,
        "rejectionReason": application.rejection_reason,
        "createdAt": application.created_at.isoformat() if application.created_at else None,
        "reviewedAt": application.reviewed_at.isoformat() if application.reviewed_at else None,
    }


@router.get("/organizer-applications")
def list_organizer_applications(
    response: Response,
    application_status: Literal["pending", "changes_requested", "approved", "rejected"] | None = Query(default=None, alias="status"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    _: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    filters = []
    if application_status is not None:
        filters.append(OrganizerApplication.status == application_status)
    total = int(db.scalar(select(func.count()).select_from(OrganizerApplication).where(*filters)) or 0)
    query = (
        select(OrganizerApplication)
        .where(*filters)
        .order_by(OrganizerApplication.created_at.desc(), OrganizerApplication.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    applications = db.scalars(query).all()
    return {
        "items": [_serialize_organizer_application(application) for application in applications],
        "page": page,
        "pageSize": page_size,
        "total": total,
    }


@router.get("/organizer-applications/{application_id}/history")
def organizer_application_history(application_id: UUID, _: User = Depends(require_roles("admin")), db: Session = Depends(get_db)) -> dict:
    from app.services.audit_service import audit_history
    return {"items": audit_history(db, resource_type="organizer_application", resource_id=application_id)}


@router.post("/organizer-applications/{application_id}/id-proof")
def read_application_proof(application_id: UUID, response: Response, admin: User = Depends(require_roles("admin")),
    _: None = Depends(require_csrf), db: Session = Depends(get_db), storage=Depends(get_storage_service)) -> dict:
    application = db.get(OrganizerApplication, application_id)
    if not application or not application.id_proof_object_key:
        raise HTTPException(404, "Document not available")
    url = storage.get_read_url(application.id_proof_object_key, expires_in=300)
    record_audit(db, actor_user_id=admin.id, action="organizer_application_document_accessed", resource_type="organizer_application", resource_id=application.id)
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return {"url": url}


class ApplicationChangesIn(BaseModel):
    reason: str = Field(min_length=5, max_length=2000)


def notify_paid_verification_review(db: Session, organization: Organization) -> None:
    from app.config import get_settings
    import logging
    organization_id = organization.id
    verification_status = organization.paid_verification_status
    try:
        recipients = db.execute(select(User.name, User.email).join(
            OrganizationMember, OrganizationMember.user_id == User.id
        ).where(OrganizationMember.organization_id == organization_id,
                OrganizationMember.member_role == "organizer", User.is_active.is_(True))).all()
        origin = get_settings().frontend_origins[0].rstrip("/")
        recipients_by_email = {email: name for name, email in recipients}
        for recipient, name in recipients_by_email.items():
            greeting = name.strip() if name else "Organizer"
            review_link = f"{origin}/organizer/setup#paid-verification"
            if verification_status == "VERIFIED":
                direct_status = "Enabled" if organization.allow_direct_upi else "Not enabled"
                cashfree_status = "Enabled" if organization.allow_cashfree else "Not enabled"
                subject = "Your SportPass paid-event verification is complete"
                body = (
                    f"Hello {greeting},\n\n"
                    f"Your paid-event verification for {organization.name} has been approved.\n\n"
                    "Payment setup:\n"
                    f"- Direct UPI: {direct_status}\n"
                    f"- Cashfree Payment Gateway: {cashfree_status}\n\n"
                    "Only payment methods marked Enabled may be used for eligible paid events and paid add-ons. "
                    "A method marked Not enabled is not currently available.\n\n"
                    "Review your payment setup securely:\n"
                    f"{review_link}\n\n"
                    "Regards,\nSportPass India Team"
                )
            elif verification_status == "SUSPENDED":
                subject = "Your SportPass paid-event payment access is suspended"
                body = (f"Hello {greeting},\n\nPaid-event verification for {organization.name} has been suspended.\n\n"
                        f"Reason:\n{organization.paid_verification_suspension_reason or 'Please contact SportPass support for details.'}\n\n"
                        "Cashfree Payment Gateway: Not enabled\nDirect UPI: Not enabled\n\n"
                        f"Review the next steps securely:\n{review_link}\n\nRegards,\nSportPass India Team")
            else:
                reason = organization.paid_verification_rejection_reason or "Please review your submitted details and update any information that needs correction."
                subject = "Action required: update your paid verification — SportPass India"
                body = (
                    f"Hello {greeting},\n\n"
                    f"We reviewed the paid verification submitted for {organization.name}. It has not been approved yet.\n\n"
                    f"Reason for review:\n{reason}\n\n"
                    "Please update the requested information and resubmit your verification. Paid registrations remain unavailable until verification is approved.\n\n"
                    f"Review and update your details securely:\n{review_link}\n\n"
                    "Regards,\nSportPass India Team"
                )
            send_email(db, recipient=recipient, subject=subject, body=body, email_type="ORGANIZER_VERIFICATION")
    except Exception:
        db.rollback()
        logging.getLogger(__name__).exception("Paid verification notification failed for %s", organization_id)


def notify_application_review(db: Session, application: OrganizerApplication) -> dict:
    from app.config import get_settings
    import logging
    try:
        origin = get_settings().frontend_origins[0].rstrip("/")
        status_link = f"{origin}/signup?type=organizer&status=1"
        if application.status == "pending":
            subject = "Welcome to SportPass India — Application Under Review"
            body = (
                f"Hello {application.applicant_name},\n\n"
                "Welcome to SportPass India, and thank you for applying to become an organizer.\n\n"
                f"Your organizer application for {application.organization_name} has been received successfully. "
                "Our admin team will review your application and approve it after completing the verification process.\n\n"
                f"You can securely check your application status and any next steps here:\n{status_link}\n\n"
                "We appreciate your interest in organizing events with SportPass India.\n\n"
                "Regards,\nSportPass India Team"
            )
        elif application.status == "changes_requested":
            subject = "Action Required: Update Your SportPass Organizer Application"
            body = (
                f"Hello {application.applicant_name},\n\n"
                "Thank you for applying to become a SportPass India organizer.\n\n"
                f"Our admin team has reviewed your application for {application.organization_name} and requires "
                "some additional information or corrections before approval.\n\n"
                f"Requested changes:\n{application.rejection_reason or 'Please review your application details and provide any missing information.'}\n\n"
                f"Please update your application and resubmit it using the secure link below:\n{status_link}\n\n"
                "Your application will be reviewed again after the requested changes are submitted.\n\n"
                "Regards,\nSportPass India Team"
            )
        elif application.status == "approved":
            subject = "Welcome to SportPass India — Organizer Application Approved"
            body = (
                f"Hello {application.applicant_name},\n\n"
                "Congratulations. Your application to become a SportPass India organizer has been approved.\n\n"
                f"Your organization, {application.organization_name}, can now access the organizer workspace. "
                "Please sign in using your registered email address to continue setting up your profile and events.\n\n"
                f"View your application status and continue securely here:\n{status_link}\n\n"
                "Please note that paid-event registration access may require a separate verification step before it is enabled.\n\n"
                "We look forward to supporting your events on SportPass India.\n\n"
                "Regards,\nSportPass India Team"
            )
        else:
            subject = "SportPass organizer application update"
            body = f"Your organizer application is {application.status.replace('_', ' ')}.\nCheck your status and next steps securely at {status_link}"
        result = send_email(db, recipient=application.email, subject=subject, body=body,
            email_type="ORGANIZER_APPLICATION")
        return result.to_dict()
    except Exception:
        db.rollback()
        logging.getLogger(__name__).exception("Organizer review notification failed")
        return {"success": False, "status": "FAILED", "message": "Could not send the organizer notification", "email_log_id": None}


@router.post("/organizer-applications/{application_id}/request-changes")
def request_application_changes(application_id: UUID, payload: ApplicationChangesIn,
    admin: User = Depends(require_roles("admin")), _: None = Depends(require_csrf), db: Session = Depends(get_db)) -> dict:
    application = db.scalar(select(OrganizerApplication).where(OrganizerApplication.id == application_id).with_for_update())
    if not application or application.status != "pending":
        raise HTTPException(409, "Only pending applications can be returned for corrections")
    if len(payload.reason.strip()) < 5:
        raise HTTPException(422, "Explain which details need correcting")
    application.status = "changes_requested"
    application.rejection_reason = payload.reason.strip()
    application.reviewed_by = admin.id
    application.reviewed_at = utc_now()
    record_audit(
        db,
        actor_user_id=admin.id,
        action="organizer_application_changes_requested",
        resource_type="organizer_application",
        resource_id=application.id,
        metadata={"reason": application.rejection_reason},
    )
    db.commit()
    email_notification = notify_application_review(db, application)
    return {"application": _serialize_organizer_application(application), "emailNotification": email_notification}


@router.post("/organizer-applications/{application_id}/approve")
def approve_organizer_application(
    application_id: UUID,
    admin: User = Depends(require_roles("admin")),
    _: None = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict:
    application = db.scalar(
        select(OrganizerApplication)
        .where(OrganizerApplication.id == application_id)
        .with_for_update()
    )
    if application is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Organizer application not found")
    if application.status != "pending":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This application has already been reviewed")

    missing = []
    if not application.id_proof_object_key:
        missing.append("ID proof")
    if not all((application.address, application.city, application.state, application.pincode)):
        missing.append("complete address")
    if not application.event_history:
        missing.append("event background")
    if not application.privacy_policy_accepted_at or not application.phone or not application.organization_type:
        missing.append("consent and contact profile")
    if missing:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Complete verification before approval: " + ", ".join(missing))

    existing_user = db.scalar(select(User).where(User.normalized_email == application.normalized_email))
    if existing_user is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This email is already linked to a SportPass account. Use that account instead of creating another one.")
    existing_phone_user = db.scalar(select(User).where(User.normalized_phone == application.normalized_phone)) if application.normalized_phone else None
    if existing_phone_user is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This phone number is already linked to another SportPass account. Ask the applicant to use that account or update the application with a different phone number.")

    organizer = User(
        name=application.applicant_name,
        email=application.email,
        normalized_email=application.normalized_email,
        phone=application.phone,
        normalized_phone=application.normalized_phone,
        password_hash=application.password_hash,
        role="organizer",
        is_active=True,
        privacy_policy_version=application.privacy_policy_version,
        privacy_policy_accepted_at=application.privacy_policy_accepted_at,
    )
    organization = Organization(
        name=application.organization_name,
        organization_type=application.organization_type.lower() if application.organization_type in {"RUNNING_CLUB", "CYCLING_CLUB", "OTHER"} else "sports_club",
        city=application.city,
        state=application.state,
        description=application.event_history,
        billing_name=application.organization_name,
        billing_address=application.address,
        billing_city=application.city,
        billing_state=application.state,
        billing_pincode=application.pincode,
        pan_number=(application.payment_details or {}).get("panNumber"),
        name_as_per_pan=(application.payment_details or {}).get("legalName"),
        onboarding_completed_at=utc_now(),
        created_by=admin.id,
        status="active",
        fee_type="none",
        fee_value_paise=0,
        fee_percentage_basis_points=0,
    )
    db.add_all([organizer, organization])
    try:
        db.flush()
        db.add(OrganizationMember(organization_id=organization.id, user_id=organizer.id, member_role="organizer"))
        from models import OrganizationVerificationDocument
        db.add(OrganizationVerificationDocument(organization_id=organization.id, uploaded_by=organizer.id,
            document_type=application.id_proof_type, original_filename=application.id_proof_filename,
            object_key=application.id_proof_object_key, content_type=application.id_proof_content_type,
            size_bytes=application.id_proof_size_bytes))
        application.status = "approved"
        application.recovery_token_hash = None
        application.recovery_expires_at = None
        application.reviewed_by = admin.id
        application.reviewed_at = utc_now()
        application.approved_user_id = organizer.id
        application.rejection_reason = None
        application.password_hash = ""
        record_audit(
            db,
            actor_user_id=admin.id,
            action="organizer_application_approved",
            resource_type="organizer_application",
            resource_id=application.id,
            metadata={"organization_id": str(organization.id)},
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Organizer application could not be approved") from exc

    email_notification = notify_application_review(db, application)
    return {
        "application": _serialize_organizer_application(application),
        "organizer": public_user(organizer),
        "organization": {"id": str(organization.id), "name": organization.name, "status": organization.status},
        "emailNotification": email_notification,
    }


@router.post("/organizer-applications/{application_id}/reject")
def reject_organizer_application(
    application_id: UUID,
    payload: OrganizerApplicationDecisionIn,
    admin: User = Depends(require_roles("admin")),
    _: None = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict:
    application = db.scalar(
        select(OrganizerApplication)
        .where(OrganizerApplication.id == application_id)
        .with_for_update()
    )
    if application is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Organizer application not found")
    if application.status != "pending":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This application has already been reviewed")

    if not payload.reason or len(payload.reason.strip()) < 5:
        raise HTTPException(422, "Provide a clear rejection reason")
    application.status = "rejected"
    application.reviewed_by = admin.id
    application.reviewed_at = utc_now()
    application.rejection_reason = payload.reason.strip() if payload.reason else None
    record_audit(
        db,
        actor_user_id=admin.id,
        action="organizer_application_rejected",
        resource_type="organizer_application",
        resource_id=application.id,
        metadata={"reason": application.rejection_reason},
    )
    db.commit()
    email_notification = notify_application_review(db, application)
    return {"application": _serialize_organizer_application(application), "emailNotification": email_notification}


class PaidVerificationReviewIn(BaseModel):
    status: Literal["VERIFIED", "REJECTED"] = Field(...)
    rejection_reason: str | None = Field(default=None, max_length=2000)
    enable_direct_upi: bool = False
    enable_cashfree: bool = False


@router.get("/paid-verifications")
def list_paid_verifications(
    status: Literal["UNDER_REVIEW", "VERIFIED", "REJECTED", "SUSPENDED"] | None = Query(default=None, alias="status"),
    _: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> list[dict]:
    """List paid organizer verification requests."""
    query = select(Organization).where(Organization.paid_verification_status != "NOT_SUBMITTED")
    if status is not None:
        query = query.where(Organization.paid_verification_status == status)
    query = query.order_by(Organization.paid_verification_submitted_at.desc())
    organizations = db.scalars(query).all()
    
    return [
        {
            "organizationId": str(org.id),
            "organizationName": org.name,
            "paidVerificationStatus": org.paid_verification_status,
            "panNumber": f"{org.pan_number[:5]}••••{org.pan_number[-1:]}" if org.pan_number else None,
            "nameAsPerPan": org.name_as_per_pan,
            "gstRegistered": org.gst_registered,
            "gstNumber": f"{org.gst_number[:4]}•••••••{org.gst_number[-4:]}" if org.gst_number else None,
            "billingName": org.billing_name,
            "billingAddress": org.billing_address,
            "billingCity": org.billing_city,
            "billingState": org.billing_state,
            "billingPincode": org.billing_pincode,
            "submittedAt": org.paid_verification_submitted_at.isoformat() if org.paid_verification_submitted_at else None,
            "reviewedAt": org.paid_verification_reviewed_at.isoformat() if org.paid_verification_reviewed_at else None,
            "rejectionReason": org.paid_verification_rejection_reason,
            "requestedPaymentMethods": org.requested_payment_methods or [],
            "allowDirectUpi": org.allow_direct_upi,
            "allowCashfree": org.allow_cashfree,
        }
        for org in organizations
    ]


@router.post("/organizations/{organization_id}/paid-verification/review")
def review_paid_verification(
    organization_id: UUID,
    payload: PaidVerificationReviewIn,
    admin: User = Depends(require_roles("admin")),
    _: None = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict:
    """Review a paid organizer verification request."""
    organization = db.scalar(
        select(Organization)
        .where(Organization.id == organization_id)
        .with_for_update()
    )
    if organization is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Organization not found")
    
    if organization.paid_verification_status != "UNDER_REVIEW":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Paid verification is not under review (current status: {organization.paid_verification_status})"
        )
    
    if payload.status == "REJECTED" and not (payload.rejection_reason and payload.rejection_reason.strip()):
        raise HTTPException(status_code=422, detail="A rejection reason is required")
    submission = db.scalar(select(OrganizationVerificationSubmission).where(
        OrganizationVerificationSubmission.organization_id == organization.id,
        OrganizationVerificationSubmission.status == "UNDER_REVIEW",
    ).order_by(OrganizationVerificationSubmission.submitted_at.desc()).with_for_update())
    if submission is None:
        raise HTTPException(status_code=409, detail="Verification submission snapshot is missing")
    requested = set(organization.requested_payment_methods or [])
    selected = {method for method, enabled in (("DIRECT_UPI", payload.enable_direct_upi), ("CASHFREE", payload.enable_cashfree)) if enabled}
    if payload.status == "VERIFIED" and not selected:
        raise HTTPException(status_code=422, detail="Select at least one payment method to enable")
    if payload.status == "VERIFIED" and not selected.issubset(requested):
        raise HTTPException(status_code=422, detail="Only payment methods requested by the organizer can be enabled")
    destination = None
    if payload.status == "VERIFIED" and payload.enable_direct_upi:
        destination = db.scalar(select(OrganizationPaymentDestination).where(
            OrganizationPaymentDestination.organization_id == organization.id,
            OrganizationPaymentDestination.status == "UNDER_REVIEW",
        ).order_by(OrganizationPaymentDestination.created_at.desc()).with_for_update())
        if destination is None:
            raise HTTPException(status_code=422, detail="Direct UPI details are not ready for approval")
    organization.paid_verification_status = payload.status
    organization.paid_verification_reviewed_at = utc_now()
    organization.paid_verification_reviewed_by = admin.id
    
    if payload.status == "REJECTED":
        organization.paid_verification_rejection_reason = payload.rejection_reason.strip() if payload.rejection_reason else None
    else:
        organization.paid_verification_rejection_reason = None
    organization.allow_direct_upi = payload.status == "VERIFIED" and payload.enable_direct_upi
    organization.allow_cashfree = payload.status == "VERIFIED" and payload.enable_cashfree
    if destination is not None:
        destination.status = "APPROVED"
        destination.reviewed_at = organization.paid_verification_reviewed_at
        destination.reviewed_by = admin.id
    submission.status = payload.status
    submission.reviewed_at = organization.paid_verification_reviewed_at
    submission.reviewed_by = admin.id
    submission.rejection_reason = organization.paid_verification_rejection_reason
    if payload.status == "VERIFIED":
        organization.paid_verification_suspension_reason = None
        organization.paid_verification_suspended_at = None
        organization.paid_verification_suspended_by = None
    
    record_audit(
        db,
        actor_user_id=admin.id,
        action="paid_verification_reviewed",
        resource_type="organization",
        resource_id=organization.id,
        metadata={"status": payload.status, "has_rejection_reason": bool(payload.rejection_reason), "enable_direct_upi": organization.allow_direct_upi, "enable_cashfree": organization.allow_cashfree},
    )
    
    db.commit()
    notify_paid_verification_review(db, organization)
    return {
        "organizationId": str(organization.id),
        "organizationName": organization.name,
        "paidVerificationStatus": organization.paid_verification_status,
        "reviewedAt": organization.paid_verification_reviewed_at.isoformat(),
        "reviewedBy": str(admin.id),
        "rejectionReason": organization.paid_verification_rejection_reason,
    }


@router.get("/organizers/overview")
def organizers_overview(
    organization_id: UUID | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=24, ge=1, le=100),
    q: str | None = Query(default=None, max_length=160),
    verification_status: str | None = Query(default=None, max_length=30),
    _: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> dict:
    """Per-organizer rollup: events, participants, revenue, verification, billing."""
    if verification_status and verification_status not in {"NOT_SUBMITTED", "UNDER_REVIEW", "VERIFIED", "REJECTED", "SUSPENDED"}:
        raise HTTPException(status_code=422, detail="Unsupported verification status")
    return get_admin_organizers_overview(db, page=page, page_size=page_size, search=q, verification_status=verification_status, organization_id=organization_id)


class OrganizerContactUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(min_length=3, max_length=320)
    phone: str = Field(min_length=1, max_length=32)

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        email = normalize_email(value)
        if not re.fullmatch(r"[^\s@<>]+@(?:[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?\.)+[A-Za-z]{2,63}", email):
            raise ValueError("Enter a valid email address")
        return email

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, value: str) -> str:
        return validate_required_phone(value)


@router.put("/organizations/{organization_id}/organizer-contact")
def update_organizer_contact(
    organization_id: UUID,
    payload: OrganizerContactUpdateIn,
    admin: User = Depends(require_roles("admin")),
    _: None = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict:
    organization = db.scalar(select(Organization).where(Organization.id == organization_id).with_for_update())
    if organization is None:
        raise HTTPException(status_code=404, detail="Organization not found")

    organizer = db.scalar(
        select(User)
        .join(OrganizationMember, OrganizationMember.user_id == User.id)
        .where(OrganizationMember.organization_id == organization.id, OrganizationMember.member_role == "organizer")
        .order_by(OrganizationMember.created_at.asc(), OrganizationMember.user_id.asc())
        .limit(1)
        .with_for_update()
    )
    if organizer is None and organization.created_by:
        organizer = db.scalar(select(User).where(User.id == organization.created_by).with_for_update())
    if organizer is None:
        raise HTTPException(status_code=409, detail="This organization has no organizer contact to update")

    normalized_phone = normalize_phone(payload.phone)
    email_owner = db.scalar(select(User).where(User.normalized_email == payload.email, User.id != organizer.id))
    if email_owner is not None:
        raise HTTPException(status_code=409, detail="This email address is already linked to another SportPass account")
    phone_owner = db.scalar(select(User).where(User.normalized_phone == normalized_phone, User.id != organizer.id)) if normalized_phone else None
    if phone_owner is not None:
        raise HTTPException(status_code=409, detail="This phone number is already linked to another SportPass account")

    changed_fields = []
    if organizer.email != payload.email:
        organizer.email = payload.email
        organizer.normalized_email = payload.email
        organizer.email_verified_at = None
        changed_fields.append("email")
    if organizer.phone != payload.phone or organizer.normalized_phone != normalized_phone:
        organizer.phone = payload.phone
        organizer.normalized_phone = normalized_phone
        organizer.phone_verified_at = None
        changed_fields.append("phone")
    if changed_fields:
        record_audit(
            db,
            actor_user_id=admin.id,
            action="organizer_contact_updated",
            resource_type="organization",
            resource_id=organization.id,
            metadata={"fields": changed_fields, "organizerUserId": str(organizer.id)},
        )
        try:
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise HTTPException(status_code=409, detail="This contact information is already linked to another SportPass account") from exc

    return {"organizationId": str(organization.id), "responsiblePerson": organizer.name, "email": organizer.email, "phone": organizer.phone}


class DirectUpiAccessIn(BaseModel):
    allow: bool


@router.put("/organizations/{organization_id}/cashfree")
def update_cashfree_access(
    organization_id: UUID,
    payload: DirectUpiAccessIn,
    admin: User = Depends(require_roles("admin")),
    _: None = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict:
    organization = db.scalar(select(Organization).where(Organization.id == organization_id).with_for_update())
    if organization is None:
        raise HTTPException(status_code=404, detail="Organization not found")
    if payload.allow and organization.paid_verification_status != "VERIFIED":
        raise HTTPException(status_code=409, detail="Paid verification must be verified before enabling Cashfree")
    active_events = []
    active_merchandise = []
    if not payload.allow and organization.allow_cashfree:
        active_events = [{"id": str(event_id), "name": name} for event_id, name in db.execute(
            select(Event.id, Event.name).where(
                Event.organization_id == organization_id,
                Event.payment_collection_method == "CASHFREE_MANAGED",
                Event.status == "published",
                Event.archived_at.is_(None),
            )
        ).all()]
        active_merchandise = [{"id": str(listing_id), "name": name} for listing_id, name in db.execute(
            select(ProductListing.id, ProductListing.name).where(
                ProductListing.organization_id == organization_id,
                ProductListing.payment_method == "CASHFREE_PLATFORM",
                ProductListing.status == "published",
            )
        ).all()]
    previous = organization.allow_cashfree
    organization.allow_cashfree = payload.allow
    record_audit(db, actor_user_id=admin.id, action="cashfree_access_updated",
        resource_type="organization", resource_id=organization.id,
        metadata={"allowCashfree": payload.allow, "previousValue": previous})
    db.commit()
    return {"organizationId": str(organization.id), "allowCashfree": organization.allow_cashfree,
            "activeCashfreeEvents": active_events, "activeCashfreeMerchandise": active_merchandise}


@router.put("/organizations/{organization_id}/direct-upi")
def update_direct_upi_access(
    organization_id: UUID,
    payload: DirectUpiAccessIn,
    admin: User = Depends(require_roles("admin")),
    _: None = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict:
    """Enable or disable Direct UPI access for an organizer.

    Warns (but does not block) when disabling an org that has active/published
    events currently configured with Direct UPI. The caller can read the
    'activeDirectUpiEvents' list from the response and decide whether to proceed.
    """
    organization = db.scalar(
        select(Organization).where(Organization.id == organization_id).with_for_update()
    )
    if organization is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Organization not found")
    if payload.allow and organization.paid_verification_status != "VERIFIED":
        raise HTTPException(status_code=409, detail="Paid verification must be verified before enabling Direct UPI")

    # Warn before disabling if there are active Direct UPI events.
    active_direct_upi_events = []
    active_direct_upi_merchandise = []
    if not payload.allow and organization.allow_direct_upi:
        rows = db.execute(
            select(Event.id, Event.name)
            .where(
                Event.organization_id == organization_id,
                Event.payment_collection_method == "DIRECT_UPI",
                Event.status == "published",
                Event.archived_at.is_(None),
            )
        ).all()
        active_direct_upi_events = [{"id": str(row.id), "name": row.name} for row in rows]
        active_direct_upi_merchandise = [{"id": str(listing_id), "name": name} for listing_id, name in db.execute(
            select(ProductListing.id, ProductListing.name).where(
                ProductListing.organization_id == organization_id,
                ProductListing.payment_method == "DIRECT_UPI",
                ProductListing.status == "published",
            )
        ).all()]

    old_value = organization.allow_direct_upi
    organization.allow_direct_upi = payload.allow

    record_audit(
        db,
        actor_user_id=admin.id,
        action="direct_upi_access_updated",
        resource_type="organization",
        resource_id=organization.id,
        metadata={
            "allowDirectUpi": payload.allow,
            "previousValue": old_value,
            "changedBy": str(admin.id),
            "adminName": admin.name,
        },
    )
    db.commit()
    return {
        "organizationId": str(organization.id),
        "organizationName": organization.name,
        "allowDirectUpi": organization.allow_direct_upi,
        "activeDirectUpiEvents": active_direct_upi_events,
        "activeDirectUpiMerchandise": active_direct_upi_merchandise,
    }


class SuspensionIn(BaseModel):
    reason: str = Field(min_length=3, max_length=2000)


@router.post("/organizations/{organization_id}/paid-verification/suspend")
def suspend_paid_verification(organization_id: UUID, payload: SuspensionIn,
    admin: User = Depends(require_roles("admin")), _: None = Depends(require_csrf), db: Session = Depends(get_db)) -> dict:
    organization = db.scalar(select(Organization).where(Organization.id == organization_id).with_for_update())
    if organization is None:
        raise HTTPException(404, "Organization not found")
    if organization.paid_verification_status != "VERIFIED":
        raise HTTPException(409, "Only verified organizations can be suspended")
    organization.paid_verification_status = "SUSPENDED"
    organization.allow_direct_upi = False
    organization.allow_cashfree = False
    organization.paid_verification_suspended_at = utc_now()
    organization.paid_verification_suspended_by = admin.id
    organization.paid_verification_suspension_reason = payload.reason.strip()
    record_audit(db, actor_user_id=admin.id, action="paid_verification_suspended",
        resource_type="organization", resource_id=organization.id, metadata={"reason": payload.reason.strip()})
    db.commit()
    notify_paid_verification_review(db, organization)
    return {"organizationId": str(organization.id), "paidVerificationStatus": "SUSPENDED"}


class DestinationReviewIn(BaseModel):
    status: Literal["APPROVED", "REJECTED"]
    rejection_reason: str | None = Field(default=None, max_length=2000)


@router.get("/organizations/{organization_id}/payment-destinations")
def list_payment_destinations(organization_id: UUID, _: User = Depends(require_roles("admin")), db: Session = Depends(get_db)) -> list[dict]:
    organization = db.get(Organization, organization_id)
    if organization is None:
        raise HTTPException(404, "Organization not found")
    rows = db.scalars(select(OrganizationPaymentDestination).where(
        OrganizationPaymentDestination.organization_id == organization_id
    ).order_by(OrganizationPaymentDestination.created_at.desc())).all()
    return [{"id": str(row.id), "upiId": row.upi_id, "payeeName": row.payee_name, "status": row.status,
             "submittedAt": row.submitted_at.isoformat(), "reviewedAt": row.reviewed_at.isoformat() if row.reviewed_at else None,
             "rejectionReason": row.rejection_reason} for row in rows]


@router.post("/organizations/{organization_id}/payment-destinations/{destination_id}/review")
def review_payment_destination(organization_id: UUID, destination_id: UUID, payload: DestinationReviewIn,
    admin: User = Depends(require_roles("admin")), _: None = Depends(require_csrf), db: Session = Depends(get_db)) -> dict:
    organization = db.scalar(select(Organization).where(Organization.id == organization_id).with_for_update())
    destination = db.scalar(select(OrganizationPaymentDestination).where(
        OrganizationPaymentDestination.id == destination_id,
        OrganizationPaymentDestination.organization_id == organization_id,
    ).with_for_update())
    if organization is None or destination is None:
        raise HTTPException(404, "Payment destination not found")
    if organization.paid_verification_status != "VERIFIED":
        raise HTTPException(409, "Paid verification must be verified before approving a destination")
    if destination.status not in {"UNDER_REVIEW", "LEGACY_APPROVED"}:
        raise HTTPException(409, "Payment destination is not awaiting review")
    if payload.status == "REJECTED" and not (payload.rejection_reason and payload.rejection_reason.strip()):
        raise HTTPException(422, "A rejection reason is required")
    previous = destination.status
    destination.status = payload.status
    destination.reviewed_at = utc_now()
    destination.reviewed_by = admin.id
    destination.rejection_reason = payload.rejection_reason.strip() if payload.status == "REJECTED" else None
    record_audit(db, actor_user_id=admin.id, action="payment_destination_reviewed",
        resource_type="organization_payment_destination", resource_id=destination.id,
        metadata={"organization_id": str(organization.id), "previous_status": previous,
                  "new_status": destination.status, "reason": destination.rejection_reason})
    db.commit()
    return {"id": str(destination.id), "status": destination.status, "reviewedAt": destination.reviewed_at.isoformat()}


@router.get("/organizations/{organization_id}/payment-destinations/audit")
def get_payment_destination_audit(
    organization_id: UUID,
    _: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> list[dict]:
    """Internal exact-value history for investigating sensitive payment changes."""
    from models import AuditLog
    rows = db.scalars(select(AuditLog).where(AuditLog.action.in_({
        "payment_settings_updated", "payment_destination_submitted", "payment_destination_reviewed",
    })).order_by(AuditLog.created_at.desc()).limit(500)).all()
    result = []
    for row in rows:
        metadata = row.metadata_json or {}
        if metadata.get("organization_id") != str(organization_id):
            continue
        result.append({
            "id": str(row.id), "action": row.action, "actorUserId": str(row.actor_user_id) if row.actor_user_id else None,
            "eventId": metadata.get("event_id") or (row.resource_id if row.resource_type == "event" else None),
            "previousUpiId": metadata.get("previous_upi_id"), "newUpiId": metadata.get("new_upi_id"),
            "previousPayeeName": metadata.get("previous_payee_name"), "newPayeeName": metadata.get("new_payee_name"),
            "previousStatus": metadata.get("previous_status"), "newStatus": metadata.get("new_status") or metadata.get("status"),
            "reason": metadata.get("reason"), "createdAt": row.created_at.isoformat(),
        })
    return result


@router.get("/organizations/{organization_id}/direct-upi/audit")
def get_direct_upi_audit(
    organization_id: UUID,
    admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> list[dict]:
    """Return the audit history for Direct UPI access changes on this organization."""
    from models import AuditLog
    rows = db.execute(
        select(AuditLog, User.name.label("actor_name"))
        .outerjoin(User, User.id == AuditLog.actor_user_id)
        .where(
            AuditLog.resource_type == "organization",
            AuditLog.resource_id == str(organization_id),
            AuditLog.action == "direct_upi_access_updated",
        )
        .order_by(AuditLog.created_at.desc())
        .limit(50)
    ).all()
    return [
        {
            "id": str(row.AuditLog.id),
            "allowDirectUpi": (row.AuditLog.metadata_json or {}).get("allowDirectUpi"),
            "previousValue": (row.AuditLog.metadata_json or {}).get("previousValue"),
            "adminName": (row.AuditLog.metadata_json or {}).get("adminName") or row.actor_name,
            "changedAt": row.AuditLog.created_at.isoformat(),
        }
        for row in rows
    ]


@router.get("/organizers")
def list_organizers(
    _: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> list[dict]:
    organizations = db.scalars(select(Organization).order_by(Organization.created_at.desc())).all()
    result = []
    for organization in organizations:
        pricing = get_effective_pricing(organization)
        result.append({
            "id": str(organization.id),
            "organizationId": str(organization.id),
            "name": organization.name,
            "organizationName": organization.name,
            "status": organization.status,
            "platformPricing": {
                "mode": pricing["mode"],
                "percentageBasisPoints": pricing["percentageBasisPoints"],
                "minimumFeePaise": pricing["minimumFeePaise"],
                "maximumFeePaise": pricing["maximumFeePaise"],
                "fixedFeePaise": pricing["fixedFeePaise"],
            },
        })
    return result


@router.put("/organizers/{organization_id}/fee-settings")
def update_fee_settings(
    organization_id: UUID,
    payload: FeeSettingsIn,
    admin: User = Depends(require_roles("admin")),
    _: None = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict:
    try:
        return update_organization_fee_settings(
            db,
            organization_id=organization_id,
            actor_user_id=admin.id,
            fee_type=payload.fee_type,
            fee_value_paise=payload.fee_value_paise,
            fee_percentage_basis_points=payload.fee_percentage_basis_points,
        )
    except OrganizationNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Organization not found") from exc
    except OrganizationFeeValidationError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc


@router.put("/organizers/{organization_id}/platform-pricing")
def update_organizer_platform_pricing(organization_id: UUID, payload: OrganizerPricingIn, _: User = Depends(require_roles("admin")), __: None = Depends(require_csrf), db: Session = Depends(get_db)) -> dict:
    try:
        return update_organizer_pricing(db, organization_id=organization_id, mode=payload.mode, percentage_basis_points=payload.percentage_basis_points, minimum_fee_paise=payload.minimum_fee_paise, maximum_fee_paise=payload.maximum_fee_paise, fixed_fee_paise=payload.fixed_fee_paise)
    except PlatformFeeValidationError as exc:
        db.rollback(); raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/plans")
def list_pricing_plans(
    _: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> dict:
    raise HTTPException(status_code=status.HTTP_410_GONE, detail="Legacy organizer plans have been unwired.")


@router.put("/plans/{plan_id}")
def update_pricing_plan(
    plan_id: UUID,
    _: User = Depends(require_roles("admin")),
    __: None = Depends(require_csrf),
) -> dict:
    raise HTTPException(status_code=status.HTTP_410_GONE, detail="Legacy organizer plans have been unwired.")


@router.put("/founding-program")
def update_founding_program_settings(
    _: User = Depends(require_roles("admin")),
    __: None = Depends(require_csrf),
) -> dict:
    raise HTTPException(status_code=status.HTTP_410_GONE, detail="Legacy founding-program billing has been unwired.")


# ---------------------------------------------------------------------------
# Legacy plan/slab-based event billing — RETIRED.
#
# The old plan/slab billing endpoints stay as 410 responses so older clients
# cannot create or mutate historical invoice records.
# ---------------------------------------------------------------------------

_LEGACY_BILLING_GONE = "Plan-based event billing has been retired. Use organizer platform fees instead."


@router.get("/billing", deprecated=True)
def list_billing_records() -> list[dict]:
    raise HTTPException(status_code=status.HTTP_410_GONE, detail=_LEGACY_BILLING_GONE)


@router.post("/billing/events/{event_id}/finalize", deprecated=True)
def finalize_billing(event_id: UUID) -> dict:
    raise HTTPException(status_code=status.HTTP_410_GONE, detail=_LEGACY_BILLING_GONE)


@router.post("/billing/{billing_id}/paid", deprecated=True)
def mark_billing_paid_endpoint(billing_id: UUID) -> dict:
    raise HTTPException(status_code=status.HTTP_410_GONE, detail=_LEGACY_BILLING_GONE)


@router.post("/billing/{billing_id}/waive", deprecated=True)
def waive_billing_endpoint(billing_id: UUID) -> dict:
    raise HTTPException(status_code=status.HTTP_410_GONE, detail=_LEGACY_BILLING_GONE)


# ---------------------------------------------------------------------------
# Organizer Platform Fee billing (separate from the plan-based billing above)
# ---------------------------------------------------------------------------


class PlatformFeeConfigIn(BaseModel):
    label: str | None = Field(default=None, max_length=120)
    percentage_basis_points: StrictInt = Field(ge=0, le=10_000)
    minimum_fee_paise: StrictInt = Field(ge=0)
    maximum_fee_paise: StrictInt = Field(ge=0)


def _platform_fee_error(db: Session, exc: PlatformFeeValidationError) -> HTTPException:
    db.rollback()
    message = str(exc)
    not_found = message in {"Event not found", "Billing record not found"}
    code = status.HTTP_404_NOT_FOUND if not_found else status.HTTP_422_UNPROCESSABLE_ENTITY
    return HTTPException(status_code=code, detail=message)


@router.get("/platform-fees")
def list_platform_fees(
    _: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> dict:
    raise HTTPException(status_code=status.HTTP_410_GONE, detail="Organizer billing has been unwired; prepaid credits are not yet available.")


@router.get("/platform-fees/config")
def get_platform_fee_config_endpoint(
    _: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> dict:
    return get_platform_fee_config(db)


@router.put("/platform-fees/config")
def update_platform_fee_config_endpoint(
    payload: PlatformFeeConfigIn,
    admin: User = Depends(require_roles("admin")),
    _: None = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict:
    try:
        return update_platform_fee_config(
            db,
            actor_user_id=admin.id,
            label=payload.label,
            percentage_basis_points=payload.percentage_basis_points,
            minimum_fee_paise=payload.minimum_fee_paise,
            maximum_fee_paise=payload.maximum_fee_paise,
        )
    except PlatformFeeValidationError as exc:
        raise _platform_fee_error(db, exc) from exc


@router.post("/platform-fees/events/{event_id}/raise")
def raise_platform_fee_endpoint(
    event_id: UUID,
    _: User = Depends(require_roles("admin")),
    __: None = Depends(require_csrf),
) -> dict:
    raise HTTPException(status_code=status.HTTP_410_GONE, detail="Organizer billing has been unwired; use prepaid Credits.")


@router.post("/platform-fees/{billing_id}/discount")
def platform_fee_discount_endpoint(
    billing_id: UUID,
    _: User = Depends(require_roles("admin")),
    __: None = Depends(require_csrf),
) -> dict:
    raise HTTPException(status_code=status.HTTP_410_GONE, detail="Organizer billing has been unwired; use prepaid Credits.")


@router.post("/platform-fees/{billing_id}/due-date")
def platform_fee_due_date_endpoint(
    billing_id: UUID,
    _: User = Depends(require_roles("admin")),
    __: None = Depends(require_csrf),
) -> dict:
    raise HTTPException(status_code=status.HTTP_410_GONE, detail="Organizer billing has been unwired; use prepaid Credits.")


@router.post("/platform-fees/{billing_id}/paid")
def platform_fee_paid_endpoint(
    billing_id: UUID,
    _: User = Depends(require_roles("admin")),
    __: None = Depends(require_csrf),
) -> dict:
    raise HTTPException(status_code=status.HTTP_410_GONE, detail="Organizer billing has been unwired; use prepaid Credits.")


@router.post("/platform-fees/{billing_id}/overdue")
def platform_fee_overdue_endpoint(
    billing_id: UUID,
    _: User = Depends(require_roles("admin")),
    __: None = Depends(require_csrf),
) -> dict:
    raise HTTPException(status_code=status.HTTP_410_GONE, detail="Organizer billing has been unwired; use prepaid Credits.")


@router.post("/platform-fees/{billing_id}/waive")
def platform_fee_waive_endpoint(
    billing_id: UUID,
    _: User = Depends(require_roles("admin")),
    __: None = Depends(require_csrf),
) -> dict:
    raise HTTPException(status_code=status.HTTP_410_GONE, detail="Organizer billing has been unwired; use prepaid Credits.")


class EmailSettingsIn(BaseModel):
    sender_name: str | None = Field(default=None, max_length=120)
    gmail_address: str | None = Field(default=None, max_length=320)
    gmail_app_password: str | None = Field(default=None, max_length=256)
    enabled: bool | None = None


class SendTestEmailIn(BaseModel):
    recipient_email: str = Field(min_length=3, max_length=320)


@router.get("/communication")
def get_communication_settings_endpoint(
    _: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> dict:
    """Get current communication settings."""
    return get_communication_settings(db)


@router.put("/communication")
def update_communication_settings_endpoint(
    payload: EmailSettingsIn,
    admin: User = Depends(require_roles("admin")),
    _: None = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict:
    """Update email communication settings."""
    try:
        return update_email_settings(
            db,
            actor_user_id=admin.id,
            sender_name=payload.sender_name,
            gmail_address=payload.gmail_address,
            gmail_app_password=payload.gmail_app_password,
            enabled=payload.enabled,
        )
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc


@router.post("/communication/test-email")
def send_test_email_endpoint(
    payload: SendTestEmailIn,
    admin: User = Depends(require_roles("admin")),
    _: None = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict:
    """Send a test email to verify configuration."""
    success, message = send_test_email(
        db,
        recipient_email=payload.recipient_email,
    )
    if success:
        return {"success": True, "message": message}
    raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=message)


@router.post("/communication/test-ai")
def test_ai_endpoint(
    _: User = Depends(require_roles("admin")),
    __: None = Depends(require_csrf),
) -> dict:
    """Run the opt-in private Ollama connectivity check for an admin."""
    try:
        result = run_diagnostic(load_config())
    except DiagnosticError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
    return {
        "success": True,
        "modelAvailable": result["model_available"],
        "response": result["response"],
        "connectionDuration": result["connection_duration"],
        "totalDuration": result["total_duration"],
        "generationDuration": result["generation_duration"],
        "ollamaTotalDuration": result["ollama_total_duration"],
        "modelLoadDuration": result["model_load_duration"],
        "ollamaGenerationDuration": result["ollama_generation_duration"],
    }


@router.post("/communication/load-test-ai")
def start_ai_load_test_endpoint(
    _: User = Depends(require_roles("admin")),
    __: None = Depends(require_csrf),
) -> dict:
    """Queue the explicitly confirmed, bounded AI load test."""
    try:
        return start_ai_load_test()
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.get("/communication/load-test-ai")
def get_ai_load_test_endpoint(_: User = Depends(require_roles("admin"))) -> dict:
    return ai_load_test_snapshot()


@router.get("/email-usage")
def get_email_usage_endpoint(
    _: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> dict:
    """Get current email usage and limit status."""
    status_value, count = get_email_limit_status(db)
    return {
        "used": count,
        "warningLimit": EMAIL_WARNING_LIMIT,
        "hardLimit": EMAIL_HARD_LIMIT,
        "status": status_value.value,
    }


@router.post("/email-usage/retry-pending")
def retry_pending_emails_endpoint(
    _: User = Depends(require_roles("admin")),
    __: None = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict:
    """Retry pending emails that were queued due to the rate limit."""
    if not EMAIL_RETRY_ENABLED:
        raise HTTPException(status_code=409, detail="Email retries are temporarily disabled")
    results = retry_pending_emails(db)
    sent = sum(1 for r in results if r.status == "SENT")
    failed = sum(1 for r in results if r.status == "FAILED")
    still_pending = sum(1 for r in results if r.status == "PENDING_LIMIT")
    return {
        "retried": len(results),
        "sent": sent,
        "failed": failed,
        "stillPending": still_pending,
    }


class PermanentEventDeleteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_name: str = Field(min_length=1, max_length=500)
    confirmation: Literal["DELETE"]


@router.delete("/events/{event_id}")
def delete_archived_event_endpoint(
    event_id: UUID,
    payload: PermanentEventDeleteIn,
    admin: User = Depends(require_roles("admin")),
    _: None = Depends(require_csrf),
    db: Session = Depends(get_db),
    storage=Depends(get_storage_service),
) -> dict:
    """
    Permanently delete an archived event and all related records.
    
    This endpoint permanently deletes event-owned data:
    - Registrations, participant snapshots, and operational records
    - Local payment rows and event-specific order items
    - Tickets, categories, courts, tournament rounds, matches
    - Checkpoints and checkins
    - Discount codes, documents, payment settings
    - Allocation history and race results

    Shared participants/accounts and required financial, privacy, delivery, and
    audit evidence are retained or de-identified. Unresolved provider or
    settlement state blocks deletion.
    
    Returns 404 if event not found or event is not archived.
    """
    from app.services.event_archive_service import delete_archived_event
    
    event = db.get(Event, event_id)
    if event is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found")
    if event.archived_at is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Event is not archived")
    if payload.event_name != event.name:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Event name confirmation does not match the archived event",
        )

    # Capture identifying values before the row is deleted.
    deleted_id = str(event.id)
    deleted_name = event.name

    delete_archived_event(db, event, admin.id, storage=storage)
    db.commit()
    
    return {
        "id": deleted_id,
        "name": deleted_name,
        "status": "deleted",
        "deletedAt": dt.datetime.now(dt.timezone.utc).isoformat(),
    }


@router.get("/credits/topups")
def admin_credit_topups(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    topup_status: str | None = Query(default=None, alias="status", max_length=30),
    _: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> dict:
    filters = []
    if topup_status:
        normalized_status = topup_status.strip().upper()
        if normalized_status not in {"PENDING", "APPROVED", "REJECTED"}:
            raise HTTPException(status_code=422, detail="Unsupported top-up status")
        filters.append(CreditTopupRequest.status == normalized_status)
    total = int(db.scalar(select(func.count()).select_from(CreditTopupRequest).where(*filters)) or 0)
    rows = db.scalars(
        select(CreditTopupRequest)
        .where(*filters)
        .order_by(CreditTopupRequest.requested_at.desc(), CreditTopupRequest.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    organization_ids = {row.organization_id for row in rows}
    org_names = {str(org.id): org.name for org in db.scalars(select(Organization).where(Organization.id.in_(organization_ids))).all()} if organization_ids else {}
    summary = db.execute(
        select(
            func.count(CreditTopupRequest.id),
            func.count(CreditTopupRequest.id).filter(CreditTopupRequest.status == "PENDING"),
            func.coalesce(func.sum(CreditTopupRequest.credits_paise).filter(CreditTopupRequest.status == "APPROVED"), 0),
        )
    ).one()
    return {
        "items": [{"id": str(row.id), "organizationId": str(row.organization_id), "organizationName": org_names.get(str(row.organization_id), "Unknown organization"), "amountPaise": row.amount_paise, "creditsPaise": row.credits_paise, "utrReference": row.utr_reference, "status": row.status, "requestedAt": row.requested_at, "rejectionReason": row.rejection_reason} for row in rows],
        "page": page,
        "pageSize": page_size,
        "total": total,
        "summary": {"total": int(summary[0] or 0), "pending": int(summary[1] or 0), "approvedCreditsPaise": int(summary[2] or 0)},
    }


@router.get("/credits/organizations/{organization_id}/balance")
def admin_credit_balance(organization_id: UUID, _: User = Depends(require_roles("admin")), db: Session = Depends(get_db)) -> dict:
    if db.get(Organization, organization_id) is None:
        raise HTTPException(status_code=404, detail="Organizer not found")
    return {"organizationId": str(organization_id), "balancePaise": get_balance(db, organization_id)}


@router.get("/credits/ledger")
def admin_credit_ledger(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
    organization_id: UUID | None = Query(default=None),
    event_id: UUID | None = Query(default=None),
    export: bool = Query(default=False),
    _: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> dict:
    filters = []
    if organization_id:
        filters.append(CreditTransaction.organization_id == organization_id)
    if event_id:
        filters.append(CreditTransaction.event_id == event_id)
    total = int(db.scalar(select(func.count()).select_from(CreditTransaction).where(*filters)) or 0)
    effective_size = min(total, 5000) if export else page_size
    offset = 0 if export else (page - 1) * page_size
    rows = db.scalars(
        select(CreditTransaction)
        .where(*filters)
        .order_by(CreditTransaction.created_at.desc(), CreditTransaction.id.desc())
        .offset(offset)
        .limit(effective_size)
    ).all()
    organization_ids = {row.organization_id for row in rows}
    event_ids = {row.event_id for row in rows if row.event_id}
    registration_ids = {row.registration_id for row in rows if row.registration_id}
    org_names = {str(org.id): org.name for org in db.scalars(select(Organization).where(Organization.id.in_(organization_ids))).all()} if organization_ids else {}
    event_names = {str(event.id): event.name for event in db.scalars(select(Event).where(Event.id.in_(event_ids))).all()} if event_ids else {}
    registration_refs = {str(registration.id): registration.registration_reference or str(registration.id) for registration in db.scalars(select(Registration).where(Registration.id.in_(registration_ids))).all()} if registration_ids else {}
    organizer_options = db.execute(select(Organization.id, Organization.name).join(CreditTransaction, CreditTransaction.organization_id == Organization.id).distinct().order_by(Organization.name)).all()
    event_options = db.execute(select(Event.id, Event.name).join(CreditTransaction, CreditTransaction.event_id == Event.id).distinct().order_by(Event.name)).all()
    return {
        "items": [{"id": str(row.id), "organizationId": str(row.organization_id), "organizationName": org_names.get(str(row.organization_id), "Unknown organization"), "type": row.type, "amountPaise": row.balance_after_paise - row.balance_before_paise, "balanceAfterPaise": row.balance_after_paise, "eventId": str(row.event_id) if row.event_id else None, "eventName": event_names.get(str(row.event_id)) if row.event_id else None, "registrationId": str(row.registration_id) if row.registration_id else None, "registrationReference": registration_refs.get(str(row.registration_id)) if row.registration_id else None, "description": f"{row.description} · Registration: {registration_refs.get(str(row.registration_id))}" if row.registration_id else row.description, "reason": row.reason, "createdAt": row.created_at} for row in rows],
        "page": 1 if export else page,
        "pageSize": effective_size if export else page_size,
        "total": total,
        "truncated": bool(export and total > 5000),
        "organizerOptions": [{"id": str(row.id), "name": row.name} for row in organizer_options],
        "eventOptions": [{"id": str(row.id), "name": row.name} for row in event_options],
    }


@router.get("/credits/payment-settings")
def admin_credit_payment_settings(_: User = Depends(require_roles("admin")), db: Session = Depends(get_db)) -> dict:
    return get_credit_payment_settings(db)


@router.put("/credits/payment-settings")
def save_admin_credit_payment_settings(payload: CreditPaymentSettingsIn, admin: User = Depends(require_roles("admin")), _: None = Depends(require_csrf), db: Session = Depends(get_db)) -> dict:
    try:
        return update_credit_payment_settings(db, method=payload.method, upi_id=payload.upi_id, payee_name=payload.payee_name, updated_by=admin.id)
    except (CreditValidationError, ValueError) as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/credits/topups/{request_id}/approve")
def admin_approve_credit_topup(request_id: UUID, admin: User = Depends(require_roles("admin")), _: None = Depends(require_csrf), db: Session = Depends(get_db)) -> dict:
    try:
        row = approve_topup(db, request_id=request_id, approved_by=admin.id)
        db.commit()
        return {"id": str(row.id), "status": row.status, "creditsPaise": row.credits_paise}
    except CreditValidationError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/credits/topups/{request_id}/reject")
def admin_reject_credit_topup(request_id: UUID, payload: CreditRejectIn, _: User = Depends(require_roles("admin")), __: None = Depends(require_csrf), db: Session = Depends(get_db)) -> dict:
    try:
        row = reject_topup(db, request_id=request_id, rejection_reason=payload.rejection_reason)
        db.commit()
        return {"id": str(row.id), "status": row.status}
    except CreditValidationError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/credits/adjust")
def admin_adjust_credits(payload: CreditAdjustmentIn, admin: User = Depends(require_roles("admin")), _: None = Depends(require_csrf), db: Session = Depends(get_db)) -> dict:
    try:
        row = add_credits(db, organization_id=payload.organization_id, amount=payload.amount_paise, transaction_type="ADMIN_ADJUSTMENT", description="Admin credit adjustment", reason=payload.reason, created_by=admin.id)
        db.commit()
        return {"transactionId": str(row.id), "balanceAfterPaise": row.balance_after_paise}
    except CreditValidationError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.put("/organizations/{organization_id}/credit-deduction-mode")
def update_credit_deduction_mode(organization_id: UUID, mode: Literal["AUTOMATIC_PER_REGISTRATION"], _: User = Depends(require_roles("admin")), __: None = Depends(require_csrf), db: Session = Depends(get_db)) -> dict:
    organization = db.scalar(select(Organization).where(Organization.id == organization_id).with_for_update())
    if organization is None:
        raise HTTPException(status_code=404, detail="Organization not found")
    organization.credit_deduction_mode = mode
    db.commit()
    return {"organizationId": str(organization.id), "creditDeductionMode": mode}



@router.post("/credits/events/{event_id}/discount")
def discount_event_credits(event_id: UUID, payload: CreditReasonIn, admin: User = Depends(require_roles("admin")), _: None = Depends(require_csrf), db: Session = Depends(get_db)) -> dict:
    try:
        row = credit_event_discount(db, event_id=event_id, amount_paise=payload.amount_paise, reason=payload.reason.strip(), created_by=admin.id, source_id=str(payload.idempotency_key)); db.commit()
        return {"transactionId": str(row.id), "amountPaise": row.amount_paise, "balanceAfterPaise": row.balance_after_paise}
    except CreditValidationError as exc:
        db.rollback(); raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/credits/events/{event_id}/summary")
def credit_event_summary(event_id: UUID, _: User = Depends(require_roles("admin")), db: Session = Depends(get_db)) -> dict:
    try:
        return event_settlement_summary(db, event_id=event_id)
    except CreditValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
