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


class _ConditionalFailure(Exception):
    response = {"Error": {"Code": "ConditionalCheckFailedException"}}


class _ProjectionCore:
    def __init__(self, *, channel: str = "email", template: str = "registration.confirmed", current_intent: str | None = None) -> None:
        self.items = {
            ("ORG#org-1#OUTBOX#notification-1", "META"): {
                "status": {"S": "dispatched"},
                "registrationId": {"S": "registration-1"},
                "notificationChannel": {"S": channel},
                "notificationTemplateId": {"S": template},
            },
            ("ORG#org-1#REG#registration-1", "META"): {
                **({"emailStatusIntentId": {"S": current_intent}} if current_intent else {}),
            },
        }
        self.updates = []

    def get_item(self, **kwargs):
        key = kwargs["Key"]
        return {"Item": self.items.get((key["PK"]["S"], key["SK"]["S"]))}

    def update_item(self, **kwargs):
        self.updates.append(kwargs)
        key = kwargs["Key"]
        if key["SK"]["S"] == "META" and "#REG#" in key["PK"]["S"]:
            expected = kwargs["ExpressionAttributeValues"].get(":expectedIntentId")
            current = self.items[(key["PK"]["S"], key["SK"]["S"])].get("emailStatusIntentId")
            if expected and current and current != expected:
                raise _ConditionalFailure()
            values = kwargs["ExpressionAttributeValues"]
            self.items[(key["PK"]["S"], key["SK"]["S"])].update({
                "emailStatus": values[":status"],
                "emailStatusIntentId": values[":intentId"],
            })
            return
        current = self.items[(key["PK"]["S"], key["SK"]["S"])].get("status")
        if current not in ({"S": "pending"}, {"S": "dispatched"}):
            raise _ConditionalFailure()
        self.items[(key["PK"]["S"], key["SK"]["S"])]["status"] = kwargs["ExpressionAttributeValues"][":status"]


def test_result_consumer_projects_each_terminal_confirmation_status(monkeypatch):
    monkeypatch.setenv("CORE_TABLE_NAME", "core")
    for event_type, expected in {
        "NotificationSent": "SENT",
        "NotificationFailed": "FAILED",
        "NotificationNeedsReview": "NEEDS_REVIEW",
        "NotificationSuppressed": "SUPPRESSED",
    }.items():
        client = _ProjectionCore()
        _process_record(client, {"body": f'{{"event_type":"{event_type}","tenant_id":"org-1","causation_id":"notification-1"}}'})
        projection = client.items[("ORG#org-1#REG#registration-1", "META")]
        assert projection["emailStatus"] == {"S": expected}
        assert projection["emailStatusIntentId"] == {"S": "notification-1"}


def test_result_consumer_does_not_project_whatsapp_or_non_confirmation_events(monkeypatch):
    monkeypatch.setenv("CORE_TABLE_NAME", "core")
    for channel, template in (("whatsapp", "registration.confirmed"), ("email", "registration.cancelled")):
        client = _ProjectionCore(channel=channel, template=template)
        _process_record(client, {"body": '{"event_type":"NotificationSent","tenant_id":"org-1","causation_id":"notification-1"}'})
        assert "emailStatus" not in client.items[("ORG#org-1#REG#registration-1", "META")]


def test_result_consumer_ignores_duplicate_and_stale_terminal_results(monkeypatch):
    monkeypatch.setenv("CORE_TABLE_NAME", "core")
    duplicate = _ProjectionCore()
    event = {"body": '{"event_type":"NotificationSent","tenant_id":"org-1","causation_id":"notification-1"}'}
    _process_record(duplicate, event)
    _process_record(duplicate, event)
    assert duplicate.items[("ORG#org-1#REG#registration-1", "META")]["emailStatus"] == {"S": "SENT"}

    stale = _ProjectionCore(current_intent="new-resend")
    _process_record(stale, event)
    assert "emailStatus" not in stale.items[("ORG#org-1#REG#registration-1", "META")]
