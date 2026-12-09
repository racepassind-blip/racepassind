"""Atomic refund reservation and provider-submission job creation."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

try:
    from payment_service.payment_domain.contracts import RequestRefundCommand, ServiceEnvelope
    from payment_service.payment_domain.errors import InvalidPaymentCommand
except ModuleNotFoundError:  # Serverless packages this directory as the service root.
    from payment_domain.contracts import RequestRefundCommand, ServiceEnvelope
    from payment_domain.errors import InvalidPaymentCommand

from .keys import command_key, payment_event_outbox_key, payment_key, refund_key


@dataclass(frozen=True, slots=True)
class RefundRequestTransaction:
    refund_id: str
    payment_id: str
    transact_items: tuple[dict[str, Any], ...]


def build_refund_request_transaction(
    envelope: ServiceEnvelope,
    command: RequestRefundCommand,
    *,
    table_name: str,
    now_epoch: int,
) -> RefundRequestTransaction:
    if command.idempotency_key != envelope.idempotency_key:
        raise InvalidPaymentCommand("envelope and refund command idempotency keys differ")
    if command.payload_digest != envelope.payload_digest:
        raise InvalidPaymentCommand("envelope and refund command payload digests differ")
    if type(now_epoch) is not int or now_epoch < 0:
        raise InvalidPaymentCommand("now_epoch must be non-negative")
    _require_id("payment_id", command.payment_id)
    _require_id("refund_id", command.refund_id)

    command_item = {
        **_item_key(command_key(envelope.product_id, envelope.tenant_id, envelope.idempotency_key)),
        "entityType": _s("COMMAND"),
        "schemaVersion": _n(1),
        "messageId": _s(envelope.message_id),
        "productId": _s(envelope.product_id),
        "tenantId": _s(envelope.tenant_id),
        "payloadDigest": _s(envelope.payload_digest),
        "resultId": _s(command.refund_id),
        "resultType": _s("refund"),
        "status": _s("completed"),
        "createdAtEpoch": _n(now_epoch),
    }
    payment_update = {
        "Update": {
            "TableName": table_name,
            "Key": _attribute_key(payment_key(command.payment_id)),
            "UpdateExpression": (
                "SET refundAvailablePaise = refundAvailablePaise - :amount, "
                "version = version + :one"
            ),
            "ConditionExpression": (
                "#status = :captured AND productOrderId = :productOrderId "
                "AND currency = :currency AND refundAvailablePaise >= :amount"
            ),
            "ExpressionAttributeNames": {"#status": "status"},
            "ExpressionAttributeValues": {
                ":captured": _s("captured"),
                ":productOrderId": _s(command.product_order_id),
                ":currency": _s(command.currency),
                ":amount": _n(command.amount_paise),
                ":one": _n(1),
            },
        }
    }
    refund_item = {
        **_item_key(refund_key(command.payment_id, command.refund_id)),
        "entityType": _s("REFUND"),
        "schemaVersion": _n(1),
        "paymentId": _s(command.payment_id),
        "refundId": _s(command.refund_id),
        "productOrderId": _s(command.product_order_id),
        "amountPaise": _n(command.amount_paise),
        "currency": _s(command.currency),
        "reason": _s(command.reason),
        "status": _s("reserved"),
        "balanceReserved": {"BOOL": True},
        "idempotencyKey": _s(command.idempotency_key),
        "createdAtEpoch": _n(now_epoch),
    }
    outbox_item = {
        **_item_key(payment_event_outbox_key(command.payment_id, f"SUBMIT_REFUND_{command.refund_id}")),
        "entityType": _s("OUTBOX"),
        "schemaVersion": _n(1),
        "jobType": _s("SUBMIT_PROVIDER_REFUND"),
        "status": _s("pending"),
        "paymentId": _s(command.payment_id),
        "refundId": _s(command.refund_id),
        "amountPaise": _n(command.amount_paise),
        "attempts": _n(0),
        "availableAtEpoch": _n(now_epoch),
        "createdAtEpoch": _n(now_epoch),
    }
    return RefundRequestTransaction(
        refund_id=command.refund_id,
        payment_id=command.payment_id,
        transact_items=(
            {
                "Put": {
                    "TableName": table_name,
                    "Item": command_item,
                    "ConditionExpression": "attribute_not_exists(PK)",
                }
            },
            payment_update,
            {"Put": {"TableName": table_name, "Item": refund_item, "ConditionExpression": "attribute_not_exists(PK)"}},
            {"Put": {"TableName": table_name, "Item": outbox_item, "ConditionExpression": "attribute_not_exists(PK)"}},
        ),
    )


def _require_id(name: str, value: str) -> None:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,160}", value):
        raise InvalidPaymentCommand(f"{name} must be a server-safe bounded string")


def _attribute_key(key: dict[str, str]) -> dict[str, dict[str, str]]:
    return {name: _s(value) for name, value in key.items()}


def _item_key(key: dict[str, str]) -> dict[str, dict[str, str]]:
    return _attribute_key(key)


def _s(value: str) -> dict[str, str]:
    return {"S": value}


def _n(value: int) -> dict[str, str]:
    return {"N": str(value)}
