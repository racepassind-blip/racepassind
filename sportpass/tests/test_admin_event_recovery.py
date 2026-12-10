from __future__ import annotations

import json

from backend.api.admin import EventDeletionInProgress, _claim_event_deletion, _delete_versioned_s3_prefix, _event_delete_keys
from backend.api.admin import _send_notification_cancellation
from notification_service.notification_domain.contracts import CancelNotificationCommand, parse_command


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


def test_event_delete_removes_snapshot_rows_from_the_registration_partition() -> None:
    records = [
        _item(
            "ORG#org-1#REG#registration-1",
            "META",
            entityType="REGISTRATION",
            eventId="event-1",
            registrationId="registration-1",
        ),
        _item(
            "ORG#org-1#REG#registration-1",
            "PERSON#PRIMARY",
            entityType="PARTICIPANT_SNAPSHOT",
            fullName="Runner",
        ),
    ]

    keys = {(item["PK"], item["SK"]) for item in _event_delete_keys(records, "event-1", "org-1")}

    assert ("ORG#org-1#REG#registration-1", "META") in keys
    assert ("ORG#org-1#REG#registration-1", "PERSON#PRIMARY") in keys


def test_event_delete_keeps_its_resumable_marker_and_cancels_dispatched_notifications(monkeypatch) -> None:
    marker = _item(
        "EVENT_DELETE#event-1",
        "STATE",
        entityType="EVENT_DELETION",
        eventId="event-1",
        status="in_progress",
    )
    notification = _item(
        "ORG#org-1#OUTBOX#notification-1",
        "META",
        entityType="JOB_INTENT",
        eventId="event-1",
        orgId="org-1",
        outboxId="notification-1",
        notificationChannel="email",
        notificationDedupeKey="registration-confirmed-registration-1",
        orderId="order-1",
        status="dispatched",
    )
    keys = {(item["PK"], item["SK"]) for item in _event_delete_keys([marker, notification], "event-1", "org-1")}
    assert ("EVENT_DELETE#event-1", "STATE") not in keys

    class FakeQueue:
        def __init__(self) -> None:
            self.messages: list[str] = []

        def send_message(self, **kwargs):
            self.messages.append(kwargs["MessageBody"])

    monkeypatch.setenv("NOTIFICATION_COMMAND_QUEUE_URL", "https://sqs.example/notifications")
    queue = FakeQueue()
    _send_notification_cancellation(queue, notification, "event-1")
    command = parse_command(json.loads(queue.messages[0]))
    assert isinstance(command, CancelNotificationCommand)
    assert command.reason == "event_deletion"
    assert command.job_id.startswith("notif-")


def test_event_delete_claim_rejects_a_second_fresh_worker() -> None:
    class FakeDynamo:
        def __init__(self) -> None:
            self.item = None

        def get_item(self, **_kwargs):
            return {"Item": self.item} if self.item is not None else {}

        def put_item(self, **kwargs):
            if self.item is not None:
                error = RuntimeError("conditional failure")
                error.response = {"Error": {"Code": "ConditionalCheckFailedException"}}
                raise error
            self.item = kwargs["Item"]

    client = FakeDynamo()
    _claim_event_deletion(client, "core", "event-1", "org-1", "Race", None)
    assert client.item["status"] == {"S": "in_progress"}
    try:
        _claim_event_deletion(client, "core", "event-1", "org-1", "Race", client.item)
    except EventDeletionInProgress:
        pass
    else:
        raise AssertionError("a fresh deletion claim must be rejected")


def test_event_delete_does_not_delete_a_cross_event_order_partition() -> None:
    records = [
        _item(
            "ORG#org-1#REG#registration-1",
            "META",
            entityType="REGISTRATION",
            eventId="event-1",
            registrationId="registration-1",
            orderId="order-1",
        ),
        _item(
            "ORG#org-1#ORDER#order-1",
            "META",
            entityType="ORDER",
            eventId="event-1",
            orderId="order-1",
            paymentStatus="free",
        ),
        _item(
            "ORG#org-1#ORDER#order-1",
            "ITEM#event-2",
            entityType="ORDER_ITEM",
            eventId="event-2",
            orderId="order-1",
        ),
    ]

    keys = {(item["PK"], item["SK"]) for item in _event_delete_keys(records, "event-1", "org-1")}

    assert ("ORG#org-1#REG#registration-1", "META") in keys
    assert not any(pk == "ORG#org-1#ORDER#order-1" for pk, _ in keys)


def test_versioned_s3_prefix_deletes_versions_and_delete_markers() -> None:
    class FakeS3:
        def __init__(self) -> None:
            self.deleted: list[dict[str, str]] = []

        def get_paginator(self, _name: str):
            return self

        def paginate(self, **_kwargs):
            return [{
                "Versions": [{"Key": "tickets/org-1/event-1/a.pdf", "VersionId": "v1"}],
                "DeleteMarkers": [{"Key": "tickets/org-1/event-1/a.pdf", "VersionId": "v2"}],
            }]

        def delete_objects(self, **kwargs):
            self.deleted.extend(kwargs["Delete"]["Objects"])

    client = FakeS3()
    assert _delete_versioned_s3_prefix(client, "tickets", "tickets/org-1/event-1/") == 2
    assert {item["VersionId"] for item in client.deleted} == {"v1", "v2"}
