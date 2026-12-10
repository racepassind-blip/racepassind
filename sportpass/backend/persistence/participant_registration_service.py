"""Participant-owned registration history reads.

The account dashboard is intentionally built from the registration records
owned by the authenticated Cognito subject.  It never accepts an organization
or participant identifier from the browser and it never scans the core table.
"""

from __future__ import annotations

import json
import time
from typing import Any, Protocol

from backend.domain.errors import RegistrationUnavailable

from .keys import event_meta_key, order_meta_key, registration_meta_key, ticket_meta_key
from .event_operations_service import load_operation_snapshot
from backend.reference_ids import display_registration_reference


class ParticipantRegistrationClient(Protocol):
    def query(self, **kwargs: Any) -> dict[str, Any]: ...

    def get_item(self, **kwargs: Any) -> dict[str, Any]: ...


def list_participant_registrations(
    client: ParticipantRegistrationClient,
    *,
    core_table_name: str,
    participant_id: str,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Return the authenticated participant's registrations, newest first."""

    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    response = client.query(
        TableName=core_table_name,
        IndexName="OwnerIndex",
        KeyConditionExpression="#g1pk = :g1pk AND begins_with(#g1sk, :prefix)",
        ExpressionAttributeNames={"#g1pk": "G1PK", "#g1sk": "G1SK"},
        ExpressionAttributeValues={
            ":g1pk": {"S": f"USER#{participant_id}"},
            ":prefix": {"S": "REG#"},
        },
        ScanIndexForward=False,
        Limit=limit,
    )
    items = response.get("Items") if isinstance(response, dict) else None
    if not isinstance(items, list):
        return []

    registrations: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        registrations.append(_registration_view(client, core_table_name, participant_id, item))
    return registrations


def _registration_view(
    client: ParticipantRegistrationClient,
    table_name: str,
    participant_id: str,
    registration: dict[str, Any],
) -> dict[str, Any]:
    event_id = _text(registration, "eventId")
    ticket_id = _text(registration, "ticketId")
    order_id = _text(registration, "orderId")
    organization_id = _text(registration, "orgId")
    if _text(registration, "participantId") != participant_id:
        raise RegistrationUnavailable("registration ownership is invalid")

    event = _get(client, table_name, event_meta_key(organization_id, event_id))
    ticket = _get(client, table_name, ticket_meta_key(organization_id, event_id, ticket_id))
    order = _get(client, table_name, order_meta_key(organization_id, order_id))
    registration_id = _text(registration, "registrationId")
    registration_reference = _optional_text(registration, "registrationReference") or display_registration_reference(registration_id)
    participant_count = _number_optional(registration, "participantCount", 1) or 1
    participant_rows = []
    for index in range(min(participant_count, 10)):
        suffix = "PRIMARY" if index == 0 else str(index + 1)
        participant = _get(client, table_name, registration_meta_key(organization_id, registration_id) | {"SK": f"PERSON#{suffix}"})
        if participant is not None:
            participant_rows.append(participant)
    participant = participant_rows[0] if participant_rows else None
    if event is None or ticket is None or order is None or participant is None:
        raise RegistrationUnavailable("registration is incomplete")

    status = _text(registration, "status")
    payment_status = _text(order, "paymentStatus")
    check_in_status = _optional_text(registration, "checkInStatus") or "not_checked_in"
    checked_in_at = _number_optional(registration, "checkInAtEpoch", None)
    compatibility = _compatibility(event)
    normalized_allocations = None
    if (_number_optional(event, "operationsStorageVersion", 1) or 1) >= 2:
        normalized_allocations, _, _ = load_operation_snapshot(
            client,
            table_name=table_name,
            organization_id=organization_id,
            event_id=event_id,
            kind="allocations",
            default={"items": {}, "plan": None},
        )
    allocation_number, race_result = _published_event_details(
        compatibility,
        ticket_id,
        registration_id,
        allocations=normalized_allocations,
    )
    refund_id = _optional_text(order, "refundId")
    refund_status = _optional_text(order, "refundStatus")
    refund_amount = _number_optional(order, "refundAmountPaise", 0) or 0
    refund = None
    if refund_id or refund_status:
        refund = {
            "id": refund_id or f"refund-{order_id}",
            "status": _refund_status(refund_status),
            "requestedRefundAmount": refund_amount,
            "approvedRefundAmount": refund_amount if refund_status in {"approved", "pending", "confirmed"} else None,
            "refundUtr": _optional_text(order, "refundUtr"),
            "organizerComments": _optional_text(order, "refundComments"),
            "refundedAt": _iso_timestamp(_number_optional(order, "refundedAtEpoch", None)),
            "confirmedAt": _iso_timestamp(_number_optional(order, "refundConfirmedAtEpoch", None)),
        }
    cutoff = _number_optional(order, "refundCutoffAtEpoch", None)
    refund_eligible = (
        status == "confirmed"
        and payment_status == "captured"
        and _bool(order, "refundPolicyEnabled", False)
        and (cutoff is None or int(time.time()) < cutoff)
        and check_in_status not in {"checked_in", "completed"}
        and refund is None
    )
    return {
        "id": _text(registration, "registrationId"),
        "registrationReference": registration_reference,
        "event": {
            "id": event_id,
            "name": _text(event, "name"),
            "date": _iso_date(_number(event, "startsAtEpoch")),
            "location": "India",
            "whatsappGroupUrl": None,
        },
        "participantName": _optional_text(participant, "fullName") or "Participant",
        "participants": [
            {
                "index": _number_optional(member, "participantIndex", index) or index,
                "participant": {
                    "name": _optional_text(member, "fullName") or "Participant",
                    "email": _optional_text(member, "email"),
                    "phone": _optional_text(member, "phone"),
                },
            }
            for index, member in enumerate(participant_rows)
        ],
        "participantCount": participant_count,
        "ticketType": {"name": _text(ticket, "name"), "category": None},
        "amountPaise": _number_optional(registration, "participantPayablePaise", _number(order, "participantPayablePaise")),
        "currency": _text(order, "currency"),
        "status": "awaiting_payment" if status == "pending_payment" else status,
        "checkInStatus": "checked_in" if check_in_status == "checked_in" else "not_checked_in",
        "checkedInAt": _iso_timestamp(checked_in_at),
        "paymentStatus": payment_status,
        "allocationNumber": allocation_number,
        "raceResult": race_result,
        # Ticket QR material is deliberately not embedded in a list response.
        # The participant-owned ticket endpoint issues short-lived access only
        # when the user explicitly opens/downloads a ticket.
        "ticket": None,
        "refund": refund,
        "refundEligible": refund_eligible,
        "refundIneligibleReason": None if refund_eligible else ("A refund request is already in progress." if refund else "This registration is not currently eligible for a refund."),
    }


def _compatibility(item: dict[str, Any]) -> dict[str, Any]:
    raw = item.get("compatibilityJson")
    if not isinstance(raw, dict) or not isinstance(raw.get("S"), str):
        return {}
    try:
        parsed = json.loads(raw["S"])
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _published_event_details(
    compatibility: dict[str, Any],
    ticket_id: str,
    registration_id: str,
    *,
    allocations: dict[str, Any] | None = None,
) -> tuple[int | None, dict[str, Any] | None]:
    if not isinstance(allocations, dict):
        legacy_allocations = compatibility.get("allocations")
        allocations = legacy_allocations if isinstance(legacy_allocations, dict) else {}
    allocation_items = allocations.get("items") if isinstance(allocations.get("items"), dict) else {}
    allocation = allocation_items.get(registration_id) if isinstance(allocation_items.get(registration_id), dict) else None
    allocation_number = allocation.get("allocationNumber") if allocation and allocation.get("status") == "published" and isinstance(allocation.get("allocationNumber"), int) else None

    categories = compatibility.get("categories") if isinstance(compatibility.get("categories"), list) else []
    category_id: str | None = None
    for index, category in enumerate(categories):
        if not isinstance(category, dict):
            continue
        resolved_category_id = category.get("id") if isinstance(category.get("id"), str) else f"category-{index}"
        tickets = category.get("tickets") if isinstance(category.get("tickets"), list) else []
        if any(
            isinstance(ticket, dict)
            and (ticket.get("id") == ticket_id or (index == 0 and ticket_index == 0 and not ticket.get("id") and ticket_id))
            for ticket_index, ticket in enumerate(tickets)
        ):
            category_id = resolved_category_id
            break
        if index == 0 and not tickets:
            category_id = resolved_category_id
    race_state = compatibility.get("raceResults") if isinstance(compatibility.get("raceResults"), dict) else {}
    entries = race_state.get("entries") if isinstance(race_state.get("entries"), list) else []
    published_categories = race_state.get("publishedCategories") if isinstance(race_state.get("publishedCategories"), list) else []
    published_key = category_id or "__none__"
    if published_key not in published_categories:
        return allocation_number, None
    result = next((item for item in entries if isinstance(item, dict) and item.get("registrationId") == registration_id), None)
    if not result:
        return allocation_number, None
    group = [item for item in entries if isinstance(item, dict) and (item.get("categoryId") or "__none__") == published_key and item.get("resultStatus") == "Finished" and _seconds(item.get("finishTimeHhmmss")) is not None]
    group.sort(key=lambda item: _seconds(item.get("finishTimeHhmmss")) or 0)
    rank = next((position for position, item in enumerate(group, start=1) if item.get("registrationId") == registration_id), None)
    return allocation_number, {
        "status": result.get("resultStatus"),
        "rank": rank,
        "finishTime": result.get("finishTimeHhmmss"),
    }


def _seconds(value: Any) -> int | None:
    if not isinstance(value, str) or len(value) != 8:
        return None
    parts = value.split(":")
    if len(parts) != 3:
        return None
    try:
        hours, minutes, seconds = (int(part) for part in parts)
    except ValueError:
        return None
    if not 0 <= hours < 100 or not 0 <= minutes < 60 or not 0 <= seconds < 60:
        return None
    return hours * 3600 + minutes * 60 + seconds


def _get(client: ParticipantRegistrationClient, table_name: str, key: dict[str, str]) -> dict[str, Any] | None:
    response = client.get_item(
        TableName=table_name,
        Key={name: {"S": value} for name, value in key.items()},
        ConsistentRead=True,
    )
    item = response.get("Item") if isinstance(response, dict) else None
    return item if isinstance(item, dict) else None


def _text(item: dict[str, Any], name: str) -> str:
    value = _optional_text(item, name)
    if value is None:
        raise RegistrationUnavailable(f"registration record is missing {name}")
    return value


def _optional_text(item: dict[str, Any], name: str) -> str | None:
    value = item.get(name)
    return value.get("S") if isinstance(value, dict) and isinstance(value.get("S"), str) and value["S"] else None


def _bool(item: dict[str, Any], name: str, default: bool) -> bool:
    value = item.get(name)
    return bool(value.get("BOOL", default)) if isinstance(value, dict) else default


def _refund_status(value: str | None) -> str:
    return {
        "requested": "REQUESTED",
        "pending": "PROCESSING",
        "confirmed": "REFUNDED",
        "approved": "APPROVED",
        "rejected": "REJECTED",
        "cancelled": "CANCELLED",
        "failed": "FAILED",
        "needs_review": "NEEDS_REVIEW",
    }.get(value or "requested", "REQUESTED")


def _number(item: dict[str, Any], name: str) -> int:
    value = item.get(name)
    try:
        return int(value["N"])
    except (KeyError, TypeError, ValueError) as error:
        raise RegistrationUnavailable(f"registration record is missing {name}") from error


def _number_optional(item: dict[str, Any], name: str, default: int | None) -> int | None:
    if name not in item:
        return default
    return _number(item, name)


def _iso_date(epoch: int) -> str:
    from datetime import datetime, timezone

    return datetime.fromtimestamp(epoch, tz=timezone.utc).date().isoformat()


def _iso_timestamp(epoch: int | None) -> str | None:
    if epoch is None:
        return None
    from datetime import datetime, timezone

    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat()
