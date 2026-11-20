"""Atomic CreatePayment transaction builder.

This writes only service-owned state. The provider call happens after the
transaction through the outbox worker and uses the same merchant reference.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from typing import Any

try:
    from payment_service.payment_domain.contracts import CreatePaymentCommand, ServiceEnvelope
    from payment_service.payment_domain.errors import InvalidPaymentCommand
    from payment_service.payment_domain.state_machine import PaymentAggregate, create_payment
except ModuleNotFoundError:  # Serverless packages this directory as the service root.
    from payment_domain.contracts import CreatePaymentCommand, ServiceEnvelope
    from payment_domain.errors import InvalidPaymentCommand
    from payment_domain.state_machine import PaymentAggregate, create_payment

from .keys import command_key, order_lookup_key, outbox_key, payment_key


@dataclass(frozen=True, slots=True)
class PaymentIntentTransaction:
    payment: PaymentAggregate
    transact_items: tuple[dict[str, Any], ...]


def build_payment_intent_transaction(
    envelope: ServiceEnvelope,
    command: CreatePaymentCommand,
    *,
    payment_id: str,
    table_name: str,
    now_epoch: int,
) -> PaymentIntentTransaction:
    """Build a bounded atomic command/payment/order-claim/outbox write."""

    _validate_command(envelope, command, payment_id, now_epoch)
    payment = create_payment(
        command,
        payment_id=payment_id,
        product_id=envelope.product_id,
        tenant_id=envelope.tenant_id,
    )
    payment_item = {
        **_item_key(payment_key(payment.payment_id)),
        "entityType": _s("PAYMENT"),
        "schemaVersion": _n(1),
        "version": _n(1),
        "productId": _s(payment.product_id),
        "tenantId": _s(payment.tenant_id),
        "productOrderId": _s(payment.product_order_id),
        "status": _s(payment.status.value),
        "amountPaise": _n(payment.amount_paise),
        "refundAvailablePaise": _n(payment.refund_available_paise),
        "currency": _s(payment.currency),
        "merchantAccountId": _s(payment.merchant_account_id),
        "providerEnvironment": _s(payment.provider_environment),
        "merchantReference": _s(payment.merchant_reference),
        **_optional_s("customerId", payment.customer_id),
        **_optional_s("customerPhone", payment.customer_phone),
        **_optional_s("customerEmail", payment.customer_email),
        **_optional_s("customerName", payment.customer_name),
        **_optional_s("returnUrl", payment.return_url),
        "G1PK": _s(f"ORDER#{payment.product_id}#{payment.tenant_id}"),
        "G1SK": _s(f"{payment.product_order_id}#{payment.payment_id}"),
        "G2PK": _s(_work_partition(payment.provider_environment, payment.payment_id, now_epoch)),
        "G2SK": _s(f"{now_epoch}#{payment.payment_id}"),
        "createdAtEpoch": _n(now_epoch),
    }
    command_item = {
        **_item_key(command_key(envelope.product_id, envelope.tenant_id, envelope.idempotency_key)),
        "entityType": _s("COMMAND"),
        "schemaVersion": _n(1),
        "messageId": _s(envelope.message_id),
        "productId": _s(envelope.product_id),
        "tenantId": _s(envelope.tenant_id),
        "payloadDigest": _s(envelope.payload_digest),
        "resultId": _s(payment.payment_id),
        "status": _s("completed"),
        "createdAtEpoch": _n(now_epoch),
    }
    order_item = {
        **_item_key(order_lookup_key(payment.product_id, payment.tenant_id, payment.product_order_id)),
        "entityType": _s("PAYMENT_ORDER_CLAIM"),
        "schemaVersion": _n(1),
        "paymentId": _s(payment.payment_id),
        "createdAtEpoch": _n(now_epoch),
    }
    outbox_item = {
        **_item_key(outbox_key(payment.payment_id)),
        "entityType": _s("OUTBOX"),
        "schemaVersion": _n(1),
        "jobType": _s("CREATE_PROVIDER_CHECKOUT"),
        "paymentId": _s(payment.payment_id),
        "merchantReference": _s(payment.merchant_reference),
        "status": _s("pending"),
        "attempts": _n(0),
        "availableAtEpoch": _n(now_epoch),
        "createdAtEpoch": _n(now_epoch),
    }
    return PaymentIntentTransaction(
        payment=payment,
        transact_items=tuple(
            {
                "Put": {
                    "TableName": table_name,
                    "Item": item,
                    "ConditionExpression": "attribute_not_exists(PK)",
                }
            }
            for item in (command_item, order_item, payment_item, outbox_item)
        ),
    )


def _validate_command(
    envelope: ServiceEnvelope,
    command: CreatePaymentCommand,
    payment_id: str,
    now_epoch: int,
) -> None:
    if command.idempotency_key != envelope.idempotency_key:
        raise InvalidPaymentCommand("envelope and payment command idempotency keys differ")
    if command.payload_digest != envelope.payload_digest:
        raise InvalidPaymentCommand("envelope and payment command payload digests differ")
    if not isinstance(payment_id, str) or not payment_id.strip():
        raise InvalidPaymentCommand("payment_id is required")
    if type(now_epoch) is not int or now_epoch < 0:
        raise InvalidPaymentCommand("now_epoch must be non-negative")


def _item_key(key: dict[str, str]) -> dict[str, dict[str, str]]:
    return {name: _s(value) for name, value in key.items()}


def _work_partition(environment: str, payment_id: str, now_epoch: int) -> str:
    bucket = now_epoch // 3600
    shard = int(hashlib.sha256(payment_id.encode()).hexdigest()[:2], 16) % 16
    return f"WORK#{environment}#{bucket}#{shard:02d}"


def _s(value: str) -> dict[str, str]:
    return {"S": value}


def _optional_s(name: str, value: str | None) -> dict[str, dict[str, str]]:
    return {} if value is None else {name: _s(value)}


def _n(value: int) -> dict[str, str]:
    return {"N": str(value)}
