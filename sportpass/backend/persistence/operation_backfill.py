"""Explicit bib/start-list storage migration; dry-run unless --apply is used.

Run from sportpass/: python -m backend.persistence.operation_backfill --table
<CoreTable> --organization-id <org> --event-id <event> [--apply]. The command
does not create registrations, change payments, publish a start list, or send
notifications. It copies the legacy compatibility state into bounded operation
records and then switches the event to the normalized writer with a conditional
metadata update.
"""

from __future__ import annotations

import argparse
import json
from typing import Any

from backend.persistence.event_operations_service import load_operation_snapshot, save_operation_snapshot
from backend.persistence.keys import event_lookup_key, event_meta_key, public_event_projection_key


def backfill_event_operations(
    client: Any,
    *,
    table: str,
    organization_id: str,
    event_id: str,
    apply: bool = False,
) -> dict[str, Any]:
    """Preview or migrate one authorized event's legacy operation state."""

    def get(key: dict[str, str]) -> dict[str, Any]:
        return client.get_item(TableName=table, Key=_typed(key), ConsistentRead=True).get("Item") or {}

    lookup = get(event_lookup_key(event_id))
    if lookup.get("organizationId") != {"S": organization_id}:
        raise ValueError("event does not belong to the organization")
    meta = get(event_meta_key(organization_id, event_id))
    if not meta:
        raise ValueError("event metadata is missing")
    current_storage = meta.get("operationsStorageVersion", {}).get("N")
    if current_storage is not None and current_storage != "1":
        return {"eventId": event_id, "organizationId": organization_id, "status": "already_normalized", "applied": False}
    compatibility = _json_object(meta.get("compatibilityJson"))
    allocations = compatibility.get("allocations") if isinstance(compatibility.get("allocations"), dict) else {"items": {}, "plan": None, "history": []}
    start_list = compatibility.get("startList") if isinstance(compatibility.get("startList"), dict) else {"draft": None, "published": None, "history": []}
    allocation_count = len(allocations.get("items", {})) if isinstance(allocations.get("items"), dict) else 0
    draft_count = _entry_count(start_list.get("draft"))
    published_count = _entry_count(start_list.get("published"))
    result = {
        "eventId": event_id,
        "organizationId": organization_id,
        "allocationCount": allocation_count,
        "draftEntryCount": draft_count,
        "publishedEntryCount": published_count,
        "applied": apply,
    }
    if not apply:
        return result

    _ensure_snapshot(
        client,
        table=table,
        organization_id=organization_id,
        event_id=event_id,
        kind="allocations",
        state=allocations,
    )
    _ensure_snapshot(
        client,
        table=table,
        organization_id=organization_id,
        event_id=event_id,
        kind="start_list",
        state=start_list,
    )
    compatibility.pop("allocations", None)
    compatibility.pop("startList", None)
    metadata_json = json.dumps(compatibility, ensure_ascii=False, separators=(",", ":"))
    current_version = _number(meta, "version")
    actions = [
        {
            "Update": {
                "TableName": table,
                "Key": _typed(event_meta_key(organization_id, event_id)),
                "UpdateExpression": "SET operationsStorageVersion = :storage, compatibilityJson = :compat",
                "ConditionExpression": "#version = :version AND (attribute_not_exists(#storage) OR #storage = :legacy)",
                "ExpressionAttributeNames": {"#version": "version", "#storage": "operationsStorageVersion"},
                "ExpressionAttributeValues": {
                    ":storage": {"N": "2"},
                    ":compat": {"S": metadata_json},
                    ":version": {"N": str(current_version)},
                    ":legacy": {"N": "1"},
                },
            }
        }
    ]
    projection = get(public_event_projection_key(event_id))
    if projection:
        actions.append({
            "Update": {
                "TableName": table,
                "Key": _typed(public_event_projection_key(event_id)),
                "UpdateExpression": "SET operationsStorageVersion = :storage, compatibilityJson = :compat",
                "ConditionExpression": "#status = :published",
                "ExpressionAttributeNames": {"#status": "status"},
                "ExpressionAttributeValues": {
                    ":storage": {"N": "2"},
                    ":compat": {"S": metadata_json},
                    ":published": {"S": "published"},
                },
            }
        })
    client.transact_write_items(TransactItems=actions)
    return result


def _ensure_snapshot(
    client: Any,
    *,
    table: str,
    organization_id: str,
    event_id: str,
    kind: str,
    state: dict[str, Any],
) -> None:
    """Seed a missing snapshot, or accept the same snapshot from a prior retry."""

    existing, _, exists = load_operation_snapshot(
        client,
        table_name=table,
        organization_id=organization_id,
        event_id=event_id,
        kind=kind,
        default={},
    )
    if exists:
        if _without_history(existing) != _without_history(state):
            raise ValueError(f"existing normalized {kind} state differs from legacy state")
        return
    save_operation_snapshot(
        client,
        table_name=table,
        organization_id=organization_id,
        event_id=event_id,
        kind=kind,
        state=state,
        expected_version=0,
        actor_id="operation-backfill",
    )


def _without_history(state: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in state.items() if key != "history"}


def _typed(key: dict[str, str]) -> dict[str, dict[str, str]]:
    return {name: {"S": value} for name, value in key.items()}


def _json_object(value: Any) -> dict[str, Any]:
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
        raise ValueError(f"record is missing {name}") from error


def _entry_count(document: Any) -> int:
    return len(document.get("entries", [])) if isinstance(document, dict) and isinstance(document.get("entries"), list) else 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--table", required=True)
    parser.add_argument("--organization-id", required=True)
    parser.add_argument("--event-id", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    import boto3

    client = boto3.client("dynamodb")
    result = backfill_event_operations(
        client,
        table=args.table,
        organization_id=args.organization_id,
        event_id=args.event_id,
        apply=args.apply,
    )
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
