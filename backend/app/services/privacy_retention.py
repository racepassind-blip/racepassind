"""Bounded, retryable redaction for abandoned guest registrations."""

from __future__ import annotations

import datetime as dt
import logging
from threading import Event as StopEvent, Thread

from sqlalchemy import select, text
from sqlalchemy.orm import Session, selectinload

from app.config import get_settings
from app.services.audit_service import record_audit
from app.services.privacy_service import redact_registration_personal_data
from models import Event, Registration

logger = logging.getLogger(__name__)
LOCK_ID = 734019823
RETENTION_DAYS = 90


def sweep_once(session_factory, *, now: dt.datetime | None = None, retention_days: int = RETENTION_DAYS) -> int:
    now = now or dt.datetime.now(dt.timezone.utc)
    cutoff = now - dt.timedelta(days=retention_days)
    with session_factory() as db:
        registrations = db.scalars(
            select(Registration)
            .join(Event, Event.id == Registration.event_id)
            .options(selectinload(Registration.participant), selectinload(Registration.participant_memberships))
            .where(
                Registration.user_id.is_(None),
                Registration.status.in_(("expired", "cancelled", "rejected")),
                Registration.created_at < cutoff,
                (Event.end_date < cutoff) | ((Event.end_date.is_(None)) & (Registration.created_at < cutoff)),
            )
            .order_by(Registration.created_at)
            .limit(500)
        ).all()
        count = 0
        for registration in registrations:
            redact_registration_personal_data(db, [registration], reason="guest_retention_expiry")
            record_audit(
                db,
                actor_user_id=None,
                action="guest_retention_redaction_completed",
                resource_type="registration",
                resource_id=registration.id,
                metadata={"retentionDays": retention_days},
            )
            count += 1
        db.commit()
        return count


def start_privacy_retention_worker(session_factory, engine):
    stop = StopEvent()

    def run():
        while not stop.is_set():
            try:
                with engine.connect() as lock:
                    postgres = engine.dialect.name == "postgresql"
                    acquired = not postgres or lock.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": LOCK_ID})
                    if acquired:
                        sweep_once(session_factory)
            except Exception as exc:
                logger.warning("privacy_retention_sweep_failed error=%s", type(exc).__name__)
            stop.wait(24 * 60 * 60)

    worker = Thread(name="privacy-retention", target=run, daemon=True)
    worker.start()
    return stop, worker
