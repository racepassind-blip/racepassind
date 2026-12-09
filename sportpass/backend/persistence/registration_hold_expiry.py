"""Atomically expire pending registration holds and release inventory."""

from __future__ import annotations

import time
from typing import Any, Protocol

from .keys import event_inventory_key, order_meta_key, registration_meta_key, ticket_inventory_key


class RegistrationHoldExpiryClient(Protocol):
    def get_item(self, **kwargs: Any) -> dict[str, Any]: ...

    def transact_write_items(self, **kwargs: Any) -> dict[str, Any]: ...


def expire_registration_hold(
    client: RegistrationHoldExpiryClient,
    *,
    core_table_name: str,
    job: dict[str, Any],
    now_epoch: int | None = None,
) -> dict[str, Any]:
    """Release one expired pending-payment reservation.

    The order, registration, both inventory records, and expiry job are updated
    in one DynamoDB transaction.  A capture event racing this transaction can
    therefore either confirm the held inventory first or lose on the same
    version/status conditions; it cannot create a ticket from released stock.
    """

    if _optional_text(job, "jobType") != "EXPIRE_REGISTRATION_HOLD":
        return {"expired": False, "state": "ignored"}
    if _optional_text(job, "status") not in {"pending", "dispatched"}:
        return {"expired": False, "state": "ignored"}
    now = int(time.time()) if now_epoch is None else now_epoch
    hold_expires_at = _optional_number(job, "holdExpiresAtEpoch")
    if hold_expires_at is None:
        return {"expired": False, "state": "invalid"}
    if now < hold_expires_at:
        return {"expired": False, "state": "fresh"}

    org_id = _optional_text(job, "orgId")
    event_id = _optional_text(job, "eventId")
    ticket_id = _optional_text(job, "ticketId")
    registration_id = _optional_text(job, "registrationId")
    order_id = _optional_text(job, "orderId")
    if not all((org_id, event_id, ticket_id, registration_id, order_id)):
        return {"expired": False, "state": "invalid"}

    order = _get(client, core_table_name, order_meta_key(org_id, order_id))
    registration = _get(client, core_table_name, registration_meta_key(org_id, registration_id))
    if order is None or registration is None:
        return {"expired": False, "state": "missing"}

    # A capture, manual resolution, or prior cancellation has already settled
    # this reservation.  Only acknowledge the expiry job; never release stock
    # based on a stale snapshot.
    if (
        _optional_text(order, "paymentStatus") != "pending"
        or _optional_text(order, "status") != "awaiting_payment"
        or _optional_text(registration, "status") != "pending_payment"
    ):
        return _complete_job(client, core_table_name, job, now, "already_settled")

    event_inventory = _get(client, core_table_name, event_inventory_key(org_id, event_id))
    ticket_inventory = _get(client, core_table_name, ticket_inventory_key(org_id, event_id, ticket_id))
    if event_inventory is None or ticket_inventory is None:
        return {"expired": False, "state": "missing_inventory"}

    participant_count = _optional_number(registration, "participantCount")
    order_hold_expires_at = _optional_number(order, "holdExpiresAtEpoch")
    if participant_count is None or order_hold_expires_at is None or order_hold_expires_at > now:
        return {"expired": False, "state": "fresh"}

    try:
        client.transact_write_items(
            TransactItems=[
                _release_event_inventory(core_table_name, event_inventory, participant_count, now),
                _release_ticket_inventory(core_table_name, ticket_inventory, now),
                _expire_registration(core_table_name, registration, now),
                _expire_order(core_table_name, order, now),
                _complete_job_action(core_table_name, job, now, "expired"),
            ]
        )
    except Exception as error:
        if _is_conditional_failure(error):
            return {"expired": False, "state": "raced"}
        raise
    return {"expired": True, "state": "expired", "registrationId": registration_id}


def _release_event_inventory(
    table_name: str,
    item: dict[str, Any],
    participant_count: int,
    now_epoch: int,
) -> dict[str, Any]:
    return {
        "Update": {
            "TableName": table_name,
            "Key": _raw_key(item),
            "UpdateExpression": (
                "SET #available = #available + :participants, "
                "#held = #held - :participants, #version = #version + :one, updatedAtEpoch = :now"
            ),
            "ConditionExpression": "#version = :version AND #held >= :participants",
            "ExpressionAttributeNames": {"#available": "available", "#held": "held", "#version": "version"},
            "ExpressionAttributeValues": {
                ":participants": {"N": str(participant_count)},
                ":version": {"N": str(_number(item, "version"))},
                ":one": {"N": "1"},
                ":now": {"N": str(now_epoch)},
            },
        }
    }


def _release_ticket_inventory(table_name: str, item: dict[str, Any], now_epoch: int) -> dict[str, Any]:
    return {
        "Update": {
            "TableName": table_name,
            "Key": _raw_key(item),
            "UpdateExpression": (
                "SET #available = #available + :one, #held = #held - :one, "
                "#version = #version + :one, updatedAtEpoch = :now"
            ),
            "ConditionExpression": "#version = :version AND #held >= :one",
            "ExpressionAttributeNames": {"#available": "available", "#held": "held", "#version": "version"},
            "ExpressionAttributeValues": {
                ":version": {"N": str(_number(item, "version"))},
                ":one": {"N": "1"},
                ":now": {"N": str(now_epoch)},
            },
        }
    }


def _expire_registration(table_name: str, registration: dict[str, Any], now_epoch: int) -> dict[str, Any]:
    return {
        "Update": {
            "TableName": table_name,
            "Key": _raw_key(registration),
            "UpdateExpression": (
                "SET #status = :expired, paymentStatus = :expired, "
                "holdExpiredAtEpoch = :now, updatedAtEpoch = :now, #version = #version + :one"
            ),
            "ConditionExpression": "#status = :pending AND paymentStatus = :pending AND #version = :version",
            "ExpressionAttributeNames": {"#status": "status", "#version": "version"},
            "ExpressionAttributeValues": {
                ":expired": {"S": "expired"},
                ":pending": {"S": "pending_payment"},
                ":version": {"N": str(_number(registration, "version"))},
                ":now": {"N": str(now_epoch)},
                ":one": {"N": "1"},
            },
        }
    }


def _expire_order(table_name: str, order: dict[str, Any], now_epoch: int) -> dict[str, Any]:
    remove = " REMOVE checkoutToken, checkoutUrl, paymentSessionAttemptId"
    return {
        "Update": {
            "TableName": table_name,
            "Key": _raw_key(order),
            "UpdateExpression": (
                "SET #status = :expired, #paymentStatus = :expired, "
                "paymentSessionStatus = :failed, paymentSessionFailureCode = :holdExpired, "
                "paymentSessionFailedAtEpoch = :now, holdExpiredAtEpoch = :now, "
                "updatedAtEpoch = :now, #version = #version + :one" + remove
            ),
            "ConditionExpression": (
                "#status = :awaiting AND #paymentStatus = :pending AND #version = :version "
                "AND holdExpiresAtEpoch <= :now"
            ),
            "ExpressionAttributeNames": {"#status": "status", "#paymentStatus": "paymentStatus", "#version": "version"},
            "ExpressionAttributeValues": {
                ":expired": {"S": "expired"},
                ":failed": {"S": "failed"},
                ":holdExpired": {"S": "hold_expired"},
                ":awaiting": {"S": "awaiting_payment"},
                ":pending": {"S": "pending"},
                ":version": {"N": str(_number(order, "version"))},
                ":now": {"N": str(now_epoch)},
                ":one": {"N": "1"},
            },
        }
    }


def _complete_job(
    client: RegistrationHoldExpiryClient,
    table_name: str,
    job: dict[str, Any],
    now_epoch: int,
    state: str,
) -> dict[str, Any]:
    try:
        client.transact_write_items(
            TransactItems=[_complete_job_action(table_name, job, now_epoch, state)]
        )
    except Exception as error:
        if _is_conditional_failure(error):
            return {"expired": False, "state": "raced"}
        raise
    return {"expired": False, "state": state}


def _complete_job_action(table_name: str, job: dict[str, Any], now_epoch: int, state: str) -> dict[str, Any]:
    return {
        "Update": {
            "TableName": table_name,
            "Key": {"PK": job["PK"], "SK": job["SK"]},
            "UpdateExpression": "SET #status = :completed, completedAtEpoch = :now, completionState = :state REMOVE G3PK, G3SK",
            "ConditionExpression": "#status IN (:pending, :dispatched)",
            "ExpressionAttributeNames": {"#status": "status"},
            "ExpressionAttributeValues": {
                ":completed": {"S": "completed"},
                ":pending": {"S": "pending"},
                ":dispatched": {"S": "dispatched"},
                ":now": {"N": str(now_epoch)},
                ":state": {"S": state},
            },
        }
    }


def _get(client: RegistrationHoldExpiryClient, table_name: str, key: dict[str, str]) -> dict[str, Any] | None:
    response = client.get_item(TableName=table_name, Key=_typed_key(key), ConsistentRead=True)
    item = response.get("Item") if isinstance(response, dict) else None
    return item if isinstance(item, dict) else None


def _typed_key(item: dict[str, Any]) -> dict[str, dict[str, str]]:
    return {name: {"S": value} for name, value in item.items() if name in {"PK", "SK"} and isinstance(value, str)}


def _raw_key(item: dict[str, Any]) -> dict[str, dict[str, str]]:
    return {
        name: value
        for name, value in (("PK", item.get("PK")), ("SK", item.get("SK")))
        if isinstance(value, dict) and isinstance(value.get("S"), str)
    }


def _number(item: dict[str, Any], name: str) -> int:
    value = _optional_number(item, name)
    if value is None:
        raise ValueError(f"missing numeric field: {name}")
    return value


def _optional_number(item: dict[str, Any], name: str) -> int | None:
    value = item.get(name)
    if value is None:
        return None
    try:
        return int(value["N"])
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError(f"invalid numeric field: {name}") from error


def _optional_text(item: dict[str, Any], name: str) -> str | None:
    value = item.get(name)
    return value.get("S") if isinstance(value, dict) and isinstance(value.get("S"), str) and value["S"] else None


def _is_conditional_failure(error: Exception) -> bool:
    response = getattr(error, "response", None)
    return isinstance(response, dict) and response.get("Error", {}).get("Code") in {
        "ConditionalCheckFailedException",
        "TransactionCanceledException",
    }
