"""Recoverable Core-side queueing for registration payment sessions.

The browser can safely ask Core to resume the original payment command.  Core
rebuilds only a ``JOB_INTENT`` from canonical order data; the existing stream
publisher then uses the stable ``payment-{orderId}`` key and never creates a
second payment order.
"""

from __future__ import annotations

import time
import uuid
from typing import Any, Protocol

from backend.domain.errors import RegistrationUnavailable
from backend.persistence.event_deletion import event_deletion_blocks_work

from .keys import event_deletion_state_key, order_meta_key, registration_lookup_key, registration_meta_key
from backend.reference_ids import resolve_registration_lookup


RETRY_COOLDOWN_SECONDS = 15
RETRY_WINDOW_SECONDS = 10 * 60
MAX_RETRIES_PER_WINDOW = 5
STALE_SESSION_SECONDS = 30
RECONCILE_COOLDOWN_SECONDS = 10
RECONCILE_WINDOW_SECONDS = 10 * 60
MAX_RECONCILES_PER_WINDOW = 6


class PaymentSessionClient(Protocol):
    def get_item(self, **kwargs: Any) -> dict[str, Any]: ...
    def transact_write_items(self, **kwargs: Any) -> dict[str, Any]: ...


def queue_payment_session_retry(
    client: PaymentSessionClient,
    *,
    core_table_name: str,
    registration_id: str,
    owner_type: str,
    owner_id: str,
    now_epoch: int | None = None,
) -> dict[str, Any]:
    """Queue one safe retry or return the current cooldown/terminal state."""

    resolved = resolve_registration_lookup(client, core_table_name, registration_id)
    if resolved is None:
        raise RegistrationUnavailable("registration is not available")
    canonical_id, lookup = resolved
    if _text(lookup, "ownerType") != owner_type or _text(lookup, "participantId") != owner_id:
        raise RegistrationUnavailable("registration is not available")
    org_id = _text(lookup, "orgId")
    order_id = _text(lookup, "orderId")
    registration = _get(client, core_table_name, registration_meta_key(org_id, canonical_id))
    order = _get(client, core_table_name, order_meta_key(org_id, order_id))
    if registration is None or order is None:
        raise RegistrationUnavailable("registration is not available")
    if event_deletion_blocks_work(client, core_table_name, _optional_text(order, "eventId")):
        return {"retryQueued": False, "retryState": "cancelled", "retryAfterSeconds": 0}

    checkout_token = _optional_text(order, "checkoutToken")
    if checkout_token:
        return {"retryQueued": False, "retryState": "ready", "retryAfterSeconds": 0}
    if _optional_text(order, "paymentStatus") != "pending" or _number(order, "participantPayablePaise") <= 0:
        return {"retryQueued": False, "retryState": "terminal", "retryAfterSeconds": 0}
    if _optional_text(order, "status") != "awaiting_payment":
        return {"retryQueued": False, "retryState": "terminal", "retryAfterSeconds": 0}

    now = int(time.time()) if now_epoch is None else now_epoch
    last_retry = _optional_number(order, "paymentSessionRetryAtEpoch")
    if last_retry is not None and now < last_retry + RETRY_COOLDOWN_SECONDS:
        return {
            "retryQueued": False,
            "retryState": "cooldown",
            "retryAfterSeconds": last_retry + RETRY_COOLDOWN_SECONDS - now,
        }

    window_started = _optional_number(order, "paymentSessionRetryWindowStartEpoch")
    retry_count = _optional_number(order, "paymentSessionRetryCount") or 0
    if window_started is None or now - window_started >= RETRY_WINDOW_SECONDS:
        window_started = now
        retry_count = 0
    if retry_count >= MAX_RETRIES_PER_WINDOW:
        return {
            "retryQueued": False,
            "retryState": "limited",
            "retryAfterSeconds": max(1, window_started + RETRY_WINDOW_SECONDS - now),
        }

    outbox_id = f"payment-session-retry-{order_id}-{uuid.uuid4().hex}"
    outbox_key = {"PK": f"ORG#{org_id}#OUTBOX#{outbox_id}", "SK": "META"}
    next_count = retry_count + 1
    client.transact_write_items(
        TransactItems=[
            {
                "ConditionCheck": {
                    "TableName": core_table_name,
                    "Key": _typed_key(event_deletion_state_key(_text(order, "eventId"))),
                    "ConditionExpression": "attribute_not_exists(PK)",
                }
            },
            {
                "Update": {
                    "TableName": core_table_name,
                    "Key": _typed_key(order_meta_key(org_id, order_id)),
                    "UpdateExpression": (
                        "SET paymentSessionStatus = :pendingSession, "
                        "paymentSessionAttemptId = :attemptId, "
                        "paymentSessionRetryAtEpoch = :now, "
                        "paymentSessionUpdatedAtEpoch = :now, "
                        "paymentSessionRetryWindowStartEpoch = :windowStarted, "
                        "paymentSessionRetryCount = :retryCount, "
                        "updatedAtEpoch = :now, version = version + :one "
                        "REMOVE paymentSessionFailureCode, paymentSessionFailedAtEpoch"
                    ),
                    "ConditionExpression": (
                        "#status = :awaiting AND #paymentStatus = :pending AND version = :version "
                        "AND attribute_not_exists(checkoutToken) "
                        "AND (attribute_not_exists(paymentSessionRetryAtEpoch) "
                        "OR paymentSessionRetryAtEpoch <= :eligibleAt) "
                        "AND (attribute_not_exists(paymentSessionStatus) "
                        "OR paymentSessionStatus IN (:pendingSession, :failedSession))"
                    ),
                    "ExpressionAttributeNames": {
                        "#status": "status",
                        "#paymentStatus": "paymentStatus",
                    },
                    "ExpressionAttributeValues": {
                        ":pendingSession": {"S": "pending"},
                        ":attemptId": {"S": outbox_id},
                        ":failedSession": {"S": "failed"},
                        ":awaiting": {"S": "awaiting_payment"},
                        ":pending": {"S": "pending"},
                        ":version": {"N": str(_number(order, "version"))},
                        ":eligibleAt": {"N": str(now - RETRY_COOLDOWN_SECONDS)},
                        ":now": {"N": str(now)},
                        ":windowStarted": {"N": str(window_started)},
                        ":retryCount": {"N": str(next_count)},
                        ":one": {"N": "1"},
                    },
                }
            },
            {
                "Put": {
                    "TableName": core_table_name,
                    "Item": {
                        **_typed_key(outbox_key),
                        "entityType": {"S": "JOB_INTENT"},
                        "schemaVersion": {"N": "1"},
                        "jobType": {"S": "CREATE_PAYMENT_SESSION"},
                        "aggregateType": {"S": "ORDER"},
                        "aggregateId": {"S": order_id},
                        "outboxId": {"S": outbox_id},
                        "orgId": {"S": org_id},
                        "eventId": {"S": _text(order, "eventId")},
                        "registrationId": {"S": canonical_id},
                        "ticketId": {"S": _text(order, "ticketId")},
                        "status": {"S": "pending"},
                        "attempts": {"N": "0"},
                        "availableAtEpoch": {"N": str(now)},
                        "createdAtEpoch": {"N": str(now)},
                        "G2PK": {"S": f"ORG#{org_id}#EVENT#{_text(order, 'eventId')}#JOBS"},
                        "G2SK": {"S": f"{now:013d}#{outbox_id}"},
                        "G3PK": {"S": _payment_work_partition(outbox_id, now)},
                        "G3SK": {"S": f"{now}#{outbox_id}"},
                    },
                    "ConditionExpression": "attribute_not_exists(PK)",
                }
            },
        ]
    )
    return {
        "retryQueued": True,
        "retryState": "queued",
        "retryAfterSeconds": RETRY_COOLDOWN_SECONDS,
        "registrationId": canonical_id,
    }


def recover_stale_payment_session(
    client: PaymentSessionClient,
    *,
    core_table_name: str,
    job: dict[str, Any],
    now_epoch: int | None = None,
) -> dict[str, Any]:
    """Reconstruct a bounded retry for a Core payment job older than the SLA.

    Stream delivery and SQS are at-least-once.  A stale job is therefore safe to
    replay using the same order idempotency key, while the Core order condition
    prevents a retry after a session has become ready or payment has captured.
    """

    if _optional_text(job, "jobType") != "CREATE_PAYMENT_SESSION":
        return {"retryQueued": False, "retryState": "ignored"}
    if event_deletion_blocks_work(client, core_table_name, _optional_text(job, "eventId")):
        return {"retryQueued": False, "retryState": "cancelled"}
    if _optional_text(job, "status") not in {"pending", "dispatched"}:
        return {"retryQueued": False, "retryState": "ignored"}
    created_at = _optional_number(job, "createdAtEpoch")
    now = int(time.time()) if now_epoch is None else now_epoch
    if created_at is None or now - created_at < STALE_SESSION_SECONDS:
        return {"retryQueued": False, "retryState": "fresh"}

    registration_id = _optional_text(job, "registrationId")
    if not registration_id:
        return {"retryQueued": False, "retryState": "invalid"}
    resolved = resolve_registration_lookup(client, core_table_name, registration_id)
    if resolved is None:
        return {"retryQueued": False, "retryState": "missing"}
    _, lookup = resolved
    owner_type = _optional_text(lookup, "ownerType")
    owner_id = _optional_text(lookup, "participantId")
    if owner_type not in {"account", "guest"} or not owner_id:
        return {"retryQueued": False, "retryState": "invalid"}
    try:
        return queue_payment_session_retry(
            client,
            core_table_name=core_table_name,
            registration_id=registration_id,
            owner_type=owner_type,
            owner_id=owner_id,
            now_epoch=now,
        )
    except Exception as error:
        if _is_conditional_failure(error):
            return {"retryQueued": False, "retryState": "raced"}
        raise


def queue_payment_reconciliation(
    client: PaymentSessionClient,
    *,
    core_table_name: str,
    registration_id: str,
    owner_type: str,
    owner_id: str,
    now_epoch: int | None = None,
) -> dict[str, Any]:
    """Queue a bounded provider-status lookup for an existing payment.

    This path never creates a registration or a checkout session. It only
    asks Payments to query the provider for the already-bound payment order.
    """

    resolved = resolve_registration_lookup(client, core_table_name, registration_id)
    if resolved is None:
        raise RegistrationUnavailable("registration is not available")
    canonical_id, lookup = resolved
    if _text(lookup, "ownerType") != owner_type or _text(lookup, "participantId") != owner_id:
        raise RegistrationUnavailable("registration is not available")
    org_id = _text(lookup, "orgId")
    order_id = _text(lookup, "orderId")
    registration = _get(client, core_table_name, registration_meta_key(org_id, canonical_id))
    order = _get(client, core_table_name, order_meta_key(org_id, order_id))
    if registration is None or order is None:
        raise RegistrationUnavailable("registration is not available")
    if event_deletion_blocks_work(client, core_table_name, _optional_text(order, "eventId")):
        return {"reconcileQueued": False, "reconcileState": "cancelled", "reconcileAfterSeconds": 0}

    if _optional_text(order, "paymentStatus") != "pending":
        return {"reconcileQueued": False, "reconcileState": "terminal", "reconcileAfterSeconds": 0}
    payment_id = _optional_text(order, "paymentId")
    provider_order_id = _optional_text(order, "providerOrderId")
    if not payment_id or not provider_order_id:
        return {"reconcileQueued": False, "reconcileState": "not_ready", "reconcileAfterSeconds": 0}
    if _optional_text(order, "status") != "awaiting_payment":
        return {"reconcileQueued": False, "reconcileState": "terminal", "reconcileAfterSeconds": 0}

    now = int(time.time()) if now_epoch is None else now_epoch
    last_request = _optional_number(order, "paymentReconciliationAtEpoch")
    if last_request is not None and now < last_request + RECONCILE_COOLDOWN_SECONDS:
        return {
            "reconcileQueued": False,
            "reconcileState": "cooldown",
            "reconcileAfterSeconds": last_request + RECONCILE_COOLDOWN_SECONDS - now,
        }
    window_started = _optional_number(order, "paymentReconciliationWindowStartEpoch")
    reconcile_count = _optional_number(order, "paymentReconciliationCount") or 0
    if window_started is None or now - window_started >= RECONCILE_WINDOW_SECONDS:
        window_started = now
        reconcile_count = 0
    if reconcile_count >= MAX_RECONCILES_PER_WINDOW:
        return {
            "reconcileQueued": False,
            "reconcileState": "limited",
            "reconcileAfterSeconds": max(1, window_started + RECONCILE_WINDOW_SECONDS - now),
        }

    outbox_id = f"payment-reconcile-{order_id}-{uuid.uuid4().hex}"
    outbox_key = {"PK": f"ORG#{org_id}#OUTBOX#{outbox_id}", "SK": "META"}
    next_count = reconcile_count + 1
    client.transact_write_items(
        TransactItems=[
            {
                "ConditionCheck": {
                    "TableName": core_table_name,
                    "Key": _typed_key(event_deletion_state_key(_text(order, "eventId"))),
                    "ConditionExpression": "attribute_not_exists(PK)",
                }
            },
            {
                "Update": {
                    "TableName": core_table_name,
                    "Key": _typed_key(order_meta_key(org_id, order_id)),
                    "UpdateExpression": (
                        "SET paymentReconciliationAtEpoch = :now, "
                        "paymentReconciliationWindowStartEpoch = :windowStarted, "
                        "paymentReconciliationCount = :count, "
                        "updatedAtEpoch = :now, version = version + :one"
                    ),
                    "ConditionExpression": (
                        "#status = :awaiting AND #paymentStatus = :pending AND version = :version "
                        "AND paymentId = :paymentId AND providerOrderId = :providerOrderId "
                        "AND (attribute_not_exists(paymentReconciliationAtEpoch) "
                        "OR paymentReconciliationAtEpoch <= :eligibleAt)"
                    ),
                    "ExpressionAttributeNames": {"#status": "status", "#paymentStatus": "paymentStatus"},
                    "ExpressionAttributeValues": {
                        ":awaiting": {"S": "awaiting_payment"},
                        ":pending": {"S": "pending"},
                        ":version": {"N": str(_number(order, "version"))},
                        ":paymentId": {"S": payment_id},
                        ":providerOrderId": {"S": provider_order_id},
                        ":eligibleAt": {"N": str(now - RECONCILE_COOLDOWN_SECONDS)},
                        ":now": {"N": str(now)},
                        ":windowStarted": {"N": str(window_started)},
                        ":count": {"N": str(next_count)},
                        ":one": {"N": "1"},
                    },
                }
            },
            {
                "Put": {
                    "TableName": core_table_name,
                    "Item": {
                        **_typed_key(outbox_key),
                        "entityType": {"S": "JOB_INTENT"},
                        "schemaVersion": {"N": "1"},
                        "jobType": {"S": "RECONCILE_PAYMENT_STATUS"},
                        "aggregateType": {"S": "ORDER"},
                        "aggregateId": {"S": order_id},
                        "outboxId": {"S": outbox_id},
                        "orgId": {"S": org_id},
                        "registrationId": {"S": canonical_id},
                        "paymentId": {"S": payment_id},
                        "providerOrderId": {"S": provider_order_id},
                        "amountPaise": {"N": str(_number(order, "participantPayablePaise"))},
                        "currency": {"S": _text(order, "currency")},
                        "status": {"S": "pending"},
                        "attempts": {"N": "0"},
                        "availableAtEpoch": {"N": str(now)},
                        "createdAtEpoch": {"N": str(now)},
                        "G2PK": {"S": f"ORG#{org_id}#EVENT#{_text(order, 'eventId')}#JOBS"},
                        "G2SK": {"S": f"{now:013d}#{outbox_id}"},
                        "G3PK": {"S": _payment_work_partition(outbox_id, now)},
                        "G3SK": {"S": f"{now}#{outbox_id}"},
                    },
                    "ConditionExpression": "attribute_not_exists(PK)",
                }
            },
        ]
    )
    return {
        "reconcileQueued": True,
        "reconcileState": "queued",
        "reconcileAfterSeconds": RECONCILE_COOLDOWN_SECONDS,
        "registrationId": canonical_id,
    }


def _payment_work_partition(outbox_id: str, now_epoch: int) -> str:
    # Keep this aligned with registration_transaction.py.  It is a stream
    # routing/index value, not payment data and is never used to set the amount.
    import hashlib

    bucket = now_epoch // 60
    shard = int(hashlib.sha256(outbox_id.encode("utf-8")).hexdigest()[:2], 16) % 16
    return f"WORK#PAYMENT#{bucket}#{shard:02d}"


def _get(client: PaymentSessionClient, table_name: str, key: dict[str, str]) -> dict[str, Any] | None:
    response = client.get_item(TableName=table_name, Key=_typed_key(key), ConsistentRead=True)
    item = response.get("Item") if isinstance(response, dict) else None
    return item if isinstance(item, dict) else None


def _is_conditional_failure(error: Exception) -> bool:
    response = getattr(error, "response", None)
    return isinstance(response, dict) and response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"


def _typed_key(key: dict[str, str]) -> dict[str, dict[str, str]]:
    return {name: {"S": value} for name, value in key.items()}


def _text(item: dict[str, Any], name: str) -> str:
    value = _optional_text(item, name)
    if value is None:
        raise RegistrationUnavailable("registration record is incomplete")
    return value


def _optional_text(item: dict[str, Any], name: str) -> str | None:
    value = item.get(name)
    return value.get("S") if isinstance(value, dict) and isinstance(value.get("S"), str) and value["S"] else None


def _number(item: dict[str, Any], name: str) -> int:
    value = _optional_number(item, name)
    if value is None:
        raise RegistrationUnavailable("registration record is incomplete")
    return value


def _optional_number(item: dict[str, Any], name: str) -> int | None:
    value = item.get(name)
    if value is None:
        return None
    try:
        return int(value["N"])
    except (KeyError, TypeError, ValueError) as error:
        raise RegistrationUnavailable("registration record is incomplete") from error
