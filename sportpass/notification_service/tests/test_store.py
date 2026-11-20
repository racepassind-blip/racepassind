from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from notification_service.notification_domain.contracts import NotificationEnvelope, SendNotificationCommand
from notification_service.notification_domain.errors import NotificationConflict
from notification_service.notification_persistence.store import NotificationStore


class ConditionalFailure(Exception):
    response = {"Error": {"Code": "ConditionalCheckFailedException"}}


class FakeDynamo:
    def __init__(self) -> None:
        self.items: dict[tuple[tuple[str, str], ...], dict[str, Any]] = {}

    def put_item(self, **kwargs: Any) -> dict[str, Any]:
        key = _key(kwargs["Item"])
        if kwargs.get("ConditionExpression") and key in self.items:
            raise ConditionalFailure()
        self.items[key] = kwargs["Item"]
        return {}

    def get_item(self, **kwargs: Any) -> dict[str, Any]:
        item = self.items.get(_key(kwargs["Key"]))
        return {"Item": item} if item is not None else {}

    def update_item(self, **kwargs: Any) -> dict[str, Any]:
        raise NotImplementedError

    def transact_write_items(self, **kwargs: Any) -> dict[str, Any]:
        raise NotImplementedError

    def query(self, **kwargs: Any) -> dict[str, Any]:
        return {"Items": []}


def _key(item: dict[str, Any]) -> tuple[tuple[str, str], ...]:
    return tuple(sorted((name, value["S"]) for name, value in item.items() if name in {"PK", "SK"}))


def _command(digest: str = "0" * 64) -> SendNotificationCommand:
    envelope = NotificationEnvelope(1, "command-1", "sportpass", "org-1", "order-1", "outbox-1", 1_700_000_000, "notification-1", digest)
    return SendNotificationCommand(
        envelope=envelope,
        template_id="registration.confirmed",
        template_version=1,
        channel="email",
        locale="en-in",
        purpose="transactional",
        recipient_ref="user-1",
        email="runner@example.com",
        phone=None,
        variables={"event_name": "Asha 5K", "participant_name": "Asha", "order_id": "order-1", "ticket_url": "https://sportpassindia.com/tickets/reg-1"},
        expires_at_epoch=2_000_000_000,
        dedupe_key="registration-confirmed-reg-1",
    )


def test_accept_is_idempotent_and_rejects_changed_payload():
    client = FakeDynamo()
    store = NotificationStore(client, "notifications")
    command = _command()
    first = store.accept(command, now_epoch=1_700_000_001)
    second = store.accept(command, now_epoch=1_700_000_002)

    assert first.created is True
    assert second.created is False
    assert second.status == "queued"

    changed_variables = {**command.variables, "participant_name": "Other runner"}
    changed = replace(command, variables=changed_variables)
    with pytest.raises(NotificationConflict):
        store.accept(changed, now_epoch=1_700_000_003)
