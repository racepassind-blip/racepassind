from __future__ import annotations

import pytest

from payment_service.payment_domain.contracts import RequestRefundCommand, ServiceEnvelope
from payment_service.payment_domain.errors import InvalidPaymentCommand
from payment_service.payment_persistence.refund_transaction import build_refund_request_transaction


def _inputs() -> tuple[ServiceEnvelope, RequestRefundCommand]:
    digest = "digest-refund-1"
    envelope = ServiceEnvelope(
        schema_version=1,
        message_id="message-refund-1",
        product_id="sportpass",
        tenant_id="org-1",
        correlation_id="correlation-refund-1",
        causation_id="causation-refund-1",
        occurred_at_epoch=1_700_000_000,
        idempotency_key="refund-key-123456",
        payload_digest=digest,
        payload={"refundId": "refund-1"},
    )
    command = RequestRefundCommand(
        payment_id="payment-1",
        product_order_id="order-1",
        refund_id="refund-1",
        amount_paise=5_200,
        currency="INR",
        idempotency_key="refund-key-123456",
        payload_digest=digest,
        reason="participant cancellation",
    )
    return envelope, command


def test_refund_transaction_reserves_balance_and_enqueues_provider_work() -> None:
    envelope, command = _inputs()
    transaction = build_refund_request_transaction(
        envelope,
        command,
        table_name="payments",
        now_epoch=1_700_000_001,
    )

    assert transaction.refund_id == "refund-1"
    assert len(transaction.transact_items) == 4
    payment_update = transaction.transact_items[1]["Update"]
    assert "refundAvailablePaise = refundAvailablePaise - :amount" in payment_update["UpdateExpression"]
    assert "#status = :captured" in payment_update["ConditionExpression"]
    assert transaction.transact_items[2]["Put"]["Item"]["status"] == {"S": "reserved"}
    assert transaction.transact_items[3]["Put"]["Item"]["jobType"] == {"S": "SUBMIT_PROVIDER_REFUND"}


def test_refund_transaction_rejects_unsafe_refund_key() -> None:
    envelope, command = _inputs()
    unsafe = RequestRefundCommand(
        payment_id=command.payment_id,
        product_order_id=command.product_order_id,
        refund_id="refund/1",
        amount_paise=command.amount_paise,
        currency=command.currency,
        idempotency_key=command.idempotency_key,
        payload_digest=command.payload_digest,
        reason=command.reason,
    )

    with pytest.raises(InvalidPaymentCommand):
        build_refund_request_transaction(
            envelope,
            unsafe,
            table_name="payments",
            now_epoch=1_700_000_001,
        )
