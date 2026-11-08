from __future__ import annotations

import datetime as dt
from html import escape as escape_html
import io
import re
from urllib.parse import urlparse
from uuid import UUID
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, File, Header, HTTPException, Query, Request, UploadFile, status
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import get_authorized_event, get_authorized_organization, get_client_ip, get_current_user, require_csrf, require_roles
from app.config import get_settings
from app.infrastructure.storage.factory import get_storage_service
from app.schemas.checkins import CheckpointCreateIn, CheckpointUpdateIn
from app.schemas.registrations import CategoryTransferIn, ManualRegistrationCreateIn, PaymentDecisionIn
from app.services.auth_service import utc_now
from app.services.credit_service import CreditValidationError, get_balance, get_credit_payment_settings, request_topup
from app.services.payment_service import normalize_upi_id
from app.services.organizer_payment_security import submit_destination
from app.services.checkpoint_service import (
    create_event_checkpoint,
    delete_event_checkpoint,
    get_event_checkin_matrix,
    get_registration_checkin_timeline,
    list_event_checkpoints,
    update_event_checkpoint,
)
from app.services.rate_limit_service import RateLimitExceeded, enforce_payment_decision_limit
from app.services.registration_service import (
    CsvExportTooLargeError,
    decide_registration_payment,
    export_organizer_registrations_csv,
    export_organizer_addons_csv,
    list_organizer_registrations,
    serialize_organizer_registration,
    create_manual_registration,
    pickup_point_summary,
    transfer_registration_category,
    list_waitlist,
    load_registration_batch,
    promote_waitlist_entry,
    cancel_organizer_registration,
    _confirmation_token,
    confirmation_token_expires_at,
    hash_opaque_token,
)
from app.services.waitlist_service import resend_offer
from app.services.email_service import send_registration_confirmation
from app.services.image_validation import ImageValidationError
from app.services.media_service import resolve_media_url, upload_media
from app.services.storage_service import StorageError, StorageMetadata
from app.services.audit_service import record_audit
from db import get_db
from models import CreditTopupRequest, CreditTransaction, EmailLog, Event, Organization, OrganizationMember, OrganizationPaymentDestination, OrganizationVerificationDocument, OrganizationVerificationSubmission, Refund, Registration, Ticket, User, WaitlistEntry

router = APIRouter()


@router.get("/events/{event_id}/waitlist")
def organizer_waitlist(event_id: UUID, user: User = Depends(require_roles("organizer", "admin")), db: Session = Depends(get_db)) -> dict:
    entries = list_waitlist(db, user, event_id)
    ids = [str(item.id) for item in entries]
    ticket_ids = {item.ticket_id for item in entries if item.ticket_id}
    tickets = {ticket.id: ticket for ticket in db.scalars(select(Ticket).where(Ticket.id.in_(ticket_ids))).all()} if ticket_ids else {}
    sent_refs = set(db.scalars(select(EmailLog.reference_id).where(EmailLog.reference_type.in_(("waitlist_joined", "waitlist_offer")), EmailLog.reference_id.in_(ids), EmailLog.status == "sent")).all()) if ids else set()
    return {"items": [{"id": str(item.id), "name": item.name, "email": item.email, "phone": item.phone, "position": item.position, "status": item.status, "ticketName": tickets[item.ticket_id].name if item.ticket_id in tickets else None, "ticketPricePaise": tickets[item.ticket_id].price if item.ticket_id in tickets else None, "registrationId": str(item.registration_id) if item.registration_id else None, "promotedAt": item.promoted_at, "paymentDueAt": item.payment_due_at, "waivePayment": item.waive_payment, "emailSent": str(item.id) in sent_refs or (item.offer_email_sent if item.status == "offered" else item.joined_email_sent)} for item in entries]}


class WaitlistPromotionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    waive_payment: bool = False


class RegistrationCancellationIn(BaseModel):
    reason: str = Field(min_length=3, max_length=120)


class PaymentLinkRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    send_email: bool = True


@router.post("/events/{event_id}/registrations/{registration_id}/send-payment-link")
def send_registration_payment_link(event_id: UUID, registration_id: UUID, payload: PaymentLinkRequest, user: User = Depends(require_roles("organizer", "admin")), _: None = Depends(require_csrf), db: Session = Depends(get_db)) -> dict:
    from app.services.email_service import send_email
    event = get_authorized_event(db, user, event_id)
    registration = db.get(Registration, registration_id)
    if registration is None or registration.event_id != event_id:
        raise HTTPException(404, "Registration not found")
    if registration.payment_status in {"approved", "not_required"} or registration.status not in {"awaiting_payment", "pending"}:
        raise HTTPException(409, "This registration does not need payment")
    recipient = registration.participant.email if registration.participant else None
    if payload.send_email and not recipient:
        raise HTTPException(422, "This participant has no email address")
    batch = load_registration_batch(db, registration)
    payable_batch = [item for item in batch if item.status in {"awaiting_payment", "pending", "pending_verification"} and item.payment_status not in {"approved", "not_required"}]
    primary = payable_batch[0] if payable_batch else registration
    token = _confirmation_token()
    primary.confirmation_token_hash = hash_opaque_token(token)
    primary.confirmation_token_expires_at = confirmation_token_expires_at()
    db.commit()
    origin = get_settings().frontend_origins[0].rstrip("/")
    payment_url = f"{origin}/checkout/{event.id}?confirmation_token={token}"
    amount_paise = sum((item.participant_total_paise or item.total_amount_paise or 0) for item in payable_batch) or (registration.participant_total_paise or registration.total_amount_paise or 0)
    payment_message = f"Hi {registration.participant.name if registration.participant else 'there'},\n\nYour registration for {event.name} is awaiting payment. Please complete the payment of ₹{(amount_paise / 100):,.2f} using this secure link:\n\n{payment_url}\n\nSportPass ID: {primary.registration_reference}\n\nOnce payment is completed and verified, your registration will be confirmed."
    if not payload.send_email:
        return {"registrationId": str(registration.id), "paymentUrl": payment_url, "paymentMessage": payment_message, "emailStatus": "NOT_SENT", "message": "Payment message prepared"}
    result = send_email(db, recipient=recipient, subject=f"Complete your payment for {event.name}", body=payment_message, email_type="PAYMENT_LINK", reference_type="REGISTRATION", reference_id=str(registration.id), event_id=event.id)
    return {"registrationId": str(registration.id), "paymentUrl": payment_url, "paymentMessage": payment_message, "emailStatus": result.status, "message": result.message}


@router.post("/events/{event_id}/registrations/{registration_id}/cancel")
def cancel_organizer_registration_endpoint(event_id: UUID, registration_id: UUID, payload: RegistrationCancellationIn, background_tasks: BackgroundTasks, user: User = Depends(require_roles("organizer", "admin")), _: None = Depends(require_csrf), db: Session = Depends(get_db)) -> dict:
    get_authorized_event(db, user, event_id)
    try:
        registration, refund, offered_entry = cancel_organizer_registration(db, user, event_id, registration_id, reason=payload.reason)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    # Notifications were durably queued in the cancellation transaction.
    # The recovery worker is the sole sender, including after API restarts.
    return {"registrationId": str(registration.id), "status": registration.status, "refund": {"id": str(refund.id), "status": refund.status, "requestedAmountPaise": refund.requested_refund_amount} if refund else None, "capacityReleased": registration.quantity, "waitlistInvited": bool(offered_entry)}


@router.post("/waitlist/{entry_id}/cancel")
def organizer_cancel_waitlist(entry_id: UUID, user: User = Depends(require_roles("organizer", "admin")), _: None = Depends(require_csrf), db: Session = Depends(get_db)):
    from models import WaitlistEntry, Ticket
    entry = db.get(WaitlistEntry, entry_id)
    if entry is None:
        raise HTTPException(404, "Waiting list entry not found")
    get_authorized_event(db, user, entry.event_id)
    db.scalar(select(Event).where(Event.id == entry.event_id).with_for_update())
    db.refresh(entry)
    if entry.status == "cancelled":
        return {"status": entry.status}
    if entry.status not in {"waiting", "offered"}:
        raise HTTPException(409, "Manage completed checkouts from registrations")
    if entry.status == "offered":
        ticket = db.scalar(select(Ticket).where(Ticket.id == entry.ticket_id).with_for_update())
        ticket.quantity_reserved = max(0, ticket.quantity_reserved - 1)
    entry.status = "cancelled"
    record_audit(db, actor_user_id=user.id, action="waitlist_cancelled", resource_type="waitlist_entry", resource_id=entry.id)
    db.commit()
    return {"status": entry.status}


@router.post("/waitlist/{entry_id}/promote")
def organizer_promote_waitlist(entry_id: UUID, payload: WaitlistPromotionIn, request: Request, user: User = Depends(require_roles("organizer", "admin")), _: None = Depends(require_csrf), db: Session = Depends(get_db)) -> dict:
    try:
        entry = promote_waitlist_entry(db, user, entry_id, waive_payment=payload.waive_payment)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    worker = getattr(request.app.state, "waitlist_worker", None)
    if worker is not None:
        worker[2].set()
    return {"waitlistEntryId": str(entry.id), "status": entry.status, "expiresAt": entry.payment_due_at, "waivePayment": entry.waive_payment, "emailStatus": "sending" if worker is not None else "queued"}


@router.post("/waitlist/{entry_id}/resend")
def organizer_resend_waitlist(entry_id: UUID, request: Request, user: User = Depends(require_roles("organizer", "admin")), _: None = Depends(require_csrf), db: Session = Depends(get_db)) -> dict:
    try:
        entry = resend_offer(db, user, entry_id)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    worker = getattr(request.app.state, "waitlist_worker", None)
    if worker is not None:
        worker[2].set()
    return {"waitlistEntryId": str(entry.id), "status": entry.status, "expiresAt": entry.payment_due_at, "waivePayment": entry.waive_payment, "emailStatus": "sending" if worker is not None else "queued"}

VERIFICATION_DOCUMENT_TYPES = {
    "BUSINESS_REGISTRATION", "GST_CERTIFICATE", "UDYAM_CERTIFICATE",
    "ASSOCIATION_PROOF", "BANK_OR_UPI_PROOF", "PAN_CARD", "OTHER",
}
VERIFICATION_DOCUMENT_MIME = {
    "application/pdf": ("pdf", lambda data: data.startswith(b"%PDF-")),
    "image/png": ("png", lambda data: data.startswith(b"\x89PNG\r\n\x1a\n")),
    "image/jpeg": ("jpg", lambda data: data.startswith(b"\xff\xd8\xff")),
    "image/webp": ("webp", lambda data: len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"),
}

class CreditTopupIn(BaseModel):
    organization_id: UUID
    amount_paise: int = Field(gt=0)
    utr_reference: str = Field(min_length=3, max_length=160)
    screenshot: str | None = Field(default=None, max_length=2000)
    payment_method: Literal["UPI"] = "UPI"

def _credit_org_ids(db: Session, user: User) -> list[UUID]:
    if user.role == "admin":
        return list(db.scalars(select(Organization.id).where(Organization.status == "active")).all())
    return list(db.scalars(select(Organization.id).join(OrganizationMember, OrganizationMember.organization_id == Organization.id).where(OrganizationMember.user_id == user.id, OrganizationMember.member_role == "organizer", Organization.status == "active")).all())


def organizer_payment_filters(event_id: UUID | None = None, date_from: dt.date | None = None,
    date_to: dt.date | None = None, search: str = Query(default="", max_length=120),
    status: Literal["all", "successful", "awaiting", "needs_review", "paid_needs_review", "refund_in_progress", "refunded", "partially_refunded", "expired", "failed"] = "all",
    environment: Literal["production", "sandbox"] = "production",
    user: User = Depends(require_roles("organizer", "admin")), db: Session = Depends(get_db)) -> dict:
    org_ids = _credit_org_ids(db, user)
    if event_id:
        event = get_authorized_event(db, user, event_id)
        if event.organization_id not in org_ids:
            raise HTTPException(status_code=404, detail="Event not found")
    if date_from and date_to and date_from > date_to or date_to == dt.date.max:
        raise HTTPException(status_code=422, detail="Choose a valid date range")
    return dict(event_id=event_id, date_from=date_from, date_to=date_to, search=search,
        status="needs_review" if status == "paid_needs_review" else status,
        environment=environment, organization_ids=org_ids)


@router.get("/payments")
def organizer_payments(filters: dict = Depends(organizer_payment_filters),
    page: int = Query(default=1, ge=1), db: Session = Depends(get_db)) -> dict:
    from app.services.cashfree_ledger_service import cashfree_ledger
    return cashfree_ledger(db, page=page, **filters)


@router.get("/payments/export")
def organizer_payments_export(filters: dict = Depends(organizer_payment_filters), db: Session = Depends(get_db)) -> Response:
    from app.services.cashfree_ledger_service import cashfree_ledger_csv
    return Response("".join(cashfree_ledger_csv(db, organizer_view=True, **filters)), media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="event-payments.csv"', "Cache-Control": "no-store"})


@router.get("/payments/overview")
def organizer_payments_overview(event_id: UUID | None = None,
    environment: Literal["production", "sandbox"] = "production",
    user: User = Depends(require_roles("organizer", "admin")), db: Session = Depends(get_db)) -> dict:
    from app.services.organizer_settlement_service import organizer_report_summary, settlement_summary
    from models import OrganizerSettlement
    org_ids = _credit_org_ids(db, user)
    events = db.scalars(select(Event).where(Event.organization_id.in_(org_ids)).order_by(Event.name, Event.id)).all()
    if event_id and event_id not in {e.id for e in events}:
        raise HTTPException(status_code=404, detail="Event not found")
    selected = [e for e in events if not event_id or e.id == event_id]
    totals = dict(organizerPayablePaise=0, settledAmountPaise=0, outstandingAmountPaise=0, pendingSettlementPaise=0,
        totalRegistrationCount=0, paidRegistrationCount=0, organizerAmountPaise=0, refundsPaise=0, netOrganizerAmountPaise=0)
    if environment == "sandbox":
        return {"events": [{"id": str(e.id), "name": e.name, "paymentMode": e.payment_collection_method} for e in events],
            "summary": totals, "eventReports": [], "payouts": [], "environment": "sandbox", "settlementEligible": False}
    event_reports = []
    for event in sorted(selected, key=lambda e: str(e.id)):
        summary = settlement_summary(db, event_id=event.id)
        for key in totals:
            if key in summary:
                totals[key] += summary[key]
        report = organizer_report_summary(db, event_id=event.id)
        event_reports.append(report)
        for key in ("totalRegistrationCount", "paidRegistrationCount", "organizerAmountPaise", "refundsPaise", "netOrganizerAmountPaise"):
            totals[key] += report[key]
    payouts = db.scalars(select(OrganizerSettlement).where(OrganizerSettlement.event_id.in_([e.id for e in selected]),
        OrganizerSettlement.organizer_id.in_(org_ids)).order_by(OrganizerSettlement.settlement_date.desc(), OrganizerSettlement.id)).all()
    names = {e.id: e.name for e in events}
    return {"events": [{"id": str(e.id), "name": e.name, "paymentMode": e.payment_collection_method} for e in events],
        "summary": totals, "eventReports": event_reports, "payouts": [{"id": str(p.id), "eventName": names[p.event_id], "amountPaise": p.amount_paise,
            "status": p.status, "method": p.method, "reference": p.reference_number, "date": p.settlement_date} for p in payouts],
        "environment": "production", "settlementEligible": True}


class OrganizationProfileIn(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    organization_type: str = Field(min_length=2, max_length=80)
    city: str = Field(min_length=2, max_length=120)
    state: str = Field(min_length=2, max_length=100)
    description: str | None = Field(default=None, max_length=2000)
    website: str | None = Field(default=None, max_length=320)

    @field_validator("name", "organization_type", "city", "state")
    @classmethod
    def normalize_required_text(cls, value: str, info) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError(f"{info.field_name.replace('_', ' ').capitalize()} is required")
        return normalized

    @field_validator("description", "website")
    @classmethod
    def normalize_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None

    @field_validator("website")
    @classmethod
    def validate_website(cls, value: str | None) -> str | None:
        if value is None:
            return None
        parsed = urlparse(value)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("Website must be a complete http:// or https:// URL")
        return value


def _serialize_organization(organization: Organization, storage=None) -> dict:
    # Treat legacy profiles as complete when their required fields are present.
    # The completion timestamp was added later and may be null for organizations
    # that finished setup before that migration.
    onboarding_complete = bool(organization.organization_type and organization.city and organization.state)
    return {
        "id": str(organization.id),
        "name": organization.name,
        "organizationType": organization.organization_type,
        "city": organization.city,
        "state": organization.state,
        "description": organization.description,
        "website": organization.website,
        "logoUrl": resolve_media_url(organization.logo_url, storage, get_settings().storage_signed_url_ttl_seconds),
        "status": organization.status,
        "onboardingStatus": "completed" if onboarding_complete else "pending",
        "onboardingCompletedAt": organization.onboarding_completed_at.isoformat() if onboarding_complete else None,
        "allowDirectUpi": organization.allow_direct_upi,
        "allowCashfree": organization.allow_cashfree,
        "paidVerificationStatus": organization.paid_verification_status,
    }


@router.get("/organizations")
def list_my_organizations(
    user: User = Depends(require_roles("organizer", "admin")),
    db: Session = Depends(get_db),
    storage=Depends(get_storage_service),
) -> list[dict]:
    if user.role == "admin":
        organizations = db.scalars(select(Organization).order_by(Organization.created_at.desc())).all()
    else:
        organizations = db.scalars(
            select(Organization)
            .join(OrganizationMember, OrganizationMember.organization_id == Organization.id)
            .where(OrganizationMember.user_id == user.id, Organization.status == "active")
            .order_by(Organization.created_at.desc())
        ).all()
    return [_serialize_organization(item, storage) for item in organizations]


@router.get("/organizations/{organization_id}")
def get_my_organization(
    organization_id: UUID,
    user: User = Depends(require_roles("organizer", "admin")),
    db: Session = Depends(get_db),
    storage=Depends(get_storage_service),
) -> dict:
    try:
        organization = get_authorized_organization(db, user, organization_id)
    except HTTPException:
        raise
    return _serialize_organization(organization, storage)


@router.put("/organizations/{organization_id}")
def update_my_organization(
    organization_id: UUID,
    payload: OrganizationProfileIn,
    user: User = Depends(require_roles("organizer", "admin")),
    _: None = Depends(require_csrf),
    db: Session = Depends(get_db),
    storage=Depends(get_storage_service),
) -> dict:
    try:
        organization = get_authorized_organization(db, user, organization_id)
    except HTTPException:
        raise
    organization.name = payload.name
    organization.organization_type = payload.organization_type
    organization.city = payload.city
    organization.state = payload.state
    organization.description = payload.description
    organization.website = payload.website
    organization.onboarding_completed_at = utc_now()
    db.commit()
    db.refresh(organization)
    return _serialize_organization(organization, storage)


class PaidVerificationIn(BaseModel):
    pan_number: str = Field(min_length=10, max_length=10)
    name_as_per_pan: str = Field(min_length=2, max_length=200)
    gst_registered: bool = Field(default=False)
    gst_number: str | None = Field(default=None, max_length=15)
    billing_name: str = Field(min_length=2, max_length=200)
    billing_address: str = Field(min_length=5, max_length=1000)
    billing_city: str = Field(min_length=2, max_length=120)
    billing_state: str = Field(min_length=2, max_length=120)
    billing_pincode: str = Field(min_length=6, max_length=10)
    accept_terms: bool = Field(...)
    terms_accepted_at: str | None = Field(default=None, description="ISO format timestamp when terms were accepted")
    terms_version: str = Field(default="2026-10-05", min_length=1, max_length=40)
    requested_payment_methods: list[Literal["DIRECT_UPI", "CASHFREE"]] = Field(default_factory=list, max_length=2)
    upi_id: str | None = Field(default=None, max_length=320)
    payee_name: str | None = Field(default=None, max_length=200)

    @field_validator("pan_number")
    @classmethod
    def _valid_pan(cls, value: str) -> str:
        normalized = value.strip().upper()
        if not re.fullmatch(r"[A-Z]{5}[0-9]{4}[A-Z]", normalized):
            raise ValueError("Enter a valid PAN")
        return normalized

    @field_validator("gst_number")
    @classmethod
    def _require_gst_when_registered(cls, value: str | None, info) -> str | None:
        if not info.data.get("gst_registered"):
            return None
        normalized = value.strip().upper() if value else ""
        if not re.fullmatch(r"[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]", normalized):
            raise ValueError("Enter a valid GSTIN")
        return normalized

    @field_validator("requested_payment_methods")
    @classmethod
    def _valid_payment_methods(cls, value: list[str]) -> list[str]:
        if not value or len(set(value)) != len(value):
            raise ValueError("Select Direct UPI, Cashfree, or both")
        return value


class PaymentMethodRequestIn(BaseModel):
    requested_payment_methods: list[Literal["DIRECT_UPI", "CASHFREE"]] = Field(min_length=1, max_length=2)
    upi_id: str | None = Field(default=None, max_length=320)
    payee_name: str | None = Field(default=None, max_length=200)

    @field_validator("requested_payment_methods")
    @classmethod
    def _unique_methods(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("Select each payment method only once")
        return value


@router.get("/organizations/{organization_id}/paid-verification")
def get_paid_verification_status(
    organization_id: UUID,
    user: User = Depends(require_roles("organizer", "admin")),
    db: Session = Depends(get_db),
) -> dict:
    """Get the paid verification status of an organization."""
    organization = get_authorized_organization(db, user, organization_id)
    destination = db.scalar(select(OrganizationPaymentDestination).where(OrganizationPaymentDestination.organization_id == organization.id).order_by(OrganizationPaymentDestination.created_at.desc()).limit(1))

    return {
        "organizationId": str(organization.id),
        "organizationName": organization.name,
        "organizationType": organization.organization_type,
        "city": organization.city,
        "state": organization.state,
        "paidVerificationStatus": organization.paid_verification_status,
        "panNumber": organization.pan_number,
        "nameAsPerPan": organization.name_as_per_pan,
        "gstRegistered": organization.gst_registered,
        "gstNumber": organization.gst_number,
        "billingName": organization.billing_name,
        "billingAddress": organization.billing_address,
        "billingCity": organization.billing_city,
        "billingState": organization.billing_state,
        "billingPincode": organization.billing_pincode,
        "submittedAt": organization.paid_verification_submitted_at.isoformat() if organization.paid_verification_submitted_at else None,
        "reviewedAt": organization.paid_verification_reviewed_at.isoformat() if organization.paid_verification_reviewed_at else None,
        "rejectionReason": organization.paid_verification_rejection_reason,
        "suspensionReason": organization.paid_verification_suspension_reason,
        "suspendedAt": organization.paid_verification_suspended_at.isoformat() if organization.paid_verification_suspended_at else None,
        "requestedPaymentMethods": organization.requested_payment_methods or [],
        "upiId": destination.upi_id if destination else None,
        "payeeName": destination.payee_name if destination else None,
        "directUpiDestinationStatus": destination.status if destination else None,
        "allowDirectUpi": organization.allow_direct_upi,
        "allowCashfree": organization.allow_cashfree,
    }


@router.post("/organizations/{organization_id}/payment-methods/request", status_code=status.HTTP_201_CREATED)
def request_additional_payment_methods(
    organization_id: UUID,
    payload: PaymentMethodRequestIn,
    user: User = Depends(require_roles("organizer", "admin")),
    _: None = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict:
    """Request a further payment method without interrupting existing paid access."""
    organization = get_authorized_organization(db, user, organization_id)
    if organization.paid_verification_status != "VERIFIED":
        raise HTTPException(status_code=409, detail="Complete paid verification before requesting another payment method")
    requested = set(organization.requested_payment_methods or [])
    methods = set(payload.requested_payment_methods)
    unavailable = {"DIRECT_UPI" for method in methods if method == "DIRECT_UPI" and not organization.allow_direct_upi}
    unavailable.update({"CASHFREE" for method in methods if method == "CASHFREE" and not organization.allow_cashfree})
    if not unavailable:
        raise HTTPException(status_code=409, detail="The selected payment method is already enabled")
    if "CASHFREE" in unavailable:
        has_pan_card = db.scalar(select(OrganizationVerificationDocument.id).where(
            OrganizationVerificationDocument.organization_id == organization.id,
            OrganizationVerificationDocument.document_type == "PAN_CARD",
        ).limit(1)) is not None
        if not has_pan_card:
            raise HTTPException(status_code=422, detail="Upload the PAN card before requesting the payment gateway")
    if "DIRECT_UPI" in unavailable:
        if not payload.upi_id or not payload.payee_name:
            raise HTTPException(status_code=422, detail="UPI ID and payee name are required for Direct UPI")
        try:
            normalize_upi_id(payload.upi_id)
            if not 2 <= len(payload.payee_name.strip()) <= 200:
                raise ValueError
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Enter a valid UPI ID and payee name") from exc
        submit_destination(db, organization_id=organization.id, upi_id=payload.upi_id, payee_name=payload.payee_name, actor_user_id=user.id)
    organization.requested_payment_methods = sorted(requested | unavailable)
    record_audit(db, actor_user_id=user.id, action="additional_payment_method_requested",
        resource_type="organization", resource_id=organization.id,
        metadata={"requested_payment_methods": sorted(unavailable)})
    db.commit()
    return {"organizationId": str(organization.id), "requestedPaymentMethods": organization.requested_payment_methods}


@router.post("/organizations/{organization_id}/paid-verification", status_code=status.HTTP_201_CREATED)
def submit_paid_verification(
    organization_id: UUID,
    payload: PaidVerificationIn,
    user: User = Depends(require_roles("organizer", "admin")),
    _: None = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict:
    """Submit paid organizer verification details."""
    if not payload.accept_terms:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="You must accept the Organizer Terms to proceed")
    
    organization = get_authorized_organization(db, user, organization_id)
    has_pan_card = db.scalar(select(OrganizationVerificationDocument.id).where(
        OrganizationVerificationDocument.organization_id == organization.id,
        OrganizationVerificationDocument.document_type == "PAN_CARD",
    ).limit(1)) is not None
    if not has_pan_card:
        raise HTTPException(status_code=422, detail="Upload the PAN card before submitting paid payment access")
    methods = list(dict.fromkeys(payload.requested_payment_methods))
    if "DIRECT_UPI" in methods:
        if not payload.upi_id or not payload.payee_name:
            raise HTTPException(status_code=422, detail="UPI ID and payee name are required for Direct UPI")
        try:
            normalize_upi_id(payload.upi_id)
            if not 2 <= len(payload.payee_name.strip()) <= 200:
                raise ValueError
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Enter a valid UPI ID and payee name") from exc
    
    # Check if already verified or under review
    if organization.paid_verification_status in ("UNDER_REVIEW", "VERIFIED"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Paid verification is already {organization.paid_verification_status.lower().replace('_', ' ')}"
        )
    
    # Update organization with verification details
    organization.pan_number = payload.pan_number
    organization.name_as_per_pan = payload.name_as_per_pan.strip()
    organization.gst_registered = payload.gst_registered
    organization.gst_number = payload.gst_number if payload.gst_registered else None
    organization.billing_name = payload.billing_name.strip()
    organization.billing_address = payload.billing_address.strip()
    organization.billing_city = payload.billing_city.strip()
    organization.billing_state = payload.billing_state.strip()
    organization.billing_pincode = payload.billing_pincode.strip()
    organization.paid_verification_status = "UNDER_REVIEW"
    organization.requested_payment_methods = methods
    organization.paid_verification_submitted_at = utc_now()
    # The server records the acceptance event; a client-provided timestamp is not
    # trusted as legal/audit evidence.
    accepted_at = utc_now()
    submission = OrganizationVerificationSubmission(
        organization_id=organization.id, organization_type=organization.organization_type,
        pan_number=organization.pan_number, name_as_per_pan=organization.name_as_per_pan,
        gst_registered=organization.gst_registered, gst_number=organization.gst_number,
        billing_name=organization.billing_name, billing_address=organization.billing_address,
        billing_city=organization.billing_city, billing_state=organization.billing_state,
        billing_pincode=organization.billing_pincode, status="UNDER_REVIEW",
        submitted_at=organization.paid_verification_submitted_at, terms_accepted_at=accepted_at,
        terms_version=payload.terms_version,
    )
    db.add(submission)
    db.flush()
    if "DIRECT_UPI" in methods:
        submit_destination(db, organization_id=organization.id, upi_id=payload.upi_id or "", payee_name=payload.payee_name or "", actor_user_id=user.id)
    
    record_audit(
        db,
        actor_user_id=user.id,
        action="paid_verification_submitted",
        resource_type="organization",
        resource_id=submission.id,
        metadata={
            "organization_id": str(organization.id),
            "status": "UNDER_REVIEW",
            "terms_accepted": payload.accept_terms,
        },
    )
    
    db.commit()
    return {
        "organizationId": str(organization.id),
        "paidVerificationStatus": organization.paid_verification_status,
        "submittedAt": organization.paid_verification_submitted_at.isoformat(),
    }


@router.get("/organizations/{organization_id}/paid-verification/history")
def get_paid_verification_history(
    organization_id: UUID,
    user: User = Depends(require_roles("organizer", "admin")),
    db: Session = Depends(get_db),
) -> list[dict]:
    get_authorized_organization(db, user, organization_id)
    submissions = db.scalars(
        select(OrganizationVerificationSubmission)
        .where(OrganizationVerificationSubmission.organization_id == organization_id)
        .order_by(OrganizationVerificationSubmission.submitted_at.desc())
    ).all()
    return [{
        "id": str(item.id),
        "status": item.status,
        "submittedAt": item.submitted_at.isoformat(),
        "reviewedAt": item.reviewed_at.isoformat() if item.reviewed_at else None,
        "rejectionReason": item.rejection_reason,
        "termsAcceptedAt": item.terms_accepted_at.isoformat(),
        "termsVersion": item.terms_version,
    } for item in submissions]


@router.get("/organizations/{organization_id}/paid-verification/documents")
def list_verification_documents(
    organization_id: UUID,
    user: User = Depends(require_roles("organizer", "admin")),
    db: Session = Depends(get_db),
    storage=Depends(get_storage_service),
) -> list[dict]:
    get_authorized_organization(db, user, organization_id)
    settings = get_settings()
    rows = db.scalars(select(OrganizationVerificationDocument).where(
        OrganizationVerificationDocument.organization_id == organization_id
    ).order_by(OrganizationVerificationDocument.created_at.desc())).all()
    return [{
        "id": str(row.id), "documentType": row.document_type,
        "filename": row.original_filename, "contentType": row.content_type,
        "sizeBytes": row.size_bytes, "createdAt": row.created_at.isoformat(),
        "readUrl": storage.get_read_url(row.object_key, settings.storage_signed_url_ttl_seconds),
    } for row in rows]


@router.post("/organizations/{organization_id}/paid-verification/documents", status_code=201)
def upload_verification_document(
    organization_id: UUID,
    document_type: str,
    file: UploadFile = File(...),
    user: User = Depends(require_roles("organizer", "admin")),
    _: None = Depends(require_csrf),
    db: Session = Depends(get_db),
    storage=Depends(get_storage_service),
) -> dict:
    organization = get_authorized_organization(db, user, organization_id)
    normalized_type = document_type.strip().upper()
    if normalized_type not in VERIFICATION_DOCUMENT_TYPES:
        raise HTTPException(422, "Unsupported verification document type")
    settings = get_settings()
    payload = file.file.read(settings.storage_max_upload_bytes + 1)
    if not payload or len(payload) > settings.storage_max_upload_bytes:
        raise HTTPException(422, "Document must be non-empty and within the upload size limit")
    declared_type = (file.content_type or "").lower()
    rule = VERIFICATION_DOCUMENT_MIME.get(declared_type)
    if rule is None or not rule[1](payload):
        raise HTTPException(422, "Upload a valid PDF, PNG, JPEG, or WebP document")
    metadata = StorageMetadata(content_type=declared_type, extension=rule[0], size_bytes=len(payload),
        width=0, height=0, purpose="verification")
    try:
        object_key = storage.put_private(io.BytesIO(payload), metadata)
    except Exception as exc:
        raise HTTPException(503, "Document storage is temporarily unavailable") from exc
    document = OrganizationVerificationDocument(
        organization_id=organization.id, document_type=normalized_type,
        original_filename=(file.filename or "document")[:255], object_key=object_key,
        content_type=declared_type, size_bytes=len(payload), uploaded_by=user.id,
    )
    try:
        db.add(document)
        db.flush()
        record_audit(db, actor_user_id=user.id, action="verification_document_uploaded",
            resource_type="organization_verification_document", resource_id=document.id,
            metadata={"organization_id": str(organization.id), "document_type": normalized_type,
                      "content_type": declared_type, "size_bytes": len(payload)})
        db.commit()
    except Exception:
        db.rollback()
        storage.remove(object_key)
        raise
    return {"id": str(document.id), "documentType": document.document_type, "filename": document.original_filename}


@router.delete("/organizations/{organization_id}/paid-verification/documents/{document_id}")
def delete_verification_document(
    organization_id: UUID,
    document_id: UUID,
    user: User = Depends(require_roles("organizer", "admin")),
    _: None = Depends(require_csrf),
    db: Session = Depends(get_db),
    storage=Depends(get_storage_service),
) -> dict:
    get_authorized_organization(db, user, organization_id)
    document = db.scalar(select(OrganizationVerificationDocument).where(
        OrganizationVerificationDocument.id == document_id,
        OrganizationVerificationDocument.organization_id == organization_id,
    ).with_for_update())
    if document is None:
        raise HTTPException(404, "Verification document not found")
    object_key = document.object_key
    record_audit(db, actor_user_id=user.id, action="verification_document_deleted",
        resource_type="organization_verification_document", resource_id=document.id,
        metadata={"organization_id": str(organization_id), "document_type": document.document_type})
    db.delete(document)
    db.commit()
    try:
        storage.remove(object_key)
    except Exception:
        pass
    return {"removed": True}


@router.get("/me")
def organizer_me(user: User = Depends(get_current_user)) -> dict:
    return {"id": str(user.id), "name": user.name, "email": user.email, "role": user.role}


@router.get("/events/{event_id}/checkpoints")
def event_checkpoints(
    event_id: UUID,
    user: User = Depends(require_roles("organizer", "admin")),
    db: Session = Depends(get_db),
) -> dict:
    try:
        return list_event_checkpoints(db, user, event_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post("/events/{event_id}/checkpoints", status_code=status.HTTP_201_CREATED)
def create_checkpoint(
    event_id: UUID,
    payload: CheckpointCreateIn,
    user: User = Depends(require_roles("organizer", "admin")),
    _: None = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict:
    try:
        checkpoint = create_event_checkpoint(
            db, user, event_id, name=payload.name, position=payload.position, addon_id=payload.addon_id
        )
        db.commit()
        return checkpoint
    except ValueError as exc:
        db.rollback()
        code = status.HTTP_404_NOT_FOUND if str(exc) == "Event not found" else status.HTTP_409_CONFLICT if "already exists" in str(exc) else status.HTTP_422_UNPROCESSABLE_ENTITY
        raise HTTPException(status_code=code, detail=str(exc)) from exc


@router.put("/events/{event_id}/checkpoints/{checkpoint_id}")
def update_checkpoint(
    event_id: UUID,
    checkpoint_id: UUID,
    payload: CheckpointUpdateIn,
    user: User = Depends(require_roles("organizer", "admin")),
    _: None = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict:
    try:
        checkpoint = update_event_checkpoint(db, user, event_id, checkpoint_id, name=payload.name, position=payload.position)
        db.commit()
        return checkpoint
    except ValueError as exc:
        db.rollback()
        code = status.HTTP_404_NOT_FOUND if str(exc) in {"Event not found", "Checkpoint not found"} else status.HTTP_409_CONFLICT if "already exists" in str(exc) else status.HTTP_422_UNPROCESSABLE_ENTITY
        raise HTTPException(status_code=code, detail=str(exc)) from exc


@router.delete("/events/{event_id}/checkpoints/{checkpoint_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_checkpoint(
    event_id: UUID,
    checkpoint_id: UUID,
    user: User = Depends(require_roles("organizer", "admin")),
    _: None = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> Response:
    try:
        delete_event_checkpoint(db, user, event_id, checkpoint_id)
        db.commit()
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except ValueError as exc:
        db.rollback()
        code = status.HTTP_404_NOT_FOUND if str(exc) in {"Event not found", "Checkpoint not found"} else status.HTTP_409_CONFLICT
        raise HTTPException(status_code=code, detail=str(exc)) from exc


@router.get("/events/{event_id}/check-in-matrix")
def event_checkin_matrix(
    event_id: UUID,
    user: User = Depends(require_roles("organizer", "admin")),
    db: Session = Depends(get_db),
) -> dict:
    try:
        return get_event_checkin_matrix(db, user, event_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/events/{event_id}/pickup-summary")
def event_pickup_summary(
    event_id: UUID,
    status_filter: str | None = Query(default="all", alias="status", max_length=30),
    payment_status: str | None = Query(default=None, max_length=30),
    check_in_status: str | None = Query(default="all", alias="check_in_status", max_length=30),
    user: User = Depends(require_roles("organizer", "admin")),
    db: Session = Depends(get_db),
) -> dict:
    """Participant-correct pickup counts across all of the event's registrations."""
    try:
        return pickup_point_summary(db, user, event_id, status_filter=status_filter,
                                    payment_status=payment_status, check_in_status=check_in_status)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/registrations/{registration_id}/check-in-timeline")
def registration_checkin_timeline(
    registration_id: UUID,
    user: User = Depends(require_roles("organizer", "admin")),
    db: Session = Depends(get_db),
) -> dict:
    try:
        return get_registration_checkin_timeline(db, user, registration_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post("/events/{event_id}/registrations/manual", status_code=201)
def create_manual_event_registration(
    event_id: UUID,
    payload: ManualRegistrationCreateIn,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key", max_length=200),
    user: User = Depends(require_roles("organizer", "admin")),
    _: None = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict:
    get_authorized_event(db, user, event_id)
    if payload.event_id != event_id:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Event id does not match the route")
    try:
        registration, event = create_manual_registration(db, user, payload, idempotency_key=idempotency_key)
    except ValueError as exc:
        db.rollback()
        code = status.HTTP_404_NOT_FOUND if str(exc) in {"Event or ticket not found", "Event is not available for registration"} else status.HTTP_422_UNPROCESSABLE_ENTITY
        raise HTTPException(status_code=code, detail=str(exc)) from exc
    return serialize_organizer_registration(registration, event)


@router.get("/registrations")
def organizer_registrations(
    event_id: UUID | None = None,
    category_id: UUID | None = None,
    ticket_id: UUID | None = None,
    status_filter: str | None = Query(default=None, alias="status", max_length=30),
    search: str | None = Query(default=None, alias="q", max_length=120),
    participant_search: str | None = Query(default=None, alias="participant", max_length=120),
    email_search: str | None = Query(default=None, alias="email", max_length=320),
    phone_search: str | None = Query(default=None, alias="phone", max_length=40),
    registration_reference: str | None = Query(default=None, alias="registration_reference", max_length=80),
    payment_status: str | None = Query(default=None, max_length=30),
    check_in_status: str | None = Query(default=None, alias="check_in_status", max_length=30),
    pickup_point_id: str | None = Query(default=None, max_length=64),
    page_size: int = Query(default=50, ge=1, le=500),
    legacy_limit: int | None = Query(default=None, alias="limit", ge=1, le=500),
    cursor: str | None = Query(default=None, max_length=512),
    user: User = Depends(require_roles("organizer", "admin")),
    db: Session = Depends(get_db),
) -> dict:
    try:
        return list_organizer_registrations(
            db,
            user,
            event_id=event_id,
            category_id=category_id,
            ticket_id=ticket_id,
            status_filter=status_filter,
            search=search,
            participant_search=participant_search,
            email_search=email_search,
            phone_search=phone_search,
            registration_reference=registration_reference,
            payment_status=payment_status,
            check_in_status=check_in_status,
            pickup_point_id=pickup_point_id,
            page_size=legacy_limit or page_size,
            cursor=cursor,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc


@router.get("/events/{event_id}/registrations.csv")
def export_registrations_csv(
    event_id: UUID,
    category_id: UUID | None = None,
    ticket_id: UUID | None = None,
    status_filter: str | None = Query(default=None, alias="status", max_length=30),
    search: str | None = Query(default=None, alias="q", max_length=120),
    participant_search: str | None = Query(default=None, alias="participant", max_length=120),
    email_search: str | None = Query(default=None, alias="email", max_length=320),
    phone_search: str | None = Query(default=None, alias="phone", max_length=40),
    registration_reference: str | None = Query(default=None, alias="registration_reference", max_length=80),
    payment_status: str | None = Query(default=None, max_length=30),
    check_in_status: str | None = Query(default=None, alias="check_in_status", max_length=30),
    pickup_point_id: str | None = Query(default=None, max_length=64),
    user: User = Depends(require_roles("organizer", "admin")),
    db: Session = Depends(get_db),
) -> Response:
    try:
        csv_content = export_organizer_registrations_csv(
            db,
            user,
            event_id=event_id,
            category_id=category_id,
            ticket_id=ticket_id,
            status_filter=status_filter,
            search=search,
            participant_search=participant_search,
            email_search=email_search,
            phone_search=phone_search,
            registration_reference=registration_reference,
            payment_status=payment_status,
            check_in_status=check_in_status,
            pickup_point_id=pickup_point_id,
        )
    except CsvExportTooLargeError as exc:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail=str(exc)) from exc
    except ValueError as exc:
        code = status.HTTP_404_NOT_FOUND if str(exc) == "Event not found" else status.HTTP_422_UNPROCESSABLE_ENTITY
        raise HTTPException(status_code=code, detail=str(exc)) from exc
    return Response(
        content=csv_content,
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="registrations-{event_id}.csv"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/events/{event_id}/addons.csv")
def export_addons_csv(event_id: UUID, user: User = Depends(require_roles("organizer", "admin")), db: Session = Depends(get_db)) -> Response:
    try:
        content = export_organizer_addons_csv(db, user, event_id=event_id)
    except CsvExportTooLargeError as exc:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return Response(content=content, media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="addons-{event_id}.csv"', "Cache-Control": "no-store"})


def _decide_registration(
    event_id: UUID,
    registration_id: UUID,
    decision: str,
    payload: PaymentDecisionIn,
    user: User,
    db: Session,
    client_ip: str,
    background_tasks: BackgroundTasks | None = None,
) -> dict:
    try:
        enforce_payment_decision_limit(
            db,
            registration_id=str(registration_id),
            user_id=str(user.id),
            client_ip=client_ip,
        )
        db.commit()
    except RateLimitExceeded as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
            headers={"Retry-After": str(exc.retry_after_seconds)},
        ) from exc
    try:
        confirmation_registration_ids: list[UUID] = []
        registration, event = decide_registration_payment(
            db,
            user,
            event_id,
            registration_id,
            decision=decision,
            reason=payload.reason,
            send_confirmation_emails=background_tasks is None,
            confirmation_registration_ids=confirmation_registration_ids,
        )
    except ValueError as exc:
        db.rollback()
        code = status.HTTP_404_NOT_FOUND if str(exc) == "Registration not found" else status.HTTP_409_CONFLICT
        raise HTTPException(status_code=code, detail=str(exc)) from exc
    if background_tasks is not None and decision == "approve":
        for approved_registration_id in confirmation_registration_ids:
            background_tasks.add_task(_send_registration_confirmation_background, approved_registration_id)
    return serialize_organizer_registration(registration, event)


def _send_registration_confirmation_background(registration_id: UUID) -> None:
    """Send the approval email after the organizer response has been returned."""
    from db import SessionLocal
    from app.services.email_service import send_registration_confirmation

    db = SessionLocal()
    try:
        registration = db.get(Registration, registration_id)
        if registration is not None:
            send_registration_confirmation(db, registration)
    except Exception:
        db.rollback()
    finally:
        db.close()


@router.post("/events/{event_id}/registrations/{registration_id}/approve")
def approve_registration(
    event_id: UUID,
    registration_id: UUID,
    request: Request,
    background_tasks: BackgroundTasks,
    payload: PaymentDecisionIn = PaymentDecisionIn(),
    user: User = Depends(require_roles("organizer", "admin")),
    _: None = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict:
    get_authorized_event(db, user, event_id)
    return _decide_registration(event_id, registration_id, "approve", payload, user, db, get_client_ip(request), background_tasks)


@router.post("/events/{event_id}/registrations/{registration_id}/reject")
def reject_registration(
    event_id: UUID,
    registration_id: UUID,
    payload: PaymentDecisionIn,
    request: Request,
    user: User = Depends(require_roles("organizer", "admin")),
    _: None = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict:
    get_authorized_event(db, user, event_id)
    return _decide_registration(event_id, registration_id, "reject", payload, user, db, get_client_ip(request))


@router.post("/events/{event_id}/registrations/{registration_id}/transfer-category")
def transfer_registration_category_endpoint(
    event_id: UUID,
    registration_id: UUID,
    payload: CategoryTransferIn,
    user: User = Depends(require_roles("organizer", "admin")),
    _: None = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict:
    """Transfer a participant to a different category / ticket within the same event.

    Returns the updated registration in the standard organiser serialisation.
    A 409 is returned for entry-type mismatches; a 404 if the registration or
    target ticket is not found. Sold-out targets are accepted with a warning
    embedded in the response body.
    """
    get_authorized_event(db, user, event_id)
    try:
        registration, event = transfer_registration_category(
            db,
            user,
            event_id,
            registration_id,
            target_ticket_id=payload.target_ticket_id,
            reason=payload.reason,
        )
    except ValueError as exc:
        msg = str(exc)
        if "not found" in msg.lower():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=msg) from exc
        if "already in this category" in msg.lower():
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=msg) from exc
        if "entry type mismatch" in msg.lower():
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=msg) from exc
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=msg) from exc
    result = serialize_organizer_registration(registration, event)
    # Surface a sold-out warning without blocking the response
    notes: list = registration.responses.get("__transfer_notes", [])
    sold_out_warning = any("⚠" in note for note in notes[-1:])
    result["transferWarning"] = (
        "Target category was at or over capacity at the time of transfer." if sold_out_warning else None
    )
    return result



@router.post("/organizations/{organization_id}/logo")
def upload_organization_logo(
    organization_id: UUID,
    request: Request,
    file: UploadFile = File(...),
    user: User = Depends(require_roles("organizer", "admin")),
    _: None = Depends(require_csrf),
    db: Session = Depends(get_db),
    storage=Depends(get_storage_service),
) -> dict:
    organization = get_authorized_organization(db, user, organization_id)
    settings = get_settings()
    payload = file.file.read(settings.storage_max_upload_bytes + 1)
    try:
        uploaded = upload_media(
            db,
            owner=organization,
            owner_type="organization",
            owner_id=organization.id,
            reference_field="logo_url",
            actor_user_id=user.id,
            payload=payload,
            filename=file.filename,
            content_type=file.content_type,
            purpose="organization-logo",
            storage=storage,
            max_upload_bytes=settings.storage_max_upload_bytes,
            max_dimension=settings.storage_max_dimension,
            signed_url_ttl_seconds=settings.storage_signed_url_ttl_seconds,
            request_id=getattr(request.state, "request_id", None),
        )
    except ImageValidationError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    except StorageError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Image storage is temporarily unavailable") from exc
    return {
        "organizationId": str(organization.id),
        # Return the freshly generated URL, matching event banner uploads.
        "logoUrl": uploaded.url,
        "contentType": uploaded.content_type,
        "sizeBytes": uploaded.size_bytes,
        "width": uploaded.width,
        "height": uploaded.height,
    }


class EventUpdateEmailIn(BaseModel):
    subject: str = Field(min_length=3, max_length=200)
    message: str = Field(min_length=1, max_length=10000)


@router.get("/events/{event_id}/email-recipients")
def get_event_email_recipients(
    event_id: UUID,
    user: User = Depends(require_roles("organizer", "admin")),
    db: Session = Depends(get_db),
) -> dict:
    """Return the number of unique registrant emails for an event."""
    from app.services.email_service import get_event_recipients

    get_authorized_event(db, user, event_id)
    recipients = get_event_recipients(db, event_id)
    return {"eventId": str(event_id), "recipientCount": len(recipients)}


@router.post("/events/{event_id}/registrations/{registration_id}/resend-email")
def resend_registration_email(
    event_id: UUID,
    registration_id: UUID,
    user: User = Depends(require_roles("organizer", "admin")),
    _: None = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict:
    """Re-send the confirmation (ticket) email to a single registrant."""
    from app.services.email_service import send_registration_confirmation
    from models import Registration

    get_authorized_event(db, user, event_id)
    registration = db.get(Registration, registration_id)
    if registration is None or registration.event_id != event_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Registration not found")

    result = send_registration_confirmation(db, registration, is_resend=True)
    # Map to a user-facing status the organizer UI can display.
    ui_status = {
        "SENT": "sent",
        "PENDING_LIMIT": "delayed",
        "SKIPPED_DISABLED": "disabled",
        "FAILED": "failed",
    }.get(result.status, "failed")
    return {
        "registrationId": str(registration_id),
        "emailStatus": registration.email_status,
        "result": ui_status,
        "message": result.message,
    }


@router.post("/events/{event_id}/resend-failed-emails")
def resend_failed_event_emails(
    event_id: UUID,
    user: User = Depends(require_roles("organizer", "admin")),
    _: None = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict:
    """Re-send confirmation emails for registrations whose email FAILED or is PENDING_LIMIT."""
    from app.services.email_service import send_registration_confirmation
    from models import Registration

    get_authorized_event(db, user, event_id)

    registrations = db.scalars(
        select(Registration).where(
            Registration.event_id == event_id,
            Registration.email_status.in_(("FAILED", "PENDING_LIMIT")),
        )
    ).all()

    sent = 0
    delayed = 0
    failed = 0
    for registration in registrations:
        result = send_registration_confirmation(db, registration, is_resend=True)
        if result.status == "SENT":
            sent += 1
        elif result.status == "PENDING_LIMIT":
            delayed += 1
        else:
            failed += 1

    return {
        "eventId": str(event_id),
        "attempted": len(registrations),
        "sent": sent,
        "delayed": delayed,
        "failed": failed,
    }


@router.post("/events/{event_id}/broadcast-email")
def broadcast_event_email(
    event_id: UUID,
    payload: EventUpdateEmailIn,
    user: User = Depends(require_roles("organizer", "admin")),
    _: None = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict:
    """Send an update email to all registrants of an event."""
    from app.services.email_service import broadcast_event_update

    get_authorized_event(db, user, event_id)

    html_body = _broadcast_html_body(payload.message)

    summary = broadcast_event_update(
        db,
        event_id=event_id,
        subject=payload.subject,
        body=payload.message,
        html_body=html_body,
    )
    return summary


def _broadcast_html_body(message: str) -> str:
    """Render organizer text as safe HTML while preserving line breaks."""
    escaped_message = escape_html(message, quote=False).replace("\n", "<br>")
    return (
        '<div style="font-family:Arial,sans-serif;max-width:600px;margin:0 auto;color:#111;">'
        f"<p>{escaped_message}</p>"
        '<p style="color:#666;font-size:13px;margin-top:16px;">Sent via SportPass India.</p>'
        "</div>"
    )


@router.get("/credits")
def organizer_credits(amount_paise: int | None = Query(default=None, ge=0), user: User = Depends(require_roles("organizer", "admin")), db: Session = Depends(get_db)) -> dict:
    organization_ids = _credit_org_ids(db, user)
    organization_name = None
    if organization_ids:
        organization = db.get(Organization, organization_ids[0])
        organization_name = organization.name if organization else None
    return {"accounts": [{"organizationId": str(org_id), "balancePaise": get_balance(db, org_id)} for org_id in organization_ids], "paymentSettings": get_credit_payment_settings(db, amount_paise=amount_paise, organizer_name=organization_name)}


def _credit_month_bounds(month: str, timezone_offset_minutes: int) -> tuple[dt.datetime, dt.datetime]:
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month) or month >= "9999-12":
        raise HTTPException(status_code=422, detail="month must be a valid YYYY-MM value")
    year, month_number = map(int, month.split("-"))
    if year < 2:
        raise HTTPException(status_code=422, detail="month must be a valid YYYY-MM value")
    local_timezone = dt.timezone(-dt.timedelta(minutes=timezone_offset_minutes))
    start = dt.datetime(year, month_number, 1, tzinfo=local_timezone)
    end = dt.datetime(year + (month_number == 12), month_number % 12 + 1, 1, tzinfo=local_timezone)
    return start.astimezone(dt.timezone.utc), end.astimezone(dt.timezone.utc)


@router.get("/credits/transactions")
def organizer_credit_transactions(
    scope: Literal["all", "events", "merchandise"] = "all",
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    event_id: UUID | None = Query(default=None),
    month: str | None = Query(default=None),
    timezone_offset_minutes: int = Query(default=0, ge=-840, le=840),
    direction: Literal["CREDIT", "DEBIT"] | None = Query(default=None),
    user: User = Depends(require_roles("organizer", "admin")),
    db: Session = Depends(get_db),
) -> dict:
    organization_ids = _credit_org_ids(db, user)
    filters = [CreditTransaction.organization_id.in_(organization_ids)]
    if scope == "merchandise":
        filters.append(CreditTransaction.source_type == "PRODUCT_ORDER")
    elif scope == "events":
        filters.append(CreditTransaction.event_id.is_not(None))
    if event_id:
        filters.append(CreditTransaction.event_id == event_id)
    if month:
        start, end = _credit_month_bounds(month, timezone_offset_minutes)
        filters.extend((CreditTransaction.created_at >= start, CreditTransaction.created_at < end))
    if direction == "CREDIT":
        filters.append(CreditTransaction.balance_after_paise > CreditTransaction.balance_before_paise)
    elif direction == "DEBIT":
        filters.append(CreditTransaction.balance_after_paise < CreditTransaction.balance_before_paise)
    total = int(db.scalar(select(func.count()).select_from(CreditTransaction).where(*filters)) or 0)
    rows = db.scalars(select(CreditTransaction).where(*filters).order_by(CreditTransaction.created_at.desc(), CreditTransaction.id.desc()).offset((page - 1) * page_size).limit(page_size)).all()
    registration_refs = {str(registration.id): registration.registration_reference or str(registration.id) for registration in db.scalars(select(Registration).where(Registration.id.in_([row.registration_id for row in rows if row.registration_id]))).all()}
    event_ids = {row.event_id for row in rows if row.event_id}
    event_names = {str(event.id): event.name for event in db.scalars(select(Event).where(Event.id.in_(event_ids))).all()} if event_ids else {}
    event_options = db.execute(select(Event.id, Event.name).where(Event.organization_id.in_(organization_ids)).order_by(Event.start_date.desc().nullslast(), Event.name)).all() if organization_ids else []
    return {"items": [{"id": str(row.id), "organizationId": str(row.organization_id), "type": row.type, "activityKind": "merchandise" if row.source_type == "PRODUCT_ORDER" else "event" if row.event_id else "account", "productOrderId": row.source_id if row.source_type == "PRODUCT_ORDER" else None, "amountPaise": row.balance_after_paise - row.balance_before_paise, "balanceBeforePaise": row.balance_before_paise, "balanceAfterPaise": row.balance_after_paise, "eventId": str(row.event_id) if row.event_id else None, "eventName": event_names.get(str(row.event_id)) if row.event_id else None, "registrationId": str(row.registration_id) if row.registration_id else None, "registrationReference": registration_refs.get(str(row.registration_id)) if row.registration_id else None, "description": f"{row.description} · Registration: {registration_refs.get(str(row.registration_id))}" if row.registration_id else row.description, "reason": row.reason, "createdAt": row.created_at} for row in rows], "page": page, "pageSize": page_size, "total": total, "eventOptions": [{"id": str(row.id), "name": row.name} for row in event_options]}


@router.get("/credits/topups")
def organizer_credit_topups(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    month: str | None = Query(default=None),
    timezone_offset_minutes: int = Query(default=0, ge=-840, le=840),
    topup_status: Literal["PENDING", "APPROVED", "REJECTED"] | None = Query(default=None),
    user: User = Depends(require_roles("organizer", "admin")),
    db: Session = Depends(get_db),
) -> dict:
    organization_ids = _credit_org_ids(db, user)
    organization_filter = CreditTopupRequest.organization_id.in_(organization_ids)
    filters = [organization_filter]
    if month:
        start, end = _credit_month_bounds(month, timezone_offset_minutes)
        filters.extend((CreditTopupRequest.requested_at >= start, CreditTopupRequest.requested_at < end))
    if topup_status:
        filters.append(CreditTopupRequest.status == topup_status)
    total = int(db.scalar(select(func.count()).select_from(CreditTopupRequest).where(*filters)) or 0)
    pending = int(db.scalar(select(func.count()).select_from(CreditTopupRequest).where(organization_filter, CreditTopupRequest.status == "PENDING")) or 0)
    rows = db.scalars(select(CreditTopupRequest).where(*filters).order_by(CreditTopupRequest.requested_at.desc(), CreditTopupRequest.id.desc()).offset((page - 1) * page_size).limit(page_size)).all()
    return {"items": [{"id": str(row.id), "organizationId": str(row.organization_id), "amountPaise": row.amount_paise, "creditsPaise": row.credits_paise, "utrReference": row.utr_reference, "status": row.status, "requestedAt": row.requested_at, "rejectionReason": row.rejection_reason} for row in rows], "page": page, "pageSize": page_size, "total": total, "pending": pending}


@router.post("/credits/topups")
def organizer_request_credit_topup(payload: CreditTopupIn, _csrf: None = Depends(require_csrf), user: User = Depends(require_roles("organizer", "admin")), db: Session = Depends(get_db)) -> dict:
    if payload.organization_id not in _credit_org_ids(db, user):
        raise HTTPException(status_code=403, detail="Organization access denied")
    try:
        row = request_topup(db, organization_id=payload.organization_id, amount_paise=payload.amount_paise, utr_reference=payload.utr_reference, screenshot=payload.screenshot, payment_method=payload.payment_method)
        db.commit()
        return {"id": str(row.id), "status": row.status, "amountPaise": row.amount_paise, "creditsPaise": row.credits_paise}
    except CreditValidationError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
