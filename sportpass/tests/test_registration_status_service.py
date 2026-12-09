from __future__ import annotations

from backend.persistence.registration_status_service import get_registration_status


class FakeDynamo:
    def __init__(self, items):
        self.items = items

    def get_item(self, **kwargs):
        key = kwargs["Key"]
        logical = tuple(sorted((name, value["S"]) for name, value in key.items()))
        return {"Item": self.items.get(logical)} if logical in self.items else {}


def _item(values):
    return {name: {"S": value} for name, value in values.items()}


def _key(pk, sk):
    return (("PK", pk), ("SK", sk))


def test_status_read_requires_owner_and_returns_payment_session_fields():
    client = FakeDynamo({
        _key("UNIQUE#REGISTRATION#registration-1", "OWNER"): _item({
            "participantId": "user-1", "orgId": "org-1", "orderId": "order-1",
        }),
        _key("ORG#org-1#REG#registration-1", "META"): {
            "eventId": {"S": "event-1"}, "ticketId": {"S": "ticket-1"}, "status": {"S": "pending_payment"},
        },
        _key("ORG#org-1#ORDER#order-1", "META"): {
            "paymentStatus": {"S": "pending"}, "participantPayablePaise": {"N": "52000"},
            "capturedPaise": {"N": "0"}, "currency": {"S": "INR"},
            "checkoutToken": {"S": "session-token"}, "paymentProviderEnvironment": {"S": "sandbox"},
            "paymentSessionPendingSinceEpoch": {"N": "1700000000"},
            "paymentSessionUpdatedAtEpoch": {"N": "1700000015"},
            "paymentSessionRetryCount": {"N": "1"},
            "refundedPaise": {"N": "0"},
        },
    })

    result = get_registration_status(
        client,
        core_table_name="core",
        caller_id="user-1",
        registration_id="registration-1",
    )

    assert result["paymentStatus"] == "pending"
    assert result["checkoutToken"] == "session-token"
    assert result["participantPayablePaise"] == 52000
    assert result["paymentSessionPendingSinceEpoch"] == 1700000000
    assert result["paymentSessionUpdatedAtEpoch"] == 1700000015
    assert result["paymentSessionRetryCount"] == 1
