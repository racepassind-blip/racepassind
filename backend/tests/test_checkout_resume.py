from unittest.mock import patch

import pytest
from fastapi import HTTPException

from app.api.v1.registrations import _confirmation_response, resume_registration
from app.services.auth_service import hash_opaque_token, utc_now
from app.services.registration_service import load_confirmation_registration
from tests.test_cashfree_integration import CashfreeIntegrationTests
from models import Registration


def test_resume_requires_owner_and_preserves_booking():
    fixture = CashfreeIntegrationTests()
    fixture.setUp()
    db = fixture.db
    try:
        registration = db.query(Registration).first()
        with pytest.raises(HTTPException) as error:
            resume_registration(registration.id, user=fixture.admin, db=db)
        assert error.value.status_code == 404
        registration.user_id = fixture.admin.id
        db.commit()
        with patch("app.api.v1.registrations._batch_confirmation_response", return_value={"registrations": []}):
            result = resume_registration(registration.id, user=fixture.admin, db=db)
        assert hash_opaque_token(result["confirmationToken"]) == registration.confirmation_token_hash
        assert registration.confirmation_token_expires_at is not None
        assert db.query(Registration).count() == 1
        assert registration.status == "awaiting_payment"
    finally:
        db.close()
        fixture.engine.dispose()


def test_expired_confirmation_token_is_rejected():
    fixture = CashfreeIntegrationTests()
    fixture.setUp()
    db = fixture.db
    try:
        registration = db.query(Registration).first()
        registration.confirmation_token_expires_at = utc_now()
        db.commit()
        assert load_confirmation_registration(db, "test-confirmation-token") is None
    finally:
        db.close()
        fixture.engine.dispose()


def test_private_confirmation_response_does_not_disclose_participant_details():
    fixture = CashfreeIntegrationTests()
    fixture.setUp()
    db = fixture.db
    try:
        registration = db.query(Registration).first()
        response = _confirmation_response(db, registration, private_link=True)
        assert response["participant"] == {"name": "Runner"}
        assert response["participants"] == []
        assert "email" not in response["participant"]
        assert "phone" not in response["participant"]
        assert response["responses"] == {}
        assert response["selections"] == {}
        assert response["computedTotal"] == {}
    finally:
        db.close()
        fixture.engine.dispose()
