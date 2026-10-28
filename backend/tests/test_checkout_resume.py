from unittest.mock import patch

import pytest
from fastapi import HTTPException

from app.api.v1.registrations import resume_registration
from app.services.auth_service import hash_opaque_token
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
        assert db.query(Registration).count() == 1
        assert registration.status == "awaiting_payment"
    finally:
        db.close()
        fixture.engine.dispose()
