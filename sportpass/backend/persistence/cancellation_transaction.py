"""Atomic registration cancellation and refund-command reservation."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Literal

from backend.domain.errors import InvalidRegistrationCommand
from backend.integration.notification_intent import build_notification_intent, format_paise

from .keys import command_key, event_meta_key, refund_meta_key
from backend.reference_ids import display_registration_reference


@dataclass(frozen=True, slots=True)
class CancellationTransactionInput:
    org_id: str
    event_id: str
    event_name: str
    ticket_id: str
    registration_id: str
    order_id: str
    command_id: str
    outbox_id: str
    notification_outbox_id: str
    caller_id: str
    idempotency_key: str
    payload_digest: str
    reason: str
    event_version: int
    registration_version: int
    order_version: int
    event_inventory_version: int
    ticket_inventory_version: int
    registration_status: Literal["pending_payment", "confirmed"]
    order_status: Literal["awaiting_payment", "confirmed", "payment_review"]
    payment_status: str
    participant_count: int
    refund_amount_paise: int
    refund_status: Literal["not_due", "requested"]
    refund_id: str
    refund_idempotency_key: str
    refund_payload_digest: str
    payment_id: str | None
    participant_name: str
    participant_email: str
    participant_phone: str | None
    currency: str
    now_epoch: int
    actor_is_organizer: bool = False
    manual_payment: bool = False
    registration_reference: str | None = None


@dataclass(frozen=True, slots=True)
class CancellationTransaction:
    transact_items: tuple[dict[str, Any], ...]


def build_cancellation_transaction(
    values: CancellationTransactionInput,
) -> CancellationTransaction:
    _validate(values)
    table_name = "__CORE_TABLE_NAME__"
    registration_reference = values.registration_reference or display_registration_reference(values.registration_id)
    event_key = {
        "PK": f"ORG#{values.org_id}#EVENT#{values.event_id}",
        "SK": "INVENTORY#EVENT",
    }
    ticket_key = {
        "PK": f"ORG#{values.org_id}#EVENT#{values.event_id}",
        "SK": f"INVENTORY#TICKET#{values.ticket_id}",
    }
    registration_key = {
        "PK": f"ORG#{values.org_id}#REG#{values.registration_id}",
        "SK": "META",
    }
    order_key = {
        "PK": f"ORG#{values.org_id}#ORDER#{values.order_id}",
        "SK": "META",
    }
    command_item_key, _ = command_key(values.org_id, values.caller_id, values.idempotency_key)
    outbox_key = {
        "PK": f"ORG#{values.org_id}#OUTBOX#{values.outbox_id}",
        "SK": "META",
    }

    expected_inventory_field = "held" if values.registration_status == "pending_payment" else "confirmed"
    inventory_values = {
        ":units": _n(values.participant_count),
        ":version": _n(values.event_inventory_version),
        ":one": _n(1),
    }
    event_inventory_update = {
        "Update": {
            "TableName": table_name,
            "Key": _item_key(event_key),
            "UpdateExpression": (
                f"SET #{expected_inventory_field} = #{expected_inventory_field} - :units, "
                "#version = #version + :one"
            ),
            "ConditionExpression": (
                f"#version = :version AND #{expected_inventory_field} >= :units"
            ),
            "ExpressionAttributeNames": {
                f"#{expected_inventory_field}": expected_inventory_field,
                "#version": "version",
            },
            "ExpressionAttributeValues": inventory_values,
        }
    }
    ticket_values = {
        ":version": _n(values.ticket_inventory_version),
        ":one": _n(1),
    }
    ticket_inventory_update = {
        "Update": {
            "TableName": table_name,
            "Key": _item_key(ticket_key),
            "UpdateExpression": (
                f"SET #{expected_inventory_field} = #{expected_inventory_field} - :one, "
                "#version = #version + :one"
            ),
            "ConditionExpression": (
                f"#version = :version AND #{expected_inventory_field} >= :one"
            ),
            "ExpressionAttributeNames": {
                f"#{expected_inventory_field}": expected_inventory_field,
                "#version": "version",
            },
            "ExpressionAttributeValues": ticket_values,
        }
    }

    registration_condition = (
        "#version = :version AND #status = :expectedStatus "
        "AND (attribute_not_exists(checkInStatus) OR checkInStatus <> :checked)"
    )
    if not values.actor_is_organizer:
        registration_condition += " AND participantId = :actor"
    registration_update = {
        "Update": {
            "TableName": table_name,
            "Key": _item_key(registration_key),
            "UpdateExpression": (
                "SET #status = :cancelled, cancellationReason = :reason, "
                "cancellationActorId = :actor, cancellationAtEpoch = :now, "
                "#version = #version + :one"
            ),
            "ConditionExpression": registration_condition,
            "ExpressionAttributeNames": {"#status": "status", "#version": "version"},
            "ExpressionAttributeValues": {
                ":cancelled": _s("cancelled"),
                ":reason": _s(values.reason),
                ":actor": _s(values.caller_id),
                ":now": _n(values.now_epoch),
                ":version": _n(values.registration_version),
                ":expectedStatus": _s(values.registration_status),
                ":checked": _s("checked_in"),
                ":one": _n(1),
            },
        }
    }

    order_sets = [
        "#status = :cancelled",
        "refundStatus = :refundStatus",
        "refundAmountPaise = :refundAmount",
        "refundId = :refundId",
        "cancellationReason = :reason",
        "cancelledAtEpoch = :now",
        "#version = #version + :one",
    ]
    order_values: dict[str, dict[str, Any]] = {
        ":cancelled": _s("cancelled"),
        ":refundStatus": _s(values.refund_status),
        ":refundAmount": _n(values.refund_amount_paise),
        ":refundId": _s(values.refund_id),
        ":reason": _s(values.reason),
        ":now": _n(values.now_epoch),
        ":version": _n(values.order_version),
        ":expectedStatus": _s(values.order_status),
        ":registrationId": _s(values.registration_id),
        ":one": _n(1),
    }
    if values.refund_amount_paise > 0:
        order_sets.insert(2, "refundReservedPaise = refundReservedPaise + :refundAmount")
        if values.payment_status == "needs_review":
            order_sets.insert(1, "paymentStatus = :captured")
            order_values[":captured"] = _s("captured")
    order_update = {
        "Update": {
            "TableName": table_name,
            "Key": _item_key(order_key),
            "UpdateExpression": "SET " + ", ".join(order_sets),
            "ConditionExpression": (
                "#version = :version AND #status = :expectedStatus "
                "AND registrationId = :registrationId AND paymentStatus = :paymentStatus"
            ),
            "ExpressionAttributeNames": {"#status": "status", "#version": "version"},
            "ExpressionAttributeValues": {
                **order_values,
                ":paymentStatus": _s(values.payment_status),
            },
        }
    }

    command_item = {
        **_item_key(command_item_key),
        "entityType": _s("COMMAND"),
        "schemaVersion": _n(1),
        "callerId": _s(values.caller_id),
        "payloadDigest": _s(values.payload_digest),
        "commandId": _s(values.command_id),
        "flow": _s("registration.cancel"),
        "status": _s("completed"),
        "resultType": _s("cancellation"),
        "resultId": _s(values.registration_id),
        "resultOrderId": _s(values.order_id),
        "resultRegistrationReference": _s(registration_reference),
        "refundId": _s(values.refund_id),
        "refundAmountPaise": _n(values.refund_amount_paise),
        "refundStatus": _s(values.refund_status),
        "createdAtEpoch": _n(values.now_epoch),
    }

    notification_put = build_notification_intent(
        org_id=values.org_id,
        event_id=values.event_id,
        registration_id=values.registration_id,
        order_id=values.order_id,
        outbox_id=values.notification_outbox_id,
        recipient_ref=values.caller_id,
        email=values.participant_email,
        phone=values.participant_phone,
        template_id="registration.cancelled",
        variables={
            "event_name": values.event_name,
            "participant_name": values.participant_name,
            "order_id": values.order_id,
            "registration_reference": registration_reference,
            "refund_status": values.refund_status,
            "refund_amount_display": format_paise(values.refund_amount_paise),
        },
        dedupe_key=f"registration-cancelled-{values.registration_id}",
        now_epoch=values.now_epoch,
    )

    actions: list[dict[str, Any]] = [
        {
            "ConditionCheck": {
                "TableName": table_name,
                "Key": _item_key(event_meta_key(values.org_id, values.event_id)),
                "ConditionExpression": "#version = :version",
                "ExpressionAttributeNames": {"#version": "version"},
                "ExpressionAttributeValues": {":version": _n(values.event_version)},
            }
        },
        event_inventory_update,
        ticket_inventory_update,
        registration_update,
        order_update,
        {"Put": {"TableName": table_name, "Item": command_item, "ConditionExpression": "attribute_not_exists(PK)"}},
        notification_put,
    ]

    if values.refund_amount_paise > 0:
        if values.payment_id is None and not values.manual_payment:
            raise InvalidRegistrationCommand("captured cancellation is missing payment ID")
        refund_item = {
            **_item_key(refund_meta_key(values.org_id, values.order_id, values.refund_id)),
            "entityType": _s("REFUND"),
            "schemaVersion": _n(1),
            "orgId": _s(values.org_id),
            "orderId": _s(values.order_id),
            "registrationId": _s(values.registration_id),
            "registrationReference": _s(registration_reference),
            "refundId": _s(values.refund_id),
            "amountPaise": _n(values.refund_amount_paise),
            "currency": _s(values.currency),
            "reason": _s(values.reason),
            "status": _s("requested"),
            "idempotencyKey": _s(values.refund_idempotency_key),
            "createdAtEpoch": _n(values.now_epoch),
            "G1PK": _s(f"ORG#{values.org_id}#REFUNDS"),
            "G1SK": _s(f"{values.now_epoch:013d}#{values.refund_id}"),
        }
        if values.payment_id is not None:
            refund_item["paymentId"] = _s(values.payment_id)
        if values.manual_payment:
            refund_item["manual"] = _bool(True)
        outbox_item = {
            **_item_key(outbox_key),
            "entityType": _s("JOB_INTENT"),
            "schemaVersion": _n(1),
            "jobType": _s("REQUEST_REFUND"),
            "aggregateType": _s("ORDER"),
            "aggregateId": _s(values.order_id),
            "outboxId": _s(values.outbox_id),
            "orgId": _s(values.org_id),
            "eventId": _s(values.event_id),
            "registrationId": _s(values.registration_id),
            "registrationReference": _s(registration_reference),
            "paymentId": _s(values.payment_id),
            "refundId": _s(values.refund_id),
            "amountPaise": _n(values.refund_amount_paise),
            "currency": _s(values.currency),
            "reason": _s(values.reason),
            "refundIdempotencyKey": _s(values.refund_idempotency_key),
            "payloadDigest": _s(values.refund_payload_digest),
            "status": _s("pending"),
            "attempts": _n(0),
            "availableAtEpoch": _n(values.now_epoch),
            "createdAtEpoch": _n(values.now_epoch),
            "G2PK": _s(f"ORG#{values.org_id}#EVENT#{values.event_id}#JOBS"),
            "G2SK": _s(f"{values.now_epoch:013d}#{values.outbox_id}"),
        }
        actions.append({"Put": {"TableName": table_name, "Item": refund_item, "ConditionExpression": "attribute_not_exists(PK)"}})
        if not values.manual_payment:
            actions.append({"Put": {"TableName": table_name, "Item": outbox_item, "ConditionExpression": "attribute_not_exists(PK)"}})
    return CancellationTransaction(tuple(actions))


def _validate(values: CancellationTransactionInput) -> None:
    for name in (
        "org_id",
        "event_id",
        "event_name",
        "ticket_id",
        "registration_id",
        "order_id",
        "command_id",
        "outbox_id",
        "notification_outbox_id",
        "caller_id",
        "idempotency_key",
        "payload_digest",
        "reason",
        "currency",
        "refund_idempotency_key",
        "refund_payload_digest",
        "participant_name",
        "participant_email",
    ):
        value = getattr(values, name)
        if not isinstance(value, str) or not value.strip() or len(value) > 512:
            raise InvalidRegistrationCommand(f"{name} must be a non-empty bounded string")
    if not re.fullmatch(r"[A-Za-z0-9._:-]{1,160}", values.refund_id):
        raise InvalidRegistrationCommand("refund_id must be server-safe")
    if values.currency != "INR":
        raise InvalidRegistrationCommand("only INR refunds are enabled")
    if values.registration_status not in {"pending_payment", "confirmed"}:
        raise InvalidRegistrationCommand("registration status is invalid")
    if values.order_status not in {"awaiting_payment", "confirmed", "payment_review"}:
        raise InvalidRegistrationCommand("order status is invalid")
    if values.refund_status not in {"not_due", "requested"}:
        raise InvalidRegistrationCommand("refund status is invalid")
    if values.payment_status not in {"pending", "captured", "free", "needs_review"}:
        raise InvalidRegistrationCommand("payment status is invalid")
    if (
        not isinstance(values.refund_amount_paise, int)
        or isinstance(values.refund_amount_paise, bool)
        or values.refund_amount_paise < 0
    ):
        raise InvalidRegistrationCommand("refund amount must be non-negative")
    if values.refund_amount_paise > 0 and values.payment_status not in {"captured", "needs_review"}:
        raise InvalidRegistrationCommand("only captured payments can be refunded")
    if values.refund_amount_paise == 0 and values.refund_status != "not_due":
        raise InvalidRegistrationCommand("zero-value cancellation cannot request a refund")
    if values.refund_amount_paise > 0 and values.refund_status != "requested":
        raise InvalidRegistrationCommand("positive cancellation amount requires a refund request")
    if values.participant_count < 1:
        raise InvalidRegistrationCommand("participant count must be positive")
    for name in (
        "event_version",
        "registration_version",
        "order_version",
        "event_inventory_version",
        "ticket_inventory_version",
        "now_epoch",
    ):
        value = getattr(values, name)
        if not isinstance(value, int) or value < 1:
            raise InvalidRegistrationCommand(f"{name} must be positive")


def _item_key(key: dict[str, str]) -> dict[str, dict[str, str]]:
    return {name: _s(value) for name, value in key.items()}


def _s(value: str) -> dict[str, str]:
    return {"S": value}


def _n(value: int) -> dict[str, str]:
    return {"N": str(value)}


def _bool(value: bool) -> dict[str, bool]:
    return {"BOOL": value}
