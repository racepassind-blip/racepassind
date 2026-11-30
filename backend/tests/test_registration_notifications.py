import datetime as dt
from dataclasses import replace
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.orm import sessionmaker

from app.config import get_settings
from app.services.auth_service import hash_opaque_token
from app.services.email_service import SendEmailResult, send_registration_confirmation
from app.services.ticket_service import ticket_token_for_registration
from app.services.whatsapp_service import send_registration_confirmation_whatsapp
from db import Base
from models import Event, Organization, Participant, Registration, Ticket, WhatsAppMessage
from models import EmailLog


def _registration(db: Session, *, phone: str | None = "9876543210") -> Registration:
    organization = Organization(name="Notification Events", status="active")
    event = Event(
        organization=organization,
        name="Notification 10K",
        description="Test event",
        category="running",
        location_name="Bengaluru",
        country="India",
        max_participants=100,
        status="published",
        start_date=dt.datetime(2027, 1, 10, tzinfo=dt.timezone.utc),
        distance="10 km",
        rules=[],
    )
    participant = Participant(
        name="Runner",
        email="runner@example.test",
        normalized_email="runner@example.test",
        phone=phone,
        normalized_phone=phone,
    )
    db.add_all([organization, event, participant])
    db.flush()
    ticket = Ticket(
        event_id=event.id,
        name="Regular",
        description="Race ticket",
        price=10000,
        currency="INR",
        quantity_total=100,
        quantity_sold=1,
        is_active=True,
    )
    db.add(ticket)
    db.flush()
    registration = Registration(
        event_id=event.id,
        participant_id=participant.id,
        ticket_id=ticket.id,
        status="confirmed",
        payment_status="approved",
        quantity=1,
        participant_count=1,
        total_amount_paise=10000,
        participant_total_paise=10000,
        responses={"email": "runner@example.test"},
        computed_total={},
        registration_reference="SPE-NOTIFICATION-001",
    )
    db.add(registration)
    db.flush()
    db.commit()
    return db.get(Registration, registration.id)


def _email_content() -> dict:
    return {
        "recipient": "runner@example.test",
        "subject": "Your registration is confirmed",
        "body": "Confirmed",
        "html_body": "<p>Confirmed</p>",
        "attachments": [],
    }


def test_failed_automatic_attempt_recovers_email_once():
    from app.services.whatsapp_service import recover_confirmation_fallbacks
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine)
    with factory() as db:
        registration = _registration(db)
        configured = replace(get_settings(), whatsapp_ticket_template_name=None)
        with patch("app.services.whatsapp_service.get_settings", return_value=configured):
            assert send_registration_confirmation_whatsapp(db, registration)
            assert send_registration_confirmation_whatsapp(db, registration)
        assert db.query(WhatsAppMessage).count() == 1

    def deliver(db, log):
        log.status = "sent"
        db.commit()
        return SendEmailResult(True, "SENT", "sent", log)

    with patch("app.services.email_service._deliver_existing_log", side_effect=deliver) as sender:
        recover_confirmation_fallbacks(factory)
        recover_confirmation_fallbacks(factory)
        sender.assert_called_once()
    with factory() as db:
        assert db.query(EmailLog).one().status == "sent"
    engine.dispose()


def test_registration_confirmation_uses_whatsapp_before_email():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        registration = _registration(db)
        with patch(
            "app.services.whatsapp_service.send_registration_confirmation_whatsapp",
            return_value=True,
        ) as whatsapp, patch("app.services.email_service.send_email") as send:
            result = send_registration_confirmation(db, registration)

        assert result.success is True
        assert result.status == "NOTIFICATION_QUEUED"
        whatsapp.assert_called_once()
        send.assert_not_called()
    engine.dispose()


def test_registration_confirmation_falls_back_to_email_when_whatsapp_fails():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        registration = _registration(db)
        with patch(
            "app.services.whatsapp_service.send_registration_confirmation_whatsapp",
            return_value=False,
        ), patch(
            "app.services.registration_email_content.build_registration_confirmation_content",
            return_value=_email_content(),
        ), patch(
            "app.services.email_service.send_email",
            return_value=SendEmailResult(True, "SENT", "Email sent"),
        ) as send:
            result = send_registration_confirmation(db, registration)

        assert result.success is True
        assert result.status == "SENT"
        send.assert_called_once()
        assert send.call_args.kwargs["is_resend"] is False
    engine.dispose()


def test_registration_without_phone_uses_email_fallback():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        registration = _registration(db, phone=None)
        with patch(
            "app.services.whatsapp_service.send_registration_confirmation_whatsapp",
            return_value=False,
        ) as whatsapp, patch(
            "app.services.registration_email_content.build_registration_confirmation_content",
            return_value=_email_content(),
        ), patch(
            "app.services.email_service.send_email",
            return_value=SendEmailResult(True, "SENT", "Email sent"),
        ) as send:
            result = send_registration_confirmation(db, registration)

        assert result.status == "SENT"
        whatsapp.assert_called_once()
        send.assert_called_once()
    engine.dispose()


def test_whatsapp_confirmation_records_provider_acceptance():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        registration = _registration(db)
        configured = replace(
            get_settings(),
            ticket_signing_secret="test-ticket-signing-secret",
            whatsapp_access_token="test-access-token",
            whatsapp_phone_number_id="test-phone-number-id",
            whatsapp_ticket_template_name="sportpass_ticket",
        )
        with patch("app.services.ticket_service.get_settings", return_value=configured):
            registration.confirmation_token_hash = hash_opaque_token("confirmation-token")
            registration.ticket_token_hash = hash_opaque_token(ticket_token_for_registration(registration))
        db.commit()

        with patch("app.services.whatsapp_service.get_settings", return_value=configured), patch(
            "app.services.ticket_service.get_settings", return_value=configured,
        ), patch(
            "app.services.whatsapp_service.build_ticket_pdf",
            return_value=b"%PDF-test",
        ), patch(
            "app.services.whatsapp_service.send_ticket_document",
            return_value={"messages": [{"id": "wamid.test"}]},
        ):
            assert send_registration_confirmation_whatsapp(db, registration) is True

        message = db.query(WhatsAppMessage).one()
        assert message.status == "accepted"
        assert message.provider_message_id == "wamid.test"
    engine.dispose()
