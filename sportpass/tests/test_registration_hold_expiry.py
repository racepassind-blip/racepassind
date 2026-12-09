from __future__ import annotations

from typing import Any

from backend.persistence.keys import event_inventory_key, order_meta_key, registration_meta_key, ticket_inventory_key
from backend.persistence.registration_hold_expiry import expire_registration_hold


class Records:
    def __init__(self, items: list[dict[str, Any]]) -> None:
        self.items = {(item["PK"]["S"], item["SK"]["S"]): item for item in items}
        self.transactions: list[list[dict[str, Any]]] = []

    def get_item(self, *, Key: dict[str, dict[str, str]], **kwargs: Any) -> dict[str, Any]:
        key = (Key["PK"]["S"], Key["SK"]["S"])
        return {"Item": self.items.get(key)}

    def transact_write_items(self, *, TransactItems: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        self.transactions.append(TransactItems)
        return {}


def _key(key: dict[str, str]) -> dict[str, dict[str, str]]:
    return {name: {"S": value} for name, value in key.items()}


def _records(*, payment_status: str = "pending", order_status: str = "awaiting_payment") -> tuple[Records, dict[str, Any]]:
    job_id = "registration-hold-expiry-registration-1"
    job = {
        **_key({"PK": "ORG#org-1#OUTBOX#" + job_id, "SK": "META"}),
        "jobType": {"S": "EXPIRE_REGISTRATION_HOLD"},
        "status": {"S": "pending"},
        "orgId": {"S": "org-1"},
        "eventId": {"S": "event-1"},
        "ticketId": {"S": "ticket-1"},
        "registrationId": {"S": "registration-1"},
        "orderId": {"S": "order-1"},
        "participantCount": {"N": "1"},
        "holdExpiresAtEpoch": {"N": "100"},
    }
    order = {
        **_key(order_meta_key("org-1", "order-1")),
        "version": {"N": "2"},
        "status": {"S": order_status},
        "paymentStatus": {"S": payment_status},
        "holdExpiresAtEpoch": {"N": "100"},
    }
    registration = {
        **_key(registration_meta_key("org-1", "registration-1")),
        "version": {"N": "3"},
        "status": {"S": "pending_payment"},
        "paymentStatus": {"S": "pending"},
        "participantCount": {"N": "1"},
    }
    event_inventory = {
        **_key(event_inventory_key("org-1", "event-1")),
        "version": {"N": "4"},
        "available": {"N": "0"},
        "held": {"N": "1"},
    }
    ticket_inventory = {
        **_key(ticket_inventory_key("org-1", "event-1", "ticket-1")),
        "version": {"N": "5"},
        "available": {"N": "0"},
        "held": {"N": "1"},
    }
    return Records([job, order, registration, event_inventory, ticket_inventory]), job


def test_expired_pending_hold_releases_both_inventory_records_atomically() -> None:
    client, job = _records()

    result = expire_registration_hold(client, core_table_name="core", job=job, now_epoch=101)

    assert result == {"expired": True, "state": "expired", "registrationId": "registration-1"}
    assert len(client.transactions) == 1
    actions = client.transactions[0]
    assert len(actions) == 5
    assert actions[0]["Update"]["ExpressionAttributeValues"][":participants"] == {"N": "1"}
    assert actions[0]["Update"]["ExpressionAttributeValues"][":now"] == {"N": "101"}
    assert actions[2]["Update"]["ExpressionAttributeValues"][":expired"] == {"S": "expired"}
    assert "holdExpiresAtEpoch <= :now" in actions[3]["Update"]["ConditionExpression"]
    assert actions[4]["Update"]["ExpressionAttributeValues"][":state"] == {"S": "expired"}


def test_hold_expiry_does_not_release_before_deadline() -> None:
    client, job = _records()

    result = expire_registration_hold(client, core_table_name="core", job=job, now_epoch=99)

    assert result == {"expired": False, "state": "fresh"}
    assert client.transactions == []


def test_hold_expiry_acknowledges_already_captured_order_without_releasing_inventory() -> None:
    client, job = _records(payment_status="captured", order_status="confirmed")

    result = expire_registration_hold(client, core_table_name="core", job=job, now_epoch=101)

    assert result == {"expired": False, "state": "already_settled"}
    assert len(client.transactions) == 1
    assert len(client.transactions[0]) == 1
    assert client.transactions[0][0]["Update"]["ExpressionAttributeValues"][":state"] == {"S": "already_settled"}
