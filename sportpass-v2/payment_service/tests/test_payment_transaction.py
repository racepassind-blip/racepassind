from __future__ import annotations

import pytest

from payment_service.payment_domain.contracts import CreatePaymentCommand, ServiceEnvelope
from payment_service.payment_domain.errors import InvalidPaymentCommand
from payment_service.payment_persistence.payment_transaction import build_payment_intent_transaction


def _inputs():
    digest = "digest-1"
    envelope = ServiceEnvelope(
        schema_version=1,
        message_id="message-1",
        product_id="sportpass",
        tenant_id="org-1",
        correlation_id="correlation-1",
        causation_id="causation-1",
        occurred_at_epoch=1_700_000_000,
        idempotency_key="payment-key-123456",
        payload_digest=digest,
        payload={"productOrderId": "order-1"},
    )
    command = CreatePaymentCommand(
        product_order_id="order-1",
        amount_paise=52_000,
        currency="INR",
        merchant_account_id="sportpass-main",
        provider_environment="sandbox",
        idempotency_key="payment-key-123456",
        payload_digest=digest,
    )
    return envelope, command


def test_payment_intent_transaction_claims_command_order_and_outbox_atomically() -> None:
    envelope, command = _inputs()
    transaction = build_payment_intent_transaction(
        envelope, command, payment_id="payment-1", table_name="payments", now_epoch=1_700_000_001
    )

    assert transaction.payment.merchant_reference == "sportpass-payment-1"
    assert len(transaction.transact_items) == 4
    assert all(item["Put"]["TableName"] == "payments" for item in transaction.transact_items)
    assert transaction.transact_items[1]["Put"]["Item"]["entityType"] == {"S": "PAYMENT_ORDER_CLAIM"}
    assert transaction.transact_items[3]["Put"]["Item"]["jobType"] == {"S": "CREATE_PROVIDER_CHECKOUT"}
    assert all(item["Put"]["ConditionExpression"] == "attribute_not_exists(PK)" for item in transaction.transact_items)


def test_payment_transaction_rejects_digest_or_idempotency_mismatch() -> None:
    envelope, command = _inputs()
    with pytest.raises(InvalidPaymentCommand):
        build_payment_intent_transaction(
            envelope,
            CreatePaymentCommand(
                product_order_id=command.product_order_id,
                amount_paise=command.amount_paise,
                currency=command.currency,
                merchant_account_id=command.merchant_account_id,
                provider_environment=command.provider_environment,
                idempotency_key="different-key-123456",
                payload_digest=command.payload_digest,
            ),
            payment_id="payment-1",
            table_name="payments",
            now_epoch=1_700_000_001,
        )
