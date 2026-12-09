from __future__ import annotations

import json
import sys
from types import SimpleNamespace

from backend.integration.payment_command_publisher import _process_record
from backend.integration.payment_event_consumer import _process_record as process_event
from payment_service.handlers.event_publisher import _process_record as publish_event


class _CoreClient:
    def __init__(self, order, participant, refund=None):
        self.order = order
        self.participant = participant
        self.refund = refund
        self.updates = []
        self.transactions = []

    def get_item(self, *, Key, **kwargs):
        pk = Key["PK"]["S"] if isinstance(Key["PK"], dict) else Key["PK"]
        sk = Key["SK"]["S"] if isinstance(Key["SK"], dict) else Key["SK"]
        if "REFUND#" in sk:
            return {"Item": self.refund} if self.refund is not None else {}
        if "ORDER#" in pk:
            return {"Item": self.order}
        if "REG#" in pk and sk == "PERSON#PRIMARY":
            return {"Item": self.participant}
        if "PAYMENT_EVENT#" in pk:
            return {}
        if "INVENTORY#EVENT" in sk:
            return {"Item": {"version": {"N": "1"}, "held": {"N": "1"}, "confirmed": {"N": "0"}}}
        if "INVENTORY#TICKET" in sk:
            return {"Item": {"version": {"N": "1"}, "held": {"N": "1"}, "confirmed": {"N": "0"}}}
        if "REG#" in pk:
            return {"Item": {"participantId": {"S": "user-1"}, "status": {"S": "pending_payment"}, "version": {"N": "1"}}}
        return {}

    def update_item(self, **kwargs):
        self.updates.append(kwargs)

    def transact_write_items(self, **kwargs):
        self.transactions.append(kwargs)


class _SQS:
    def __init__(self):
        self.messages = []

    def send_message(self, **kwargs):
        self.messages.append(kwargs)


def test_registration_outbox_publishes_idempotent_payment_command(monkeypatch):
    monkeypatch.setenv("CORE_TABLE_NAME", "core")
    monkeypatch.setenv("PAYMENT_COMMAND_QUEUE_URL", "queue")
    monkeypatch.setenv("PAYMENT_RETURN_URL", "https://sportpass.example/payment-return")
    monkeypatch.setenv("PAYMENT_MERCHANT_ACCOUNT_ID", "client-1")
    monkeypatch.setenv("PAYMENT_PROVIDER_ENVIRONMENT", "sandbox")
    order = {
        "registrationId": {"S": "registration-1"},
        "participantPayablePaise": {"N": "52000"},
        "currency": {"S": "INR"},
    }
    participant = {
        "email": {"S": "asha@example.com"},
        "phone": {"S": "9876543210"},
        "fullName": {"S": "Asha Rao"},
    }
    core = _CoreClient(order, participant)
    sqs = _SQS()
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=lambda name: sqs))
    _process_record(
        core,
        {
            "eventName": "INSERT",
            "dynamodb": {
                "NewImage": {
                    "PK": {"S": "ORG#org-1#OUTBOX#outbox-1"},
                    "SK": {"S": "META"},
                    "entityType": {"S": "JOB_INTENT"},
                    "jobType": {"S": "CREATE_PAYMENT_SESSION"},
                    "status": {"S": "pending"},
                    "orgId": {"S": "org-1"},
                    "aggregateId": {"S": "order-1"},
                    "outboxId": {"S": "outbox-1"},
                }
            },
        },
    )

    message = json.loads(sqs.messages[0]["MessageBody"])
    assert message["command"]["product_order_id"] == "order-1"
    assert message["command"]["amount_paise"] == 52000
    assert message["command"]["customer_phone"] == "9876543210"
    assert core.updates[0]["ExpressionAttributeValues"][":dispatched"] == {"S": "dispatched"}


def test_reconciliation_outbox_publishes_existing_payment_lookup(monkeypatch):
    monkeypatch.setenv("CORE_TABLE_NAME", "core")
    monkeypatch.setenv("PAYMENT_COMMAND_QUEUE_URL", "queue")
    order = {
        "paymentId": {"S": "payment-1"},
        "providerOrderId": {"S": "sp-payment-1"},
        "status": {"S": "awaiting_payment"},
        "paymentStatus": {"S": "pending"},
        "participantPayablePaise": {"N": "2000"},
        "currency": {"S": "INR"},
    }
    core = _CoreClient(order, {})
    sqs = _SQS()
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=lambda name: sqs))
    _process_record(
        core,
        {
            "eventName": "INSERT",
            "dynamodb": {"NewImage": {
                "PK": {"S": "ORG#org-1#OUTBOX#reconcile-1"},
                "SK": {"S": "META"},
                "entityType": {"S": "JOB_INTENT"},
                "jobType": {"S": "RECONCILE_PAYMENT_STATUS"},
                "status": {"S": "pending"},
                "orgId": {"S": "org-1"},
                "aggregateId": {"S": "order-1"},
                "outboxId": {"S": "reconcile-1"},
                "registrationId": {"S": "registration-1"},
                "paymentId": {"S": "payment-1"},
                "providerOrderId": {"S": "sp-payment-1"},
                "amountPaise": {"N": "2000"},
                "currency": {"S": "INR"},
            }},
        },
    )
    message = json.loads(sqs.messages[0]["MessageBody"])
    assert message["command_type"] == "ReconcilePayment"
    assert message["command"]["payment_id"] == "payment-1"
    assert core.updates[0]["ExpressionAttributeValues"][":dispatched"] == {"S": "dispatched"}


def test_cancellation_outbox_publishes_request_refund_command(monkeypatch):
    monkeypatch.setenv("CORE_TABLE_NAME", "core")
    monkeypatch.setenv("PAYMENT_COMMAND_QUEUE_URL", "queue")
    monkeypatch.setenv("PAYMENT_REFUND_MODE", "automatic")
    order = {
        "paymentId": {"S": "payment-1"},
        "registrationId": {"S": "registration-1"},
        "participantPayablePaise": {"N": "52000"},
        "currency": {"S": "INR"},
    }
    core = _CoreClient(order, {})
    sqs = _SQS()
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=lambda name: sqs))
    _process_record(
        core,
        {
            "eventName": "INSERT",
            "dynamodb": {
                "NewImage": {
                    "PK": {"S": "ORG#org-1#OUTBOX#outbox-refund-1"},
                    "SK": {"S": "META"},
                    "entityType": {"S": "JOB_INTENT"},
                    "jobType": {"S": "REQUEST_REFUND"},
                    "status": {"S": "pending"},
                    "orgId": {"S": "org-1"},
                    "aggregateId": {"S": "order-1"},
                    "outboxId": {"S": "outbox-refund-1"},
                    "registrationId": {"S": "registration-1"},
                    "paymentId": {"S": "payment-1"},
                    "refundId": {"S": "refund-order-1"},
                    "amountPaise": {"N": "50000"},
                    "currency": {"S": "INR"},
                    "reason": {"S": "cannot attend"},
                    "refundIdempotencyKey": {"S": "refund-order-1"},
                    "payloadDigest": {"S": "refund-digest-1"},
                }
            },
        },
    )

    message = json.loads(sqs.messages[0]["MessageBody"])
    assert message["command_type"] == "RequestRefund"
    assert message["command"]["payment_id"] == "payment-1"
    assert message["command"]["amount_paise"] == 50000
    assert core.updates[0]["ExpressionAttributeValues"][":dispatched"] == {"S": "dispatched"}


def test_cancellation_outbox_is_held_for_manual_refund(monkeypatch):
    monkeypatch.setenv("CORE_TABLE_NAME", "core")
    monkeypatch.setenv("PAYMENT_COMMAND_QUEUE_URL", "queue")
    monkeypatch.setenv("PAYMENT_REFUND_MODE", "manual")
    core = _CoreClient(
        {
            "paymentId": {"S": "payment-1"},
            "registrationId": {"S": "registration-1"},
            "participantPayablePaise": {"N": "52000"},
            "currency": {"S": "INR"},
        },
        {},
    )
    sqs = _SQS()
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=lambda name: sqs))
    _process_record(
        core,
        {
            "eventName": "INSERT",
            "dynamodb": {
                "NewImage": {
                    "PK": {"S": "ORG#org-1#OUTBOX#outbox-refund-manual"},
                    "SK": {"S": "META"},
                    "entityType": {"S": "JOB_INTENT"},
                    "jobType": {"S": "REQUEST_REFUND"},
                    "status": {"S": "pending"},
                    "orgId": {"S": "org-1"},
                    "aggregateId": {"S": "order-1"},
                    "outboxId": {"S": "outbox-refund-manual"},
                },
            },
        },
    )

    assert sqs.messages == []
    assert core.updates[0]["ExpressionAttributeValues"][":manual"] == {"S": "manual_required"}


def test_manual_refund_evidence_outbox_publishes_record_command(monkeypatch):
    monkeypatch.setenv("CORE_TABLE_NAME", "core")
    monkeypatch.setenv("PAYMENT_COMMAND_QUEUE_URL", "queue")
    core = _CoreClient(
        {"paymentId": {"S": "payment-1"}, "registrationId": {"S": "registration-1"}, "currency": {"S": "INR"}},
        {},
    )
    sqs = _SQS()
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=lambda name: sqs))
    _process_record(
        core,
        {
            "eventName": "INSERT",
            "dynamodb": {
                "NewImage": {
                    "PK": {"S": "ORG#org-1#OUTBOX#manual-refund-1"},
                    "SK": {"S": "META"},
                    "entityType": {"S": "JOB_INTENT"},
                    "jobType": {"S": "RECORD_MANUAL_REFUND"},
                    "status": {"S": "pending"},
                    "orgId": {"S": "org-1"},
                    "aggregateId": {"S": "order-1"},
                    "outboxId": {"S": "manual-refund-1"},
                    "paymentId": {"S": "payment-1"},
                    "refundId": {"S": "refund-1"},
                    "amountPaise": {"N": "50000"},
                    "currency": {"S": "INR"},
                    "reason": {"S": "manual dashboard refund"},
                    "providerRefundId": {"S": "cashfree-refund-1"},
                    "manualRefundIdempotencyKey": {"S": "manual-refund-key-1234"},
                    "manualRefundPayloadDigest": {"S": "manual-refund-digest-1"},
                    "registrationId": {"S": "registration-1"},
                },
            },
        },
    )

    message = json.loads(sqs.messages[0]["MessageBody"])
    assert message["command_type"] == "RecordManualRefund"
    assert message["command"]["provider_refund_id"] == "cashfree-refund-1"
    assert core.updates[0]["ExpressionAttributeValues"][":dispatched"] == {"S": "dispatched"}


def test_payment_event_consumer_confirms_registration_and_inventory(monkeypatch):
    monkeypatch.setenv("CORE_TABLE_NAME", "core")
    order = {
        "PK": {"S": "ORG#org-1#ORDER#order-1"},
        "SK": {"S": "META"},
        "orgId": {"S": "org-1"},
        "eventId": {"S": "event-1"},
        "eventName": {"S": "Asha 5K"},
        "ticketId": {"S": "ticket-1"},
        "registrationId": {"S": "registration-1"},
        "participantPayablePaise": {"N": "1000"},
        "currency": {"S": "INR"},
        "status": {"S": "awaiting_payment"},
        "paymentStatus": {"S": "pending"},
        "version": {"N": "1"},
    }
    core = _CoreClient(order, {"email": {"S": "asha@example.com"}, "fullName": {"S": "Asha Rao"}})
    process_event(
        core,
        {
            "body": json.dumps(
                {
                    "schema_version": 1,
                    "event_id": "PAYMENT#p:OUTBOX#PAYMENT_CAPTURED",
                    "event_type": "PaymentCaptured",
                    "product_id": "sportpass",
                    "tenant_id": "org-1",
                    "payment_id": "pay-1",
                    "product_order_id": "order-1",
                    "amount_paise": 1000,
                    "currency": "INR",
                    "provider_order_id": "sp-pay-1",
                    "provider_payment_id": "cf-pay-1",
                }
            )
        },
    )

    actions = core.transactions[0]["TransactItems"]
    assert len(actions) == 6
    assert actions[0]["Update"]["ExpressionAttributeValues"][":status"] == {"S": "confirmed"}
    assert actions[-1]["Put"]["Item"]["entityType"] == {"S": "PAYMENT_EVENT_RECEIPT"}


def test_payment_event_consumer_confirms_refund_and_moves_core_balances(monkeypatch):
    monkeypatch.setenv("CORE_TABLE_NAME", "core")
    order = {
        "PK": {"S": "ORG#org-1#ORDER#order-1"},
        "SK": {"S": "META"},
        "orgId": {"S": "org-1"},
        "eventId": {"S": "event-1"},
        "eventName": {"S": "Asha 5K"},
        "ticketId": {"S": "ticket-1"},
        "registrationId": {"S": "registration-1"},
        "participantPayablePaise": {"N": "1000"},
        "currency": {"S": "INR"},
        "status": {"S": "cancelled"},
        "paymentStatus": {"S": "captured"},
        "paymentId": {"S": "pay-1"},
        "refundReservedPaise": {"N": "1000"},
        "refundedPaise": {"N": "0"},
        "version": {"N": "2"},
    }
    refund = {
        "registrationId": {"S": "registration-1"},
        "amountPaise": {"N": "1000"},
        "currency": {"S": "INR"},
        "status": {"S": "requested"},
    }
    core = _CoreClient(order, {"email": {"S": "asha@example.com"}, "fullName": {"S": "Asha Rao"}}, refund)
    process_event(
        core,
        {
            "body": json.dumps(
                {
                    "schema_version": 1,
                    "event_id": "PAYMENT#pay-1:OUTBOX#REFUND_CONFIRMED_refund-1",
                    "event_type": "RefundConfirmed",
                    "product_id": "sportpass",
                    "tenant_id": "org-1",
                    "payment_id": "pay-1",
                    "product_order_id": "order-1",
                    "amount_paise": 1000,
                    "currency": "INR",
                    "refund_id": "refund-1",
                    "provider_refund_id": "cf-refund-1",
                }
            )
        },
    )

    actions = core.transactions[0]["TransactItems"]
    assert len(actions) == 4
    assert "refundReserved = #refundReserved - :refundAmount" in actions[0]["Update"]["UpdateExpression"]
    assert actions[1]["Update"]["ExpressionAttributeValues"][":status"] == {"S": "confirmed"}
    assert actions[1]["Update"]["ExpressionAttributeValues"][":providerStatus"] == {"S": "CONFIRMED"}
