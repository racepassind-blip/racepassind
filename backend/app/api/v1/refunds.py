"""Refund management API routes for SportPass.

Endpoints:
  Participant (auth required):
    POST  /registrations/{registration_id}/refund-request
    POST  /refunds/{refund_id}/confirm-received
    GET   /registrations/{registration_id}/refund         — current refund state

  Organizer:
    GET   /organizer/refunds
    GET   /organizer/refunds/{refund_id}
    POST  /organizer/registrations/{registration_id}/refund-request
    POST  /organizer/refunds/{refund_id}/review
    POST  /organizer/refunds/{refund_id}/mark-sent

  Admin:
    GET   /admin/refunds
    GET   /admin/refunds/{refund_id}
"""
from __future__ import annotations

from uuid import UUID
import csv
import datetime as dt
import io
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.api.deps import get_authorized_event, get_current_user, require_csrf, require_roles
from app.schemas.refunds import RefundDecisionIn, RefundMarkSentIn, RefundRequestIn, ManualRefundCreateIn
from app.services.email_service import (
    send_refund_approved_notification,
    send_refund_rejected_notification,
    send_refund_requested_notification,
    send_refund_sent_notification,
    send_cashfree_refund_admin_approval_notification,
    send_cashfree_refund_request_notification,
)
from app.services.refund_service import (
    check_refund_eligibility,
    confirm_refund_received,
    create_manual_refund,
    get_refund_for_registration,
    get_refund_with_context,
    list_refunds_for_admin,
    list_refunds_for_organizer,
    mark_refund_sent,
    request_refund,
    review_refund,
    serialize_refund,
)
from db import get_db
from models import (
    Event,
    Organization,
    OrganizationMember,
    Refund,
    Registration,
    User,
    REFUND_STATUS_REFUND_SENT,
)

router = APIRouter()


def _refund_list_response(refunds, limit, export_csv):
    if not export_csv:
        return {"refunds": [serialize_refund(r) for r in refunds[:limit]],
                "hasMore": len(refunds) > limit,
                "nextCursor": str(refunds[limit - 1].id) if len(refunds) > limit else None}
    if len(refunds) > 10000:
        raise HTTPException(422, "Export exceeds 10,000 refunds. Narrow the event or date filters.")
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["refund_id", "registration_reference", "event", "organization_id", "provider",
                     "status", "provider_status", "provider_refund_id", "refund_utr", "original_paid_paise",
                     "approved_refund_paise", "requested_refund_paise", "platform_fee_refund_paise",
                     "accounting_treatment", "credit_fee_treatment", "requested_at", "sent_at", "completed_at"])
    def safe(value):
        text = str(value) if value is not None else ""
        return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) or text.startswith(("\t", "\r", "\n")) else text
    def timestamp(value):
        if value is None:
            return ""
        return (value.replace(tzinfo=dt.timezone.utc) if value.tzinfo is None else value).astimezone(
            dt.timezone(dt.timedelta(hours=5, minutes=30))).isoformat()
    for refund in refunds:
        writer.writerow([safe(value) for value in [refund.id,
            refund.registration.registration_reference if refund.registration else "", refund.event.name,
            refund.organizer_id, refund.payment_provider, refund.status, refund.provider_refund_status,
            refund.provider_refund_id, refund.refund_utr, refund.original_total_paid,
            refund.approved_refund_amount, refund.requested_refund_amount, refund.platform_fee_refund_amount,
            "audit_only" if refund.is_manual_refund else "registration_refund", "retained",
            timestamp(refund.requested_at), timestamp(refund.refunded_at), timestamp(refund.confirmed_at)]])
    return Response(output.getvalue(), media_type="text/csv", headers={
        "Content-Disposition": 'attachment; filename="refund-ledger.csv"', "Cache-Control": "no-store"})


def _validate_refund_dates(date_from, date_to):
    if date_from and date_to and date_from > date_to:
        raise HTTPException(422, "Start date must be on or before end date")


# ---------------------------------------------------------------------------
# Participant endpoints
# ---------------------------------------------------------------------------

@router.post("/registrations/{registration_id}/refund-request", status_code=201)
def create_refund_request(
    registration_id: UUID,
    payload: RefundRequestIn,
    _csrf=Depends(require_csrf),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Submit a refund request for a confirmed registration."""
    # Verify ownership — user must own the registration
    registration = db.scalar(
        select(Registration).where(
            Registration.id == registration_id,
            Registration.user_id == user.id,
        )
    )
    if registration is None:
        raise HTTPException(status_code=404, detail="Registration not found")

    try:
        refund = request_refund(
            db,
            registration_id=registration_id,
            actor_user_id=user.id,
            refund_reason=payload.refund_reason,
            participant_comments=payload.participant_comments,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    # Notify organizer (best-effort — never fail the request)
    try:
        loaded = get_refund_with_context(db, refund.id)
        if loaded:
            send_refund_requested_notification(db, loaded)
    except Exception:
        pass

    loaded = get_refund_with_context(db, refund.id)
    return serialize_refund(loaded)


@router.post("/organizer/registrations/{registration_id}/refund-request", status_code=201)
def organizer_create_cashfree_refund_request(
    registration_id: UUID,
    payload: RefundRequestIn,
    _csrf=Depends(require_csrf),
    user: User = Depends(require_roles("organizer", "admin")),
    db: Session = Depends(get_db),
):
    """Create an internal Cashfree refund request on behalf of a participant.

    This records the request and leaves provider initiation to an admin. It is
    intentionally separate from the manual/off-platform refund endpoint so an
    organizer cannot accidentally create an untracked or duplicate Cashfree
    refund.
    """
    registration = db.scalar(select(Registration).where(Registration.id == registration_id))
    if registration is None:
        raise HTTPException(status_code=404, detail="Registration not found")
    get_authorized_event(db, user, registration.event_id)
    if registration.payment is None or (registration.payment.payment_gateway or "").lower() != "cashfree":
        raise HTTPException(status_code=422, detail="This registration does not use Cashfree")

    try:
        refund = request_refund(
            db,
            registration_id=registration_id,
            actor_user_id=user.id,
            refund_reason=payload.refund_reason,
            participant_comments=payload.participant_comments,
            for_participant=False,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    loaded = get_refund_with_context(db, refund.id)
    try:
        if loaded:
            send_cashfree_refund_request_notification(db, loaded)
    except Exception:
        pass
    return serialize_refund(loaded)


@router.get("/registrations/{registration_id}/refund")
def get_registration_refund(
    registration_id: UUID,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Return the current refund status for a registration, or eligibility info."""
    registration = db.scalar(
        select(Registration).where(
            Registration.id == registration_id,
            Registration.user_id == user.id,
        )
    )
    if registration is None:
        raise HTTPException(status_code=404, detail="Registration not found")

    refund = get_refund_for_registration(db, registration_id)
    if refund:
        loaded = get_refund_with_context(db, refund.id)
        return {"refund": serialize_refund(loaded), "eligibility": None}

    eligibility = check_refund_eligibility(db, registration_id, for_participant=True)
    return {
        "refund": None,
        "eligibility": {
            "eligible": eligibility["eligible"],
            "reason": eligibility["reason"],
        },
    }


@router.post("/refunds/{refund_id}/confirm-received")
def confirm_received(
    refund_id: UUID,
    _csrf=Depends(require_csrf),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Participant confirms they received the refund."""
    # Verify the refund belongs to this user's registration
    refund = db.scalar(
        select(Refund)
        .join(Registration, Registration.id == Refund.registration_id)
        .where(Refund.id == refund_id, Registration.user_id == user.id)
    )
    if refund is None:
        raise HTTPException(status_code=404, detail="Refund not found")
    if refund.status != REFUND_STATUS_REFUND_SENT:
        raise HTTPException(status_code=422, detail="Refund cannot be confirmed in its current state")

    try:
        updated = confirm_refund_received(db, refund_id=refund_id, actor_user_id=user.id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    loaded = get_refund_with_context(db, updated.id)
    return serialize_refund(loaded)


# ---------------------------------------------------------------------------
# Organizer endpoints
# ---------------------------------------------------------------------------

def _assert_organizer_owns_refund(db: Session, user: User, refund: Refund) -> None:
    """Raise 404 unless this user (organizer or admin) owns the event."""
    if user.role == "admin":
        return
    membership = db.scalar(
        select(OrganizationMember).where(
            OrganizationMember.organization_id == refund.organizer_id,
            OrganizationMember.user_id == user.id,
            OrganizationMember.member_role == "organizer",
        )
    )
    if membership is None:
        raise HTTPException(status_code=404, detail="Refund not found")


@router.post("/organizer/refunds", status_code=201)
def organizer_create_manual_refund(
    payload: ManualRefundCreateIn,
    _csrf=Depends(require_csrf),
    user: User = Depends(require_roles("organizer", "admin")),
    db: Session = Depends(get_db),
):
    """Organizer creates a manual refund not linked to any SportPass registration.

    Use this for participants who paid outside the platform (cash, direct transfer,
    in-person) and need a refund record for your own audit trail.

    Unlinked records are flagged is_manual_refund=True and are NEVER included in
    event earnings totals or SportPass billing calculations.
    """
    from uuid import UUID as _UUID
    try:
        event_uuid = _UUID(payload.event_id)
    except (ValueError, AttributeError):
        raise HTTPException(status_code=422, detail="Invalid event_id")

    # Optional registration_id
    registration_uuid = None
    if payload.registration_id:
        try:
            registration_uuid = _UUID(payload.registration_id)
        except (ValueError, AttributeError):
            raise HTTPException(status_code=422, detail="Invalid registration_id")

    # Resolve organizer_id for this user
    if user.role == "admin":
        # Admin must specify event; we find organizer from the event
        event = db.scalar(select(Event).where(Event.id == event_uuid))
        if event is None:
            raise HTTPException(status_code=404, detail="Event not found")
        organizer_id = event.organization_id
    else:
        membership = db.scalar(
            select(OrganizationMember).where(
                OrganizationMember.user_id == user.id,
                OrganizationMember.member_role == "organizer",
            )
        )
        if membership is None:
            raise HTTPException(status_code=403, detail="No organizer account found")
        organizer_id = membership.organization_id

    try:
        refund = create_manual_refund(
            db,
            organizer_id=organizer_id,
            event_id=event_uuid,
            registration_id=registration_uuid,
            participant_name=payload.participant_name,
            participant_contact=payload.participant_contact,
            amount_paise=payload.amount_paise,
            refund_reason=payload.refund_reason,
            notes=payload.notes,
            refund_utr=payload.refund_utr,
            actor_user_id=user.id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    loaded = get_refund_with_context(db, refund.id)
    return serialize_refund(loaded)


@router.get("/organizer/registrations/{registration_id}/refund")
def organizer_get_registration_refund(
    registration_id: UUID,
    user: User = Depends(require_roles("organizer", "admin")),
    db: Session = Depends(get_db),
):
    """Return the current refund for a registration — organizer/admin view.

    Unlike the participant endpoint this does not check user ownership;
    it checks organizer membership instead.
    """
    # Verify the registration belongs to one of this organizer's events
    registration = db.scalar(select(Registration).where(Registration.id == registration_id))
    if registration is None:
        raise HTTPException(status_code=404, detail="Registration not found")

    if user.role != "admin":
        membership = db.scalar(
            select(OrganizationMember).where(
                OrganizationMember.user_id == user.id,
                OrganizationMember.member_role == "organizer",
            )
        )
        if membership is None:
            raise HTTPException(status_code=404, detail="Registration not found")
        # Check event belongs to this org
        event = db.get(Event, registration.event_id)
        if event is None or event.organization_id != membership.organization_id:
            raise HTTPException(status_code=404, detail="Registration not found")

    refund = get_refund_for_registration(db, registration_id)
    if refund is None:
        return {"refund": None}
    loaded = get_refund_with_context(db, refund.id)
    return {"refund": serialize_refund(loaded)}


@router.get("/organizer/refunds")
def organizer_list_refunds(event_id: UUID | None = None,
    refund_status: str | None = None,
    payment_provider: str | None = None,
    limit: int = Query(default=50, ge=1, le=100),
    cursor: UUID | None = None,
    date_from: dt.date | None = None,
    date_to: dt.date | None = None,
    date_field: Literal["requested", "sent", "completed"] = "requested",
    export_csv: bool = False,
    user: User = Depends(require_roles("organizer", "admin")),
    db: Session = Depends(get_db),
):
    """List refunds for the organizer's events."""
    _validate_refund_dates(date_from, date_to)
    if export_csv:
        limit, cursor = 10000, None
    if user.role == "admin":
        # Admin calling this endpoint sees all (use /admin/refunds for filtering by org)
        refunds = list_refunds_for_admin(
            db,
            event_id=event_id,
            status=refund_status,
            payment_provider=payment_provider,
            limit=limit,
            cursor=str(cursor) if cursor else None,
            date_from=date_from, date_to=date_to, date_field=date_field,
        )
        return _refund_list_response(refunds, limit, export_csv)

    # Find organizer_id for this user
    membership = db.scalar(
        select(OrganizationMember).where(
            OrganizationMember.user_id == user.id,
            OrganizationMember.member_role == "organizer",
        )
    )
    if membership is None:
        return _refund_list_response([], limit, export_csv)

    refunds = list_refunds_for_organizer(
        db,
        organizer_id=membership.organization_id,
        event_id=event_id,
        status=refund_status,
        payment_provider=payment_provider,
        limit=limit,
        cursor=str(cursor) if cursor else None,
        date_from=date_from, date_to=date_to, date_field=date_field,
    )
    return _refund_list_response(refunds, limit, export_csv)


@router.get("/organizer/refunds/{refund_id}")
def organizer_get_refund(
    refund_id: UUID,
    user: User = Depends(require_roles("organizer", "admin")),
    db: Session = Depends(get_db),
):
    """Get a single refund detail for organizer review."""
    refund = db.scalar(select(Refund).where(Refund.id == refund_id))
    if refund is None:
        raise HTTPException(status_code=404, detail="Refund not found")
    _assert_organizer_owns_refund(db, user, refund)
    loaded = get_refund_with_context(db, refund_id)
    return serialize_refund(loaded)


@router.post("/organizer/refunds/{refund_id}/review")
def organizer_review_refund(
    refund_id: UUID,
    payload: RefundDecisionIn,
    _csrf=Depends(require_csrf),
    user: User = Depends(require_roles("organizer", "admin")),
    db: Session = Depends(get_db),
):
    """Approve or reject a REQUESTED refund."""
    refund = db.scalar(select(Refund).where(Refund.id == refund_id))
    if refund is None:
        raise HTTPException(status_code=404, detail="Refund not found")
    _assert_organizer_owns_refund(db, user, refund)

    try:
        updated = review_refund(
            db,
            refund_id=refund_id,
            reviewer_user_id=user.id,
            decision=payload.decision,
            approved_amount_paise=payload.approved_amount_paise,
            organizer_comments=payload.organizer_comments,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    # Send notification (best-effort)
    try:
        loaded = get_refund_with_context(db, updated.id)
        if loaded:
            if payload.decision == "approve":
                send_refund_approved_notification(db, loaded)
                send_cashfree_refund_admin_approval_notification(db, loaded)
            else:
                send_refund_rejected_notification(db, loaded)
    except Exception:
        pass

    loaded = get_refund_with_context(db, updated.id)
    return serialize_refund(loaded)


@router.post("/organizer/refunds/{refund_id}/mark-sent")
def organizer_mark_refund_sent(
    refund_id: UUID,
    payload: RefundMarkSentIn,
    _csrf=Depends(require_csrf),
    user: User = Depends(require_roles("organizer", "admin")),
    db: Session = Depends(get_db),
):
    """Mark a Direct UPI refund as sent with the UTR/transaction reference."""
    refund = db.scalar(select(Refund).where(Refund.id == refund_id))
    if refund is None:
        raise HTTPException(status_code=404, detail="Refund not found")
    _assert_organizer_owns_refund(db, user, refund)

    try:
        updated = mark_refund_sent(
            db,
            refund_id=refund_id,
            reviewer_user_id=user.id,
            refund_utr=payload.refund_utr,
            actual_amount_paise=payload.actual_amount_paise,
            organizer_comments=payload.organizer_comments,
            refund_proof_url=payload.refund_proof_url,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    # Notify participant (best-effort)
    try:
        loaded = get_refund_with_context(db, updated.id)
        if loaded:
            send_refund_sent_notification(db, loaded)
    except Exception:
        pass

    loaded = get_refund_with_context(db, updated.id)
    return serialize_refund(loaded)


# ---------------------------------------------------------------------------
# Admin endpoints
# ---------------------------------------------------------------------------

@router.get("/admin/refunds")
def admin_list_refunds(
    event_id: UUID | None = None,
    organizer_id: UUID | None = None,
    refund_status: str | None = None,
    payment_provider: str | None = None,
    limit: int = Query(default=50, ge=1, le=100),
    cursor: UUID | None = None,
    date_from: dt.date | None = None,
    date_to: dt.date | None = None,
    date_field: Literal["requested", "sent", "completed"] = "requested",
    export_csv: bool = False,
    user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
):
    """Admin view: all refunds across SportPass with full filtering."""
    _validate_refund_dates(date_from, date_to)
    if export_csv:
        limit, cursor = 10000, None
    refunds = list_refunds_for_admin(
        db,
        event_id=event_id,
        organizer_id=organizer_id,
        status=refund_status,
        payment_provider=payment_provider,
        limit=limit,
        cursor=str(cursor) if cursor else None,
        date_from=date_from, date_to=date_to, date_field=date_field,
    )
    return _refund_list_response(refunds, limit, export_csv)


@router.get("/admin/refunds/filter-options")
def admin_refund_filter_options(
    search: str = Query(default="", max_length=100),
    user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
):
    """Search only events and organizers that actually have refund records."""
    pattern = f"%{search.strip()}%"
    events = db.execute(select(Event.id, Event.name).join(Refund, Refund.event_id == Event.id)
                        .where(Event.name.ilike(pattern)).distinct().order_by(Event.name).limit(50)).all()
    organizers = db.execute(select(Organization.id, Organization.name)
                            .join(Refund, Refund.organizer_id == Organization.id)
                            .where(Organization.name.ilike(pattern)).distinct()
                            .order_by(Organization.name).limit(50)).all()
    return {"events": [{"id": str(identifier), "name": name} for identifier, name in events],
            "organizers": [{"id": str(identifier), "name": name} for identifier, name in organizers]}


@router.get("/admin/refunds/{refund_id}")
def admin_get_refund(
    refund_id: UUID,
    user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
):
    """Admin: full refund detail."""
    loaded = get_refund_with_context(db, refund_id)
    if loaded is None:
        raise HTTPException(status_code=404, detail="Refund not found")
    return serialize_refund(loaded)
