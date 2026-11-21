from __future__ import annotations

from backend.api.admin import _event_delete_keys


def _s(value: str) -> dict[str, str]:
    return {"S": value}


def _item(pk: str, sk: str, **fields: str) -> dict[str, dict[str, str]]:
    return {
        "PK": _s(pk),
        "SK": _s(sk),
        **{name: _s(value) for name, value in fields.items()},
    }


def test_event_delete_selects_only_archived_event_owned_records() -> None:
    records = [
        _item(
            "ORG#org-1#EVENT#event-1",
            "META",
            entityType="EVENT",
            eventId="event-1",
            organizationId="org-1",
        ),
        _item("UNIQUE#EVENT#event-1", "OWNER", entityType="EVENT_LOOKUP", eventId="event-1"),
        _item("PUBLIC#EVENT#event-1", "META", entityType="EVENT_PUBLIC", eventId="event-1"),
        _item(
            "UNIQUE#REGISTRATION#registration-1",
            "OWNER",
            entityType="REGISTRATION_LOOKUP",
            eventId="event-1",
            registrationId="registration-1",
        ),
        _item(
            "ORG#org-1#REG#registration-1",
            "META",
            entityType="REGISTRATION",
            eventId="event-1",
            registrationId="registration-1",
        ),
        _item(
            "ORG#org-1#ORDER#order-1",
            "META",
            entityType="ORDER",
            eventId="event-1",
            orderId="order-1",
        ),
        _item("WAITLIST#EMAIL#event-1#hash", "META", entityType="WAITLIST_EMAIL_LOCK"),
        _item("ORG#org-2#EVENT#event-2", "META", entityType="EVENT", eventId="event-2", organizationId="org-2"),
        _item("ORG#org-1", "PROFILE", entityType="ORGANIZATION", organizationId="org-1"),
    ]

    keys = {(item["PK"], item["SK"]) for item in _event_delete_keys(records, "event-1", "org-1")}

    assert ("ORG#org-1#EVENT#event-1", "META") in keys
    assert ("UNIQUE#REGISTRATION#registration-1", "OWNER") in keys
    assert ("ORG#org-1#ORDER#order-1", "META") in keys
    assert ("WAITLIST#EMAIL#event-1#hash", "META") in keys
    assert ("ORG#org-2#EVENT#event-2", "META") not in keys
    assert ("ORG#org-1", "PROFILE") not in keys


def test_event_delete_requires_an_event_owned_registration_before_deleting_aggregate() -> None:
    records = [
        _item(
            "ORG#org-1#REG#registration-1",
            "META",
            entityType="REGISTRATION",
            eventId="event-2",
            registrationId="registration-1",
        ),
        _item(
            "ORG#org-1#REG#registration-1",
            "PERSON#PRIMARY",
            entityType="PARTICIPANT_SNAPSHOT",
            registrationId="registration-1",
        ),
    ]

    assert _event_delete_keys(records, "event-1", "org-1") == []
