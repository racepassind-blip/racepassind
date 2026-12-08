from __future__ import annotations

import pytest

from backend.persistence.keys import event_lookup_key, registration_meta_key
from backend.persistence.registration_roster_service import _row, list_event_registrations


class FakeDynamo:
    def __init__(self):
        self.items = {}
        self.query_response = {"Items": []}
        self.batch_response = {"Responses": {"core": []}}
        self.queries = []

    def get_item(self, **kwargs):
        key = tuple(sorted((name, value["S"]) for name, value in kwargs["Key"].items()))
        return {"Item": self.items[key]} if key in self.items else {}

    def query(self, **kwargs):
        self.queries.append(kwargs)
        return self.query_response

    def batch_get_item(self, **kwargs):
        return self.batch_response


def _key(key):
    return tuple(sorted(key.items()))


def _s(value):
    return {"S": value}


def _n(value):
    return {"N": str(value)}


def test_roster_is_event_scoped_and_fetches_private_participant_snapshots():
    client = FakeDynamo()
    client.items[_key(event_lookup_key("event-1"))] = {"organizationId": _s("org-1")}
    client.query_response = {
        "Items": [{
            "registrationId": _s("registration-1"),
            "orderId": _s("order-1"),
            "ticketId": _s("ticket-event-1"),
            "participantId": _s("user-1"),
            "status": _s("confirmed"),
            "paymentStatus": _s("captured"),
            "createdAtEpoch": _n(1_700),
        }],
        "LastEvaluatedKey": {
            "PK": _s("ORG#org-1#REG#registration-1"),
            "SK": _s("META"),
            "G2PK": _s("ORG#org-1#EVENT#event-1#REGS"),
            "G2SK": _s("0000000001700#registration-1"),
        },
    }
    client.batch_response = {"Responses": {"core": [{
        "PK": _s("ORG#org-1#REG#registration-1"),
        "SK": _s("PERSON#PRIMARY"),
        "fullName": _s("Asha Rao"),
        "email": _s("asha@example.com"),
        "phone": _s("9876543210"),
    }]}}

    result = list_event_registrations(
        client,
        core_table_name="core",
        organization_id="org-1",
        event_id="event-1",
        limit=10,
    )

    assert result["registrations"][0]["participant"] == {
        "fullName": "Asha Rao", "email": "asha@example.com", "phone": "9876543210",
    }
    assert result["registrations"][0]["checkInStatus"] is None
    assert result["nextCursor"]
    assert client.queries[0]["ExpressionAttributeValues"][":g2pk"] == {"S": "ORG#org-1#EVENT#event-1#REGS"}


def test_roster_rejects_cursor_bound_to_another_event():
    client = FakeDynamo()
    client.items[_key(event_lookup_key("event-1"))] = {"organizationId": _s("org-1")}
    with pytest.raises(ValueError, match="cursor is invalid"):
        list_event_registrations(
            client,
            core_table_name="core",
            organization_id="org-1",
            event_id="event-1",
            cursor="eyJldmVudFBhcnRpdGlvbiI6Ik9SRyNvcmdfMSNFVkVOVCNldmVudC0yI1JFR1MiLCJsYXN0S2V5Ijp7fX0",
        )


@pytest.mark.parametrize("status", ["QUEUED", "SENT", "FAILED", "NEEDS_REVIEW", "SUPPRESSED"])
def test_roster_serializes_public_email_status(status):
    row = _row(
        {
            "registrationId": _s("registration-1"),
            "orderId": _s("order-1"),
            "ticketId": _s("ticket-1"),
            "participantId": _s("user-1"),
            "status": _s("confirmed"),
            "paymentStatus": _s("captured"),
            "createdAtEpoch": _n(1_700),
            "emailStatus": _s(status),
        },
        {},
    )

    assert row["emailStatus"] == status
