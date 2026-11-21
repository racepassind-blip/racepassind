"""Event checkpoint persistence for organizer check-in operations."""

from __future__ import annotations

import time
import uuid
from typing import Any, Protocol

from backend.domain.errors import EventUnavailable

from .keys import event_checkpoint_key, event_lookup_key, event_meta_key


class CheckpointClient(Protocol):
    def get_item(self, **kwargs: Any) -> dict[str, Any]: ...

    def query(self, **kwargs: Any) -> dict[str, Any]: ...

    def transact_write_items(self, **kwargs: Any) -> dict[str, Any]: ...


def list_event_checkpoints(client: CheckpointClient, *, core_table_name: str, organization_id: str, event_id: str) -> dict[str, Any]:
    _event(client, core_table_name, organization_id, event_id)
    checkpoints = _query_checkpoints(client, core_table_name, organization_id, event_id)
    if not checkpoints:
        checkpoint = _checkpoint_item(organization_id, event_id, "checkpoint-start", "Check-In", 1)
        client.transact_write_items(TransactItems=[{"Put": {"TableName": core_table_name, "Item": checkpoint, "ConditionExpression": "attribute_not_exists(PK)"}}])
        checkpoints = [checkpoint]
    return {
        "eventId": event_id,
        "eventName": _text(_event(client, core_table_name, organization_id, event_id), "name"),
        "checkpoints": [_view(item) for item in checkpoints],
        "suggestedAddons": [],
    }


def create_event_checkpoint(
    client: CheckpointClient,
    *,
    core_table_name: str,
    organization_id: str,
    event_id: str,
    name: str,
    position: int | None = None,
) -> dict[str, Any]:
    _event(client, core_table_name, organization_id, event_id)
    normalized = _name(name)
    checkpoints = _query_checkpoints(client, core_table_name, organization_id, event_id)
    if any(_text(item, "name").casefold() == normalized.casefold() for item in checkpoints):
        raise ValueError("A checkpoint with this name already exists")
    insertion = max(1, min(position or len(checkpoints) + 1, len(checkpoints) + 1))
    now = int(time.time())
    # Positions are presentation metadata; each item remains protected by its
    # canonical event partition and the caller has already passed membership.
    writes = [_position_update(core_table_name, item, index if index < insertion else index + 1) for index, item in enumerate(checkpoints, start=1)]
    checkpoint_id = f"checkpoint-{uuid.uuid4().hex}"
    writes.append({"Put": {"TableName": core_table_name, "Item": _checkpoint_item(organization_id, event_id, checkpoint_id, normalized, insertion, now)}})
    client.transact_write_items(TransactItems=writes)
    return _view(_checkpoint_item(organization_id, event_id, checkpoint_id, normalized, insertion, now))


def update_event_checkpoint(
    client: CheckpointClient,
    *,
    core_table_name: str,
    organization_id: str,
    event_id: str,
    checkpoint_id: str,
    name: str,
    position: int,
) -> dict[str, Any]:
    _event(client, core_table_name, organization_id, event_id)
    normalized = _name(name)
    checkpoints = _query_checkpoints(client, core_table_name, organization_id, event_id)
    target = next((item for item in checkpoints if _text(item, "checkpointId") == checkpoint_id), None)
    if target is None:
        raise EventUnavailable("checkpoint is not available")
    if any(_text(item, "name").casefold() == normalized.casefold() and _text(item, "checkpointId") != checkpoint_id for item in checkpoints):
        raise ValueError("A checkpoint with this name already exists")
    remaining = [item for item in checkpoints if _text(item, "checkpointId") != checkpoint_id]
    insertion = max(1, min(position, len(remaining) + 1))
    writes = [_position_update(core_table_name, item, index if index < insertion else index + 1) for index, item in enumerate(remaining, start=1)]
    writes.append(_checkpoint_update(core_table_name, target, normalized, insertion))
    client.transact_write_items(TransactItems=writes)
    updated = dict(target)
    updated["name"] = {"S": normalized}
    updated["position"] = {"N": str(insertion)}
    return _view(updated)


def delete_event_checkpoint(
    client: CheckpointClient,
    *,
    core_table_name: str,
    organization_id: str,
    event_id: str,
    checkpoint_id: str,
) -> None:
    _event(client, core_table_name, organization_id, event_id)
    checkpoints = _query_checkpoints(client, core_table_name, organization_id, event_id)
    target = next((item for item in checkpoints if _text(item, "checkpointId") == checkpoint_id), None)
    if target is None:
        raise EventUnavailable("checkpoint is not available")
    if len(checkpoints) <= 1:
        raise ValueError("At least one checkpoint is required")
    scans = client.query(
        TableName=core_table_name,
        IndexName="EventIndex",
        KeyConditionExpression="#g2pk = :g2pk",
        FilterExpression="#checkpoint = :checkpoint",
        ExpressionAttributeNames={"#g2pk": "G2PK", "#checkpoint": "checkpointId"},
        ExpressionAttributeValues={":g2pk": {"S": f"ORG#{organization_id}#EVENT#{event_id}#CHECKINS"}, ":checkpoint": {"S": checkpoint_id}},
        Limit=1,
    )
    if scans.get("Items"):
        raise ValueError("Checkpoint has scans and cannot be deleted")
    remaining = [item for item in checkpoints if _text(item, "checkpointId") != checkpoint_id]
    writes = [_position_update(core_table_name, item, index) for index, item in enumerate(remaining, start=1)]
    writes.append({"Delete": {"TableName": core_table_name, "Key": _key(event_checkpoint_key(organization_id, event_id, checkpoint_id))}})
    client.transact_write_items(TransactItems=writes)


def _event(client: CheckpointClient, table: str, organization_id: str, event_id: str) -> dict[str, Any]:
    lookup = _get(client, table, event_lookup_key(event_id))
    if lookup is None or _optional_text(lookup, "organizationId") != organization_id:
        raise EventUnavailable("event is not available")
    event = _get(client, table, event_meta_key(organization_id, event_id))
    if event is None:
        raise EventUnavailable("event is not available")
    return event


def _query_checkpoints(client: CheckpointClient, table: str, organization_id: str, event_id: str) -> list[dict[str, Any]]:
    response = client.query(
        TableName=table,
        KeyConditionExpression="#pk = :pk AND begins_with(#sk, :prefix)",
        ExpressionAttributeNames={"#pk": "PK", "#sk": "SK"},
        ExpressionAttributeValues={":pk": {"S": f"ORG#{organization_id}#EVENT#{event_id}"}, ":prefix": {"S": "CHECKPOINT#"}},
        ScanIndexForward=True,
        Limit=100,
    )
    items = response.get("Items") if isinstance(response, dict) else None
    return sorted([item for item in items or [] if isinstance(item, dict)], key=lambda item: (_number(item, "position"), _text(item, "checkpointId")))


def _checkpoint_item(organization_id: str, event_id: str, checkpoint_id: str, name: str, position: int, now: int | None = None) -> dict[str, Any]:
    timestamp = int(time.time()) if now is None else now
    key = event_checkpoint_key(organization_id, event_id, checkpoint_id)
    return {**_key(key), "entityType": {"S": "EVENT_CHECKPOINT"}, "schemaVersion": {"N": "1"}, "organizationId": {"S": organization_id}, "eventId": {"S": event_id}, "checkpointId": {"S": checkpoint_id}, "name": {"S": name}, "position": {"N": str(position)}, "createdAtEpoch": {"N": str(timestamp)}, "updatedAtEpoch": {"N": str(timestamp)}}


def _position_update(table: str, item: dict[str, Any], position: int) -> dict[str, Any]:
    return {"Update": {"TableName": table, "Key": _key({"PK": _text(item, "PK"), "SK": _text(item, "SK")}), "UpdateExpression": "SET #position = :position, updatedAtEpoch = :updated", "ExpressionAttributeNames": {"#position": "position"}, "ExpressionAttributeValues": {":position": {"N": str(position)}, ":updated": {"N": str(int(time.time()))}}}}


def _checkpoint_update(table: str, item: dict[str, Any], name: str, position: int) -> dict[str, Any]:
    return {"Update": {"TableName": table, "Key": _key({"PK": _text(item, "PK"), "SK": _text(item, "SK")}), "UpdateExpression": "SET #name = :name, #position = :position, updatedAtEpoch = :updated", "ExpressionAttributeNames": {"#name": "name", "#position": "position"}, "ExpressionAttributeValues": {":name": {"S": name}, ":position": {"N": str(position)}, ":updated": {"N": str(int(time.time()))}}}}


def _view(item: dict[str, Any]) -> dict[str, Any]:
    return {"id": _text(item, "checkpointId"), "eventId": _text(item, "eventId"), "name": _text(item, "name"), "position": _number(item, "position")}


def _get(client: CheckpointClient, table: str, key: dict[str, str]) -> dict[str, Any] | None:
    response = client.get_item(TableName=table, Key=_key(key), ConsistentRead=True)
    item = response.get("Item") if isinstance(response, dict) else None
    return item if isinstance(item, dict) else None


def _key(key: dict[str, str]) -> dict[str, dict[str, str]]:
    return {name: {"S": value} for name, value in key.items()}


def _name(value: Any) -> str:
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 160:
        raise ValueError("Checkpoint name is required")
    return value.strip()


def _text(item: dict[str, Any], name: str) -> str:
    value = _optional_text(item, name)
    if value is None:
        raise EventUnavailable("checkpoint record is incomplete")
    return value


def _optional_text(item: dict[str, Any], name: str) -> str | None:
    value = item.get(name)
    return value.get("S") if isinstance(value, dict) and isinstance(value.get("S"), str) else None


def _number(item: dict[str, Any], name: str) -> int:
    try:
        return int(item[name]["N"])
    except (KeyError, TypeError, ValueError) as error:
        raise EventUnavailable("checkpoint record is incomplete") from error
