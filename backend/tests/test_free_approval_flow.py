from unittest.mock import patch
import importlib.util
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.orm import sessionmaker
from sqlalchemy import select
from sqlalchemy import text
from alembic.migration import MigrationContext
from alembic.operations import Operations

from db import Base
from tests.test_sport_isolation import make_event, register
from app.api.v1.events import update_event
from app.schemas.events import OrganizerEventUpdateV1
from app.services.registration_service import decide_registration_payment
from app.services.ticket_service import verified_ticket_qr_payload
from app.services.registration_email_content import build_registration_pending_approval_content, build_registration_confirmation_content
from app.services.email_service import send_registration_pending_approval
from models import CommunicationConfig, EmailLog


def test_existing_event_enable_disable_and_approval_preserve_old_tickets():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        event, user, payload = make_event(db, "running")
        original = register(db, event)
        original_qr = verified_ticket_qr_payload(original)
        payload.pop("organization_id")
        payload["categories"][0]["id"] = event.categories[0].id
        payload["categories"][0]["tickets"][0]["id"] = event.categories[0].tickets[0].id
        payload["approval_required"] = True
        update_event(event.id, OrganizerEventUpdateV1.model_validate(payload), user=user, db=db, storage=None)
        pending = register(db, event, "New applicant")
        assert pending.status == "pending_approval"
        assert verified_ticket_qr_payload(pending) is None
        assert verified_ticket_qr_payload(original) == original_qr
        content = build_registration_pending_approval_content(db, pending)
        assert "pending organizer approval" in content["subject"]
        assert content["attachments"] == []
        assert "payment is being reviewed" not in content["body"]
        payload["approval_required"] = False
        update_event(event.id, OrganizerEventUpdateV1.model_validate(payload), user=user, db=db, storage=None)
        assert register(db, event, "Later applicant").status == "confirmed"
        ids = []
        decide_registration_payment(db, user, event.id, pending.id, decision="approve", send_confirmation_emails=False, confirmation_registration_ids=ids)
        assert pending.status == "confirmed"
        assert ids == [pending.id]
        assert verified_ticket_qr_payload(pending)
        sold = pending.ticket.quantity_sold
        decide_registration_payment(db, user, event.id, pending.id, decision="approve", send_confirmation_emails=False)
        assert pending.ticket.quantity_sold == sold
        with patch("app.services.registration_email_content.build_ticket_pdf", return_value=b"pdf"):
            approved = build_registration_confirmation_content(db, pending)
        assert "Registration approved" in approved["subject"]
        assert approved["attachments"]
        with patch("app.services.email_service.send_email") as send:
            assert send_registration_pending_approval(db, pending).status == "SKIPPED"
            send.assert_not_called()
    engine.dispose()


def test_migration_preserves_existing_events_and_defaults_off():
    path = Path(__file__).resolve().parents[1] / "migrations/versions/0104_registration_approval.py"
    spec = importlib.util.spec_from_file_location("approval_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE events (id INTEGER PRIMARY KEY, name TEXT)"))
        connection.execute(text("INSERT INTO events VALUES (1, 'Existing event')"))
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
            assert connection.execute(text("SELECT name, approval_required FROM events")).one() == ("Existing event", 0)
            migration.downgrade()
            assert connection.execute(text("SELECT name FROM events")).scalar_one() == "Existing event"
    engine.dispose()


def test_approval_emails_recover_and_suppress_obsolete_pending_notice():
    from app.services.approval_notifications import recover_notifications, PENDING, APPROVED
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    with factory() as db:
        event, user, _ = make_event(db, "running")
        event.approval_required = True
        db.add(CommunicationConfig(channel="EMAIL", enabled=True, configuration={"sender_name": "SportPass", "gmail_address": "sender@example.test"}))
        db.commit()
        pending = register(db, event)
        # Simulate the HTTP process stopping before its background task ran.
        assert db.scalar(select(EmailLog).where(EmailLog.email_type == PENDING)).status == "pending_limit"
        decide_registration_payment(db, user, event.id, pending.id, decision="approve", send_confirmation_emails=False)
    with patch("app.services.email_service.gmail_api_configured", return_value=True), patch("app.services.email_service.send_gmail_message") as send, patch("app.services.registration_email_content.build_ticket_pdf", return_value=b"pdf"):
        recover_notifications(factory)
        recover_notifications(factory)
        assert send.call_count == 1
        message = send.call_args.args[0]
        assert "Registration approved" in message["Subject"]
        assert any(part.get_content_type() == "application/pdf" for part in message.walk())
    with factory() as db:
        assert db.scalar(select(EmailLog).where(EmailLog.email_type == PENDING)).status == "skipped_disabled"
        assert db.scalar(select(EmailLog).where(EmailLog.email_type == APPROVED)).status == "sent"
    engine.dispose()
