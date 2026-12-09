from __future__ import annotations

import json

import pytest
from botocore.exceptions import ClientError

from backend.api.registration import (
    _provider_error_code,
    _provider_error_log,
    _registration_payload,
    _route,
    _sanitize_log_value,
    handler,
)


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


def test_account_creation_route_still_requires_jwt() -> None:
    response = handler(
        {
            "routeKey": "POST /events/{eventId}/registrations",
            "requestContext": {"requestId": "request-2"},
        },
        object(),
    )

    assert response["statusCode"] == 401
    assert json.loads(response["body"])["code"] == "authentication_required"


def test_guest_routes_are_distinct_public_contracts() -> None:
    assert _route({"routeKey": "POST /guest/events/{eventId}/registrations"}) == "POST /guest/events/{eventId}/registrations"
    assert _route({"routeKey": "POST /guest/registrations/{registrationId}/status"}) == "POST /guest/registrations/{registrationId}/status"
    assert _route({"routeKey": "POST /guest/registrations/{registrationId}/resume"}) == "POST /guest/registrations/{registrationId}/resume"
    assert _route({"routeKey": "POST /guest/registrations/{registrationId}/reconcile"}) == "POST /guest/registrations/{registrationId}/reconcile"
    assert _route({"routeKey": "POST /guest/registrations/{registrationId}/ticket"}) == "POST /guest/registrations/{registrationId}/ticket"
    assert _route({"routeKey": "POST /public/tickets/{registrationId}/access"}) == "POST /public/tickets/{registrationId}/access"


def test_provider_error_code_is_safe_and_preserves_dynamo_condition_classification() -> None:
    error = ClientError(
        {"Error": {"Code": "TransactionCanceledException", "Message": "private provider details"}},
        "TransactWriteItems",
    )

    assert _provider_error_code(error) == "TransactionCanceledException"
    assert _provider_error_code(RuntimeError("private details")) is None


def test_provider_error_log_keeps_provider_context_and_redacts_credentials() -> None:
    error = ClientError(
        {
            "Error": {
                "Code": "ValidationException",
                "Message": "invalid request",
                "RequestId": "aws-request-1",
            },
            "ResponseMetadata": {"HTTPStatusCode": 400},
        },
        "TransactWriteItems",
    )

    log = _provider_error_log(error, "request-3", {"route": "POST /guest/events/{eventId}/registrations", "event_id": "event-1"})

    assert log["error"]["code"] == "ValidationException"
    assert log["error"]["operation"] == "TransactWriteItems"
    assert log["error"]["response"]["Error"]["RequestId"] == "aws-request-1"
    assert _sanitize_log_value({"confirmationToken": "do-not-log"}) == {"confirmationToken": "[REDACTED]"}
    assert "Traceback" not in log["error"]["traceback"]
