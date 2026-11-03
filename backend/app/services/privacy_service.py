"""Privacy-rights workflows and cautious personal-data redaction."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, selectinload

from app.services.audit_service import record_audit
from app.services.auth_service import hash_ip, hash_opaque_token, normalize_email, utc_now
from models import (
    AuthSession,
    EmailLog,
    GuardianConsent,
    Order,
    OrderItem,
    Participant,
    PasswordResetToken,
    PrivacyRequest,
    PushSubscription,
    Refund,
    Registration,
    RegistrationParticipant,
    User,
    WhatsAppMessage,
)


DELETED_PARTICIPANT_NAME = "Deleted participant"
REDACTED_RESPONSE = {"privacyRedacted": True}


def _registration_email(registration: Registration) -> str | None:
    responses = registration.responses or {}
    value = responses.get("email") or (registration.participant.email if registration.participant else None)
    return normalize_email(str(value)) if value else None


def _participant_ids_for_registrations(db: Session, registrations: list[Registration]) -> set[UUID]:
    participant_ids: set[UUID] = set()
    for registration in registrations:
        participant_ids.add(registration.participant_id)
        participant_ids.update(member.participant_id for member in registration.participant_memberships)
    return participant_ids


def _redact_participant_if_private(db: Session, participant: Participant, registration_ids: set[UUID]) -> bool:
    """Redact a participant only when no unrelated registration still uses it."""
    other_registration = db.scalar(
        select(Registration.id)
        .where(Registration.participant_id == participant.id, ~Registration.id.in_(registration_ids))
        .limit(1)
    )
    # RegistrationParticipant is checked separately so a participant shared by
    # another registration is never erased by somebody else's request.
    other_membership = db.scalar(
        select(RegistrationParticipant.id)
        .join(Registration, Registration.id == RegistrationParticipant.registration_id)
        .where(
            RegistrationParticipant.participant_id == participant.id,
            ~RegistrationParticipant.registration_id.in_(registration_ids),
        )
        .limit(1)
    )
    if other_registration is not None or other_membership is not None:
        return False
    participant.name = DELETED_PARTICIPANT_NAME
    participant.email = None
    participant.normalized_email = None
    participant.phone = None
    participant.normalized_phone = None
    participant.date_of_birth = None
    participant.gender = None
    participant.jersey_size = None
    participant.team_name = None
    participant.emergency_contact = None
    return True


def redact_registration_personal_data(
    db: Session,
    registrations: list[Registration],
    *,
    reason: str,
) -> dict[str, int]:
    """Remove personal fields while preserving minimal event/payment evidence."""
    registration_ids = {registration.id for registration in registrations}
    participant_ids = _participant_ids_for_registrations(db, registrations)
    order_ids = set(db.scalars(select(OrderItem.order_id).where(OrderItem.registration_id.in_(registration_ids))).all()) if registration_ids else set()
    refund_ids = set(db.scalars(select(Refund.id).where(Refund.registration_id.in_(registration_ids))).all()) if registration_ids else set()
    redacted_participants = 0

    # Keep financial and audit rows, but remove recipients from notification
    # history that is directly tied to this registration. This also prevents a
    # queued Cashfree or cancellation email from being delivered after erasure.
    related_ids = {str(value) for value in registration_ids | order_ids | refund_ids}
    related_reference_types = {
        "REGISTRATION",
        "REGISTRATION_CANCELLATION",
        "CANCELLATION_JOB",
        "CASHFREE_BOOKING",
        "REFUND",
        "CANCELLATION_REFUND_REQUEST",
        "CASHFREE_REFUND_ADMIN_APPROVED",
        "CASHFREE_REFUND_SUCCESS_PARTICIPANT",
        "CASHFREE_REFUND_ISSUE_PARTICIPANT",
        "CASHFREE_PAYMENT_REVIEW_PARTICIPANT",
    }
    related_email_logs = db.scalars(
        select(EmailLog).where(
            EmailLog.reference_id.in_(related_ids),
            EmailLog.reference_type.in_(related_reference_types),
        )
    ).all() if related_ids else []
    for email_log in related_email_logs:
        email_log.recipient = "redacted@erased.sportpass.invalid"
        email_log.subject = "SportPass notification (redacted)"
        if email_log.status in {"pending", "pending_limit", "queued"}:
            email_log.status = "skipped_disabled"
            email_log.failure_reason = "PERSONAL_DATA_ERASED"

    whatsapp_logs = db.scalars(select(WhatsAppMessage).where(
        WhatsAppMessage.registration_id.in_(registration_ids)
    ).with_for_update()).all() if registration_ids else []
    for message in whatsapp_logs:
        message.recipient_phone = "redacted"
        message.provider_error_message = None

    for registration in registrations:
        registration.responses = dict(REDACTED_RESPONSE)
        registration.selections = {}
        registration.computed_total = {}
        registration.qr_code = None
        registration.confirmation_token_hash = None
        registration.confirmation_token_expires_at = None
        registration.claim_code_hash = None
        registration.claim_code_expires_at = None
        registration.claim_code_claimed_at = None
        registration.ticket_token_hash = None
        registration.email_status = None
        registration.user_id = None
        record_audit(
            db,
            actor_user_id=None,
            action="registration_personal_data_redacted",
            resource_type="registration",
            resource_id=registration.id,
            metadata={"reason": reason, "paymentRecordRetained": registration.payment is not None},
        )

    # Consent remains as an audit record, but copied guardian contact details
    # are personal data and must be redacted with the registration.
    guardian_consents = db.scalars(
        select(GuardianConsent).where(GuardianConsent.registration_id.in_(registration_ids))
    ).all() if registration_ids else []
    for consent in guardian_consents:
        consent.guardian_name = "Deleted guardian"
        consent.guardian_relationship = "Redacted"
        consent.guardian_email = "redacted@erased.sportpass.invalid"
        consent.guardian_phone = None
        consent.consent_ip_hash = None

    participants = db.scalars(select(Participant).where(Participant.id.in_(participant_ids))).all() if participant_ids else []
    for participant in participants:
        if _redact_participant_if_private(db, participant, registration_ids):
            redacted_participants += 1

    return {
        "registrations": len(registrations),
        "participants": redacted_participants,
        "emailLogs": len(related_email_logs),
        "whatsappLogs": len(whatsapp_logs),
    }


def user_deletion_preview(db: Session, user: User) -> dict:
    registrations = db.scalars(select(Registration).where(Registration.user_id == user.id)).all()
    pending_payments = sum(1 for registration in registrations if registration.payment_status in {"pending", "awaiting", "needs_review", "paid_needs_review", "under_review"})
    return {
        "registrationCount": len(registrations),
        "pendingPaymentCount": pending_payments,
        "ticketAccessWillBeRevoked": bool(registrations),
        "paymentAndAuditRecordsMayBeRetained": any(registration.payment is not None for registration in registrations),
        "warning": "Deletion is permanent. Ticket PDFs, claim links, event history access, and pending checkout access cannot be restored. It does not cancel or refund a payment automatically.",
    }


def erase_user_account(db: Session, user: User, *, reason: str = "account_erasure") -> dict[str, int | str | bool]:
    registrations = db.scalars(
        select(Registration)
        .options(selectinload(Registration.participant), selectinload(Registration.participant_memberships))
        .where(Registration.user_id == user.id)
    ).all()
    preview = user_deletion_preview(db, user)
    details = redact_registration_personal_data(db, registrations, reason=reason)

    now = utc_now()
    erased_id = hash_opaque_token(f"{user.id}:{now.isoformat()}")[:24]
    orders = db.scalars(select(Order).where(Order.user_id == user.id)).all()
    db.execute(delete(AuthSession).where(AuthSession.user_id == user.id))
    db.execute(delete(PasswordResetToken).where(PasswordResetToken.user_id == user.id))
    db.execute(delete(PushSubscription).where(PushSubscription.user_id == user.id))
    db.query(Order).filter(Order.user_id == user.id).update({Order.user_id: None}, synchronize_session=False)
    user.name = "Deleted user"
    user.email = f"deleted-{erased_id}@erased.sportpass.invalid"
    user.normalized_email = user.email
    user.phone = None
    user.normalized_phone = None
    user.password_hash = hash_opaque_token(f"disabled:{user.id}:{now.isoformat()}")
    user.mfa_secret_encrypted = None
    user.mfa_enabled = False
    user.privacy_policy_version = None
    user.privacy_policy_accepted_at = None
    user.is_active = False
    user.deleted_at = now
    record_audit(
        db,
        actor_user_id=None,
        action="account_erased",
        resource_type="user",
        resource_id=user.id,
        metadata={"requestedAt": now.isoformat(), **details},
    )
    return {
        **details,
        "orders": len(orders),
        "paymentAndAuditRecordsMayBeRetained": bool(preview["paymentAndAuditRecordsMayBeRetained"]),
    }


def find_verified_guest_registration(
    db: Session,
    *,
    registration_reference: str,
    confirmation_token: str,
    email: str,
) -> Registration:
    registration = db.scalar(
        select(Registration)
        .options(selectinload(Registration.participant))
        .where(
            Registration.registration_reference == registration_reference.strip(),
            Registration.confirmation_token_hash == hash_opaque_token(confirmation_token.strip()),
            Registration.confirmation_token_expires_at.is_not(None),
            Registration.confirmation_token_expires_at > utc_now(),
        )
    )
    if registration is None or registration.user_id is not None:
        raise ValueError("We could not verify this guest registration. Check the reference, email, and private confirmation link.")
    supplied_email = normalize_email(email)
    if not supplied_email or _registration_email(registration) != supplied_email:
        raise ValueError("The email does not match this registration.")
    return registration


def guest_erasure_preview(db: Session, *, registration_reference: str, confirmation_token: str, email: str) -> dict:
    registration = find_verified_guest_registration(
        db,
        registration_reference=registration_reference,
        confirmation_token=confirmation_token,
        email=email,
    )
    return {
        "registrationReference": registration.registration_reference,
        "status": registration.status,
        "paymentStatus": registration.payment_status,
        "ticketAccessWillBeRevoked": True,
        "paymentRecordWillBeRetained": registration.payment is not None,
        "warning": "This cannot be undone. The guest ticket, QR/PDF access, claim code, and personal registration answers will stop working. It will not cancel or refund a payment automatically.",
    }


def erase_guest_registration(
    db: Session,
    *,
    registration_reference: str,
    confirmation_token: str,
    email: str,
    request_ip: str | None,
) -> PrivacyRequest:
    registration = find_verified_guest_registration(
        db,
        registration_reference=registration_reference,
        confirmation_token=confirmation_token,
        email=email,
    )
    request = PrivacyRequest(
        registration_id=registration.id,
        request_type="erasure",
        status="completed",
        requester_email_hash=hash_opaque_token(normalize_email(email)),
        registration_reference=registration.registration_reference,
        verification_method="confirmation_token_and_email",
        requested_at=utc_now(),
        resolved_at=utc_now(),
        resolution_note="Guest registration personal data redacted; payment/audit evidence retained where present.",
        request_ip_hash=hash_ip(request_ip),
    )
    db.add(request)
    db.flush()
    details = redact_registration_personal_data(db, [registration], reason="guest_erasure")
    record_audit(
        db,
        actor_user_id=None,
        action="guest_erasure_completed",
        resource_type="privacy_request",
        resource_id=request.id,
        metadata={"registrationId": registration.id, **details},
    )
    return request


def create_privacy_request(
    db: Session,
    *,
    user: User | None,
    request_type: str,
    email: str | None,
    details: str | None,
    registration_reference: str | None,
    request_ip: str | None,
) -> PrivacyRequest:
    requester_email = normalize_email(email or (user.email if user else "") or "")
    if not requester_email:
        raise ValueError("Enter an email address so we can verify and respond to your request.")
    request = PrivacyRequest(
        user_id=user.id if user else None,
        request_type=request_type,
        status="review_required" if user and user.role in {"admin", "organizer"} else "received",
        requester_email_hash=hash_opaque_token(requester_email),
        registration_reference=registration_reference.strip() if registration_reference else None,
        verification_method="authenticated_account" if user else "manual_contact",
        details=(details or "").strip()[:4000] or None,
        request_ip_hash=hash_ip(request_ip),
    )
    db.add(request)
    db.flush()
    record_audit(
        db,
        actor_user_id=user.id if user else None,
        action="privacy_request_received",
        resource_type="privacy_request",
        resource_id=request.id,
        metadata={"requestType": request_type, "verificationMethod": request.verification_method},
    )
    return request


def list_user_privacy_requests(db: Session, user: User) -> list[PrivacyRequest]:
    return db.scalars(
        select(PrivacyRequest)
        .where(PrivacyRequest.user_id == user.id)
        .order_by(PrivacyRequest.requested_at.desc())
        .limit(50)
    ).all()
