from __future__ import annotations

import json

from backend.integration.ticket_command_publisher import _process_record


class Core:
    def __init__(self):
        self.updates = []

    def update_item(self, **kwargs):
        self.updates.append(kwargs)


class Sqs:
    def __init__(self):
        self.messages = []

    def send_message(self, **kwargs):
        self.messages.append(kwargs)


def test_ticket_outbox_publishes_bounded_worker_command(monkeypatch):
    monkeypatch.setenv("CORE_TABLE_NAME", "core")
    monkeypatch.setenv("TICKET_QUEUE_URL", "tickets")
    core = Core()
    sqs = Sqs()
    _process_record(
        core,
        sqs,
        {
            "eventName": "INSERT",
            "dynamodb": {
                "NewImage": {
                    "PK": {"S": "ORG#org-1#OUTBOX#ticket-1"},
                    "SK": {"S": "META"},
                    "entityType": {"S": "JOB_INTENT"},
                    "jobType": {"S": "ISSUE_TICKET"},
                    "status": {"S": "pending"},
                    "outboxId": {"S": "ticket-1"},
                    "orgId": {"S": "org-1"},
                    "eventId": {"S": "event-1"},
                    "registrationId": {"S": "registration-1"},
                    "orderId": {"S": "order-1"},
                }
            },
        },
    )

    assert json.loads(sqs.messages[0]["MessageBody"]) == {
        "outbox_id": "ticket-1",
        "org_id": "org-1",
        "event_id": "event-1",
        "registration_id": "registration-1",
        "order_id": "order-1",
    }
    assert core.updates[0]["ExpressionAttributeValues"][":dispatched"] == {"S": "dispatched"}
