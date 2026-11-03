import datetime as dt
from uuid import UUID

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.services.auth_service import hash_password, hash_opaque_token
from app.services.privacy_retention import sweep_once
from app.services.privacy_service import erase_guest_registration, erase_user_account, guest_erasure_preview
from db import Base
from models import EmailLog, Event, Participant, PrivacyRequest, Registration, User, WhatsAppMessage


def _registration(db: Session, *, user_id=None, status="pending", created_at=None):
    participant = Participant(name="Runner", email="runner@example.test", normalized_email="runner@example.test", phone="9876543210")
    db.add(participant)
    db.flush()
    registration = Registration(
        event_id=UUID("00000000-0000-0000-0000-000000000001"),
        participant_id=participant.id,
        ticket_id=UUID("00000000-0000-0000-0000-000000000002"),
        user_id=user_id,
        status=status,
        payment_status="pending",
        responses={"email": "runner@example.test", "full_name": "Runner"},
        selections={"shirt": "M"},
        computed_total={"total": 120},
        registration_reference="SP-PRIVACY-001",
        confirmation_token_hash=hash_opaque_token("confirmation-token-123456"),
        confirmation_token_expires_at=(created_at or dt.datetime.now(dt.timezone.utc)) + dt.timedelta(days=7),
        claim_code_hash=hash_opaque_token("claim-code-123456"),
        ticket_token_hash=hash_opaque_token("ticket-token-123456"),
        created_at=created_at or dt.datetime.now(dt.timezone.utc),
    )
    db.add(registration)
    db.commit()
    return registration, participant


def test_guest_preview_and_erasure_revoke_credentials_and_redact_data():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        registration, participant = _registration(db)
        message = WhatsAppMessage(registration_id=registration.id, recipient_phone="919876543210",
                                  status="failed", provider_error_message="Recipient 919876543210 failed")
        unrelated = WhatsAppMessage(recipient_phone="919999999999", status="accepted")
        db.add_all([message, unrelated])
        db.add(EmailLog(
            recipient="runner@example.test",
            subject="Your ticket",
            email_type="TICKET",
            reference_type="REGISTRATION",
            reference_id=str(registration.id),
            status="pending",
        ))
        db.commit()
        preview = guest_erasure_preview(db, registration_reference=registration.registration_reference, confirmation_token="confirmation-token-123456", email="runner@example.test")
        assert preview["ticketAccessWillBeRevoked"] is True
        request = erase_guest_registration(db, registration_reference=registration.registration_reference, confirmation_token="confirmation-token-123456", email="runner@example.test", request_ip="127.0.0.1")
        db.commit()
        db.refresh(registration)
        db.refresh(participant)
        assert request.status == "completed"
        db.refresh(message)
        assert message.recipient_phone == "redacted"
        assert message.provider_error_message is None
        assert unrelated.recipient_phone == "919999999999"
        assert registration.confirmation_token_hash is None
        assert registration.claim_code_hash is None
        assert registration.ticket_token_hash is None
        assert registration.responses == {"privacyRedacted": True}
        assert participant.name == "Deleted participant"
        assert participant.email is None
        email_log = db.scalar(select(EmailLog))
        assert email_log.recipient == "redacted@erased.sportpass.invalid"
        assert email_log.status == "skipped_disabled"
        assert db.scalar(select(PrivacyRequest.id)) == request.id


def test_signed_in_erasure_removes_account_and_linked_registration_personal_data():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        user = User(name="Runner", email="runner@example.test", normalized_email="runner@example.test", password_hash=hash_password("strong-password"), role="participant", is_active=True)
        db.add(user)
        db.commit()
        registration, participant = _registration(db, user_id=user.id)
        summary = erase_user_account(db, user)
        db.commit()
        db.refresh(user)
        db.refresh(registration)
        db.refresh(participant)
        assert summary["registrations"] == 1
        assert not user.is_active
        assert user.email.endswith("@erased.sportpass.invalid")
        assert registration.user_id is None
        assert registration.responses == {"privacyRedacted": True}
        assert participant.name == "Deleted participant"


def test_retention_sweep_redacts_old_cancelled_guest_data():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        old = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=120)
        db.add(Event(
            id=UUID("00000000-0000-0000-0000-000000000001"),
            organization_id=UUID("00000000-0000-0000-0000-000000000003"),
            name="Old race", description="Old race", category="running", max_participants=100,
            status="published", distance="5K", participants=0, rules=[], end_date=old,
        ))
        db.commit()
        registration, participant = _registration(db, status="cancelled", created_at=old)
        count = sweep_once(lambda: Session(engine), now=dt.datetime.now(dt.timezone.utc), retention_days=90)
        assert count == 1
        db.expire_all()
        assert db.get(Registration, registration.id).responses == {"privacyRedacted": True}
        assert db.get(Participant, participant.id).name == "Deleted participant"
