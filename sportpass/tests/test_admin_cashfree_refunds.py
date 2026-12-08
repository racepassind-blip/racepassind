from __future__ import annotations

import json
import sys
import types

from backend.api.admin import _cashfree_refund_action
from backend.persistence.keys import (
    event_meta_key,
    order_meta_key,
    organization_profile_key,
    refund_meta_key,
    registration_lookup_key,
    registration_meta_key,
)


def _s(value: str) -> dict[str, str]:
    return {"S": value}


def _n(value: int) -> dict[str, str]:
    return {"N": str(value)}


class FakeDynamo:
    def __init__(self, records: list[dict[str, dict[str, str]]]) -> None:
        self.records = records
        self.updated: list[dict[str, object]] = []
        self.transactions: list[dict[str, object]] = []

    def scan(self, **_: object) -> dict[str, object]:
        return {"Items": self.records}

    def get_item(self, *, Key: dict[str, dict[str, str]], **_: object) -> dict[str, object]:
        wanted = tuple(Key[name]["S"] for name in ("PK", "SK"))
        for item in self.records:
            if (item["PK"]["S"], item["SK"]["S"]) == wanted:
                return {"Item": item}
        return {}

    def update_item(self, **kwargs: object) -> dict[str, object]:
        self.updated.append(kwargs)
        return {}

    def transact_write_items(self, **kwargs: object) -> dict[str, object]:
        self.transactions.append(kwargs)
        return {}


class FakeSqs:
    def __init__(self) -> None:
        self.messages: list[dict[str, str]] = []

    def send_message(self, **kwargs: str) -> None:
        self.messages.append(kwargs)


def _fixture() -> tuple[FakeDynamo, FakeSqs]:
    org_id, event_id, order_id, registration_id, ticket_id, refund_id = (
        "org-1",
        "event-1",
        "order-1",
        "registration-1",
        "ticket-1",
        "refund-1",
    )
    refund_key = refund_meta_key(org_id, order_id, refund_id)
    order_key = order_meta_key(org_id, order_id)
    records = [
        {
            **{name: _s(value) for name, value in refund_key.items()},
            "entityType": _s("REFUND"),
            "refundId": _s(refund_id),
            "orgId": _s(org_id),
            "orderId": _s(order_id),
            "eventId": _s(event_id),
            "registrationId": _s(registration_id),
            "paymentId": _s("pay-1"),
            "amountPaise": _n(1200),
            "approvedAmountPaise": _n(1200),
            "currency": _s("INR"),
            "reason": _s("Admin-approved cancellation"),
            "status": _s("approved"),
            "createdAtEpoch": _n(100),
        },
        {
            **{name: _s(value) for name, value in order_key.items()},
            "entityType": _s("ORDER"),
            "orgId": _s(org_id),
            "orderId": _s(order_id),
            "eventId": _s(event_id),
            "registrationId": _s(registration_id),
            "ticketId": _s(ticket_id),
            "paymentId": _s("pay-1"),
            "paymentStatus": _s("captured"),
            "participantPayablePaise": _n(1200),
            "sportpassFeePaise": _n(0),
            "currency": _s("INR"),
        },
        {
            **{name: _s(value) for name, value in event_meta_key(org_id, event_id).items()},
            "entityType": _s("EVENT"),
            "eventId": _s(event_id),
            "name": _s("Test event"),
        },
        {
            **{name: _s(value) for name, value in registration_lookup_key(registration_id).items()},
            "entityType": _s("REGISTRATION_LOOKUP"),
            "registrationId": _s(registration_id),
            "eventId": _s(event_id),
            "orgId": _s(org_id),
            "orderId": _s(order_id),
            "participantId": _s("participant-1"),
        },
        {
            **{name: _s(value) for name, value in registration_meta_key(org_id, registration_id).items()},
            "SK": _s("PERSON#PRIMARY"),
            "entityType": _s("PARTICIPANT_SNAPSHOT"),
            "fullName": _s("Participant"),
            "email": _s("participant@example.com"),
        },
        {
            "PK": _s(f"ORG#{org_id}#EVENT#{event_id}"),
            "SK": _s(f"TICKET#{ticket_id}"),
            "entityType": _s("TICKET"),
            "name": _s("General"),
        },
        {
            **{name: _s(value) for name, value in organization_profile_key(org_id).items()},
            "entityType": _s("ORGANIZATION"),
            "organizationId": _s(org_id),
            "name": _s("Organizer"),
        },
    ]
    # The participant snapshot key has a different sort key from the helper's
    # default META key; keep the fixture explicit and unambiguous.
    records[4]["PK"] = _s(f"ORG#{org_id}#REG#{registration_id}")
    records[4]["SK"] = _s("PERSON#PRIMARY")
    return FakeDynamo(records), FakeSqs()


def test_link_queues_manual_refund_evidence_without_cashfree_call(monkeypatch) -> None:
    dynamo, sqs = _fixture()
    monkeypatch.setitem(sys.modules, "boto3", types.SimpleNamespace(client=lambda name: sqs if name == "sqs" else dynamo))

    result = _cashfree_refund_action(
        dynamo,
        "CoreTable",
        "refund-1",
        "link",
        "admin-1",
        {"provider_refund_id": "cashfree-refund-1", "refund_utr": "utr-1"},
    )

    assert result["status"] == "PROCESSING"
    assert sqs.messages == []
    actions = dynamo.transactions[0]["TransactItems"]
    assert actions[0]["Update"]["ExpressionAttributeValues"][":pending"] == {"S": "pending"}
    assert actions[1]["Put"]["Item"]["jobType"] == {"S": "RECORD_MANUAL_REFUND"}
    assert actions[1]["Put"]["Item"]["providerRefundId"] == {"S": "cashfree-refund-1"}


def test_process_is_disabled_even_if_called_directly() -> None:
    dynamo, _ = _fixture()
    try:
        _cashfree_refund_action(dynamo, "CoreTable", "refund-1", "process", "admin-1")
    except ValueError as error:
        assert "automatic Cashfree refunds are disabled" in str(error)
    else:
        raise AssertionError("automatic Cashfree refund action was not rejected")


def test_link_rejects_duplicate_provider_refund_ids(monkeypatch) -> None:
    dynamo, sqs = _fixture()
    duplicate = dict(dynamo.records[0])
    duplicate["refundId"] = _s("refund-2")
    duplicate["providerRefundId"] = _s("cashfree1")
    dynamo.records.append(duplicate)
    monkeypatch.setitem(sys.modules, "boto3", types.SimpleNamespace(client=lambda name: sqs if name == "sqs" else dynamo))

    try:
        _cashfree_refund_action(dynamo, "CoreTable", "refund-1", "link", "admin-1", {"provider_refund_id": "cashfree1"})
    except ValueError as error:
        assert str(error) == "provider refund ID is already linked to another refund"
    else:
        raise AssertionError("duplicate provider refund ID was accepted")


def test_link_accepts_a_webhook_needs_review_refund(monkeypatch) -> None:
    dynamo, sqs = _fixture()
    dynamo.records[0]["status"] = _s("needs_review")
    dynamo.records[0]["organizerDecision"] = _s("approved")
    dynamo.records[0]["providerRefundId"] = _s("cashfree-refund-after-webhook")
    monkeypatch.setitem(sys.modules, "boto3", types.SimpleNamespace(client=lambda name: sqs if name == "sqs" else dynamo))

    result = _cashfree_refund_action(
        dynamo,
        "CoreTable",
        "refund-1",
        "link",
        "admin-1",
        {"provider_refund_id": "cashfree-refund-after-webhook"},
    )

    assert result["status"] == "PROCESSING"
    assert "organizerDecision = :approvedDecision" in dynamo.transactions[0]["TransactItems"][0]["Update"]["ConditionExpression"]


def test_link_rejects_requested_refund_before_organizer_approval(monkeypatch) -> None:
    dynamo, sqs = _fixture()
    dynamo.records[0]["status"] = _s("requested")
    monkeypatch.setitem(sys.modules, "boto3", types.SimpleNamespace(client=lambda name: sqs if name == "sqs" else dynamo))

    try:
        _cashfree_refund_action(dynamo, "CoreTable", "refund-1", "link", "admin-1", {"provider_refund_id": "cashfree-refund-1"})
    except ValueError as error:
        assert str(error) == "organizer approval is required before recording a Cashfree refund"
    else:
        raise AssertionError("requested refund reached the admin execution step")
    assert dynamo.transactions == []


def test_link_rejects_needs_review_without_organizer_approval(monkeypatch) -> None:
    dynamo, sqs = _fixture()
    dynamo.records[0]["status"] = _s("needs_review")
    monkeypatch.setitem(sys.modules, "boto3", types.SimpleNamespace(client=lambda name: sqs if name == "sqs" else dynamo))

    try:
        _cashfree_refund_action(dynamo, "CoreTable", "refund-1", "link", "admin-1", {"provider_refund_id": "cashfree-refund-1"})
    except ValueError as error:
        assert str(error) == "organizer approval is required before recording a Cashfree refund"
    else:
        raise AssertionError("unapproved needs-review refund reached the admin execution step")
    assert dynamo.transactions == []
