from __future__ import annotations

from backend.integration.notification_result_consumer import _process_record


class _Core:
    def __init__(self) -> None:
        self.items = {
            ("ORG#org-1#OUTBOX#notification-1", "META"): {"status": {"S": "dispatched"}}
        }
        self.updates = []

    def get_item(self, **kwargs):
        key = kwargs["Key"]
        return {"Item": self.items.get((key["PK"]["S"], key["SK"]["S"]))}

    def update_item(self, **kwargs):
        self.updates.append(kwargs)


def test_result_consumer_reconciles_notification_to_core_intent(monkeypatch):
    monkeypatch.setenv("CORE_TABLE_NAME", "core")
    client = _Core()

    _process_record(client, {"body": '{"event_type":"NotificationSent","tenant_id":"org-1","causation_id":"notification-1","provider_message_id":"provider-1"}'})

    assert client.updates[0]["ExpressionAttributeValues"][":status"] == {"S": "sent"}
    assert client.updates[0]["ExpressionAttributeValues"][":providerMessageId"] == {"S": "provider-1"}


def test_result_consumer_ignores_provider_only_test_without_core_intent(monkeypatch):
    monkeypatch.setenv("CORE_TABLE_NAME", "core")
    client = _Core()

    _process_record(client, {"body": '{"event_type":"NotificationSent","tenant_id":"platform","causation_id":"admin-test-1"}'})

    assert client.updates == []
