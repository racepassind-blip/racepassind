from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from backend.api.admin import _route


def test_paid_verification_admin_routes_are_registered():
    serverless = (Path(__file__).parents[1] / "serverless.yml").read_text()

    expected_routes = (
        "method: POST\n          path: /admin/organizations/{organizationId}/paid-verification/review",
        "method: POST\n          path: /admin/organizations/{organizationId}/paid-verification/suspend",
        "method: GET\n          path: /admin/organizations/{organizationId}/direct-upi/audit",
        "method: GET\n          path: /admin/organizations/{organizationId}/payment-destinations",
        "method: POST\n          path: /admin/organizations/{organizationId}/payment-destinations/{destinationId}/review",
        "method: PUT\n          path: /admin/organizations/{organizationId}/direct-upi",
        "method: PUT\n          path: /admin/organizations/{organizationId}/cashfree",
    )
    for route in expected_routes:
        assert route in serverless


def test_paid_verification_admin_routes_are_supported_by_http_api_events():
    assert _route({"requestContext": {"http": {"method": "POST", "path": "/admin/organizations/org-1/paid-verification/review"}}}) == "POST /admin/organizations/org-1/paid-verification/review"
    assert _route({"requestContext": {"http": {"method": "POST", "path": "/admin/organizations/org-1/paid-verification/suspend"}}}) == "POST /admin/organizations/org-1/paid-verification/suspend"
    assert _route({"requestContext": {"http": {"method": "GET", "path": "/admin/organizations/org-1/direct-upi/audit"}}}) == "GET /admin/organizations/org-1/direct-upi/audit"
    assert _route({"requestContext": {"http": {"method": "GET", "path": "/admin/organizations/org-1/payment-destinations"}}}) == "GET /admin/organizations/org-1/payment-destinations"
    assert _route({"requestContext": {"http": {"method": "POST", "path": "/admin/organizations/org-1/payment-destinations/primary/review"}}}) == "POST /admin/organizations/org-1/payment-destinations/primary/review"
    assert _route({"requestContext": {"http": {"method": "PUT", "path": "/admin/organizations/org-1/direct-upi"}}}) == "PUT /admin/organizations/org-1/direct-upi"
    assert _route({"requestContext": {"http": {"method": "PUT", "path": "/admin/organizations/org-1/cashfree"}}}) == "PUT /admin/organizations/org-1/cashfree"


def test_payment_destination_review_rejects_unknown_destination_ids():
    from backend.api import admin as admin_api

    event = {
        "routeKey": "POST /admin/organizations/{organizationId}/payment-destinations/{destinationId}/review",
        "pathParameters": {"organizationId": "org-1", "destinationId": "not-primary"},
        "requestContext": {"requestId": "request-destination-1", "authorizer": {"jwt": {"claims": {"sub": "admin-1", "groups": ["admin"], "amr": ["mfa"]}}}},
        "body": '{"status":"APPROVED"}',
    }
    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setenv("CORE_TABLE_NAME", "core-test")
        monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=lambda _name: object()))
        response = admin_api.handler(event, object())
    finally:
        monkeypatch.undo()

    assert response["statusCode"] == 422
    assert "not available" in response["body"]


def test_paid_verification_view_includes_organization_context():
    from backend.api.organization import _paid_verification_view

    view = _paid_verification_view(
        {
            "name": {"S": "Asha Runners"},
            "organizationType": {"S": "SCHOOL"},
            "city": {"S": "Mysuru"},
            "state": {"S": "Karnataka"},
        },
        "org-1",
    )

    assert view["organizationName"] == "Asha Runners"
    assert view["organizationType"] == "SCHOOL"
    assert view["city"] == "Mysuru"
    assert view["state"] == "Karnataka"
