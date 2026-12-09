from __future__ import annotations

import pytest
from botocore.session import get_session
from botocore.validate import validate_parameters

from backend.integration.payment_event_consumer import PaymentEventReview, _apply_payment_failed, _apply_refund, _apply_session, _apply_session_failed

_DYNAMO_MODEL = get_session().get_service_model("dynamodb")
from backend.persistence.keys import (
    event_inventory_key,
    order_meta_key,
    organization_profile_key,
    refund_meta_key,
    registration_meta_key,
    ticket_inventory_key,
)


def _s(value: str) -> dict[str, str]:
    return {"S": value}


def _n(value: int) -> dict[str, str]:
    return {"N": str(value)}


class _Dynamo:
    def __init__(self, items: list[dict[str, dict[str, str]]]) -> None:
        self.items = items
        self.transactions: list[list[dict[str, object]]] = []

    def get_item(self, *, Key: dict[str, str], **_: object) -> dict[str, object]:
        wanted = (Key["PK"]["S"], Key["SK"]["S"])
        for item in self.items:
            if (item["PK"]["S"], item["SK"]["S"]) == wanted:
                return {"Item": item}
        return {}

    def transact_write_items(self, *, TransactItems: list[dict[str, object]], **_: object) -> None:
        validate_parameters({"TransactItems": TransactItems}, _DYNAMO_MODEL.operation_model("TransactWriteItems").input_shape)
        self.transactions.append(TransactItems)


def test_confirmed_refund_notifies_participant_and_organizer(monkeypatch) -> None:
    org_id, order_id, registration_id, refund_id = "org-1", "order-1", "registration-1", "refund-1"
    order_key = order_meta_key(org_id, order_id)
    registration_key = registration_meta_key(org_id, registration_id)
    items = [
        {
            **{name: _s(value) for name, value in refund_meta_key(org_id, order_id, refund_id).items()},
            "status": _s("pending"),
            "amountPaise": _n(2000),
            "approvedAmountPaise": _n(1200),
            "currency": _s("INR"),
            "registrationId": _s(registration_id),
        },
        {
            **{name: _s(value) for name, value in order_key.items()},
            "orgId": _s(org_id),
            "eventId": _s("event-1"),
            "eventName": _s("Asha 5K"),
            "paymentId": _s("pay-1"),
            "paymentStatus": _s("captured"),
            "status": _s("cancelled"),
            "version": _n(4),
            "refundReservedPaise": _n(1200),
        },
        {
            **{name: _s(value) for name, value in registration_key.items()},
            "participantId": _s("participant-1"),
        },
        {
            "PK": _s(registration_key["PK"]),
            "SK": _s("PERSON#PRIMARY"),
            "fullName": _s("Runner"),
            "email": _s("runner@example.com"),
        },
        {
            **{name: _s(value) for name, value in organization_profile_key(org_id).items()},
            "name": _s("Asha Runners"),
            "responsiblePerson": _s("Asha"),
            "email": _s("organizer@example.com"),
        },
    ]
    client = _Dynamo(items)
    monkeypatch.setenv("CORE_TABLE_NAME", "CoreTable")
    message = {
        "tenant_id": org_id,
        "event_id": "payment-event-1",
        "event_type": "RefundConfirmed",
        "product_order_id": order_id,
        "payment_id": "pay-1",
        "refund_id": refund_id,
        "amount_paise": 1200,
        "currency": "INR",
        "provider_refund_id": "cf-refund-1",
    }

    _apply_refund(client, "CoreTable", message, items[1])

    actions = client.transactions[0]
    notification_puts = [
        action["Put"]
        for action in actions
        if "Put" in action and action["Put"].get("Item", {}).get("jobType") == {"S": "SEND_NOTIFICATION"}
    ]
    assert len(notification_puts) == 2
    assert all(put["TableName"] == "CoreTable" for put in notification_puts)
    templates = {put["Item"]["notificationTemplateId"]["S"] for put in notification_puts}
    assert templates == {"refund.confirmed", "organizer.refund.confirmed"}
    refund_update = next(action["Update"] for action in actions if "Update" in action and action["Update"]["Key"] == {name: _s(value) for name, value in refund_meta_key(org_id, order_id, refund_id).items()})
    assert ":approved" in refund_update["ExpressionAttributeValues"]
    assert any(
        put["Item"]["notificationEmail"] == {"S": "organizer@example.com"}
        for put in notification_puts
    )


def test_payment_capture_binds_ticket_intent_to_core_table(monkeypatch) -> None:
    from backend.integration.payment_event_consumer import _apply_capture

    org_id, event_id, ticket_id, registration_id, order_id = (
        "org-1",
        "event-1",
        "ticket-1",
        "registration-1",
        "order-1",
    )
    order = {
        **{name: _s(value) for name, value in order_meta_key(org_id, order_id).items()},
        "orgId": _s(org_id),
        "eventId": _s(event_id),
        "ticketId": _s(ticket_id),
        "registrationId": _s(registration_id),
        "paymentId": _s("pay-1"),
        "paymentStatus": _s("pending"),
        "status": _s("awaiting_payment"),
        "participantPayablePaise": _n(2000),
        "currency": _s("INR"),
        "version": _n(2),
    }
    registration = {
        **{name: _s(value) for name, value in registration_meta_key(org_id, registration_id).items()},
        "status": _s("pending_payment"),
        "version": _n(1),
        "registrationReference": _s("SP-TEST-0001"),
    }
    event_inventory = {
        **{name: _s(value) for name, value in event_inventory_key(org_id, event_id).items()},
        "version": _n(1),
        "held": _n(1),
        "confirmed": _n(0),
    }
    ticket_inventory = {
        **{name: _s(value) for name, value in ticket_inventory_key(org_id, event_id, ticket_id).items()},
        "version": _n(1),
        "held": _n(1),
        "confirmed": _n(0),
    }
    client = _Dynamo([order, registration, event_inventory, ticket_inventory])
    monkeypatch.setenv("CORE_TABLE_NAME", "CoreTable")

    _apply_capture(
        client,
        "CoreTable",
        {
            "tenant_id": org_id,
            "event_id": "payment-event-1",
            "event_type": "PaymentCaptured",
            "product_order_id": order_id,
            "payment_id": "pay-1",
            "provider_order_id": "sp-pay-1",
            "provider_payment_id": "cf-pay-1",
            "amount_paise": 2000,
            "currency": "INR",
        },
        order,
    )

    actions = client.transactions[0]
    ticket_put = next(
        action["Put"]
        for action in actions
        if "Put" in action and action["Put"]["Item"].get("jobType") == _s("ISSUE_TICKET")
    )
    assert ticket_put["TableName"] == "CoreTable"


def test_capture_after_expired_hold_is_sent_to_review() -> None:
    from backend.integration.payment_event_consumer import _apply_capture

    order = {
        **{name: _s(value) for name, value in order_meta_key("org-1", "order-1").items()},
        "orgId": _s("org-1"),
        "eventId": _s("event-1"),
        "ticketId": _s("ticket-1"),
        "registrationId": _s("registration-1"),
        "paymentId": _s("pay-1"),
        "paymentStatus": _s("expired"),
        "status": _s("expired"),
        "participantPayablePaise": _n(2000),
        "currency": _s("INR"),
        "version": _n(4),
    }

    with pytest.raises(PaymentEventReview, match="order is not awaiting payment"):
        _apply_capture(
            _Dynamo([order]),
            "CoreTable",
            {
                "tenant_id": "org-1",
                "event_id": "payment-event-late",
                "event_type": "PaymentCaptured",
                "product_order_id": "order-1",
                "payment_id": "pay-1",
                "provider_order_id": "sp-pay-1",
                "provider_payment_id": "cf-pay-1",
                "amount_paise": 2000,
                "currency": "INR",
            },
            order,
        )


def test_session_failure_keeps_order_pending_without_inventory_release(monkeypatch) -> None:
    org_id, order_id = "org-1", "order-1"
    order = {
        **{name: _s(value) for name, value in order_meta_key(org_id, order_id).items()},
        "orgId": _s(org_id), "status": _s("awaiting_payment"), "paymentStatus": _s("pending"),
        "paymentId": _s("pay-1"), "version": _n(2),
    }
    client = _Dynamo([order])
    monkeypatch.setenv("CORE_TABLE_NAME", "CoreTable")
    _apply_session_failed(
        client,
        "CoreTable",
        {
            "tenant_id": org_id,
            "event_id": "payment-event-failed-1",
            "event_type": "PaymentSessionFailed",
            "product_order_id": order_id,
            "payment_id": "pay-1",
            "amount_paise": 2000,
            "currency": "INR",
            "merchant_account_id": "client-1",
            "provider_environment": "sandbox",
            "failure_code": "provider_configuration",
            "failure_at_epoch": 1_700_000_010,
        },
        order,
    )

    update = client.transactions[0][0]["Update"]
    assert update["ExpressionAttributeValues"][":status"] == {"S": "awaiting_payment"}
    assert update["ExpressionAttributeValues"][":paymentStatus"] == {"S": "pending"}
    assert update["ExpressionAttributeValues"][":paymentSessionStatus"] == {"S": "failed"}
    assert update["ExpressionAttributeValues"][":paymentSessionFailureCode"] == {"S": "provider_configuration"}
    assert update["ExpressionAttributeValues"][":paymentSessionFailedAtEpoch"] == {"N": "1700000010"}
    assert len(client.transactions[0]) == 2


def test_session_failure_records_result_time_without_releasing_inventory():
    order = {
        "PK": _s("ORG#org-1#ORDER#order-1"), "SK": _s("META"),
        "status": _s("awaiting_payment"), "paymentStatus": _s("pending"),
        "paymentId": _s("pay-1"), "version": _n(2),
    }
    client = _Dynamo([order])
    _apply_session_failed(
        client,
        "CoreTable",
        {
            "tenant_id": "org-1", "event_id": "payment-event-failed-2", "event_type": "PaymentSessionFailed",
            "product_order_id": "order-1", "payment_id": "pay-1", "attempt_id": "attempt-1",
            "failure_code": "provider_unavailable", "failure_at_epoch": 1_700_000_010,
            "occurred_at_epoch": 1_700_000_011,
        },
        order,
    )
    update = client.transactions[0][0]["Update"]
    assert update["ExpressionAttributeValues"][":paymentSessionUpdatedAtEpoch"] == {"N": "1700000011"}


def test_payment_failure_keeps_order_retryable_without_releasing_inventory():
    org_id, order_id = "org-1", "order-1"
    order = {
        **{name: _s(value) for name, value in order_meta_key(org_id, order_id).items()},
        "orgId": _s(org_id), "status": _s("awaiting_payment"), "paymentStatus": _s("pending"),
        "paymentId": _s("pay-1"), "providerOrderId": _s("sp-pay-1"), "version": _n(3),
    }
    client = _Dynamo([order])
    _apply_payment_failed(
        client,
        "CoreTable",
        {
            "tenant_id": org_id,
            "event_id": "payment-failed-1",
            "event_type": "PaymentFailed",
            "product_order_id": order_id,
            "payment_id": "pay-1",
            "provider_order_id": "sp-pay-1",
            "provider_payment_id": "cf-pay-1",
            "failure_code": "user_dropped",
            "failure_at_epoch": 1_700_000_010,
        },
        order,
    )

    update = client.transactions[0][0]["Update"]
    assert update["ExpressionAttributeValues"][":status"] == {"S": "awaiting_payment"}
    assert update["ExpressionAttributeValues"][":paymentStatus"] == {"S": "pending"}
    assert update["ExpressionAttributeValues"][":paymentAttemptStatus"] == {"S": "failed"}
    assert update["ExpressionAttributeValues"][":paymentAttemptFailureCode"] == {"S": "user_dropped"}
    assert len(client.transactions[0]) == 2


@pytest.mark.parametrize("extra", [
    {"checkoutToken": _s("ready-token")},
    {"paymentSessionStatus": _s("ready")},
    {"paymentStatus": _s("captured")},
    {"paymentSessionAttemptId": _s("new-attempt")},
])
def test_stale_session_failure_is_receipted_without_regressing_state(extra):
    order = {"PK": _s("ORG#org-1#ORDER#order-1"), "SK": _s("META"), "status": _s("awaiting_payment"), "paymentStatus": _s("pending"), "version": _n(2), **extra}
    message = {"tenant_id": "org-1", "event_id": "old-failure", "event_type": "PaymentSessionFailed", "payment_id": "pay-1", "attempt_id": "old-attempt"}
    client = _Dynamo([order])
    _apply_session_failed(client, "CoreTable", message, order)
    assert len(client.transactions[0]) == 1
    assert client.transactions[0][0]["Put"]["Item"]["status"] == _s("duplicate")


@pytest.mark.parametrize("status,payment_status", [("cancelled", "pending"), ("rejected", "pending"), ("expired", "pending"), ("payment_review", "needs_review"), ("cancelled", "refunded")])
@pytest.mark.parametrize("apply", [_apply_session, _apply_session_failed])
def test_session_events_never_reopen_terminal_or_review_orders(status, payment_status, apply):
    order = {"status": _s(status), "paymentStatus": _s(payment_status)}
    client = _Dynamo([order])
    with pytest.raises(PaymentEventReview):
        apply(client, "CoreTable", {}, order)
    assert not client.transactions


def test_session_ready_after_capture_is_a_safe_duplicate():
    client = _Dynamo([])
    _apply_session(client, "CoreTable", {"tenant_id": "org-1", "event_id": "ready", "event_type": "PaymentSessionReady", "payment_id": "pay-1"}, {"paymentStatus": _s("captured")})
    assert len(client.transactions[0]) == 1


def test_stale_ready_session_cannot_overwrite_newer_attempt():
    order = {
        "PK": _s("ORG#org-1#ORDER#order-1"), "SK": _s("META"),
        "status": _s("awaiting_payment"), "paymentStatus": _s("pending"),
        "paymentSessionAttemptId": _s("new-attempt"), "version": _n(2),
    }
    client = _Dynamo([order])
    _apply_session(
        client,
        "CoreTable",
        {
            "tenant_id": "org-1", "event_id": "old-ready", "event_type": "PaymentSessionReady",
            "product_order_id": "order-1", "payment_id": "pay-1", "attempt_id": "old-attempt",
        },
        order,
    )
    assert len(client.transactions[0]) == 1
    assert client.transactions[0][0]["Put"]["Item"]["status"] == _s("duplicate")
