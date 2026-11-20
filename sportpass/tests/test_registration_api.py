from __future__ import annotations

import json

import pytest

from backend.api.registration import _registration_payload, handler


def test_handler_rejects_requests_without_jwt_subject() -> None:
    response = handler({"requestContext": {"requestId": "request-1"}}, object())

    assert response["statusCode"] == 401
    assert json.loads(response["body"])["code"] == "authentication_required"


def test_registration_payload_rejects_client_pricing_and_tenant_fields() -> None:
    with pytest.raises(ValueError):
        _registration_payload(
            {
                "ticketId": "ticket-1",
                "orgId": "attacker-org",
                "pricePaise": 1,
                "participant": {
                    "fullName": "Asha Rao",
                    "email": "asha@example.com",
                    "consentVersion": "v1",
                },
            }
        )
