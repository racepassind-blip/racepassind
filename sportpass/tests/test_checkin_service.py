from __future__ import annotations

import pytest

from backend.domain.errors import RegistrationUnavailable
from backend.persistence.checkin_service import check_in_registration
from backend.persistence.keys import (
    checkin_key,
    event_meta_key,
    event_operations_state_key,
    issued_ticket_key,
    order_meta_key,
    registration_lookup_key,
    registration_meta_key,
    ticket_lookup_key,
)
from backend.ticket_pdf import signed_ticket_token


class FakeDynamo:
    def __init__(self, items):
        self.items = items
        self.transactions = []

    def get_item(self, **kwargs):
        key = tuple(sorted((name, value["S"]) for name, value in kwargs["Key"].items()))
        return {"Item": self.items[key]} if key in self.items else {}

    def transact_write_items(self, **kwargs):
        self.transactions.append(kwargs)


def _s(value: str):
    return {"S": value}


def _n(value: int):
    return {"N": str(value)}


def _key(key):
    return tuple(sorted(key.items()))


def _records():
    org_id = "org-1"
    event_id = "event-1"
    registration_id = "registration-1"
    order_id = "order-1"
    event_ticket_id = "ticket-event-1"
    issued_ticket_id = "ticket-registration-1"
    return {
        _key(registration_lookup_key(registration_id)): {
            "orgId": _s(org_id), "eventId": _s(event_id), "orderId": _s(order_id),
        },
        _key(registration_meta_key(org_id, registration_id)): {
            "eventId": _s(event_id), "ticketId": _s(event_ticket_id), "status": _s("confirmed"),
            "version": _n(2),
        },
        _key(order_meta_key(org_id, order_id)): {
            "eventId": _s(event_id), "status": _s("confirmed"),
        },
        _key(event_meta_key(org_id, event_id)): {
            "status": _s("published"), "version": _n(3), "endsAtEpoch": _n(2_000),
        },
        _key(ticket_lookup_key(issued_ticket_id)): {
            "registrationId": _s(registration_id), "orgId": _s(org_id), "eventId": _s(event_id),
        },
        _key(issued_ticket_key(org_id, registration_id)): {
            "status": _s("ready"), "version": _n(1), "ticketId": _s(issued_ticket_id),
        },
    }


def test_qr_checkin_updates_registration_and_creates_unique_admission_record():
    client = FakeDynamo(_records())
    token = signed_ticket_token(
        ticket_id="ticket-registration-1",
        registration_id="registration-1",
        version=1,
        secret="s" * 32,
    )

    result = check_in_registration(
        client,
        core_table_name="core",
        organization_id="org-1",
        event_id="event-1",
        actor_id="organizer-1",
        qr_token=token,
        ticket_signing_secret="s" * 32,
        device_id="scanner-1",
        now_epoch=1_900,
    )

    assert result.status == "checked_in"
    assert result.duplicate is False
    assert len(client.transactions) == 1
    actions = client.transactions[0]["TransactItems"]
    assert actions[0]["ConditionCheck"]["Key"]["SK"] == {"S": "META"}
    assert actions[1]["Update"]["ExpressionAttributeValues"][":checkedIn"] == {"S": "checked_in"}
    assert actions[2]["Put"]["Item"]["SK"] == {"S": "CHECKIN#START"}


def test_normalized_checkin_advances_allocation_guard_version():
    records = _records()
    records[_key(event_meta_key("org-1", "event-1"))]["operationsStorageVersion"] = _n(2)
    records[_key(event_operations_state_key("org-1", "event-1", "allocations"))] = {
        "version": _n(7),
        "stateJson": _s('{"items":{},"plan":null}'),
    }
    client = FakeDynamo(records)

    result = check_in_registration(
        client,
        core_table_name="core",
        organization_id="org-1",
        event_id="event-1",
        actor_id="organizer-1",
        registration_id="registration-1",
        now_epoch=1_900,
    )

    assert result.status == "checked_in"
    allocation_guard = client.transactions[0]["TransactItems"][1]["Update"]
    assert allocation_guard["Key"]["SK"] == {"S": "OPERATIONS#ALLOCATIONS#STATE"}
    assert allocation_guard["ConditionExpression"] == "#version = :allocationVersion"
    assert allocation_guard["ExpressionAttributeValues"][":allocationVersion"] == {"N": "7"}


def test_normalized_checkin_initializes_missing_allocation_guard_state():
    records = _records()
    records[_key(event_meta_key("org-1", "event-1"))]["operationsStorageVersion"] = _n(2)
    client = FakeDynamo(records)

    check_in_registration(
        client,
        core_table_name="core",
        organization_id="org-1",
        event_id="event-1",
        actor_id="organizer-1",
        registration_id="registration-1",
        now_epoch=1_900,
    )

    allocation_guard = client.transactions[0]["TransactItems"][1]["Put"]
    assert allocation_guard["Item"]["version"] == {"N": "1"}
    assert allocation_guard["ConditionExpression"] == "attribute_not_exists(PK)"


def test_manual_retry_returns_duplicate_without_a_second_transaction():
    records = _records()
    records[_key(checkin_key("org-1", "registration-1"))] = {
        "checkedInAtEpoch": _n(1_800),
    }
    client = FakeDynamo(records)

    result = check_in_registration(
        client,
        core_table_name="core",
        organization_id="org-1",
        event_id="event-1",
        actor_id="organizer-1",
        registration_id="registration-1",
        now_epoch=1_900,
    )

    assert result.status == "already_checked_in"
    assert result.duplicate is True
    assert result.checked_in_at_epoch == 1_800
    assert client.transactions == []


def test_qr_checkin_rejects_a_ticket_bound_to_another_registration():
    client = FakeDynamo(_records())
    token = signed_ticket_token(
        ticket_id="ticket-registration-1",
        registration_id="registration-2",
        version=1,
        secret="s" * 32,
    )

    with pytest.raises(RegistrationUnavailable, match="registration is not available"):
        check_in_registration(
            client,
            core_table_name="core",
            organization_id="org-1",
            event_id="event-1",
            actor_id="organizer-1",
            qr_token=token,
            ticket_signing_secret="s" * 32,
            now_epoch=1_900,
        )


def test_checkin_rejects_cancelled_registration():
    records = _records()
    records[_key(registration_meta_key("org-1", "registration-1"))]["status"] = _s("cancelled")
    client = FakeDynamo(records)

    with pytest.raises(RegistrationUnavailable, match="not eligible"):
        check_in_registration(
            client,
            core_table_name="core",
            organization_id="org-1",
            event_id="event-1",
            actor_id="organizer-1",
            registration_id="registration-1",
            now_epoch=1_900,
        )


@pytest.mark.parametrize("org_id,event_id", [("other-org", "event-1"), ("org-1", "other-event")])
def test_short_reference_cannot_cross_organization_or_event(org_id, event_id):
    from backend.reference_ids import registration_reference
    from backend.persistence.keys import registration_reference_key

    records = _records()
    reference = registration_reference("registration-1")
    records[_key(registration_reference_key(reference))] = {"registrationId": _s("registration-1")}
    records[_key(registration_lookup_key("registration-1"))]["registrationReference"] = _s(reference)
    client = FakeDynamo(records)
    with pytest.raises(RegistrationUnavailable):
        check_in_registration(client, core_table_name="core", organization_id=org_id, event_id=event_id, actor_id="organizer-1", registration_id=reference, now_epoch=1_900)
    assert client.transactions == []


def test_short_reference_checkin_preserves_canonical_id_and_saved_reference():
    from backend.reference_ids import registration_reference
    from backend.persistence.keys import registration_reference_key

    records = _records()
    reference = registration_reference("registration-1")
    records[_key(registration_reference_key(reference))] = {"registrationId": _s("registration-1")}
    records[_key(registration_lookup_key("registration-1"))]["registrationReference"] = _s(reference)
    records[_key(registration_meta_key("org-1", "registration-1"))]["registrationReference"] = _s(reference)
    client = FakeDynamo(records)
    result = check_in_registration(client, core_table_name="core", organization_id="org-1", event_id="event-1", actor_id="organizer-1", registration_id=reference.lower(), now_epoch=1_900)
    assert result.registration_id == "registration-1"
    saved = client.transactions[0]["TransactItems"][2]["Put"]["Item"]
    assert saved["registrationReference"] == _s(reference)
    assert saved["PK"] == _s("ORG#org-1#REG#registration-1")
