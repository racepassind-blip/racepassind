"""DynamoDB-backed waitlist compatibility for the copied V1 event flows."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import time
import uuid
from typing import Any

from backend.domain.errors import RegistrationUnavailable

from .keys import event_inventory_key, event_lookup_key, event_meta_key, ticket_inventory_key, ticket_meta_key


def join_waitlist(client: Any, *, table: str, event_id: str, ticket_id: str, name: str, email: str) -> dict[str, Any]:
    lookup = _get(client, table, event_lookup_key(event_id))
    organization_id = _text(lookup, "organizationId")
    event = _get(client, table, event_meta_key(organization_id, event_id))
    if not event or _text(event, "status") != "published":
        raise RegistrationUnavailable("event is not available")
    compatibility = _compatibility(event)
    if not bool(compatibility.get("waitlistEnabled", False)):
        raise RegistrationUnavailable("waitlist is not enabled for this event")
    if not _bool(event, "registrationOpen"):
        raise RegistrationUnavailable("registration is closed")
    canonical_ticket_id = _text(event, "ticketId")
    if ticket_id != canonical_ticket_id:
        raise RegistrationUnavailable("ticket is not available")
    ticket = _get(client, table, ticket_meta_key(organization_id, event_id, canonical_ticket_id))
    inventory = _get(client, table, ticket_inventory_key(organization_id, event_id, canonical_ticket_id))
    if not ticket or not inventory:
        raise RegistrationUnavailable("ticket is not available")
    if _number(inventory, "available") > 0:
        raise RegistrationUnavailable("waitlist is only available after the ticket sells out")
    email_digest = _digest(email.lower())
    existing_lock = _get(client, table, {"PK": f"WAITLIST#EMAIL#{event_id}#{email_digest}", "SK": "META"})
    if existing_lock:
        raise RegistrationUnavailable("this email is already on the event waitlist")
    now = int(time.time())
    counter = client.update_item(
        TableName=table,
        Key=_typed_key({"PK": f"WAITLIST#EVENT#{event_id}", "SK": "COUNTER"}),
        UpdateExpression="ADD nextPosition :one",
        ExpressionAttributeValues={":one": {"N": "1"}},
        ReturnValues="UPDATED_NEW",
    )
    position = int(counter.get("Attributes", {}).get("nextPosition", {}).get("N", "1"))
    entry_id = uuid.uuid4().hex
    entry = {
        **_typed_key({"PK": f"WAITLIST#ENTRY#{entry_id}", "SK": "META"}),
        "entityType": {"S": "WAITLIST_ENTRY"},
        "waitlistEntryId": {"S": entry_id},
        "eventId": {"S": event_id},
        "organizationId": {"S": organization_id},
        "ticketId": {"S": canonical_ticket_id},
        "name": {"S": name},
        "email": {"S": email.lower()},
        "phone": {"S": ""},
        "position": {"N": str(position)},
        "status": {"S": "waiting"},
        "paymentDueAtEpoch": {"N": "0"},
        "waivePayment": {"BOOL": False},
        "emailSent": {"BOOL": False},
        "offerTokenDigest": {"S": ""},
        "createdAtEpoch": {"N": str(now)},
        "updatedAtEpoch": {"N": str(now)},
        "G2PK": {"S": f"WAITLIST#EVENT#{event_id}"},
        "G2SK": {"S": f"{position:012d}#{entry_id}"},
    }
    lock = {
        **_typed_key({"PK": f"WAITLIST#EMAIL#{event_id}#{email_digest}", "SK": "META"}),
        "entityType": {"S": "WAITLIST_EMAIL_LOCK"},
        "waitlistEntryId": {"S": entry_id},
    }
    try:
        client.transact_write_items(TransactItems=[
            {"Put": {"TableName": table, "Item": entry, "ConditionExpression": "attribute_not_exists(PK)"}},
            {"Put": {"TableName": table, "Item": lock, "ConditionExpression": "attribute_not_exists(PK)"}},
        ])
    except Exception as error:
        if type(error).__name__ == "TransactionCanceledException":
            raise RegistrationUnavailable("waitlist changed; please retry") from error
        raise
    return _view(entry)


def list_waitlist(client: Any, *, table: str, event_id: str) -> list[dict[str, Any]]:
    response = client.query(
        TableName=table,
        IndexName="EventIndex",
        KeyConditionExpression="#g2pk = :g2pk",
        ExpressionAttributeNames={"#g2pk": "G2PK"},
        ExpressionAttributeValues={":g2pk": {"S": f"WAITLIST#EVENT#{event_id}"}},
        ScanIndexForward=True,
        Limit=500,
    )
    return [_view(item) for item in response.get("Items", []) if isinstance(item, dict) and _text_optional(item, "entityType") == "WAITLIST_ENTRY"]


def get_waitlist_entry(client: Any, *, table: str, entry_id: str) -> dict[str, Any]:
    """Return one waitlist entry for an already-authorized organizer action."""

    return _view(_required_entry(client, table, entry_id))


def get_waitlist_entry_record(client: Any, *, table: str, entry_id: str) -> dict[str, Any]:
    """Return the canonical entry so an API adapter can authorize its owner."""

    return _required_entry(client, table, entry_id)


def promote_waitlist_entry(client: Any, *, table: str, entry_id: str, waive_payment: bool) -> dict[str, Any]:
    entry = _required_entry(client, table, entry_id)
    if _text(entry, "status") not in {"waiting", "expired"}:
        raise RegistrationUnavailable("waitlist entry cannot be invited")
    organization_id = _text(entry, "organizationId")
    event_id = _text(entry, "eventId")
    ticket_id = _text(entry, "ticketId")
    event = _get(client, table, event_meta_key(organization_id, event_id))
    ticket_inventory = _get(client, table, ticket_inventory_key(organization_id, event_id, ticket_id))
    event_inventory = _get(client, table, event_inventory_key(organization_id, event_id))
    if not event or not ticket_inventory or not event_inventory:
        raise RegistrationUnavailable("event inventory is not available")
    if _number(ticket_inventory, "available") < 1 or _number(event_inventory, "available") < 1:
        raise RegistrationUnavailable("no place is available for this invitation")
    now = int(time.time())
    due = _offer_deadline(_compatibility(event), _number(event, "registrationEndEpoch", now + 1800), now)
    token = uuid.uuid4().hex + uuid.uuid4().hex
    token_digest = _digest(token)
    updated = dict(entry)
    updated.update({
        "status": {"S": "offered"},
        "paymentDueAtEpoch": {"N": str(due)},
        "waivePayment": {"BOOL": bool(waive_payment)},
        "offerTokenDigest": {"S": token_digest},
        "emailSent": {"BOOL": False},
        "updatedAtEpoch": {"N": str(now)},
    })
    offer = {
        **_typed_key({"PK": f"WAITLIST#OFFER#{token_digest}", "SK": "META"}),
        "entityType": {"S": "WAITLIST_OFFER"},
        "waitlistEntryId": {"S": entry_id},
        "eventId": {"S": event_id},
        "ticketId": {"S": ticket_id},
        "expiresAtEpoch": {"N": str(due)},
    }
    try:
        client.transact_write_items(TransactItems=[
            *_reserve_inventory_actions(table, organization_id, event_id, ticket_id, ticket_inventory, event_inventory, now),
            {"Put": {"TableName": table, "Item": updated, "ConditionExpression": "#status = :waiting", "ExpressionAttributeNames": {"#status": "status"}, "ExpressionAttributeValues": {":waiting": {"S": _text(entry, "status")}}}},
            {"Put": {"TableName": table, "Item": offer, "ConditionExpression": "attribute_not_exists(PK)"}},
        ])
    except Exception as error:
        if type(error).__name__ == "TransactionCanceledException":
            raise RegistrationUnavailable("waitlist changed; please retry") from error
        raise
    result = _view(updated)
    result["claimToken"] = token
    result["emailStatus"] = "QUEUED"
    return result


def resend_waitlist_entry(client: Any, *, table: str, entry_id: str, waive_payment: bool = False) -> dict[str, Any]:
    """Re-open an expired invitation and issue a new private claim token."""

    entry = _required_entry(client, table, entry_id)
    status = _text(entry, "status")
    if status == "offered":
        due = _number(entry, "paymentDueAtEpoch", 0)
        if due > int(time.time()):
            raise RegistrationUnavailable("this invitation is still active")
        _release_offer_inventory(client, table, entry)
        expired = dict(entry)
        expired.update({
            "status": {"S": "expired"},
            "paymentDueAtEpoch": {"N": "0"},
            "offerTokenDigest": {"S": ""},
            "updatedAtEpoch": {"N": str(int(time.time()))},
        })
        client.put_item(
            TableName=table,
            Item=expired,
            ConditionExpression="#status = :status",
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={":status": {"S": "offered"}},
        )
    elif status != "expired":
        raise RegistrationUnavailable("only expired invitations can be resent")
    return promote_waitlist_entry(client, table=table, entry_id=entry_id, waive_payment=waive_payment)


def cancel_waitlist_entry(client: Any, *, table: str, entry_id: str) -> dict[str, Any]:
    entry = _required_entry(client, table, entry_id)
    status = _text(entry, "status")
    if status == "cancelled":
        return _view(entry)
    if status not in {"waiting", "offered", "expired"}:
        raise RegistrationUnavailable("completed waitlist entries cannot be removed")
    if status == "offered":
        _release_offer_inventory(client, table, entry)
    updated = dict(entry)
    updated.update({"status": {"S": "cancelled"}, "updatedAtEpoch": {"N": str(int(time.time()))}})
    client.put_item(TableName=table, Item=updated, ConditionExpression="#status = :status", ExpressionAttributeNames={"#status": "status"}, ExpressionAttributeValues={":status": {"S": status}})
    return _view(updated)


def resolve_offer(client: Any, *, table: str, token: str) -> dict[str, Any]:
    digest = _digest(token)
    offer = _get(client, table, {"PK": f"WAITLIST#OFFER#{digest}", "SK": "META"})
    if not offer:
        raise RegistrationUnavailable("this invitation is not valid")
    entry = _required_entry(client, table, _text(offer, "waitlistEntryId"))
    due = _number(offer, "expiresAtEpoch")
    if _text(entry, "status") != "offered" or due <= int(time.time()):
        raise RegistrationUnavailable("this invitation has expired or has already been used")
    return {"eventId": _text(offer, "eventId"), "ticketId": _text(offer, "ticketId"), "email": _text(entry, "email"), "name": _text(entry, "name"), "expiresAt": _iso(due), "waivePayment": _bool(entry, "waivePayment")}


def _reserve_inventory_actions(table: str, org: str, event_id: str, ticket_id: str, ticket: dict[str, Any], event: dict[str, Any], now: int) -> list[dict[str, Any]]:
    actions = []
    for key, item in ((ticket_inventory_key(org, event_id, ticket_id), ticket), (event_inventory_key(org, event_id), event)):
        version = _number(item, "version")
        actions.append({"Update": {"TableName": table, "Key": _typed_key(key), "UpdateExpression": "SET held = held + :one, available = available - :one, #version = :next, updatedAtEpoch = :now", "ConditionExpression": "#version = :version AND available >= :one", "ExpressionAttributeNames": {"#version": "version"}, "ExpressionAttributeValues": {":one": {"N": "1"}, ":version": {"N": str(version)}, ":next": {"N": str(version + 1)}, ":now": {"N": str(now)}}}})
    return actions


def _release_offer_inventory(client: Any, table: str, entry: dict[str, Any]) -> None:
    org = _text(entry, "organizationId")
    event_id = _text(entry, "eventId")
    ticket_id = _text(entry, "ticketId")
    ticket = _get(client, table, ticket_inventory_key(org, event_id, ticket_id))
    event = _get(client, table, event_inventory_key(org, event_id))
    if ticket and event:
        _release_inventory_best_effort(client, table, org, event_id, ticket_id, ticket, event, int(time.time()))


def _release_inventory_best_effort(client: Any, table: str, org: str, event_id: str, ticket_id: str, ticket: dict[str, Any], event: dict[str, Any], now: int) -> None:
    actions = []
    for key, item in ((ticket_inventory_key(org, event_id, ticket_id), ticket), (event_inventory_key(org, event_id), event)):
        version = _number(item, "version")
        actions.append({"Update": {"TableName": table, "Key": _typed_key(key), "UpdateExpression": "SET held = held - :one, available = available + :one, #version = :next, updatedAtEpoch = :now", "ConditionExpression": "#version = :version AND held >= :one", "ExpressionAttributeNames": {"#version": "version"}, "ExpressionAttributeValues": {":one": {"N": "1"}, ":version": {"N": str(version)}, ":next": {"N": str(version + 1)}, ":now": {"N": str(now)}}}})
    try:
        client.transact_write_items(TransactItems=actions)
    except Exception:
        pass


def _required_entry(client: Any, table: str, entry_id: str) -> dict[str, Any]:
    entry = _get(client, table, {"PK": f"WAITLIST#ENTRY#{entry_id}", "SK": "META"})
    if not entry or _text_optional(entry, "entityType") != "WAITLIST_ENTRY":
        raise RegistrationUnavailable("waiting list entry not found")
    return entry


def _offer_deadline(compatibility: dict[str, Any], registration_end: int, now: int) -> int:
    window = compatibility.get("waitlistOfferWindow", "30")
    if window == "until_close":
        return max(now + 60, registration_end)
    try:
        minutes = 60 if int(window) == 60 else 30
    except (TypeError, ValueError):
        minutes = 30
    return now + minutes * 60


def _view(item: dict[str, Any]) -> dict[str, Any]:
    due = _number(item, "paymentDueAtEpoch", 0)
    return {"id": _text(item, "waitlistEntryId"), "eventId": _text(item, "eventId"), "name": _text(item, "name"), "email": _text(item, "email"), "phone": _text_optional(item, "phone"), "position": _number(item, "position"), "status": _text(item, "status"), "ticketId": _text(item, "ticketId"), "ticketName": None, "ticketPricePaise": None, "registrationId": None, "promotedAt": _iso(_number(item, "updatedAtEpoch", 0)) if _text(item, "status") == "offered" else None, "paymentDueAt": _iso(due) if due else None, "waivePayment": _bool(item, "waivePayment"), "emailSent": _bool(item, "emailSent")}


def _compatibility(item: dict[str, Any]) -> dict[str, Any]:
    raw = _text_optional(item, "compatibilityJson")
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _get(client: Any, table: str, key: dict[str, str]) -> dict[str, Any] | None:
    response = client.get_item(TableName=table, Key=_typed_key(key), ConsistentRead=True)
    item = response.get("Item") if isinstance(response, dict) else None
    return item if isinstance(item, dict) else None


def _typed_key(key: dict[str, str]) -> dict[str, dict[str, str]]:
    return {name: {"S": value} for name, value in key.items()}


def _text(item: dict[str, Any] | None, name: str) -> str:
    value = _text_optional(item, name)
    if value is None:
        raise RegistrationUnavailable(f"record is missing {name}")
    return value


def _text_optional(item: dict[str, Any] | None, name: str) -> str | None:
    if not isinstance(item, dict):
        return None
    value = item.get(name)
    return value.get("S") if isinstance(value, dict) and isinstance(value.get("S"), str) else None


def _number(item: dict[str, Any] | None, name: str, default: int | None = None) -> int:
    if not isinstance(item, dict) or name not in item:
        if default is not None:
            return default
        raise RegistrationUnavailable(f"record is missing {name}")
    try:
        return int(item[name]["N"])
    except (KeyError, TypeError, ValueError) as error:
        raise RegistrationUnavailable(f"record has invalid {name}") from error


def _bool(item: dict[str, Any] | None, name: str, default: bool = False) -> bool:
    if not isinstance(item, dict) or name not in item:
        return default
    value = item[name]
    return bool(value.get("BOOL", default)) if isinstance(value, dict) else default


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _iso(epoch: int) -> str | None:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat() if epoch else None
