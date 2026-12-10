from __future__ import annotations

import json

import pytest

from backend.persistence.event_operations_service import (
    MAX_OPERATION_HISTORY_ENTRIES,
    MAX_OPERATION_STATE_BYTES,
    load_operation_snapshot,
    save_operation_snapshot,
)
from backend.persistence.operation_backfill import _ensure_snapshot, backfill_event_operations
from backend.persistence.keys import (
    event_operations_history_key,
    event_operations_state_key,
)


class FakeDynamo:
    def __init__(self):
        self.items = {}
        self.transactions = []

    def get_item(self, **kwargs):
        key = tuple(sorted((name, value["S"]) for name, value in kwargs["Key"].items()))
        return {"Item": self.items[key]} if key in self.items else {}

    def transact_write_items(self, **kwargs):
        self.transactions.append(kwargs)
        for action in kwargs["TransactItems"]:
            if "ConditionCheck" in action:
                continue
            put = action["Put"]
            key = tuple(sorted((name, value["S"]) for name, value in put["Item"].items() if name in {"PK", "SK"}))
            current = self.items.get(key)
            if current is not None and put.get("ConditionExpression"):
                expected = put["ExpressionAttributeValues"][":expected"]["N"]
                if current.get("version", {}).get("N") != expected:
                    error = RuntimeError("conditional failure")
                    error.response = {"Error": {"Code": "TransactionCanceledException"}}
                    raise error
            self.items[key] = put["Item"]


def test_operation_keys_are_scoped_to_organization_and_event():
    first = event_operations_state_key("org-a", "event-1", "allocations")
    second = event_operations_state_key("org-a", "event-2", "allocations")
    third = event_operations_state_key("org-b", "event-1", "allocations")

    assert first != second
    assert first != third
    assert first["SK"] == "OPERATIONS#ALLOCATIONS#STATE"
    assert event_operations_history_key("org-a", "event-1", "start_list")["SK"] == "OPERATIONS#START_LIST#HISTORY"


def test_snapshot_is_versioned_and_history_is_bounded():
    client = FakeDynamo()
    state = {
        "items": {"registration-1": {"allocationNumber": 101, "status": "draft"}},
        "history": [{"id": str(index)} for index in range(MAX_OPERATION_HISTORY_ENTRIES + 25)],
    }

    version = save_operation_snapshot(
        client,
        table_name="core",
        organization_id="org-a",
        event_id="event-1",
        kind="allocations",
        state=state,
        expected_version=0,
        actor_id="organizer-1",
        now_epoch=123,
    )

    loaded, loaded_version, exists = load_operation_snapshot(
        client,
        table_name="core",
        organization_id="org-a",
        event_id="event-1",
        kind="allocations",
        default={"items": {}, "history": []},
    )

    assert version == 1
    assert loaded_version == 1
    assert exists is True
    assert len(loaded["history"]) == MAX_OPERATION_HISTORY_ENTRIES
    assert loaded["items"]["registration-1"]["allocationNumber"] == 101
    assert client.transactions[0]["TransactItems"][0]["Put"]["ConditionExpression"].startswith("attribute_not_exists")


def test_snapshot_rejects_oversized_state_before_writing():
    client = FakeDynamo()
    with pytest.raises(ValueError, match="too large"):
        save_operation_snapshot(
            client,
            table_name="core",
            organization_id="org-a",
            event_id="event-1",
            kind="start_list",
            state={"entries": [{"registrationId": "x", "padding": "x" * MAX_OPERATION_STATE_BYTES}]},
            expected_version=0,
        )
    assert client.transactions == []


def test_snapshot_state_is_compact_json():
    client = FakeDynamo()
    save_operation_snapshot(
        client,
        table_name="core",
        organization_id="org-a",
        event_id="event-1",
        kind="start_list",
        state={"draft": {"entries": []}, "history": []},
        expected_version=0,
    )
    item = next(item for key, item in client.items.items() if dict(key)["SK"] == "OPERATIONS#START_LIST#STATE")
    assert json.loads(item["stateJson"]["S"]) == {"draft": {"entries": []}}
    assert int(item["stateBytes"]["N"]) < 1024


def test_snapshot_can_guard_a_related_operation_version():
    client = FakeDynamo()
    save_operation_snapshot(
        client,
        table_name="core",
        organization_id="org-a",
        event_id="event-1",
        kind="start_list",
        state={"draft": {"entries": []}, "history": []},
        expected_version=0,
        operation_version_guard=("allocations", 4),
    )

    actions = client.transactions[0]["TransactItems"]
    assert actions[0]["ConditionCheck"]["Key"]["SK"] == {"S": "OPERATIONS#ALLOCATIONS#STATE"}
    assert actions[0]["ConditionCheck"]["ConditionExpression"] == "#version = :expected"
    assert actions[1]["Put"]["Item"]["SK"] == {"S": "OPERATIONS#START_LIST#STATE"}


def test_typical_thousand_participant_start_list_stays_below_budget():
    client = FakeDynamo()
    entries = [
        {
            "registrationId": f"registration-{index}",
            "groupId": "category-general",
            "groupLabel": "General",
            "position": index,
            "participantName": f"Participant {index}",
            "categoryName": "General",
            "registrationReference": f"SP-{index:04d}",
            "bibNumber": index,
        }
        for index in range(1, 1001)
    ]
    save_operation_snapshot(
        client,
        table_name="core",
        organization_id="org-a",
        event_id="marathon-1",
        kind="start_list",
        state={"published": {"version": 1, "entries": entries}, "history": []},
        expected_version=0,
    )
    item = next(item for key, item in client.items.items() if dict(key)["SK"] == "OPERATIONS#START_LIST#STATE")
    assert int(item["stateBytes"]["N"]) < MAX_OPERATION_STATE_BYTES


def test_typical_thousand_participant_allocations_stays_below_budget():
    client = FakeDynamo()
    items = {
        f"registration-{index}": {
            "allocationNumber": index,
            "status": "published",
            "assignedAt": "2026-12-10T00:00:00Z",
            "updatedAt": "2026-12-10T00:00:00Z",
        }
        for index in range(1, 1001)
    }
    save_operation_snapshot(
        client,
        table_name="core",
        organization_id="org-a",
        event_id="marathon-1",
        kind="allocations",
        state={"items": items, "plan": {"startNumber": 1, "endNumber": 1000}, "history": []},
        expected_version=0,
    )
    item = next(item for key, item in client.items.items() if dict(key)["SK"] == "OPERATIONS#ALLOCATIONS#STATE")
    assert int(item["stateBytes"]["N"]) < MAX_OPERATION_STATE_BYTES


def test_backfill_preview_is_scoped_and_does_not_write():
    client = FakeDynamo()
    lookup_key = tuple(sorted((name, value) for name, value in {"PK": {"S": "UNIQUE#EVENT#event-1"}, "SK": {"S": "OWNER"}}.items()))
    meta_key = tuple(sorted((name, value) for name, value in {"PK": {"S": "ORG#org-a#EVENT#event-1"}, "SK": {"S": "META"}}.items()))
    client.items[tuple((name, value["S"]) for name, value in lookup_key)] = {
        "organizationId": {"S": "org-a"},
    }
    client.items[tuple((name, value["S"]) for name, value in meta_key)] = {
        "version": {"N": "4"},
        "compatibilityJson": {"S": json.dumps({"allocations": {"items": {"r-1": {"allocationNumber": 11}}}, "startList": {"draft": {"entries": [{"registrationId": "r-1"}]}}})},
    }

    result = backfill_event_operations(
        client,
        table="core",
        organization_id="org-a",
        event_id="event-1",
        apply=False,
    )

    assert result["allocationCount"] == 1
    assert result["draftEntryCount"] == 1
    assert result["applied"] is False
    assert client.transactions == []


def test_backfill_snapshot_seed_is_safe_to_retry_after_partial_write():
    client = FakeDynamo()
    state = {"items": {"r-1": {"allocationNumber": 11}}, "history": []}

    _ensure_snapshot(
        client,
        table="core",
        organization_id="org-a",
        event_id="event-1",
        kind="allocations",
        state=state,
    )
    _ensure_snapshot(
        client,
        table="core",
        organization_id="org-a",
        event_id="event-1",
        kind="allocations",
        state=state,
    )

    assert len(client.transactions) == 1
