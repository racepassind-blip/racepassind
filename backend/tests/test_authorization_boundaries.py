"""Regression tests for cross-tenant authorization boundaries."""

from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.api.deps import get_authorized_event, get_authorized_organization, require_csrf
from app.services.refund_service import create_manual_refund
from db import Base
from models import Event, Organization, OrganizationMember, User


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def _tenant(db, suffix: str):
    organization = Organization(name=f"Club {suffix}", status="active")
    user = User(name=f"Organizer {suffix}", email=f"{uuid4()}@example.test",
                password_hash="test", role="organizer", is_active=True)
    db.add_all([organization, user])
    db.flush()
    db.add(OrganizationMember(organization_id=organization.id, user_id=user.id,
                              member_role="organizer"))
    event = Event(
        name=f"Event {suffix}", description="Authorization test event",
        organization_id=organization.id, status="draft", category="running",
        distance="5 KM", max_participants=100, location_name="Test venue",
        rules=[], field_config={}, addon_config={},
    )
    db.add(event)
    db.commit()
    return organization, user, event


def test_organizer_cannot_access_another_organization(db):
    _, user_a, event_a = _tenant(db, "A")
    _, user_b, event_b = _tenant(db, "B")

    assert get_authorized_event(db, user_a, event_a.id).id == event_a.id
    with pytest.raises(HTTPException) as event_error:
        get_authorized_event(db, user_a, event_b.id)
    assert event_error.value.status_code == 404

    with pytest.raises(HTTPException) as org_error:
        get_authorized_organization(db, user_a, event_b.organization_id)
    assert org_error.value.status_code == 404
    assert get_authorized_event(db, user_b, event_b.id).id == event_b.id


def test_manual_refund_rejects_foreign_event(db):
    _, user_a, event_a = _tenant(db, "A")
    _, _, event_b = _tenant(db, "B")

    with pytest.raises(ValueError, match="does not belong"):
        create_manual_refund(
            db, organizer_id=event_a.organization_id, event_id=event_b.id,
            registration_id=None, participant_name="Participant",
            participant_contact=None, amount_paise=100,
            refund_reason="Test", notes=None, refund_utr=None,
            actor_user_id=user_a.id,
        )


def test_csrf_rejects_mismatched_tokens():
    with pytest.raises(HTTPException) as exc:
        require_csrf(None, "cookie-token", "cookie-tokex")
    assert exc.value.status_code == 403
