"""Approval email intents committed atomically with registration state changes."""
import datetime as dt
import logging

from sqlalchemy import select

from app.services.auth_service import utc_now
from models import EmailLog, Event

PENDING = "REGISTRATION_PENDING_APPROVAL"
APPROVED = "REGISTRATION_APPROVED"
logger = logging.getLogger(__name__)


def queue_notification(db, registration, *, approved=False):
    # Call only under the event/registration gate, on the actual transition.
    recipient = (registration.responses or {}).get("email") or registration.participant.email
    event_name = db.get(Event, registration.event_id).name
    db.add(EmailLog(
        recipient=recipient or "", event_id=registration.event_id,
        subject=(f"Registration approved — your ticket for {event_name}" if approved
                 else f"Registration pending organizer approval — {event_name}"),
        email_type=APPROVED if approved else PENDING,
        reference_type="REGISTRATION", reference_id=str(registration.id),
        status="pending_limit",
    ))


def deliver_notification(db, registration, *, approved=False):
    from app.services.email_service import _deliver_existing_log, SendEmailResult
    log = db.scalar(select(EmailLog).where(
        EmailLog.reference_type == "REGISTRATION",
        EmailLog.reference_id == str(registration.id),
        EmailLog.email_type == (APPROVED if approved else PENDING),
    ).order_by(EmailLog.created_at.desc()).limit(1))
    if log is None:
        return SendEmailResult(False, "SKIPPED", "No approval notification queued")
    result = _deliver_existing_log(db, log)
    if log.status == "pending_limit":
        log.attempted_at = utc_now()
    registration.email_status = "SENT" if log.status == "sent" else ("PENDING_LIMIT" if log.status == "pending_limit" else registration.email_status)
    db.commit()
    return result


def recover_notifications(session_factory):
    """Called by the elected worker; row locks also serialize immediate delivery."""
    from uuid import UUID
    from models import Registration
    cutoff = utc_now() - dt.timedelta(minutes=5)
    with session_factory() as db:
        jobs = list(db.execute(select(EmailLog.reference_id, EmailLog.email_type).where(
            EmailLog.reference_type == "REGISTRATION",
            EmailLog.email_type.in_((PENDING, APPROVED)),
            EmailLog.status == "pending_limit",
            (EmailLog.attempted_at.is_(None)) | (EmailLog.attempted_at <= cutoff),
        ).order_by(EmailLog.created_at).limit(50)))
    for reference, kind in jobs:
        with session_factory() as db:
            try:
                registration = db.get(Registration, UUID(reference))
                if registration is not None:
                    deliver_notification(db, registration, approved=kind == APPROVED)
            except Exception as exc:
                db.rollback()
                logger.warning("approval_email_recovery_failed error_type=%s", type(exc).__name__)
