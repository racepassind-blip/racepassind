import json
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


class _PaidReviewDynamo:
    def __init__(self):
        self.profile = {
            "PK": {"S": "ORG#org-1"},
            "SK": {"S": "PROFILE"},
            "organizationId": {"S": "org-1"},
            "entityType": {"S": "ORGANIZATION"},
            "name": {"S": "Asha Runners"},
            "responsiblePerson": {"S": "Asha"},
            "email": {"S": "asha@example.com"},
            "status": {"S": "active"},
            "paidVerificationStatus": {"S": "UNDER_REVIEW"},
            "allowDirectUpi": {"BOOL": False},
            "allowCashfree": {"BOOL": False},
            "compatibilityJson": {"S": json.dumps({"applicationUserId": "user-1"})},
        }
        self.transactions = []

    def get_item(self, **_kwargs):
        return {"Item": self.profile}

    def transact_write_items(self, **kwargs):
        self.transactions.append(kwargs)
        update = kwargs["TransactItems"][0]["Update"]
        for assignment in update["UpdateExpression"][4:].split(", "):
            alias, token = assignment.split(" = ")
            self.profile[update["ExpressionAttributeNames"][alias]] = update["ExpressionAttributeValues"][token]


def test_paid_verification_review_queues_rejection_and_approval_emails(monkeypatch):
    from backend.api import admin as admin_api

    dynamo = _PaidReviewDynamo()
    monkeypatch.setattr(admin_api, "require_privileged_admin", lambda _event: None)
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=lambda name: dynamo if name == "dynamodb" else object()))
    monkeypatch.setenv("CORE_TABLE_NAME", "core-test")
    monkeypatch.setenv("SPORTPASS_STAGE", "dev")

    base_event = {
        "routeKey": "POST /admin/organizations/{organizationId}/paid-verification/review",
        "pathParameters": {"organizationId": "org-1"},
        "requestContext": {"requestId": "review-request", "authorizer": {"jwt": {"claims": {"sub": "admin-1"}}}},
    }
    rejected = admin_api.handler({**base_event, "body": json.dumps({"status": "REJECTED", "rejection_reason": "Billing name not matching"})}, None)
    assert rejected["statusCode"] == 200
    rejection_put = dynamo.transactions[0]["TransactItems"][1]["Put"]
    assert rejection_put["Item"]["notificationTemplateId"] == {"S": "organizer.paid_verification.rejected"}
    rejection_variables = json.loads(rejection_put["Item"]["notificationVariablesJson"]["S"])
    assert rejection_variables["details"] == "Billing name not matching"
    assert rejection_variables["setup_url"] == "https://dev.sportpassindia.com/organizer?tab=organization#paid-verification"

    verified = admin_api.handler({**base_event, "body": json.dumps({"status": "VERIFIED", "enable_direct_upi": True, "enable_cashfree": True})}, None)
    assert verified["statusCode"] == 200
    approval_put = dynamo.transactions[1]["TransactItems"][1]["Put"]
    assert approval_put["Item"]["notificationTemplateId"] == {"S": "organizer.paid_verification.verified"}
    approval_variables = json.loads(approval_put["Item"]["notificationVariablesJson"]["S"])
    assert approval_variables["details"] == "Enabled payment methods: Direct UPI, Cashfree."


class _DirectUpiDynamo:
    def __init__(self):
        self.profile = {
            "PK": {"S": "ORG#org-1"},
            "SK": {"S": "PROFILE"},
            "organizationId": {"S": "org-1"},
            "entityType": {"S": "ORGANIZATION"},
            "paidVerificationStatus": {"S": "VERIFIED"},
            "directUpiDestinationStatus": {"S": "APPROVED"},
            "allowDirectUpi": {"BOOL": False},
            "compatibilityJson": {"S": json.dumps({"directUpiAudit": []})},
        }

    def get_item(self, **_kwargs):
        return {"Item": self.profile}

    def update_item(self, **kwargs):
        names = kwargs.get("ExpressionAttributeNames", {})
        values = kwargs["ExpressionAttributeValues"]
        for assignment in kwargs["UpdateExpression"][4:].split(", "):
            alias, token = assignment.split(" = ")
            self.profile[names.get(alias, alias)] = values[token]
        return {"Attributes": self.profile}


def test_direct_upi_toggle_updates_access_and_audits_previous_value(monkeypatch):
    from backend.api import admin as admin_api

    dynamo = _DirectUpiDynamo()
    monkeypatch.setattr(admin_api, "require_privileged_admin", lambda _event: None)
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=lambda name: dynamo))
    monkeypatch.setenv("CORE_TABLE_NAME", "core-test")

    base_event = {
        "routeKey": "PUT /admin/organizations/{organizationId}/direct-upi",
        "pathParameters": {"organizationId": "org-1"},
        "requestContext": {"requestId": "direct-upi-request", "authorizer": {"jwt": {"claims": {"sub": "admin-1"}}}},
    }

    enabled = admin_api.handler({**base_event, "body": '{"allow":true}'}, None)

    assert enabled["statusCode"] == 200
    assert json.loads(enabled["body"]) == {"allowDirectUpi": True, "activeDirectUpiEvents": []}
    enabled_audit = json.loads(dynamo.profile["compatibilityJson"]["S"])["directUpiAudit"][-1]
    assert enabled_audit["allowDirectUpi"] is True
    assert enabled_audit["previousValue"] is False

    disabled = admin_api.handler({**base_event, "body": '{"allow":false}'}, None)

    assert disabled["statusCode"] == 200
    assert json.loads(disabled["body"]) == {"allowDirectUpi": False, "activeDirectUpiEvents": []}
    disabled_audit = json.loads(dynamo.profile["compatibilityJson"]["S"])["directUpiAudit"][-1]
    assert disabled_audit["allowDirectUpi"] is False
    assert disabled_audit["previousValue"] is True
