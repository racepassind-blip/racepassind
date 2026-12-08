from __future__ import annotations

import json

from backend.integration import ticket_worker
from backend.persistence.keys import event_meta_key, order_meta_key, registration_meta_key, ticket_meta_key


def _s(value: str) -> dict[str, str]:
    return {"S": value}


def _n(value: int) -> dict[str, str]:
    return {"N": str(value)}


def _key(key: dict[str, str]) -> tuple[tuple[str, str], ...]:
    return tuple(sorted(key.items()))


class FakeDynamo:
    def __init__(self, items: dict[tuple[tuple[str, str], ...], dict[str, dict[str, str]]]):
        self.items = items
        self.transactions: list[dict[str, object]] = []

    def get_item(self, *, Key, **kwargs):
        key = _key({name: value["S"] for name, value in Key.items()})
        item = self.items.get(key)
        return {"Item": item} if item is not None else {}

    def transact_write_items(self, **kwargs):
        self.transactions.append(kwargs)


class FakeS3:
    def __init__(self):
        self.puts: list[dict[str, object]] = []

    def put_object(self, **kwargs):
        self.puts.append(kwargs)


def test_ticket_worker_stores_only_the_pdf_artifact(monkeypatch):
    org_id = "org-1"
    event_id = "event-1"
    registration_id = "registration-1"
    order_id = "order-1"
    ticket_id = "ticket-1"
    registration_key = registration_meta_key(org_id, registration_id)
    items = {
        _key(registration_key): {
            "registrationId": _s(registration_id),
            "registrationReference": _s("SP-ABCD-2345"),
            "orgId": _s(org_id),
            "eventId": _s(event_id),
            "orderId": _s(order_id),
            "participantId": _s("participant-1"),
            "ticketId": _s(ticket_id),
            "status": _s("confirmed"),
            "participantCount": _n(1),
        },
        _key(registration_key | {"SK": "PERSON#PRIMARY"}): {
            "fullName": _s("Asha Rao"),
            "email": _s("asha@example.com"),
            "phone": _s("9876543210"),
            "selectionsJson": _s("{}"),
        },
        _key(order_meta_key(org_id, order_id)): {
            "status": _s("confirmed"),
            "paymentStatus": _s("free"),
            "participantPayablePaise": _n(0),
            "currency": _s("INR"),
        },
        _key(event_meta_key(org_id, event_id)): {
            "name": _s("Asha 5K"),
            "startsAtEpoch": _n(1_700_000_000),
            "endsAtEpoch": _n(1_700_000_100),
            "compatibilityJson": _s("{}"),
        },
        _key(ticket_meta_key(org_id, event_id, ticket_id)): {"name": _s("5K Entry")},
    }
    dynamodb = FakeDynamo(items)
    s3 = FakeS3()
    monkeypatch.setenv("CORE_TABLE_NAME", "core")
    monkeypatch.setenv("TICKETS_BUCKET", "tickets")
    monkeypatch.setattr(ticket_worker, "ticket_signing_secret", lambda: "s" * 32)
    rendered = []
    monkeypatch.setattr(ticket_worker, "render_ticket_pdf", lambda **kwargs: rendered.append(kwargs) or b"%PDF-1.7")

    ticket_worker._process_record(
        dynamodb,
        s3,
        {
            "body": json.dumps({
                "outbox_id": "ticket-job-1",
                "org_id": org_id,
                "event_id": event_id,
                "registration_id": registration_id,
                "order_id": order_id,
            })
        },
    )

    assert len(s3.puts) == 1
    retention_until = 1_700_000_100 + 90 * 24 * 60 * 60
    assert s3.puts[0]["Key"] == f"tickets/{org_id}/{event_id}/expires-{retention_until}/{registration_id}/ticket-v1.pdf"
    assert s3.puts[0]["ContentType"] == "application/pdf"
    ticket_item = dynamodb.transactions[0]["TransactItems"][0]["Put"]["Item"]
    assert ticket_item["retentionUntilEpoch"] == _n(retention_until)
    assert "qrObjectKey" not in ticket_item
    assert "qrTokenDigest" not in ticket_item
    notification = next(
        item["Put"]["Item"] for item in dynamodb.transactions[0]["TransactItems"]
        if "Put" in item and "notificationAttachmentKey" in item["Put"]["Item"]
    )
    assert notification["notificationAttachmentKey"] == _s(s3.puts[0]["Key"])
    assert rendered[0]["registration_reference"] == "SP-ABCD-2345"
    assert notification["registrationId"] == _s(registration_id)
    assert json.loads(notification["notificationVariablesJson"]["S"])["registration_reference"] == "SP-ABCD-2345"
    assert notification["notificationAttachmentFilename"] == _s("sportpass-SP-ABCD-2345.pdf")
    assert "sportpass-SP-ABCD-2345.pdf" in s3.puts[0]["ContentDisposition"]
