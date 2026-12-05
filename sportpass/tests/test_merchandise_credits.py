from __future__ import annotations

import json
import sys
from types import SimpleNamespace

from backend.api.merchandise import handler


def _s(value: str) -> dict[str, str]:
    return {"S": value}


def _n(value: int) -> dict[str, str]:
    return {"N": str(value)}


class _CreditsDynamo:
    def query(self, *, TableName, **_kwargs):
        assert TableName == "identity"
        return {
            "Items": [
                {
                    "organizationId": _s("org-1"),
                    "role": _s("organizer"),
                    "status": _s("active"),
                }
            ]
        }

    def get_item(self, *, TableName, Key, **_kwargs):
        key = {name: value["S"] for name, value in Key.items()}
        records = {
            ("core", "ORG#org-1", "PROFILE"): {
                "name": _s("Asha Runners"),
                "organizationType": _s("club"),
                "city": _s("Pune"),
                "state": _s("Maharashtra"),
            },
            ("core", "ORG#org-1#CREDITS", "ACCOUNT"): {
                "balancePaise": _n(125000),
            },
            ("core", "ADMIN#SETTINGS", "CREDITS"): {
                "upiId": _s("sportpassind@oksbi"),
                "payeeName": _s("SportPass India"),
            },
        }
        item = records.get((TableName, key["PK"], key["SK"]))
        return {"Item": item} if item else {}


def test_organizer_credits_returns_existing_account_balance(monkeypatch):
    monkeypatch.setenv("CORE_TABLE_NAME", "core")
    monkeypatch.setenv("IDENTITY_TABLE_NAME", "identity")
    dynamo = _CreditsDynamo()
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=lambda name: dynamo))

    response = handler(
        {
            "routeKey": "GET /organizer/credits",
            "requestContext": {
                "requestId": "request-1",
                "authorizer": {
                    "jwt": {"claims": {"sub": "user-1", "groups": ["organizer"]}}
                },
            },
        },
        object(),
    )

    assert response["statusCode"] == 200
    assert json.loads(response["body"]) == {
        "accounts": [{"organizationId": "org-1", "balancePaise": 125000}],
        "paymentSettings": {
            "method": "UPI",
            "upiId": "sportpassind@oksbi",
            "payeeName": "SportPass India",
            "qrDataUrl": None,
            "configured": True,
        },
    }


class _AdminOrganizationsDynamo:
    def admin_list_groups_for_user(self, **_kwargs):
        return {"Groups": [{"GroupName": "admin"}]}

    def scan(self, **_kwargs):
        return {
            "Items": [
                {
                    "organizationId": _s("org-active"),
                    "name": _s("Sportpass Events"),
                    "status": _s("active"),
                    "organizationType": _s("club"),
                    "city": _s("Mysuru"),
                    "state": _s("Karnataka"),
                    "allowDirectUpi": {"BOOL": True},
                    "paidVerificationStatus": _s("VERIFIED"),
                },
                {
                    "organizationId": _s("org-pending"),
                    "name": _s("Pending Events"),
                    "status": _s("pending"),
                },
            ]
        }


def test_admin_organizer_options_include_active_profiles(monkeypatch):
    monkeypatch.setenv("CORE_TABLE_NAME", "core")
    monkeypatch.setenv("IDENTITY_TABLE_NAME", "identity")
    monkeypatch.setenv("COGNITO_USER_POOL_ID", "pool")
    dynamo = _AdminOrganizationsDynamo()
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=lambda name: dynamo))

    response = handler(
        {
            "routeKey": "GET /organizer/organizations",
            "requestContext": {
                "requestId": "request-admin-organizations",
                "authorizer": {
                    "jwt": {"claims": {"sub": "admin-1"}}
                },
            },
        },
        object(),
    )

    assert response["statusCode"] == 200
    assert json.loads(response["body"]) == [
        {
            "id": "org-active",
            "name": "Sportpass Events",
            "organizationType": "club",
            "city": "Mysuru",
            "state": "Karnataka",
            "description": None,
            "website": None,
            "logoUrl": None,
            "status": "active",
            "onboardingStatus": "completed",
            "allowDirectUpi": True,
            "allowCashfree": False,
            "paidVerificationStatus": "VERIFIED",
        }
    ]
