"""Atomic organizer lifecycle actions for the V1-compatible registration desk."""

from __future__ import annotations

import time
import uuid
from typing import Any

from backend.domain.errors import RegistrationUnavailable
from backend.integration.notification_intent import build_notification_intent, ticket_url
from backend.persistence.cancellation_service import (
    CancellationResult,
    cancel_registration,
    canonical_cancellation_digest,
)
from backend.persistence.keys import (
    event_inventory_key,
    event_lookup_key,
    event_meta_key,
    order_meta_key,
    registration_lookup_key,
    registration_meta_key,
    ticket_inventory_key,
)
from backend.persistence.registration_service import _get, _replace_table_name


def decide_registration(
    client: Any,
    *,
    core_table_name: str,
    event_id: str,
    registration_id: str,
    decision: str,
    reason: str | None,
    actor_id: str,
    now_epoch: int | None = None,
) -> dict[str, Any]:
    """Approve a free/approval entry or reject a pending entry atomically.

    Paid entries are confirmed only by the signed payment consumer. The
    organizer screen therefore receives an explicit conflict instead of being
    allowed to manufacture a captured payment.
    """

    if decision not in {"approve", "reject"}:
        raise ValueError("decision is not supported")
    now = int(time.time()) if now_epoch is None else now_epoch
    lookup = _get(client, core_table_name, registration_lookup_key(registration_id))
    if lookup is None or _text(lookup, "eventId") != event_id:
        raise RegistrationUnavailable("registration is not available")
    org_id = _text(lookup, "orgId")
    registration = _get(client, core_table_name, registration_meta_key(org_id, registration_id))
    order_id = _text(lookup, "orderId")
    order = _get(client, core_table_name, order_meta_key(org_id, order_id))
    if registration is None or order is None:
        raise RegistrationUnavailable("registration is not available")
    current_status = _text(registration, "status")
    if current_status not in {"pending_payment", "pending_approval", "awaiting_payment"}:
        raise RegistrationUnavailable("registration is not awaiting an organizer decision")
    if _text(order, "eventId") != event_id or _text(order, "registrationId") != registration_id:
        raise RegistrationUnavailable("registration and order are not bound")
    payment_status = _text(order, "paymentStatus")
    if decision == "approve" and payment_status not in {"free"}:
        raise RegistrationUnavailable("paid registrations require verified payment confirmation")
    event = _get(client, core_table_name, event_meta_key(org_id, event_id))
    event_inventory = _get(client, core_table_name, event_inventory_key(org_id, event_id))
    ticket_id = _text(registration, "ticketId")
    ticket_inventory = _get(client, core_table_name, ticket_inventory_key(org_id, event_id, ticket_id))
    if not event or not event_inventory or not ticket_inventory:
        raise RegistrationUnavailable("registration inventory is not available")
    participant = _get(client, core_table_name, registration_meta_key(org_id, registration_id) | {"SK": "PERSON#PRIMARY"}) or {}
    participant_count = _number(registration, "participantCount", 1)
    inventory_field = "held"
    if decision == "approve":
        inventory_update = (
            "SET #held = #held - :participants, #confirmed = #confirmed + :participants, #version = #version + :one"
        )
        ticket_update = "SET #held = #held - :one, #confirmed = #confirmed + :one, #version = #version + :one"
        next_registration_status = "confirmed"
        next_order_status = "confirmed"
        next_payment_status = "free"
    else:
        inventory_update = "SET #held = #held - :participants, #available = #available + :participants, #version = #version + :one"
        ticket_update = "SET #held = #held - :one, #available = #available + :one, #version = #version + :one"
        next_registration_status = "rejected"
        next_order_status = "rejected"
        next_payment_status = payment_status
    reason_text = (reason or ("Approved by organizer" if decision == "approve" else "Rejected by organizer")).strip()[:1000]
    common = {
        ":one": {"N": "1"},
        ":pending": {"S": current_status},
        ":awaiting": {"S": "awaiting_payment"},
        ":nextRegistration": {"S": next_registration_status},
        ":nextOrder": {"S": next_order_status},
        ":nextPayment": {"S": next_payment_status},
        ":reason": {"S": reason_text},
        ":actor": {"S": actor_id},
        ":now": {"N": str(now)},
    }
    actions: list[dict[str, Any]] = [
        {"ConditionCheck": {"TableName": core_table_name, "Key": _typed_key(event_meta_key(org_id, event_id)), "ConditionExpression": "#version = :eventVersion", "ExpressionAttributeNames": {"#version": "version"}, "ExpressionAttributeValues": {":eventVersion": {"N": str(_number(event, "version"))}}}},
        {"Update": {"TableName": core_table_name, "Key": _typed_key(event_inventory_key(org_id, event_id)), "UpdateExpression": inventory_update, "ConditionExpression": "#version = :eventInventoryVersion AND #held >= :participants", "ExpressionAttributeNames": {"#held": "held", "#available": "available", "#confirmed": "confirmed", "#version": "version"}, "ExpressionAttributeValues": {":eventInventoryVersion": {"N": str(_number(event_inventory, "version"))}, ":participants": {"N": str(participant_count)}, ":one": {"N": "1"}}}},
        {"Update": {"TableName": core_table_name, "Key": _typed_key(ticket_inventory_key(org_id, event_id, ticket_id)), "UpdateExpression": ticket_update, "ConditionExpression": "#version = :ticketInventoryVersion AND #held >= :one", "ExpressionAttributeNames": {"#held": "held", "#available": "available", "#confirmed": "confirmed", "#version": "version"}, "ExpressionAttributeValues": {":ticketInventoryVersion": {"N": str(_number(ticket_inventory, "version"))}, ":one": {"N": "1"}}}},
        {"Update": {"TableName": core_table_name, "Key": _typed_key(registration_meta_key(org_id, registration_id)), "UpdateExpression": "SET #status = :nextRegistration, paymentStatus = :nextPayment, decisionReason = :reason, reviewedBy = :actor, reviewedAtEpoch = :now, #version = #version + :one", "ConditionExpression": "#version = :registrationVersion AND (#status = :pending OR #status = :awaiting)", "ExpressionAttributeNames": {"#status": "status", "#version": "version"}, "ExpressionAttributeValues": {**common, ":registrationVersion": {"N": str(_number(registration, "version"))}}}},
        {"Update": {"TableName": core_table_name, "Key": _typed_key(order_meta_key(org_id, order_id)), "UpdateExpression": "SET #status = :nextOrder, paymentStatus = :nextPayment, decisionReason = :reason, reviewedBy = :actor, reviewedAtEpoch = :now, #version = #version + :one", "ConditionExpression": "#version = :orderVersion AND #status = :awaiting", "ExpressionAttributeNames": {"#status": "status", "#version": "version"}, "ExpressionAttributeValues": {**common, ":orderVersion": {"N": str(_number(order, "version"))}}}},
    ]
    if decision == "approve":
        intent = build_notification_intent(
            org_id=org_id,
            event_id=event_id,
            registration_id=registration_id,
            order_id=order_id,
            outbox_id=uuid.uuid4().hex,
            recipient_ref=_optional_text(registration, "participantId") or registration_id,
            email=_optional_text(participant, "email") or "",
            phone=_optional_text(participant, "phone"),
            template_id="registration.confirmed",
            variables={"event_name": _text(order, "eventName"), "participant_name": _optional_text(participant, "fullName") or "Participant", "order_id": order_id, "ticket_url": ticket_url(registration_id)},
            dedupe_key=f"organizer-approval-{registration_id}",
            now_epoch=now,
        )
        actions.append(_replace_table_name((intent,), core_table_name)[0])
    client.transact_write_items(TransactItems=actions)
    result = _registration_response(registration, order, next_registration_status, next_payment_status)
    result["decisionReason"] = reason_text
    return result


def cancel_registration_as_organizer(
    client: Any,
    *,
    core_table_name: str,
    event_id: str,
    registration_id: str,
    actor_id: str,
    reason: str,
    now_epoch: int | None = None,
) -> CancellationResult:
    return cancel_registration(
        client,
        core_table_name=core_table_name,
        event_id=event_id,
        registration_id=registration_id,
        caller_id=actor_id,
        allow_organizer=True,
        idempotency_key=f"organizer-cancel-{registration_id}-{uuid.uuid5(uuid.NAMESPACE_URL, reason).hex[:16]}",
        payload_digest=canonical_cancellation_digest(event_id=event_id, registration_id=registration_id, reason=reason),
        reason=reason,
        now_epoch=now_epoch,
    )


def transfer_registration(
    client: Any,
    *,
    core_table_name: str,
    event_id: str,
    registration_id: str,
    target_ticket_id: str,
    actor_id: str,
    reason: str | None,
    now_epoch: int | None = None,
) -> dict[str, Any]:
    """Move one held/confirmed seat between tickets in the same event.

    The order price is intentionally preserved as a frozen pricing snapshot;
    the response flags a warning when the target ticket has a different list
    price. This matches V1's operational transfer behavior without rewriting a
    paid financial record.
    """

    now = int(time.time()) if now_epoch is None else now_epoch
    lookup = _get(client, core_table_name, registration_lookup_key(registration_id))
    if lookup is None or _text(lookup, "eventId") != event_id:
        raise RegistrationUnavailable("registration is not available")
    org_id = _text(lookup, "orgId")
    registration = _get(client, core_table_name, registration_meta_key(org_id, registration_id))
    order_id = _text(lookup, "orderId")
    order = _get(client, core_table_name, order_meta_key(org_id, order_id))
    old_ticket_id = _text(registration or {}, "ticketId")
    if registration is None or order is None or old_ticket_id == target_ticket_id:
        raise RegistrationUnavailable("target ticket is not available")
    if _text(registration, "eventId") != event_id:
        raise RegistrationUnavailable("registration does not belong to this event")
    status = _text(registration, "status")
    if status not in {"pending_payment", "confirmed"}:
        raise RegistrationUnavailable("registration cannot be transferred in its current state")
    event = _get(client, core_table_name, event_meta_key(org_id, event_id))
    old_inventory = _get(client, core_table_name, ticket_inventory_key(org_id, event_id, old_ticket_id))
    target_inventory = _get(client, core_table_name, ticket_inventory_key(org_id, event_id, target_ticket_id))
    target_ticket = _get(client, core_table_name, {"PK": f"ORG#{org_id}#EVENT#{event_id}", "SK": f"TICKET#{target_ticket_id}"})
    if not event or not old_inventory or not target_inventory or not target_ticket:
        raise RegistrationUnavailable("target ticket is not available")
    if _optional_text(target_ticket, "status") != "active":
        raise RegistrationUnavailable("target ticket is not active")
    held_or_confirmed = "held" if status == "pending_payment" else "confirmed"
    target_bucket = "held" if status == "pending_payment" else "confirmed"
    target_available = _number(target_inventory, "available", 0)
    target_has_capacity = target_available > 0
    old_update = f"SET #{held_or_confirmed} = #{held_or_confirmed} - :one, #available = #available + :one, #version = #version + :one"
    target_update = (
        f"SET #{target_bucket} = #{target_bucket} + :one, #available = #available - :one, #version = #version + :one"
        if target_has_capacity
        else f"SET #{target_bucket} = #{target_bucket} + :one, #version = #version + :one"
    )
    reason_text = (reason or "Category transfer by organizer").strip()[:1000]
    actions: list[dict[str, Any]] = [
        {"ConditionCheck": {"TableName": core_table_name, "Key": _typed_key(event_meta_key(org_id, event_id)), "ConditionExpression": "#version = :eventVersion", "ExpressionAttributeNames": {"#version": "version"}, "ExpressionAttributeValues": {":eventVersion": {"N": str(_number(event, "version"))}}}},
        {"Update": {"TableName": core_table_name, "Key": _typed_key(ticket_inventory_key(org_id, event_id, old_ticket_id)), "UpdateExpression": old_update, "ConditionExpression": "#version = :oldVersion AND #oldBucket >= :one", "ExpressionAttributeNames": {f"#{held_or_confirmed}": held_or_confirmed, "#oldBucket": held_or_confirmed, "#available": "available", "#version": "version"}, "ExpressionAttributeValues": {":oldVersion": {"N": str(_number(old_inventory, "version"))}, ":one": {"N": "1"}}}},
        {"Update": {"TableName": core_table_name, "Key": _typed_key(ticket_inventory_key(org_id, event_id, target_ticket_id)), "UpdateExpression": target_update, "ConditionExpression": "#version = :targetVersion AND (attribute_not_exists(#available) OR #available >= :one)" if target_has_capacity else "#version = :targetVersion", "ExpressionAttributeNames": {f"#{target_bucket}": target_bucket, "#available": "available", "#version": "version"}, "ExpressionAttributeValues": {":targetVersion": {"N": str(_number(target_inventory, "version"))}, ":one": {"N": "1"}}}},
        {"Update": {"TableName": core_table_name, "Key": _typed_key(registration_meta_key(org_id, registration_id)), "UpdateExpression": "SET ticketId = :targetTicket, transferReason = :reason, transferredBy = :actor, transferredAtEpoch = :now, #version = #version + :one", "ConditionExpression": "#version = :registrationVersion AND #status = :status", "ExpressionAttributeNames": {"#version": "version", "#status": "status"}, "ExpressionAttributeValues": {":registrationVersion": {"N": str(_number(registration, "version"))}, ":status": {"S": status}, ":targetTicket": {"S": target_ticket_id}, ":reason": {"S": reason_text}, ":actor": {"S": actor_id}, ":now": {"N": str(now)}, ":one": {"N": "1"}}}},
        {"Update": {"TableName": core_table_name, "Key": _typed_key(order_meta_key(org_id, order_id)), "UpdateExpression": "SET ticketId = :targetTicket, transferReason = :reason, transferredBy = :actor, transferredAtEpoch = :now, #version = #version + :one", "ConditionExpression": "#version = :orderVersion AND registrationId = :registrationId", "ExpressionAttributeValues": {":orderVersion": {"N": str(_number(order, "version"))}, ":registrationId": {"S": registration_id}, ":targetTicket": {"S": target_ticket_id}, ":reason": {"S": reason_text}, ":actor": {"S": actor_id}, ":now": {"N": str(now)}, ":one": {"N": "1"}}}},
    ]
    client.transact_write_items(TransactItems=actions)
    result = _registration_response(registration, order, status, _text(order, "paymentStatus"))
    result["ticketId"] = target_ticket_id
    result["transferWarning"] = None if target_has_capacity else "Target category was at or over capacity at the time of transfer."
    return result


def _registration_response(registration: dict[str, Any], order: dict[str, Any], status: str, payment_status: str) -> dict[str, Any]:
    return {"id": _text(registration, "registrationId"), "registrationReference": _text(registration, "registrationId"), "status": status, "paymentStatus": payment_status, "amountPaise": _number(order, "participantPayablePaise", 0), "event": {"id": _text(registration, "eventId"), "name": _text(order, "eventName")}}


def _typed_key(key: dict[str, str]) -> dict[str, dict[str, str]]:
    return {name: {"S": value} for name, value in key.items()}


def _text(item: dict[str, Any], name: str) -> str:
    value = item.get(name)
    if not isinstance(value, dict) or not isinstance(value.get("S"), str) or not value["S"]:
        raise RegistrationUnavailable(f"record is missing {name}")
    return value["S"]


def _optional_text(item: dict[str, Any], name: str) -> str | None:
    value = item.get(name)
    return value.get("S") if isinstance(value, dict) and isinstance(value.get("S"), str) and value["S"] else None


def _number(item: dict[str, Any], name: str, default: int | None = None) -> int:
    value = item.get(name)
    if value is None and default is not None:
        return default
    try:
        return int(value["N"])
    except (KeyError, TypeError, ValueError) as error:
        raise RegistrationUnavailable(f"record is missing {name}") from error
