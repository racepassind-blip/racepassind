from __future__ import annotations

import logging
from uuid import UUID
from pydantic import BaseModel, Field

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, selectinload

from app.api.deps import get_client_ip, get_optional_current_user, require_csrf, require_roles
from app.config import get_settings
from app.infrastructure.storage.factory import get_storage_service
from app.services.audit_service import record_audit
from app.services.media_service import resolve_media_url
from app.services.organization_qr_service import qr_image_response
from app.services.payment_service import build_upi_payment_details
from app.services.rate_limit_service import (
    RateLimitExceeded,
    enforce_claim_attempt_limit,
    enforce_confirmation_lookup_limit,
    enforce_payment_reference_limit,
    enforce_race_registration_limit,
)
from app.services.registration_service import (
    claim_registration,
    create_guest_batch_registration,
    create_guest_registration,
    join_waitlist,
    list_my_registrations,
    load_confirmation_registration,
    load_registration_batch,
    serialize_registration,
    update_payment_reference,
)
from app.services.ticket_bundle_pdf_service import build_ticket_bundle_pdf
from app.services.ticket_pdf_service import build_ticket_pdf
from app.services.ticket_service import serialize_ticket, verified_ticket_qr_payload
from app.schemas.registrations import (
    BatchRegistrationCreateIn,
    ClaimRegistrationIn,
    ConfirmationLookupIn,
    PaymentReferenceIn,
    RegistrationCreateIn,
    WaitlistCreateIn,
)
from app.services.email_service import send_registration_confirmation, send_registration_pending_approval
from db import get_db
from models import Event, User, Registration

router = APIRouter()


@router.post("/registrations/{registration_id}/resume")
def resume_registration(registration_id: UUID, user=Depends(require_roles("participant", "user")),
                        _: None = Depends(require_csrf), db: Session = Depends(get_db)):
    from app.services.registration_service import _confirmation_token, confirmation_token_expires_at, hash_opaque_token
    registration = db.scalar(select(Registration).where(
        Registration.id == registration_id, Registration.user_id == user.id).with_for_update())
    if registration is None:
        raise HTTPException(404, "Registration not found")
    token = _confirmation_token()
    registration.confirmation_token_hash = hash_opaque_token(token)
    registration.confirmation_token_expires_at = confirmation_token_expires_at()
    record_audit(db, actor_user_id=user.id, action="checkout_resumed",
                 resource_type="registration", resource_id=registration.id)
    db.commit()
    result = _batch_confirmation_response(db, load_registration_batch(db, registration))
    result["confirmationToken"] = token
    return result


@router.post("/waitlist", status_code=status.HTTP_201_CREATED)
def create_waitlist_entry(
    payload: WaitlistCreateIn,
    request: Request,
    _: None = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict:
    try:
        enforce_race_registration_limit(db, event_id=str(payload.event_id), ticket_id="waitlist", client_ip=get_client_ip(request))
        db.commit()
        entry = join_waitlist(db, payload)
        # Wake the existing serialized sender only after the entry is committed.
        # Persisted recovery remains the fallback if this process restarts.
        worker = getattr(request.app.state, "waitlist_worker", None)
        if worker is not None:
            worker[2].set()
    except RateLimitExceeded as exc:
        db.rollback()
        raise HTTPException(429, str(exc), headers={"Retry-After": str(exc.retry_after_seconds)}) from exc
    except (IntegrityError, OperationalError) as exc:
        db.rollback()
        raise HTTPException(409, "Waiting list changed; please retry") from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    return {"id": str(entry.id), "eventId": str(entry.event_id), "position": entry.position, "status": entry.status}


class WaitlistOfferIn(BaseModel):
    token: str = Field(min_length=40, max_length=200)


@router.post("/waitlist/offer")
def get_waitlist_offer(payload: WaitlistOfferIn, response: Response, _: None = Depends(require_csrf), db: Session = Depends(get_db)):
    from app.services.waitlist_service import resolve, aware
    from app.services.auth_service import utc_now
    response.headers["Cache-Control"] = "no-store"
    try:
        entry = resolve(db, payload.token)
        if entry.registration_id and entry.status in {"booked", "confirmed"}:
            import hashlib
            from models import Registration
            registration = db.get(Registration, entry.registration_id)
            credential = hashlib.sha256(f"waitlist-confirmation:{payload.token}".encode()).hexdigest()
            return {"eventId": str(entry.event_id), "ticketId": str(entry.ticket_id), "registration": _batch_confirmation_response(db, [registration], confirmation_tokens=[credential])}
        if entry.status != "offered" or aware(entry.payment_due_at) <= utc_now():
            raise ValueError("This invitation has expired or has already been used")
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"eventId": str(entry.event_id), "ticketId": str(entry.ticket_id), "email": entry.email, "name": entry.name,
            "expiresAt": entry.payment_due_at, "waivePayment": entry.waive_payment}
logger = logging.getLogger(__name__)


def _send_confirmation_email_safe(db: Session, registration) -> str:
    """Send confirmation email without ever failing the registration.

    Returns a user-facing email status: "sent", "delayed", or "failed".
    """
    try:
        result = send_registration_confirmation(db, registration)
    except Exception as exc:
        # Registration must never depend on email. Swallow any unexpected error.
        logger.error("Registration email failed registration_id=%s error_type=%s", registration.id, type(exc).__name__)
        db.rollback()
        return "failed"

    if result.status in {"SENT", "WHATSAPP_SENT"}:
        return "sent"
    if result.status in {"PENDING_LIMIT", "NOTIFICATION_QUEUED"}:
        return "delayed"
    if result.status == "SKIPPED_DISABLED":
        return "disabled"
    return "failed"


def _send_confirmation_email_background(registration_id, event_id) -> None:
    """Fire-and-forget email send called from a BackgroundTask.

    Opens its own DB session so it runs completely after the HTTP response
    has been sent to the participant.  Failures are logged but never bubble up.
    """
    from db import SessionLocal  # local import to avoid circular at module level
    db = SessionLocal()
    try:
        from models import Registration as _Registration
        registration = db.get(_Registration, registration_id)
        if registration is not None:
            send_registration_confirmation(db, registration)
        else:
            logger.warning("Registration email skipped: registration_id=%s not found", registration_id)
    except Exception as exc:
        # Background tasks must never crash the worker.
        logger.error(
            "Registration email background task failed registration_id=%s event_id=%s error_type=%s",
            registration_id, event_id, type(exc).__name__,
        )
        try:
            db.rollback()
        except Exception:
            pass
    finally:
        db.close()


def _send_pending_approval_email_background(registration_id, event_id) -> None:
    """Send the pending-review email after the registration response returns."""
    from db import SessionLocal
    db = SessionLocal()
    try:
        from models import Registration as _Registration
        registration = db.get(_Registration, registration_id)
        if registration is not None:
            send_registration_pending_approval(db, registration)
        else:
            logger.warning("Pending approval email skipped: registration_id=%s not found", registration_id)
    except Exception as exc:
        logger.error(
            "Pending approval email background task failed registration_id=%s event_id=%s error_type=%s",
            registration_id, event_id, type(exc).__name__,
        )
        try:
            db.rollback()
        except Exception:
            pass
    finally:
        db.close()


def _combine_email_statuses(statuses: list[str]) -> str:
    """Combine per-registration email statuses into one overall status.

    Priority (worst first): failed > delayed > disabled > sent.
    """
    if not statuses:
        return "disabled"
    for candidate in ("failed", "delayed", "disabled"):
        if candidate in statuses:
            return candidate
    return "sent"


def _participant_user_id(user: User | None):
    return user.id if user is not None and user.role in {"participant", "user"} else None


def _confirmation_response(
    db: Session,
    registration,
    *,
    confirmation_token: str | None = None,
    claim_code: str | None = None,
    amount_paise: int | None = None,
    private_link: bool = False,
) -> dict:
    event = db.scalar(
        select(Event)
        .options(selectinload(Event.organization), selectinload(Event.payment_settings))
        .where(Event.id == registration.event_id)
    )
    result = serialize_registration(registration, confirmation_token=confirmation_token, claim_code=claim_code)
    if private_link:
        # Show only the name needed to verify that a bearer checkout link is for
        # the intended registration. Never disclose contact details or answers.
        result["participant"] = {"name": registration.participant.name} if registration.participant else None
        result["participants"] = [
            {"index": member.participant_index, "participant": {"name": member.participant.name}}
            for member in registration.participant_memberships
            if member.participant is not None
        ]
        result["responses"] = {}
        result["selections"] = {}
        result["computedTotal"] = {}
    result["event"] = {
        "id": str(event.id),
        "name": event.name,
        "date": event.date,
        "startDate": event.start_date,
        "endDate": event.end_date,
        "location": event.location,
        "address": event.address,
        "city": event.city,
        "state": event.state,
        "country": event.country,
        "description": event.description,
        "rules": event.rules,
        "organizer": event.organization.name,
        "approvalRequired": bool(event.approval_required),
        "organizerInfo": {
            "name": event.organization.name,
            "website": event.organization.website,
            "logoUrl": resolve_media_url(
                event.organization.logo_url,
                get_storage_service(),
                get_settings().storage_signed_url_ttl_seconds,
            ),
        },
    }
    ticket = serialize_ticket(registration)
    if ticket is not None:
        ticket["name"] = registration.ticket.name
        ticket["category"] = registration.ticket.category.name if registration.ticket.category else None
        ticket["quantity"] = registration.quantity
    result["ticket"] = ticket
    result["event"]["whatsappGroupUrl"] = event.whatsapp_group_url if ticket is not None else None
    payment_settings = None
    if registration.status != "pending_approval" and event.payment_collection_method == "DIRECT_UPI" and event.payment_settings is not None:
        try:
            payment_settings = build_upi_payment_details(
                event.payment_settings,
                amount_paise=amount_paise if amount_paise is not None else (registration.participant_total_paise or registration.total_amount_paise or 0),
                registration_reference=registration.registration_reference or "",
            )
        except ValueError:
            # Never expose unusable payment settings; organizer configuration must be fixed before payment.
            payment_settings = None
        if payment_settings is not None:
            signed_qr = qr_image_response(
                event.payment_settings,
                get_storage_service(),
                get_settings().storage_signed_url_ttl_seconds,
            )
            payment_settings["qrImageUrl"] = signed_qr["qrImageUrl"]
            payment_settings["qrImageExpiresAt"] = signed_qr["qrImageExpiresAt"]
    result["paymentSettings"] = payment_settings
    result["paymentCollectionMethod"] = event.payment_collection_method
    result["ticket"] = ticket
    return result


def _batch_confirmation_response(
    db: Session,
    registrations: list,
    *,
    confirmation_tokens: list[str] | None = None,
    claim_codes: list[str | None] | None = None,
    private_link: bool = False,
) -> dict:
    tokens = confirmation_tokens or []
    claims = claim_codes or []
    total_amount_paise = sum((registration.participant_total_paise or registration.total_amount_paise or 0) for registration in registrations)
    children = [
        _confirmation_response(
            db,
            registration,
            confirmation_token=tokens[index] if index < len(tokens) and tokens[index] else None,
            claim_code=claims[index] if index < len(claims) and claims[index] else None,
            private_link=private_link,
        )
        for index, registration in enumerate(registrations)
    ]
    primary_index = next((index for index, registration in enumerate(registrations) if registration.status in {"pending_approval", "awaiting_payment", "pending_verification"}), 0)
    primary = registrations[primary_index]
    result = _confirmation_response(
        db,
        primary,
        confirmation_token=tokens[primary_index] if primary_index < len(tokens) else None,
        claim_code=claims[primary_index] if primary_index < len(claims) else None,
        amount_paise=total_amount_paise,
        private_link=private_link,
    )
    result["registrations"] = children
    result["quantity"] = len(registrations)
    return result


def _ticket_pdf_response(db: Session, registrations: list[Registration], event: Event, *, actor_user_id=None) -> Response:
    if any(child.status not in {"confirmed", "checked_in"} for child in registrations):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Ticket PDFs are available only after every rider registration is confirmed",
        )

    qr_payloads: list[str] = []
    try:
        for child in registrations:
            qr_payload = verified_ticket_qr_payload(child)
            if qr_payload is None:
                raise ValueError("The ticket credential is temporarily unavailable")
            qr_payloads.append(qr_payload)
        pdf = (
            build_ticket_bundle_pdf(registrations, event, qr_payloads)
            if len(registrations) > 1
            else build_ticket_pdf(registrations[0], event, qr_payloads[0])
        )
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The ticket credential is temporarily unavailable",
        ) from exc

    for child in registrations:
        record_audit(
            db,
            actor_user_id=actor_user_id,
            action="ticket_pdf_downloaded",
            resource_type="registration",
            resource_id=child.id,
            metadata={"status": child.status, "registration_count": len(registrations)},
        )
    db.commit()
    if len(registrations) > 1:
        filename = "sportpass-tickets.pdf"
    else:
        reference = registrations[0].registration_reference or "registration"
        safe_reference = "".join(character if character.isalnum() or character in "-_." else "-" for character in reference)
        filename = f"sportpass-ticket-{safe_reference}.pdf"
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/registrations", status_code=status.HTTP_201_CREATED)
def create_registration(
    payload: RegistrationCreateIn,
    request: Request,
    background_tasks: BackgroundTasks,
    user: User | None = Depends(get_optional_current_user),
    _: None = Depends(require_csrf),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key", max_length=200),
    db: Session = Depends(get_db),
) -> dict:
    client_ip = get_client_ip(request)
    try:
        enforce_race_registration_limit(
            db,
            event_id=str(payload.event_id),
            ticket_id=str(payload.ticket_id),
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
        registration, confirmation_token, claim_code = create_guest_registration(
            db, payload, idempotency_key=idempotency_key, user_id=_participant_user_id(user), request_ip=client_ip
        )
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

    # Queue email after response — participant doesn't wait for SMTP.
    if registration.status == "pending_approval":
        background_tasks.add_task(_send_pending_approval_email_background, registration.id, registration.event_id)
    elif not registration.payment or registration.payment.payment_gateway != "cashfree":
        background_tasks.add_task(_send_confirmation_email_background, registration.id, registration.event_id)

    response = _confirmation_response(db, registration, confirmation_token=confirmation_token or None, claim_code=claim_code or None)
    response["emailStatus"] = "awaiting_payment" if registration.payment and registration.payment.payment_gateway == "cashfree" else "pending"
    return response


@router.post("/registrations/batch", status_code=status.HTTP_201_CREATED)
def create_batch_registration(
    payload: BatchRegistrationCreateIn,
    request: Request,
    background_tasks: BackgroundTasks,
    user: User | None = Depends(get_optional_current_user),
    _: None = Depends(require_csrf),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key", max_length=200),
    db: Session = Depends(get_db),
) -> dict:
    client_ip = get_client_ip(request)
    try:
        for entry in payload.effective_entries:
            enforce_race_registration_limit(
                db,
                event_id=str(payload.event_id),
                ticket_id=str(entry.ticket_id),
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
        registrations, confirmation_tokens, claim_codes = create_guest_batch_registration(
            db, payload, idempotency_key=idempotency_key, user_id=_participant_user_id(user), request_ip=client_ip
        )
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    except IntegrityError as exc:
        # The idempotency key and inventory constraints are intentionally
        # enforced by the database. Surface a retryable conflict instead of
        # leaking a generic 500 when two checkout submissions race.
        db.rollback()
        logger.warning(
            "Batch registration conflict event_id=%s idempotency_key_present=%s error_type=%s",
            payload.event_id,
            bool(idempotency_key),
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This registration was submitted already or the remaining spots changed. Please review your order and try again.",
        ) from exc
    except OperationalError as exc:
        db.rollback()
        logger.exception("Batch registration database unavailable event_id=%s", payload.event_id)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Registration is temporarily unavailable. Please try again in a moment.",
        ) from exc
    except Exception as exc:
        db.rollback()
        request_id = getattr(request.state, "request_id", None)
        logger.exception(
            "Batch registration failed event_id=%s request_id=%s error_type=%s",
            payload.event_id,
            request_id,
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="We could not save this registration. Please retry without refreshing the payment page.",
        ) from exc

    # Queue one email per registration — fires after response is sent, never blocks the participant.
    for reg in registrations:
        if reg.status == "pending_approval":
            background_tasks.add_task(_send_pending_approval_email_background, reg.id, reg.event_id)
        elif not reg.payment or reg.payment.payment_gateway != "cashfree":
            background_tasks.add_task(_send_confirmation_email_background, reg.id, reg.event_id)

    try:
        response = _batch_confirmation_response(
            db,
            registrations,
            confirmation_tokens=confirmation_tokens,
            claim_codes=claim_codes,
        )
    except Exception as exc:
        # The registration is already committed at this point. Log the
        # response-stage failure clearly so it can be repaired without asking
        # the participant to submit a second payment/registration.
        logger.exception(
            "Batch registration committed but confirmation response failed event_id=%s request_id=%s error_type=%s",
            payload.event_id,
            getattr(request.state, "request_id", None),
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Registration was saved, but the confirmation could not be loaded. Please open My registrations or contact support.",
        ) from exc
    response["emailStatus"] = "awaiting_payment" if any(reg.payment and reg.payment.payment_gateway == "cashfree" for reg in registrations) else "pending"
    return response


@router.post("/registrations/payment-reference")
def submit_payment_reference(
    payload: PaymentReferenceIn,
    request: Request,
    _: None = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict:
    client_ip = get_client_ip(request)
    try:
        enforce_payment_reference_limit(
            db,
            confirmation_token=payload.confirmation_token,
            client_ip=client_ip,
        )
        # Keep the durable rate-limit increment even when the protected update fails.
        db.commit()
        registration = update_payment_reference(db, payload.confirmation_token, payload.utr_reference)
    except RateLimitExceeded as exc:
        db.rollback()
        raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=str(exc),
                headers={"Retry-After": str(exc.retry_after_seconds)},
            ) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    return _batch_confirmation_response(db, load_registration_batch(db, registration), private_link=True)


@router.post("/registrations/confirmation")
def get_confirmation(
    payload: ConfirmationLookupIn,
    request: Request,
    _: None = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict:
    client_ip = get_client_ip(request)
    try:
        enforce_confirmation_lookup_limit(
            db,
            confirmation_token=payload.confirmation_token,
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

    registration = load_confirmation_registration(db, payload.confirmation_token)
    if registration is None:
        record_audit(
            db,
            actor_user_id=None,
            action="confirmation_lookup_failed",
            resource_type="registration",
            resource_id=None,
            metadata={"credential_valid": False},
        )
        db.commit()
        raise HTTPException(status_code=404, detail="Registration not found")
    record_audit(
        db,
        actor_user_id=None,
        action="confirmation_viewed",
        resource_type="registration",
        resource_id=registration.id,
        metadata={"status": registration.status},
    )
    db.commit()
    return _batch_confirmation_response(db, load_registration_batch(db, registration), private_link=True)


@router.post("/registrations/confirmation/ticket.pdf")
def download_confirmation_ticket(
    payload: ConfirmationLookupIn,
    request: Request,
    _: None = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> Response:
    client_ip = get_client_ip(request)
    try:
        enforce_confirmation_lookup_limit(
            db,
            confirmation_token=payload.confirmation_token,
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

    registration = load_confirmation_registration(db, payload.confirmation_token)
    if registration is None:
        record_audit(
            db,
            actor_user_id=None,
            action="ticket_pdf_lookup_failed",
            resource_type="registration",
            resource_id=None,
            metadata={"credential_valid": False},
        )
        db.commit()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Registration not found")

    registrations = load_registration_batch(db, registration)
    event = db.scalar(
        select(Event)
        .options(selectinload(Event.organization))
        .where(Event.id == registration.event_id)
    )
    if event is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found")

    return _ticket_pdf_response(db, registrations, event)


@router.get("/registrations/{registration_id}/ticket.pdf")
def download_participant_ticket(
    registration_id: UUID,
    user=Depends(require_roles("participant", "user")),
    db: Session = Depends(get_db),
) -> Response:
    registration = db.scalar(
        select(Registration).where(
            Registration.id == registration_id,
            Registration.user_id == user.id,
        )
    )
    if registration is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Registration not found")

    registrations = load_registration_batch(db, registration)
    event = db.scalar(
        select(Event)
        .options(selectinload(Event.organization))
        .where(Event.id == registration.event_id)
    )
    if event is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found")
    return _ticket_pdf_response(db, registrations, event, actor_user_id=user.id)


@router.get("/registrations/me")
def get_my_registrations(
    user=Depends(require_roles("participant", "user")),
    db: Session = Depends(get_db),
) -> list[dict]:
    return list_my_registrations(db, user)


@router.post("/registrations/claim")
def claim_guest_registration(
    payload: ClaimRegistrationIn,
    request: Request,
    user=Depends(require_roles("participant", "user")),
    _: None = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict:
    client_ip = get_client_ip(request)
    try:
        enforce_claim_attempt_limit(
            db,
            registration_reference=payload.registration_reference,
            claim_code=payload.claim_code,
            user_id=str(user.id),
            client_ip=client_ip,
        )
        db.commit()
        return claim_registration(
            db,
            user,
            registration_reference=payload.registration_reference,
            claim_code=payload.claim_code,
        )
    except RateLimitExceeded as exc:
        db.rollback()
        raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=str(exc),
                headers={"Retry-After": str(exc.retry_after_seconds)},
            ) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Registration not found or claim failed") from exc
