from __future__ import annotations

from backend.persistence.cancellation_service import cancel_registration
from backend.persistence.keys import (
    event_inventory_key,
    event_lookup_key,
    event_meta_key,
    order_meta_key,
    registration_meta_key,
    ticket_inventory_key,
    ticket_meta_key,
)


def _s(value: str) -> dict[str, str]:
    return {"S": value}


def _n(value: int) -> dict[str, str]:
    return {"N": str(value)}


class FakeClient:
    def __init__(self, records):
        self.records = records
        self.transactions = []

    def get_item(self, *, Key, **kwargs):
        logical_key = (Key["PK"]["S"], Key["SK"]["S"])
        return {"Item": self.records[logical_key]} if logical_key in self.records else {}

    def transact_write_items(self, **kwargs):
        self.transactions.append(kwargs)


def _client() -> FakeClient:
    event_id = "event-1"
    org_id = "org-1"
    registration_id = "registration-1"
    order_id = "order-1"
    ticket_id = "ticket-1"
    records = {
        tuple(event_lookup_key(event_id).values()): {"orgId": _s(org_id)},
        tuple(registration_meta_key(org_id, registration_id).values()): {
            "eventId": _s(event_id),
            "ticketId": _s(ticket_id),
            "orderId": _s(order_id),
            "participantId": _s("user-1"),
            "status": _s("confirmed"),
            "participantCount": _n(1),
            "version": _n(3),
        },
        (registration_meta_key(org_id, registration_id)["PK"], "PERSON#PRIMARY"): {
            "fullName": _s("Asha Rao"),
            "email": _s("asha@example.com"),
            "phone": _s("9876543210"),
        },
        tuple(order_meta_key(org_id, order_id).values()): {
            "eventId": _s(event_id),
            "eventName": _s("Asha 5K"),
            "ticketId": _s(ticket_id),
            "registrationId": _s(registration_id),
            "paymentId": _s("payment-1"),
            "status": _s("confirmed"),
            "paymentStatus": _s("captured"),
            "participantPayablePaise": _n(52_000),
            "sportpassFeePaise": _n(2_000),
            "feeBearer": _s("participant"),
            "currency": _s("INR"),
            "refundPolicyEnabled": {"BOOL": True},
            "refundPolicyType": _s("full_refund"),
            "refundCutoffAtEpoch": _n(1_800_000_000),
            "platformFeeRefundable": {"BOOL": False},
            "version": _n(4),
        },
        tuple(event_meta_key(org_id, event_id).values()): {
            "version": _n(2),
            "status": _s("published"),
        },
        tuple(ticket_meta_key(org_id, event_id, ticket_id).values()): {"status": _s("active")},
        tuple(event_inventory_key(org_id, event_id).values()): {
            "version": _n(5),
            "held": _n(0),
            "confirmed": _n(1),
        },
        tuple(ticket_inventory_key(org_id, event_id, ticket_id).values()): {
            "version": _n(6),
            "held": _n(0),
            "confirmed": _n(1),
        },
    }
    return FakeClient(records)


def test_cancel_registration_commits_policy_amount_and_refund_outbox() -> None:
    client = _client()

    result = cancel_registration(
        client,
        core_table_name="core",
        event_id="event-1",
        registration_id="registration-1",
        caller_id="user-1",
        idempotency_key="cancel-key-123456",
        payload_digest="cancel-digest-1",
        reason="cannot attend",
        now_epoch=1_700_000_000,
    )

    assert result.refund_amount_paise == 50_000
    assert result.refund_status == "requested"
    actions = client.transactions[0]["TransactItems"]
    assert actions[7]["Put"]["Item"]["paymentId"] == {"S": "payment-1"}
    assert actions[8]["Put"]["Item"]["payloadDigest"]["S"]


def test_cancel_registration_rejects_other_participant() -> None:
    client = _client()

    try:
        cancel_registration(
            client,
            core_table_name="core",
            event_id="event-1",
            registration_id="registration-1",
            caller_id="user-2",
            idempotency_key="cancel-key-123456",
            payload_digest="cancel-digest-1",
            reason="cannot attend",
            now_epoch=1_700_000_000,
        )
    except PermissionError as error:
        assert str(error) == "registration is not owned by this participant"
    else:
        raise AssertionError("an unrelated participant must not cancel the registration")
