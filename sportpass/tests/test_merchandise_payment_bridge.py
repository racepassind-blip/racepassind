from __future__ import annotations

import hashlib
import json
import sys
from types import SimpleNamespace

from backend.api.merchandise import _cashfree_session
from backend.integration.payment_event_consumer import _process_record


class _Sqs:
    def __init__(self) -> None:
        self.messages: list[dict] = []

    def send_message(self, **kwargs):
        self.messages.append(kwargs)


class _MerchClient:
    def __init__(self, order, listing=None) -> None:
        self.order = order
        self.listing = listing or {}
        self.updates: list[dict] = []
        self.transactions: list[dict] = []

    def get_item(self, *, Key, **kwargs):
        pk = Key["PK"]["S"] if isinstance(Key["PK"], dict) else Key["PK"]
        if pk.startswith("MERCH#ORDER#"):
            return {"Item": self.order}
        if pk.startswith("MERCH#LISTING#"):
            return {"Item": self.listing}
        if "PAYMENT_EVENT#" in pk:
            return {}
        return {}

    def update_item(self, **kwargs):
        self.updates.append(kwargs)

    def transact_write_items(self, **kwargs):
        self.transactions.append(kwargs)


def _order(*, status="awaiting_payment", payment_status=None):
    order = {
        "PK": {"S": "MERCH#ORDER#order-1"},
        "SK": {"S": "META"},
        "orderId": {"S": "order-1"},
        "listingId": {"S": "listing-1"},
        "buyerName": {"S": "Asha Rao"},
        "buyerEmail": {"S": "asha@example.com"},
        "buyerPhone": {"S": "9876543210"},
        "status": {"S": status},
        "snapshotJson": {"S": json.dumps({"total_paise": 52000, "payment_method": "CASHFREE_PLATFORM"})},
        "accessTokenDigest": {"S": hashlib.sha256(("a" * 32).encode()).hexdigest()},
    }
    if payment_status:
        order["paymentStatus"] = {"S": payment_status}
    return order


def test_merchandise_session_publishes_idempotent_payment_command(monkeypatch):
    monkeypatch.setenv("PAYMENT_COMMAND_QUEUE_URL", "queue")
    monkeypatch.setenv("PAYMENT_MERCHANT_ACCOUNT_ID", "client-1")
    monkeypatch.setenv("PAYMENT_PROVIDER_ENVIRONMENT", "sandbox")
    monkeypatch.setenv("PAYMENT_RETURN_URL", "https://dev.sportpassindia.com/checkout")
    sqs = _Sqs()
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=lambda name: sqs))
    client = _MerchClient(
        _order(),
        {"listingId": {"S": "listing-1"}, "organizationId": {"S": "org-1"}, "status": {"S": "published"}},
    )

    result = _cashfree_session(
        client,
        "core",
        {"pathParameters": {"orderId": "order-1"}, "headers": {"X-Order-Token": "a" * 32}},
    )

    message = json.loads(sqs.messages[0]["MessageBody"])
    assert result == {"status": "pending"}
    assert message["envelope"]["product_id"] == "sportpass-merchandise"
    assert message["envelope"]["tenant_id"] == "org-1"
    assert message["command"]["amount_paise"] == 52000
    assert message["command"]["customer_phone"] == "9876543210"
    assert client.updates[0]["ExpressionAttributeValues"][":now"]["N"]


def test_merchandise_capture_updates_order_without_ticket_side_effects(monkeypatch):
    monkeypatch.setenv("CORE_TABLE_NAME", "core")
    client = _MerchClient(_order())

    _process_record(
        client,
        {
            "body": json.dumps(
                {
                    "schema_version": 1,
                    "event_id": "PAYMENT#pay-1:OUTBOX#PAYMENT_CAPTURED",
                    "event_type": "PaymentCaptured",
                    "product_id": "sportpass-merchandise",
                    "tenant_id": "org-1",
                    "payment_id": "pay-1",
                    "product_order_id": "order-1",
                    "amount_paise": 52000,
                    "currency": "INR",
                    "provider_order_id": "sp_pay-1",
                    "provider_payment_id": "cf-pay-1",
                }
            )
        },
    )

    actions = client.transactions[0]["TransactItems"]
    assert len(actions) == 2
    assert actions[0]["Update"]["ExpressionAttributeValues"][":status"] == {"S": "confirmed"}
    assert actions[-1]["Put"]["Item"]["entityType"] == {"S": "PAYMENT_EVENT_RECEIPT"}
