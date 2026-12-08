"""Bounded organizer roster reads for one authorized event."""

from __future__ import annotations

import base64
import json
from typing import Any, Protocol

from backend.domain.errors import RegistrationUnavailable

from .keys import event_lookup_key, registration_meta_key
from backend.reference_ids import display_registration_reference


class RosterClient(Protocol):
    def get_item(self, **kwargs: Any) -> dict[str, Any]: ...

    def query(self, **kwargs: Any) -> dict[str, Any]: ...

    def batch_get_item(self, **kwargs: Any) -> dict[str, Any]: ...


def list_event_registrations(
    client: RosterClient,
    *,
    core_table_name: str,
    organization_id: str,
    event_id: str,
    limit: int = 50,
    cursor: str | None = None,
) -> dict[str, Any]:
    """Return a paginated, event-scoped roster without table scans."""

    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    event_lookup = _get(client, core_table_name, event_lookup_key(event_id))
    if event_lookup is None or _text(event_lookup, "organizationId") != organization_id:
        raise RegistrationUnavailable("event is not available")
    event_partition = f"ORG#{organization_id}#EVENT#{event_id}#REGS"
    exclusive_start_key = _decode_cursor(cursor, event_partition) if cursor else None
    response = client.query(
        TableName=core_table_name,
        IndexName="EventIndex",
        KeyConditionExpression="#g2pk = :g2pk",
        ExpressionAttributeNames={"#g2pk": "G2PK"},
        ExpressionAttributeValues={":g2pk": {"S": event_partition}},
        ScanIndexForward=False,
        Limit=limit,
        **({"ExclusiveStartKey": exclusive_start_key} if exclusive_start_key else {}),
    )
    items = response.get("Items") if isinstance(response, dict) else None
    registrations = [item for item in items or [] if isinstance(item, dict)]
    participants = _load_participants(client, core_table_name, organization_id, registrations)
    rows = [_row(item, participants) for item in registrations]
    last_key = response.get("LastEvaluatedKey") if isinstance(response, dict) else None
    return {
        "registrations": rows,
        "nextCursor": _encode_cursor(last_key, event_partition) if isinstance(last_key, dict) else None,
    }


def _load_participants(
    client: RosterClient,
    table_name: str,
    organization_id: str,
    registrations: list[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    keys = []
    for item in registrations:
        registration_id = _optional_text(item, "registrationId")
        if registration_id:
            participant_count = _number(item, "participantCount") if item.get("participantCount") else 1
            for index in range(participant_count):
                suffix = "PRIMARY" if index == 0 else str(index + 1)
                key = registration_meta_key(organization_id, registration_id) | {"SK": f"PERSON#{suffix}"}
                keys.append({name: {"S": value} for name, value in key.items()})
    if not keys:
        return {}
    found: list[dict[str, Any]] = []
    for offset in range(0, len(keys), 100):
        request_items: dict[str, Any] = {table_name: {"Keys": keys[offset:offset + 100], "ConsistentRead": True}}
        for _ in range(3):
            response = client.batch_get_item(RequestItems=request_items)
            if isinstance(response, dict):
                found.extend(item for item in response.get("Responses", {}).get(table_name, []) if isinstance(item, dict))
                unprocessed = response.get("UnprocessedKeys")
                if not isinstance(unprocessed, dict) or not unprocessed:
                    request_items = {}
                    break
                request_items = unprocessed
            else:
                break
        if request_items:
            raise RegistrationUnavailable("participant roster is temporarily unavailable")
    result: dict[str, list[dict[str, Any]]] = {}
    for item in found:
        if not isinstance(item, dict):
            continue
        key = _optional_text(item, "registrationId")
        if key:
            result.setdefault(key, []).append(item)
            continue
        pk = item.get("PK", {}).get("S") if isinstance(item.get("PK"), dict) else None
        if isinstance(pk, str) and "#REG#" in pk:
            result.setdefault(pk.split("#REG#", 1)[1], []).append(item)
    return result


def _row(item: dict[str, Any], participants: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    registration_id = _text(item, "registrationId")
    registration_reference = _optional_text(item, "registrationReference") or display_registration_reference(registration_id)
    participant_rows = sorted(participants.get(registration_id, []), key=lambda row: _number(row, "participantIndex") if row.get("participantIndex") else 0)
    participant = participant_rows[0] if participant_rows else {}
    responses = _json_object(participant, "responsesJson")
    selections = _json_object(participant, "selectionsJson")
    return {
        "registrationId": registration_id,
        "registrationReference": registration_reference,
        "orderId": _text(item, "orderId"),
        "ticketId": _text(item, "ticketId"),
        "participantId": _text(item, "participantId"),
        "status": _text(item, "status"),
        "paymentStatus": _text(item, "paymentStatus"),
        "emailStatus": _optional_text(item, "emailStatus"),
        "participantCount": _number(item, "participantCount") if item.get("participantCount") else 1,
        "checkInStatus": _optional_text(item, "checkInStatus"),
        "createdAtEpoch": _number(item, "createdAtEpoch"),
        "participant": {
            "fullName": _optional_text(participant, "fullName"),
            "email": _optional_text(participant, "email"),
            "phone": _optional_text(participant, "phone"),
        },
        "participants": [
            {
                "index": _number(member, "participantIndex") if member.get("participantIndex") else index,
                "participant": {
                    "fullName": _optional_text(member, "fullName"),
                    "email": _optional_text(member, "email"),
                    "phone": _optional_text(member, "phone"),
                    "responses": _json_object(member, "responsesJson"),
                    "selections": _json_object(member, "selectionsJson"),
                },
            }
            for index, member in enumerate(participant_rows)
        ] or [{
            "index": 0,
            "participant": {
                "fullName": _optional_text(participant, "fullName"),
                "email": _optional_text(participant, "email"),
                "phone": _optional_text(participant, "phone"),
                "responses": responses,
                "selections": selections,
            },
        }],
        "manualEntry": _bool(item, "manualEntry", False),
        "source": _optional_text(item, "source"),
        "responses": responses,
        "selections": selections,
    }


def _get(client: RosterClient, table_name: str, key: dict[str, str]) -> dict[str, Any] | None:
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
        raise RegistrationUnavailable(f"roster record is missing {name}")
    return value


def _optional_text(item: dict[str, Any], name: str) -> str | None:
    value = item.get(name)
    return value.get("S") if isinstance(value, dict) and isinstance(value.get("S"), str) and value["S"] else None


def _bool(item: dict[str, Any], name: str, default: bool) -> bool:
    value = item.get(name)
    return value.get("BOOL", default) if isinstance(value, dict) and isinstance(value.get("BOOL", default), bool) else default


def _json_object(item: dict[str, Any], name: str) -> dict[str, Any]:
    value = item.get(name)
    raw = value.get("S") if isinstance(value, dict) else None
    if not isinstance(raw, str):
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _number(item: dict[str, Any], name: str) -> int:
    value = item.get(name)
    try:
        return int(value["N"])
    except (KeyError, TypeError, ValueError) as error:
        raise RegistrationUnavailable(f"roster record is missing {name}") from error


def _encode_cursor(last_key: dict[str, Any], event_partition: str) -> str:
    if last_key.get("G2PK") != {"S": event_partition}:
        raise RegistrationUnavailable("roster cursor is invalid")
    payload = {"eventPartition": event_partition, "lastKey": last_key}
    encoded = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    return encoded.rstrip(b"=").decode("ascii")


def _decode_cursor(cursor: str, event_partition: str) -> dict[str, Any]:
    if len(cursor) > 4096:
        raise ValueError("cursor is too large")
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        payload = json.loads(raw)
    except (ValueError, json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ValueError("cursor is invalid") from error
    last_key = payload.get("lastKey") if isinstance(payload, dict) else None
    if not isinstance(payload, dict) or payload.get("eventPartition") != event_partition or not isinstance(last_key, dict):
        raise ValueError("cursor is invalid")
    if last_key.get("G2PK") != {"S": event_partition}:
        raise ValueError("cursor is invalid")
    required = {"PK", "SK", "G2PK", "G2SK"}
    if set(last_key) != required or any(
        not isinstance(value, dict) or set(value) != {"S"} or not isinstance(value["S"], str)
        for value in last_key.values()
    ):
        raise ValueError("cursor is invalid")
    return last_key
