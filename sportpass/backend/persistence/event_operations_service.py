"""Bounded event operations storage for bibs and start lists.

The compatibility event document is useful for older events, but it is a poor
canonical store for mutable rosters. This module keeps the same domain shape
while storing allocation and start-list snapshots in their own event-scoped
items. Each snapshot has an optimistic version and a separately bounded audit
history. A failed conditional write leaves the previous snapshot readable.
"""

from __future__ import annotations

import json
import time
from typing import Any, Protocol

from backend.persistence.keys import event_operations_history_key, event_operations_state_key


MAX_OPERATION_STATE_BYTES = 300 * 1024
MAX_OPERATION_HISTORY_ENTRIES = 200


class EventOperationsClient(Protocol):
    def get_item(self, **kwargs: Any) -> dict[str, Any]: ...

    def transact_write_items(self, **kwargs: Any) -> dict[str, Any]: ...


def load_operation_version(
    client: EventOperationsClient,
    *,
    table_name: str,
    organization_id: str,
    event_id: str,
    kind: str,
) -> tuple[int, bool]:
    """Load only an operation version for a cross-operation transaction guard."""

    item = _get(client, table_name, event_operations_state_key(organization_id, event_id, kind))
    if not item:
        return 0, False
    return _number(item, "version", 0), True


def load_operation_snapshot(
    client: EventOperationsClient,
    *,
    table_name: str,
    organization_id: str,
    event_id: str,
    kind: str,
    default: dict[str, Any],
) -> tuple[dict[str, Any], int, bool]:
    """Load one normalized snapshot, returning state, version, and existence."""

    state_item = _get(client, table_name, event_operations_state_key(organization_id, event_id, kind))
    if not state_item:
        return dict(default), 0, False
    raw_state = state_item.get("stateJson")
    state = _json_object(raw_state)
    if not state:
        state = dict(default)
    history_item = _get(client, table_name, event_operations_history_key(organization_id, event_id, kind))
    history = _json_array(history_item.get("historyJson") if history_item else None)
    state["history"] = history[-MAX_OPERATION_HISTORY_ENTRIES:]
    return state, _number(state_item, "version", 0), True


def save_operation_snapshot(
    client: EventOperationsClient,
    *,
    table_name: str,
    organization_id: str,
    event_id: str,
    kind: str,
    state: dict[str, Any],
    expected_version: int,
    actor_id: str | None = None,
    now_epoch: int | None = None,
    operation_version_guard: tuple[str, int] | None = None,
) -> int:
    """Conditionally publish a bounded snapshot and its audit history."""

    if isinstance(expected_version, bool) or not isinstance(expected_version, int) or expected_version < 0:
        raise ValueError("expected operation version is invalid")
    if operation_version_guard is not None:
        guard_kind, guard_version = operation_version_guard
        if not isinstance(guard_kind, str) or not guard_kind:
            raise ValueError("operation guard kind is invalid")
        if isinstance(guard_version, bool) or not isinstance(guard_version, int) or guard_version < 0:
            raise ValueError("operation guard version is invalid")
    now = int(time.time()) if now_epoch is None else now_epoch
    normalized_state = {key: value for key, value in state.items() if key != "history"}
    state_json = json.dumps(normalized_state, ensure_ascii=False, separators=(",", ":"))
    state_size = len(state_json.encode("utf-8"))
    if state_size > MAX_OPERATION_STATE_BYTES:
        raise ValueError("event operation state is too large; reduce the roster or split the event")
    history = state.get("history") if isinstance(state.get("history"), list) else []
    history = [dict(item) for item in history if isinstance(item, dict)][-MAX_OPERATION_HISTORY_ENTRIES:]
    history_json = json.dumps(history, ensure_ascii=False, separators=(",", ":"))
    next_version = expected_version + 1
    state_key = event_operations_state_key(organization_id, event_id, kind)
    history_key = event_operations_history_key(organization_id, event_id, kind)
    common = {
        "entityType": {"S": f"EVENT_{kind.upper()}_STATE"},
        "schemaVersion": {"N": "1"},
        "organizationId": {"S": organization_id},
        "eventId": {"S": event_id},
        "version": {"N": str(next_version)},
        "updatedAtEpoch": {"N": str(now)},
        "updatedBy": {"S": actor_id or "system"},
    }
    state_item = {
        **_typed_key(state_key),
        **common,
        "stateJson": {"S": state_json},
        "stateBytes": {"N": str(state_size)},
    }
    history_item = {
        **_typed_key(history_key),
        "entityType": {"S": f"EVENT_{kind.upper()}_HISTORY"},
        "schemaVersion": {"N": "1"},
        "organizationId": {"S": organization_id},
        "eventId": {"S": event_id},
        "version": {"N": str(next_version)},
        "historyJson": {"S": history_json},
        "updatedAtEpoch": {"N": str(now)},
    }
    transact_items: list[dict[str, Any]] = []
    if operation_version_guard is not None:
        guard_kind, guard_version = operation_version_guard
        guard_expression = "attribute_not_exists(#version) OR #version = :expected" if guard_version == 0 else "#version = :expected"
        transact_items.append({
            "ConditionCheck": {
                "TableName": table_name,
                "Key": _typed_key(event_operations_state_key(organization_id, event_id, guard_kind)),
                "ConditionExpression": guard_expression,
                "ExpressionAttributeNames": {"#version": "version"},
                "ExpressionAttributeValues": {":expected": {"N": str(guard_version)}},
            }
        })
    transact_items.extend([
            {
                "Put": {
                    "TableName": table_name,
                    "Item": state_item,
                    "ConditionExpression": "attribute_not_exists(#version) OR #version = :expected",
                    "ExpressionAttributeNames": {"#version": "version"},
                    "ExpressionAttributeValues": {":expected": {"N": str(expected_version)}},
                }
            },
            {
                "Put": {
                    "TableName": table_name,
                    "Item": history_item,
                }
            },
        ])
    client.transact_write_items(TransactItems=transact_items)
    return next_version


def _get(client: EventOperationsClient, table_name: str, key: dict[str, str]) -> dict[str, Any] | None:
    response = client.get_item(TableName=table_name, Key=_typed_key(key), ConsistentRead=True)
    item = response.get("Item") if isinstance(response, dict) else None
    return item if isinstance(item, dict) else None


def _typed_key(key: dict[str, str]) -> dict[str, dict[str, str]]:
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


def _json_array(value: Any) -> list[dict[str, Any]]:
    raw = value.get("S") if isinstance(value, dict) else None
    if not isinstance(raw, str):
        return []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return []
    return [dict(item) for item in parsed if isinstance(item, dict)] if isinstance(parsed, list) else []


def _number(item: dict[str, Any], name: str, default: int) -> int:
    value = item.get(name)
    try:
        return int(value["N"])
    except (KeyError, TypeError, ValueError):
        return default
