from __future__ import annotations

import json
import os

from backend.integration.notification_command_publisher import _process_record
from notification_service.notification_domain.contracts import SendNotificationCommand, parse_command


class _Core:
    def __init__(self) -> None:
        self.updates = []

    def update_item(self, **kwargs):
        self.updates.append(kwargs)

    def get_item(self, **kwargs):
        return {"Item": {"enabled": {"BOOL": True}, "whatsappEnabled": {"BOOL": False}}}


class _Sqs:
    def __init__(self) -> None:
        self.messages = []

    def send_message(self, **kwargs):
        self.messages.append(kwargs)


def _image() -> dict[str, dict[str, str]]:
    return {
        "PK": {"S": "ORG#org-1#OUTBOX#notification-1"},
        "SK": {"S": "META"},
        "entityType": {"S": "JOB_INTENT"},
        "jobType": {"S": "SEND_NOTIFICATION"},
        "status": {"S": "pending"},
        "orgId": {"S": "org-1"},
        "eventId": {"S": "event-1"},
        "orderId": {"S": "order-1"},
        "registrationId": {"S": "registration-1"},
        "outboxId": {"S": "notification-1"},
        "notificationTemplateId": {"S": "registration.confirmed"},
        "notificationTemplateVersion": {"N": "1"},
        "notificationChannel": {"S": "email"},
        "notificationLocale": {"S": "en-in"},
        "notificationPurpose": {"S": "transactional"},
        "notificationRecipientRef": {"S": "user-1"},
        "notificationEmail": {"S": "asha@example.com"},
        "notificationVariablesJson": {
            "S": json.dumps({
                "event_name": "Asha 5K",
                "participant_name": "Asha Rao",
                "order_id": "order-1",
                "ticket_url": "https://sportpassindia.com/registrations/reg-1",
            }, sort_keys=True, separators=(",", ":")),
        },
        "notificationExpiresAtEpoch": {"N": "2000000000"},
        "notificationDedupeKey": {"S": "registration-confirmed-reg-1"},
    }


def test_core_notification_outbox_publishes_valid_versioned_command(monkeypatch):
    monkeypatch.setenv("CORE_TABLE_NAME", "core")
    monkeypatch.setenv("NOTIFICATION_COMMAND_QUEUE_URL", "notification-commands")
    core = _Core()
    sqs = _Sqs()

    _process_record(core, sqs, {"eventName": "INSERT", "dynamodb": {"NewImage": _image()}})

    message = parse_command(json.loads(sqs.messages[0]["MessageBody"]))
    assert isinstance(message, SendNotificationCommand)
    assert message.template_id == "registration.confirmed"
    assert message.email == "asha@example.com"
    assert core.updates[0]["ExpressionAttributeValues"][":dispatched"] == {"S": "dispatched"}


def test_core_notification_outbox_publishes_ticket_attachment_reference(monkeypatch):
    monkeypatch.setenv("CORE_TABLE_NAME", "core")
    monkeypatch.setenv("NOTIFICATION_COMMAND_QUEUE_URL", "notification-commands")
    core = _Core()
    sqs = _Sqs()
    image = _image()
    image.update(
        {
            "notificationAttachmentBucket": {"S": "sportpass-dev-tickets"},
            "notificationAttachmentKey": {"S": "tickets/org-1/reg-1/ticket-v1.pdf"},
            "notificationAttachmentFilename": {"S": "sportpass-reg-1.pdf"},
            "notificationAttachmentContentType": {"S": "application/pdf"},
        }
    )

    _process_record(core, sqs, {"eventName": "INSERT", "dynamodb": {"NewImage": image}})

    message = parse_command(json.loads(sqs.messages[0]["MessageBody"]))
    assert isinstance(message, SendNotificationCommand)
    assert message.attachment is not None
    assert message.attachment.filename == "sportpass-reg-1.pdf"


def test_core_notification_outbox_suppresses_paused_email(monkeypatch):
    monkeypatch.setenv("CORE_TABLE_NAME", "core")
    monkeypatch.setenv("NOTIFICATION_COMMAND_QUEUE_URL", "notification-commands")
    core = _Core()
    core.get_item = lambda **kwargs: {"Item": {"enabled": {"BOOL": False}, "whatsappEnabled": {"BOOL": False}}}
    sqs = _Sqs()

    _process_record(core, sqs, {"eventName": "INSERT", "dynamodb": {"NewImage": _image()}})

    assert sqs.messages == []
    assert core.updates[0]["ExpressionAttributeValues"][":suppressed"] == {"S": "suppressed"}
    assert core.updates[1]["ExpressionAttributeValues"][":status"] == {"S": "SUPPRESSED"}
