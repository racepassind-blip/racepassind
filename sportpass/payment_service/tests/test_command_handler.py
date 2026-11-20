from __future__ import annotations

import json

from payment_service.handlers import command as command_handler
from payment_service.payment_domain import PaymentAggregate, ProviderRefundStatus, RefundEvidence
from payment_service.payment_persistence.dynamodb_store import StoredRefund


def _payment() -> PaymentAggregate:
    return PaymentAggregate(
        payment_id="payment-1",
        product_id="sportpass",
        tenant_id="org-1",
        product_order_id="order-1",
        amount_paise=10_000,
        currency="INR",
        merchant_account_id="account",
        provider_environment="sandbox",
        merchant_reference="sportpass-payment-1",
        status="captured",
        provider_order_id="provider-order-1",
        refund_available_paise=5_000,
    )


class FakeStore:
    def __init__(self) -> None:
        self.command_result = None
        self.created = None
        self.applied = None

    def get_command_result(self, envelope):
        return self.command_result

    def create_refund_request(self, envelope, command, *, now_epoch):
        self.created = command
        self.command_result = command.refund_id
        return command.refund_id

    def get_refund(self, payment_id, refund_id):
        return StoredRefund(
            payment_id=payment_id,
            refund_id=refund_id,
            product_order_id="order-1",
            amount_paise=5_000,
            currency="INR",
            status="reserved",
            idempotency_key="refund-key-123456",
        )

    def get_payment(self, payment_id):
        return _payment()

    def apply_refund(self, evidence, *, now_epoch=None):
        self.applied = evidence
        return "RefundConfirmed"

    def mark_refund_failed(self, payment_id, refund_id, *, reason, now_epoch=None):
        raise AssertionError("the provider should not fail")


class FakeProvider:
    def create_refund(self, payment, *, refund_id, amount_paise, idempotency_key):
        return RefundEvidence(
            refund_id=refund_id,
            provider_refund_id="provider-refund-1",
            status=ProviderRefundStatus.CONFIRMED,
            amount_paise=amount_paise,
            currency="INR",
            provider_order_id=payment.provider_order_id,
            merchant_account_id=payment.merchant_account_id,
            provider_environment=payment.provider_environment,
        )


def test_command_handler_accepts_provider_neutral_request_refund(monkeypatch) -> None:
    store = FakeStore()
    monkeypatch.setattr(command_handler, "_provider", lambda: FakeProvider())
    digest = "refund-digest-1"
    body = {
        "command_type": "RequestRefund",
        "envelope": {
            "schema_version": 1,
            "message_id": "message-refund-1",
            "product_id": "sportpass",
            "tenant_id": "org-1",
            "correlation_id": "correlation-refund-1",
            "causation_id": "causation-refund-1",
            "occurred_at_epoch": 1_700_000_000,
            "idempotency_key": "refund-key-123456",
            "payload_digest": digest,
        },
        "command": {
            "payment_id": "payment-1",
            "product_order_id": "order-1",
            "refund_id": "refund-1",
            "amount_paise": 5_000,
            "currency": "INR",
            "idempotency_key": "refund-key-123456",
            "payload_digest": digest,
            "reason": "participant cancellation",
        },
    }

    command_handler._process_record(store, {"body": json.dumps(body)})

    assert store.created.refund_id == "refund-1"
    assert store.applied.refund_id == "refund-1"
