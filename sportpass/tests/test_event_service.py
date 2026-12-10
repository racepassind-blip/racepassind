from __future__ import annotations

import json
from dataclasses import replace

import pytest

from backend.domain.errors import EventUnavailable
from backend.persistence.event_service import (
    EventDraft,
    create_event,
    get_public_event,
    list_public_events,
    list_organization_events,
    publish_event,
)
from backend.persistence.keys import event_inventory_key, event_lookup_key, event_meta_key


class FakeDynamo:
    def __init__(self):
        self.items = {}
        self.transactions = []
        self.query_response = None

    def get_item(self, **kwargs):
        key = tuple(sorted((name, value["S"]) for name, value in kwargs["Key"].items()))
        return {"Item": self.items[key]} if key in self.items else {}

    def query(self, **kwargs):
        return self.query_response if self.query_response is not None else {"Items": []}

    def transact_write_items(self, **kwargs):
        self.transactions.append(kwargs)
        for operation in kwargs["TransactItems"]:
            put = operation.get("Put")
            if put:
                item = put["Item"]
                key = tuple(sorted((name, value["S"]) for name, value in item.items() if name in {"PK", "SK"}))
                self.items[key] = item
        return {}


def _draft() -> EventDraft:
    return EventDraft(
        name="Asha 5K",
        sport="running",
        starts_at_epoch=2_000,
        ends_at_epoch=4_000,
        registration_start_epoch=1_100,
        registration_end_epoch=1_900,
        capacity=500,
        ticket_name="5K Entry",
        ticket_price_paise=50000,
    )


def test_create_event_writes_canonical_event_ticket_and_inventory_records():
    client = FakeDynamo()

    first = create_event(
        client,
        core_table_name="core",
        organization_id="org-1",
        actor_id="user-1",
        draft=_draft(),
        sportpass_fee_paise=2000,
        fee_bearer="participant",
        pricing_policy_id="default-v1",
        pricing_policy_version=1,
        idempotency_key="event-command-0001",
        now_epoch=1_000,
    )

    assert first.status == "draft"
    assert len(client.transactions) == 1
    assert len(client.transactions[0]["TransactItems"]) == 5
    assert client.transactions[0]["TransactItems"][1]["Put"]["Item"]["registrationOpen"] == {"BOOL": False}
    assert client.transactions[0]["TransactItems"][1]["Put"]["Item"]["operationsStorageVersion"] == {"N": "2"}

    retry = create_event(
        client,
        core_table_name="core",
        organization_id="org-1",
        actor_id="user-1",
        draft=_draft(),
        sportpass_fee_paise=2000,
        fee_bearer="participant",
        pricing_policy_id="default-v1",
        pricing_policy_version=1,
        idempotency_key="event-command-0001",
        now_epoch=1_001,
    )

    assert retry.reused_idempotent_result is True
    assert retry.event_id == first.event_id
    assert len(client.transactions) == 1


def test_new_event_metadata_does_not_embed_operation_rosters():
    client = FakeDynamo()

    create_event(
        client,
        core_table_name="core",
        organization_id="org-1",
        actor_id="user-1",
        draft=replace(_draft(), compatibility={
            "categories": [{"id": "general"}],
            "allocations": {"items": {"registration-1": {"allocationNumber": 1}}},
            "startList": {"draft": {"entries": [{"registrationId": "registration-1"}]}},
        }),
        sportpass_fee_paise=0,
        fee_bearer="participant",
        pricing_policy_id="default-v1",
        pricing_policy_version=1,
        idempotency_key="event-command-roster-boundary",
        now_epoch=1_000,
    )

    event_item = client.transactions[0]["TransactItems"][1]["Put"]["Item"]
    assert json.loads(event_item["compatibilityJson"]["S"]) == {"categories": [{"id": "general"}]}


def test_publish_event_updates_meta_and_lookup_in_one_transaction():
    client = FakeDynamo()
    created = create_event(
        client,
        core_table_name="core",
        organization_id="org-1",
        actor_id="user-1",
        draft=_draft(),
        sportpass_fee_paise=0,
        fee_bearer="participant",
        pricing_policy_id="default-v1",
        pricing_policy_version=1,
        idempotency_key="event-command-0002",
        now_epoch=1_000,
    )

    result = publish_event(
        client,
        core_table_name="core",
        organization_id="org-1",
        event_id=created.event_id,
        now_epoch=1_010,
    )

    assert result.status == "published"
    assert result.version == 2
    assert len(client.transactions) == 2
    operations = client.transactions[1]["TransactItems"]
    assert "Update" in operations[0]
    assert "Update" in operations[1]
    assert "Put" in operations[2]
    assert operations[2]["Put"]["Item"]["G2PK"] == {"S": "PUBLIC#EVENTS"}
    assert operations[2]["Put"]["Item"]["operationsStorageVersion"] == {"N": "2"}


def test_public_event_read_rejects_draft_and_returns_fee_aware_view_after_publish():
    client = FakeDynamo()
    created = create_event(
        client,
        core_table_name="core",
        organization_id="org-1",
        actor_id="user-1",
        draft=_draft(),
        sportpass_fee_paise=2000,
        fee_bearer="participant",
        pricing_policy_id="default-v1",
        pricing_policy_version=1,
        idempotency_key="event-command-0003",
        now_epoch=1_000,
    )

    with pytest.raises(EventUnavailable):
        get_public_event(client, core_table_name="core", event_id=created.event_id)

    lookup_key = tuple(sorted(event_lookup_key(created.event_id).items()))
    meta_key = tuple(sorted(event_meta_key("org-1", created.event_id).items()))
    client.items[lookup_key]["status"] = {"S": "published"}
    client.items[lookup_key]["version"] = {"N": "2"}
    client.items[meta_key]["status"] = {"S": "published"}
    client.items[meta_key]["registrationOpen"] = {"BOOL": True}
    client.items[meta_key]["version"] = {"N": "2"}
    inventory_key = tuple(sorted(event_inventory_key("org-1", created.event_id).items()))
    client.items[inventory_key]["confirmed"] = {"N": "23"}

    view = get_public_event(client, core_table_name="core", event_id=created.event_id)

    assert view.registration_open is True
    assert view.participant_payable_paise == 52000
    assert view.ticket_id == created.ticket_id
    assert view.confirmed_participants == 23


def test_organization_event_list_uses_owner_index_query():
    client = FakeDynamo()
    client.query_response = {
        "Items": [{
            "eventId": {"S": "event-1"},
            "name": {"S": "Asha 5K"},
            "sport": {"S": "running"},
            "status": {"S": "published"},
            "startsAtEpoch": {"N": "2000"},
            "endsAtEpoch": {"N": "4000"},
            "version": {"N": "2"},
        }]
    }

    result = list_organization_events(client, core_table_name="core", organization_id="org-1")

    assert result[0]["eventId"] == "event-1"


def test_public_event_list_reads_published_projection_from_event_index():
    client = FakeDynamo()
    client.query_response = {
        "Items": [{
            "eventId": {"S": "event-1"},
            "organizationId": {"S": "org-1"},
            "name": {"S": "Asha 5K"},
            "sport": {"S": "running"},
            "status": {"S": "published"},
            "registrationOpen": {"BOOL": True},
            "startsAtEpoch": {"N": "2000"},
            "endsAtEpoch": {"N": "4000"},
            "registrationStartEpoch": {"N": "1100"},
            "registrationEndEpoch": {"N": "1900"},
            "capacity": {"N": "500"},
            "ticketId": {"S": "ticket-1"},
            "ticketName": {"S": "5K Entry"},
            "ticketPricePaise": {"N": "50000"},
            "sportpassFeePaise": {"N": "2000"},
            "feeBearer": {"S": "participant"},
            "currency": {"S": "INR"},
            "pricingPolicyId": {"S": "default-v1"},
            "pricingPolicyVersion": {"N": "1"},
            "version": {"N": "2"},
        }],
        "LastEvaluatedKey": {
            "PK": {"S": "PUBLIC#EVENT#event-1"},
            "SK": {"S": "META"},
            "G2PK": {"S": "PUBLIC#EVENTS"},
            "G2SK": {"S": "0000000002000#event-1"},
        },
    }

    page = list_public_events(client, core_table_name="core", now_epoch=1_000)

    assert page.events[0].event_id == "event-1"
    assert page.events[0].participant_payable_paise == 52000
    assert page.next_key == {
        "PK": "PUBLIC#EVENT#event-1",
        "SK": "META",
        "G2PK": "PUBLIC#EVENTS",
        "G2SK": "0000000002000#event-1",
    }


def test_event_rejects_zero_percent_partial_refund_policy():
    client = FakeDynamo()
    draft = replace(
        _draft(),
        refund_policy_type="partial_refund",
        refund_cutoff_at_epoch=1_500,
        refund_percentage=0,
    )

    with pytest.raises(EventUnavailable, match="refund percentage is invalid"):
        create_event(
            client,
            core_table_name="core",
            organization_id="org-1",
            actor_id="user-1",
            draft=draft,
            sportpass_fee_paise=0,
            fee_bearer="participant",
            pricing_policy_id="default-v1",
            pricing_policy_version=1,
            idempotency_key="event-command-invalid-refund",
            now_epoch=1_000,
        )
