from __future__ import annotations

import json
import sys
import types

from botocore.exceptions import ClientError

from backend.api import admin
from backend.persistence.keys import organization_profile_key, user_profile_key


def _key(key: dict[str, str]) -> tuple[tuple[str, str], ...]:
    return tuple(sorted(key.items()))


def _text_item(values: dict[str, str]) -> dict[str, dict[str, str]]:
    return {name: {"S": value} for name, value in values.items()}


class FakeDynamo:
    def __init__(self, items: dict[tuple[tuple[str, str], ...], dict[str, dict[str, str]]]):
        self.items = items
        self.transactions = []

    def get_item(self, **kwargs):
        key = _key({name: value["S"] for name, value in kwargs["Key"].items()})
        item = self.items.get(key)
        return {"Item": item} if item else {}

    def transact_write_items(self, **kwargs):
        self.transactions.append(kwargs)
        profile_key = _key(organization_profile_key("application-1"))
        update = kwargs["TransactItems"][2]["Update"]
        self.items[profile_key]["status"] = {"S": "active"}
        self.items[profile_key]["compatibilityJson"] = update["ExpressionAttributeValues"][":compatibility"]
        raise ClientError(
            {"Error": {"Code": "TransactionCanceledException", "Message": "conditional write lost a race"}},
            "TransactWriteItems",
        )


class FakeCognito:
    def admin_get_user(self, **kwargs):
        return {"UserStatus": "CONFIRMED", "UserAttributes": [{"Name": "email_verified", "Value": "true"}]}

    def admin_add_user_to_group(self, **kwargs):
        return {}


def test_approval_race_returns_success_after_winning_transaction(monkeypatch):
    application_id = "application-1"
    compatibility = {
        "applicationStatus": "pending",
        "applicationUserId": "user-1",
        "applicationHistory": [],
    }
    profile = _text_item(
        {
            "PK": f"ORG#{application_id}",
            "SK": "PROFILE",
            "entityType": "ORGANIZATION",
            "organizationId": application_id,
            "name": "Asha Runners",
            "email": "asha@example.com",
            "responsiblePerson": "Asha",
            "status": "pending",
        }
    )
    profile["compatibilityJson"] = {"S": json.dumps(compatibility, separators=(",", ":"))}
    dynamo = FakeDynamo(
        {
            _key(organization_profile_key(application_id)): profile,
            _key(user_profile_key("user-1")): _text_item(
                {"PK": "USER#user-1", "SK": "PROFILE", "email": "asha@example.com"}
            ),
        }
    )
    cognito = FakeCognito()
    boto3 = types.ModuleType("boto3")
    boto3.client = lambda name: {"dynamodb": dynamo, "cognito-idp": cognito}[name]

    monkeypatch.setattr(admin, "require_privileged_admin", lambda event: None)
    monkeypatch.setitem(sys.modules, "boto3", boto3)
    monkeypatch.setenv("CORE_TABLE_NAME", "core")
    monkeypatch.setenv("IDENTITY_TABLE_NAME", "identity")
    monkeypatch.setenv("COGNITO_USER_POOL_ID", "pool")

    response = admin.handler(
        {
            "routeKey": "POST /admin/organizer-applications/{applicationId}/approve",
            "pathParameters": {"applicationId": application_id},
            "body": "{}",
            "requestContext": {"authorizer": {"jwt": {"claims": {"sub": "admin-1"}}}},
        },
        None,
    )

    assert response["statusCode"] == 200
    assert json.loads(response["body"])["application"]["status"] == "approved"
    assert len(dynamo.transactions) == 1
