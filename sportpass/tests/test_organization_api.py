from __future__ import annotations

import json

from backend.api.organization import handler


def test_organization_routes_require_verified_authentication():
    response = handler(
        {"routeKey": "GET /organizations", "requestContext": {"requestId": "request-1"}},
        object(),
    )

    assert response["statusCode"] == 401
    assert json.loads(response["body"])["code"] == "authentication_required"


def test_organization_payload_cannot_smuggle_role_or_tenant_fields():
    event = {
        "routeKey": "POST /admin/organizations",
        "requestContext": {
            "requestId": "request-1",
            "authorizer": {"jwt": {"claims": {"sub": "admin-1", "groups": ["admin"], "amr": ["mfa"]}}},
        },
        "headers": {"idempotency-key": "org-command-1"},
        "body": json.dumps({"name": "Asha Runners", "role": "admin"}),
    }

    response = handler(event, object())

    assert response["statusCode"] == 422
    assert json.loads(response["body"])["code"] == "invalid_request"
