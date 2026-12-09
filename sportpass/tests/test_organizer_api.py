import json
import sys
from types import SimpleNamespace

import pytest

from backend.api import organizer
from backend.api.organizer import (
    _authenticated,
    _domain_error,
    _notification_action,
    _safe_error_metadata,
    _update_refund_state,
)
from backend.domain.errors import RegistrationUnavailable


class _NotificationClient:
    def __init__(self, *, status: str = "confirmed") -> None:
        self.items = {
            ("UNIQUE#REGISTRATION#registration-1", "OWNER"): {
                "eventId": {"S": "event-1"},
                "orgId": {"S": "org-1"},
                "orderId": {"S": "order-1"},
                "participantId": {"S": "participant-1"},
            },
            ("ORG#org-1#REG#registration-1", "META"): {
                "status": {"S": status},
                "participantId": {"S": "participant-1"},
            },
            ("ORG#org-1#ORDER#order-1", "META"): {
                "eventName": {"S": "Asha 5K"},
            },
            ("ORG#org-1#REG#registration-1", "PERSON#PRIMARY"): {
                "email": {"S": "asha@example.com"},
                "fullName": {"S": "Asha Rao"},
            },
            ("ORG#org-1#REG#registration-1", "TICKET#META"): {
                "status": {"S": "ready"},
                "objectKey": {"S": "tickets/org-1/registration-1/ticket-v1.pdf"},
            },
        }
        self.transactions: list[dict[str, object]] = []

    def get_item(self, *, Key: dict[str, dict[str, str]], **_kwargs: object) -> dict[str, object]:
        key = (Key["PK"]["S"], Key["SK"]["S"])
        item = self.items.get(key)
        return {"Item": item} if item is not None else {}

    def transact_write_items(self, **kwargs: object) -> None:
        self.transactions.append(kwargs)


def test_organizer_authentication_resolves_omitted_cognito_groups(monkeypatch):
    class CognitoGroups:
        def admin_list_groups_for_user(self, **kwargs):
            assert kwargs == {"UserPoolId": "pool-1", "Username": "admin@example.test"}
            return {"Groups": [{"GroupName": "admin"}]}

    monkeypatch.setenv("COGNITO_USER_POOL_ID", "pool-1")
    monkeypatch.setitem(
        sys.modules,
        "boto3",
        SimpleNamespace(client=lambda service: CognitoGroups() if service == "cognito-idp" else object()),
    )

    auth = _authenticated({
        "requestContext": {
            "authorizer": {
                "jwt": {"claims": {"sub": "admin-1", "email": "admin@example.test"}}
            }
        }
    })

    assert auth.has_role("admin")


def test_organizer_authorization_failures_do_not_masquerade_as_authentication_failures():
    response = _domain_error(PermissionError("organization membership is required"), "request-1")

    assert response["statusCode"] == 403
    assert json.loads(response["body"]) == {
        "code": "access_denied",
        "message": "organization membership is required",
    }


def test_error_metadata_includes_provider_reason_and_operation():
    class ProviderError(Exception):
        operation_name = "Query"
        response = {
            "Error": {
                "Code": "AccessDeniedException",
                "Message": "not authorized to perform: dynamodb:Query",
            }
        }

    assert _safe_error_metadata(ProviderError()) == {
        "errorType": "ProviderError",
        "errorCode": "AccessDeniedException",
        "reason": "not authorized to perform: dynamodb:Query",
        "operation": "Query",
    }


def test_resend_email_writes_a_core_notification_intent(monkeypatch):
    client = _NotificationClient()
    monkeypatch.setenv("TICKETS_BUCKET", "sportpass-dev-tickets")
    monkeypatch.setattr(
        organizer,
        "require_organization_membership",
        lambda *_args, **_kwargs: None,
    )

    result = _notification_action(
        client,
        {"pathParameters": {"eventId": "event-1", "registrationId": "registration-1"}},
        route="POST /organizer/events/{eventId}/registrations/{registrationId}/resend-email",
        auth=SimpleNamespace(subject="organizer-1"),
        core_table_name="sportpass-dev-core",
        identity_table_name="sportpass-dev-identity",
    )

    assert result == {
        "result": "queued",
        "emailStatus": "QUEUED",
        "message": "Confirmation email queued for delivery.",
    }
    update = client.transactions[0]["TransactItems"][0]["Update"]
    assert update["ExpressionAttributeValues"][":hash"]["S"]
    registration_status_update = next(
        item["Update"]
        for item in client.transactions[0]["TransactItems"]
        if "Update" in item
        and item["Update"]["Key"]["PK"]["S"] == "ORG#org-1#REG#registration-1"
        and item["Update"]["Key"]["SK"]["S"] == "META"
    )
    assert registration_status_update["ExpressionAttributeValues"][":status"] == {"S": "QUEUED"}
    action = next(item["Put"] for item in client.transactions[0]["TransactItems"] if "Put" in item)
    assert action["TableName"] == "sportpass-dev-core"
    assert action["Item"]["notificationChannel"] == {"S": "email"}
    assert action["Item"]["notificationEmail"] == {"S": "asha@example.com"}
    assert action["Item"]["notificationAttachmentBucket"] == {"S": "sportpass-dev-tickets"}
    assert action["Item"]["notificationAttachmentKey"] == {"S": "tickets/org-1/registration-1/ticket-v1.pdf"}
    assert action["Item"]["notificationAttachmentFilename"] == {"S": "sportpass-registration-1.pdf"}
    variables = json.loads(action["Item"]["notificationVariablesJson"]["S"])
    assert variables["ticket_url"].startswith("https://sportpassindia.com/ticket/registration-1#access_token=")


def test_resend_email_rejects_unconfirmed_registration(monkeypatch):
    client = _NotificationClient(status="pending_payment")
    monkeypatch.setattr(
        organizer,
        "require_organization_membership",
        lambda *_args, **_kwargs: None,
    )

    with pytest.raises(RegistrationUnavailable, match="only confirmed registrations"):
        _notification_action(
            client,
            {"pathParameters": {"eventId": "event-1", "registrationId": "registration-1"}},
            route="POST /organizer/events/{eventId}/registrations/{registrationId}/resend-email",
            auth=SimpleNamespace(subject="organizer-1"),
            core_table_name="sportpass-dev-core",
            identity_table_name="sportpass-dev-identity",
        )

    assert client.transactions == []


def test_refund_review_can_promote_webhook_needs_review_and_releases_difference():
    client = _NotificationClient()
    _update_refund_state(
        client,
        "sportpass-dev-core",
        {"PK": "ORG#org-1#ORDER#order-1", "SK": "REFUND#refund-1"},
        {"PK": "ORG#org-1#ORDER#order-1", "SK": "META"},
        next_status="approved",
        amount_paise=800,
        requested_amount_paise=1000,
        comments="Approved partial refund",
        now=1_700_000_000,
        actor_id="organizer-1",
    )

    refund_update = client.transactions[0]["TransactItems"][0]["Update"]
    assert ":needsReview" in refund_update["ExpressionAttributeValues"]
    assert ":needsReview" in refund_update["ConditionExpression"]
    order_update = client.transactions[0]["TransactItems"][1]["Update"]
    assert "refundReservedPaise = refundReservedPaise - :release" in order_update["UpdateExpression"]
    assert order_update["ExpressionAttributeValues"][":release"] == {"N": "200"}
