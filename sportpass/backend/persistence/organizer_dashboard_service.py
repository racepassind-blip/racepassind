"""Compatibility projection for the V1 organizer event dashboard.

The V1 organizer console expects one denormalized dashboard document.  V2
keeps the source of truth normalized across the event, inventory, order,
registration, and participant records, so this module composes that document
from authorized event-scoped reads without introducing a second data model.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from backend.domain.errors import EventUnavailable, RegistrationUnavailable

from .event_service import list_organization_events
from .keys import event_lookup_key, order_meta_key
from backend.reference_ids import display_registration_reference
from .registration_roster_service import list_event_registrations


class OrganizerDashboardClient(Protocol):
    def get_item(self, **kwargs: Any) -> dict[str, Any]: ...

    def query(self, **kwargs: Any) -> dict[str, Any]: ...

    def batch_get_item(self, **kwargs: Any) -> dict[str, Any]: ...


def get_organizer_event_dashboard(
    client: OrganizerDashboardClient,
    *,
    core_table_name: str,
    organization_id: str,
    event_id: str,
) -> dict[str, Any]:
    """Build the V1-shaped event dashboard from the V2 canonical records."""

    lookup = _get(client, core_table_name, event_lookup_key(event_id))
    if lookup is None or _text(lookup, "organizationId") != organization_id:
        raise EventUnavailable("event is not available")

    summaries = list_organization_events(
        client,
        core_table_name=core_table_name,
        organization_id=organization_id,
    )
    event = next((item for item in summaries if item.get("eventId") == event_id), None)
    if event is None:
        raise EventUnavailable("event is not available")

    rows = _all_registrations(
        client,
        core_table_name=core_table_name,
        organization_id=organization_id,
        event_id=event_id,
    )
    amounts = _order_amounts(client, core_table_name, organization_id, rows)
    ticket = event.get("ticket") if isinstance(event.get("ticket"), dict) else {}
    inventory_view = event.get("inventory") if isinstance(event.get("inventory"), dict) else {}
    ticket_id = _string(ticket.get("ticketId"), f"ticket-{event_id}")
    ticket_name = _string(ticket.get("name"), "General admission")
    price_paise = _integer(ticket.get("pricePaise"), 0)
    capacity = _integer(inventory_view.get("capacity"), 0)
    sold = _integer(inventory_view.get("confirmed"), 0)
    reserved = _integer(inventory_view.get("held"), 0)
    confirmed_rows = [row for row in rows if row.get("status") in {"confirmed", "checked_in"}]
    checked_in_rows = [row for row in rows if row.get("checkInStatus") == "checked_in"]
    pending_rows = [row for row in rows if row.get("status") in {"pending", "pending_payment", "awaiting_payment"}]
    rejected_rows = [row for row in rows if row.get("status") == "rejected"]
    expired_rows = [row for row in rows if row.get("status") == "expired"]
    approved_amount = sum(
        amounts.get(row.get("orderId", ""), 0)
        for row in rows
        if row.get("paymentStatus") in {"free", "captured", "approved"}
    )
    payment_pending = sum(1 for row in rows if row.get("paymentStatus") in {"pending", "pending_payment"})
    payment_free = sum(1 for row in rows if row.get("paymentStatus") == "free")
    payment_approved = sum(1 for row in rows if row.get("paymentStatus") in {"captured", "approved"})
    today = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    today_signups = sum(1 for row in rows if _local_date(row.get("createdAtEpoch")) == today)
    confirmed_quantity = len(confirmed_rows)
    checked_in_quantity = len(checked_in_rows)
    payment_attempts = payment_pending + payment_free + payment_approved
    payment_success_rate = round((payment_free + payment_approved) * 100 / payment_attempts) if payment_attempts else 0
    check_in_rate = round(checked_in_quantity * 100 / confirmed_quantity) if confirmed_quantity else 0

    category_id = f"category-{event_id}"
    category = {
        "categoryId": category_id,
        "categoryName": ticket_name,
        "distance": None,
        "capacity": capacity,
        "registrationCount": len(rows),
        "totalQuantity": len(rows),
        "confirmedQuantity": confirmed_quantity,
        "pendingQuantity": len(pending_rows),
        "checkedInQuantity": checked_in_quantity,
    }
    ticket_summary = {
        "ticketId": ticket_id,
        "categoryId": category_id,
        "categoryName": ticket_name,
        "ticketName": ticket_name,
        "pricePaise": price_paise,
        "quantityTotal": capacity,
        "quantitySold": sold,
        "quantityReserved": reserved,
        "available": max(0, capacity - sold - reserved),
        "confirmedQuantity": confirmed_quantity,
        "pendingQuantity": len(pending_rows),
        "checkedInQuantity": checked_in_quantity,
    }
    visibility = {
        "plan": None,
        "upgradePlan": None,
        "planLimit": None,
        "effectiveLimit": None,
        "totalConfirmedQuantity": confirmed_quantity,
        "visibleConfirmedQuantity": confirmed_quantity,
        "lockedConfirmedQuantity": 0,
        "lockedConfirmedRecords": 0,
        "visibleConfirmedRecords": confirmed_quantity,
        "visibleCheckedInQuantity": checked_in_quantity,
        "visibleCheckedInRecords": checked_in_quantity,
        "visibleApprovedAmountPaise": approved_amount,
        "graceActive": False,
        "graceEndsAt": None,
        "lockedSummary": None,
        "isLocked": False,
    }
    return {
        "event": event,
        "inventory": {
            "total": capacity,
            "sold": sold,
            "reserved": reserved,
            "available": max(0, capacity - sold - reserved),
        },
        "registrations": {
            "total": len(rows),
            "awaitingPayment": sum(1 for row in rows if row.get("status") == "pending_payment"),
            "pendingApproval": sum(1 for row in rows if row.get("status") in {"pending", "awaiting_approval"}),
            "pendingVerification": 0,
            "confirmed": confirmed_quantity,
            "checkedIn": checked_in_quantity,
            "rejected": len(rejected_rows),
            "expired": len(expired_rows),
        },
        "payments": {
            "pending": payment_pending,
            "referenceSubmitted": 0,
            "approved": payment_approved,
            "notRequired": payment_free,
            "rejected": sum(1 for row in rows if row.get("paymentStatus") == "rejected"),
            "expired": 0,
            "approvedAmountPaise": approved_amount,
        },
        "byTicket": [ticket_summary],
        "byCategory": [category],
        "overview": {
            "confirmedParticipants": confirmed_quantity,
            "totalConfirmedParticipants": confirmed_quantity,
            "lockedConfirmedParticipants": 0,
            "registrationLimit": None,
            "visibility": visibility,
            "totalRegistrationRecords": len(rows),
            "approvedAmountPaise": approved_amount,
            "ticketsSold": sold,
            "checkInRate": check_in_rate,
            "signupsToday": today_signups,
            "paymentSuccessRate": payment_success_rate,
        },
        "signupTrend": _signup_trend(rows, today),
        "recentRegistrations": [_recent_view(row, amounts, ticket_name) for row in rows[:20]],
        "byAddon": [],
    }


def _all_registrations(
    client: OrganizerDashboardClient,
    *,
    core_table_name: str,
    organization_id: str,
    event_id: str,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        page = list_event_registrations(
            client,
            core_table_name=core_table_name,
            organization_id=organization_id,
            event_id=event_id,
            limit=100,
            cursor=cursor,
        )
        rows.extend(page.get("registrations", []))
        cursor = page.get("nextCursor")
        if not isinstance(cursor, str) or not cursor:
            break
    rows.sort(key=lambda row: _integer(row.get("createdAtEpoch"), 0), reverse=True)
    return rows


def _order_amounts(
    client: OrganizerDashboardClient,
    table_name: str,
    organization_id: str,
    rows: list[dict[str, Any]],
) -> dict[str, int]:
    amounts: dict[str, int] = {}
    for row in rows:
        order_id = row.get("orderId")
        if not isinstance(order_id, str) or order_id in amounts:
            continue
        order = _get(client, table_name, order_meta_key(organization_id, order_id))
        amounts[order_id] = _integer(_attribute(order, "participantPayablePaise"), 0)
    return amounts


def _recent_view(row: dict[str, Any], amounts: dict[str, int], ticket_name: str) -> dict[str, Any]:
    created = _integer(row.get("createdAtEpoch"), 0)
    registration_id = row.get("registrationId")
    registration_reference = row.get("registrationReference")
    if not isinstance(registration_reference, str) or not registration_reference:
        registration_reference = display_registration_reference(registration_id) if isinstance(registration_id, str) else None
    return {
        "id": registration_id,
        "registrationReference": registration_reference,
        "participant": {
            "name": (row.get("participant") or {}).get("fullName") or "Participant",
            "email": (row.get("participant") or {}).get("email"),
            "phone": (row.get("participant") or {}).get("phone"),
        },
        "ticket": {"name": ticket_name, "category": None},
        "amountPaise": amounts.get(row.get("orderId", ""), 0),
        "status": "awaiting_payment" if row.get("status") == "pending_payment" else row.get("status", "pending"),
        "paymentStatus": row.get("paymentStatus", "pending"),
        "checkInStatus": row.get("checkInStatus") or "not_checked_in",
        "createdAt": datetime.fromtimestamp(created, tz=timezone.utc).isoformat(),
    }


def _signup_trend(rows: list[dict[str, Any]], today: Any) -> list[dict[str, Any]]:
    start = today - timedelta(days=29)
    result = []
    for offset in range(30):
        day = start + timedelta(days=offset)
        day_rows = [row for row in rows if _local_date(row.get("createdAtEpoch")) == day]
        result.append({
            "date": day.isoformat(),
            "registrations": len(day_rows),
            "quantity": len(day_rows),
            "confirmedQuantity": sum(1 for row in day_rows if row.get("status") in {"confirmed", "checked_in"}),
        })
    return result


def _get(client: OrganizerDashboardClient, table_name: str, key: dict[str, str]) -> dict[str, Any] | None:
    response = client.get_item(TableName=table_name, Key={name: {"S": value} for name, value in key.items()}, ConsistentRead=True)
    item = response.get("Item") if isinstance(response, dict) else None
    return item if isinstance(item, dict) else None


def _attribute(item: dict[str, Any] | None, name: str) -> Any:
    if not isinstance(item, dict):
        return None
    value = item.get(name)
    return value.get("N") if isinstance(value, dict) and "N" in value else None


def _text(item: dict[str, Any], name: str) -> str:
    value = item.get(name)
    if not isinstance(value, dict) or not isinstance(value.get("S"), str) or not value["S"]:
        raise RegistrationUnavailable(f"record is missing {name}")
    return value["S"]


def _integer(value: Any, default: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed


def _string(value: Any, default: str) -> str:
    return value if isinstance(value, str) and value else default


def _local_date(epoch: Any) -> Any:
    value = _integer(epoch, 0)
    return datetime.fromtimestamp(value, tz=ZoneInfo("Asia/Kolkata")).date()
