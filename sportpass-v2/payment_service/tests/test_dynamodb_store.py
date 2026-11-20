from __future__ import annotations

import pytest

from payment_service.payment_domain.providers import ProviderRefundStatus, RefundEvidence
from payment_service.payment_domain.errors import InvalidPaymentCommand
from payment_service.payment_domain.contracts import ServiceEnvelope
from payment_service.payment_domain.state_machine import CaptureEvidence
from payment_service.payment_domain.state_machine import PaymentAggregate
from payment_service.payment_persistence.dynamodb_store import DynamoPaymentStore


class FakeClient:
    def __init__(self, item, refund_item=None):
        self.item = item
        self.refund_item = refund_item
        self.updates = []
        self.transactions = []

    def get_item(self, **kwargs):
        self.last_get = kwargs
        if kwargs.get("Key", {}).get("SK") == "REFUND#refund-1":
            return {"Item": self.refund_item} if self.refund_item is not None else {}
        return {"Item": self.item} if self.item is not None else {}

    def update_item(self, **kwargs):
        self.updates.append(kwargs)
        return {}

    def transact_write_items(self, **kwargs):
        self.transactions.append(kwargs)
        return {}

    def query(self, **kwargs):
        return {"Items": [self.item]}


def _item():
    return {
        "PK": {"S": "PAYMENT#payment-1"},
        "SK": {"S": "META"},
        "productId": {"S": "sportpass"},
        "tenantId": {"S": "org-1"},
        "productOrderId": {"S": "order-1"},
        "amountPaise": {"N": "100"},
        "currency": {"S": "INR"},
        "merchantAccountId": {"S": "account"},
        "providerEnvironment": {"S": "sandbox"},
        "merchantReference": {"S": "sportpass-payment-1"},
        "status": {"S": "pending"},
        "version": {"N": "1"},
    }


def test_store_reads_payment_and_writes_conditional_checkout_update():
    client = FakeClient(_item())
    store = DynamoPaymentStore(client, "payments")
    payment = store.get_payment("payment-1")

    # Slots make the production aggregate immutable; construct the expected
    # updated value explicitly so the test also checks the public contract.
    updated = PaymentAggregate(
        payment_id=payment.payment_id,
        product_id=payment.product_id,
        tenant_id=payment.tenant_id,
        product_order_id=payment.product_order_id,
        amount_paise=payment.amount_paise,
        currency=payment.currency,
        merchant_account_id=payment.merchant_account_id,
        provider_environment=payment.provider_environment,
        merchant_reference=payment.merchant_reference,
        provider_order_id="provider-order-1",
        checkout_token="session-1",
    )
    store.save_checkout_session("payment-1", 1, updated)

    assert payment.amount_paise == 100
    transaction = client.transactions[0]["TransactItems"]
    assert transaction[0]["Update"]["ConditionExpression"].startswith("#version = :expectedVersion")
    assert transaction[0]["Update"]["ExpressionAttributeValues"][":providerOrderId"] == {"S": "provider-order-1"}
    assert transaction[2]["Put"]["Item"]["eventType"] == {"S": "PaymentSessionReady"}


def test_store_rejects_reused_idempotency_key_with_changed_digest():
    envelope = ServiceEnvelope(
        schema_version=1,
        message_id="message-1",
        product_id="sportpass",
        tenant_id="org-1",
        correlation_id="correlation-1",
        causation_id="causation-1",
        occurred_at_epoch=1_700_000_000,
        idempotency_key="payment-key-123456",
        payload_digest="changed-digest",
        payload={},
    )
    item = _item()
    client = FakeClient(item)
    store = DynamoPaymentStore(client, "payments")

    # The fake returns a payment item for arbitrary reads, so replace the
    # command lookup response for this focused idempotency check.
    command_item = {
        "payloadDigest": {"S": "original-digest"},
        "resultId": {"S": "payment-1"},
    }
    client.item = command_item
    with pytest.raises(InvalidPaymentCommand):
        store.get_command_result(envelope)


def test_store_applies_capture_and_writes_payment_event_atomically():
    item = _item() | {
        "providerOrderId": {"S": "provider-order-1"},
        "checkoutToken": {"S": "session-1"},
    }
    client = FakeClient(item)
    store = DynamoPaymentStore(client, "payments")
    result = store.apply_capture(
        CaptureEvidence(
            provider_payment_id="provider-payment-1",
            amount_paise=100,
            currency="INR",
            merchant_account_id="account",
            provider_environment="sandbox",
            captured_at_epoch=1_700_000_001,
            provider_order_id="provider-order-1",
        ),
        now_epoch=1_700_000_002,
    )

    assert result == "PaymentCaptured"
    transaction = client.transactions[0]["TransactItems"]
    assert transaction[0]["Update"]["ExpressionAttributeValues"][":status"] == {"S": "captured"}
    assert transaction[1]["Put"]["Item"]["eventType"] == {"S": "PaymentCaptured"}


def test_store_persists_refund_evidence_and_event():
    item = _item() | {"providerOrderId": {"S": "provider-order-1"}}
    client = FakeClient(
        item,
        {
            "PK": {"S": "PAYMENT#payment-1"},
            "SK": {"S": "REFUND#refund-1"},
            "paymentId": {"S": "payment-1"},
            "refundId": {"S": "refund-1"},
            "productOrderId": {"S": "order-1"},
            "amountPaise": {"N": "50"},
            "currency": {"S": "INR"},
            "status": {"S": "reserved"},
            "idempotencyKey": {"S": "refund-key-123456"},
        },
    )
    store = DynamoPaymentStore(client, "payments")
    result = store.apply_refund(
        RefundEvidence(
            refund_id="refund-1",
            provider_refund_id="provider-refund-1",
            status=ProviderRefundStatus.CONFIRMED,
            amount_paise=50,
            currency="INR",
            provider_order_id="provider-order-1",
            merchant_account_id="account",
            provider_environment="sandbox",
        ),
        now_epoch=1_700_000_002,
    )

    assert result == "RefundConfirmed"
    transaction = client.transactions[0]["TransactItems"]
    assert transaction[0]["Update"]["ExpressionAttributeValues"][":status"] == {"S": "confirmed"}
    assert transaction[1]["Put"]["Item"]["eventType"] == {"S": "RefundConfirmed"}


def test_store_releases_reserved_balance_when_provider_reports_refund_failure():
    item = _item() | {
        "providerOrderId": {"S": "provider-order-1"},
        "refundAvailablePaise": {"N": "50"},
    }
    refund_item = {
        "PK": {"S": "PAYMENT#payment-1"},
        "SK": {"S": "REFUND#refund-1"},
        "paymentId": {"S": "payment-1"},
        "refundId": {"S": "refund-1"},
        "productOrderId": {"S": "order-1"},
        "amountPaise": {"N": "50"},
        "currency": {"S": "INR"},
        "status": {"S": "reserved"},
        "idempotencyKey": {"S": "refund-key-123456"},
    }
    client = FakeClient(item, refund_item)
    store = DynamoPaymentStore(client, "payments")

    result = store.apply_refund(
        RefundEvidence(
            refund_id="refund-1",
            provider_refund_id=None,
            status=ProviderRefundStatus.FAILED,
            amount_paise=50,
            currency="INR",
            provider_order_id="provider-order-1",
            merchant_account_id="account",
            provider_environment="sandbox",
        ),
        now_epoch=1_700_000_002,
    )

    assert result == "RefundFailed"
    transaction = client.transactions[0]["TransactItems"]
    assert transaction[0]["Update"]["ExpressionAttributeValues"][":amount"] == {"N": "50"}
    assert transaction[1]["Update"]["ExpressionAttributeValues"][":status"] == {"S": "failed"}
    assert transaction[2]["Put"]["Item"]["merchantAccountId"] == {"S": "account"}


def test_store_does_not_confirm_unreserved_refund_webhook():
    item = _item() | {"providerOrderId": {"S": "provider-order-1"}}
    client = FakeClient(item)
    store = DynamoPaymentStore(client, "payments")

    result = store.apply_refund(
        RefundEvidence(
            refund_id="refund-1",
            provider_refund_id="provider-refund-1",
            status=ProviderRefundStatus.CONFIRMED,
            amount_paise=50,
            currency="INR",
            provider_order_id="provider-order-1",
            merchant_account_id="account",
            provider_environment="sandbox",
        ),
        now_epoch=1_700_000_002,
    )

    assert result == "RefundNeedsReview"
    assert client.transactions[0]["TransactItems"][0]["Put"]["Item"]["status"] == {"S": "needs_review"}
