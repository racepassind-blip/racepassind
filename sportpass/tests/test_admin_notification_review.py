from __future__ import annotations

from backend.api.admin import _notification_review_view, _reconcile_unknown_notification, _retry_unknown_notification, _route, _unknown_notification_page


def _s(value: str) -> dict[str, str]:
    return {"S": value}


def _n(value: int) -> dict[str, str]:
    return {"N": str(value)}


def _item(*, status: str = "needs_review", channel: str = "email", outbox_id: str = "notification-1") -> dict[str, dict[str, str]]:
    return {
        "PK": _s(f"ORG#org-1#OUTBOX#{outbox_id}"),
        "SK": _s("META"),
        "entityType": _s("JOB_INTENT"),
        "jobType": _s("SEND_NOTIFICATION"),
        "orgId": _s("org-1"),
        "outboxId": _s(outbox_id),
        "status": _s(status),
        "notificationChannel": _s(channel),
        "notificationPurpose": _s("transactional"),
        "notificationTemplateId": _s("registration.confirmed"),
        "notificationRecipientRef": _s("participant-1"),
        "notificationEmail": _s("asha@example.com"),
        "notificationDedupeKey": _s("registration-confirmed-1"),
        "notificationResultEventType": _s("NotificationNeedsReview"),
        "notificationResultReason": _s("provider timeout"),
        "createdAtEpoch": _n(100),
        "notificationCompletedAtEpoch": _n(120),
        "attempts": _n(1),
    }


class _Dynamo:
    def __init__(self, items):
        self.items = items
        self.transactions = []
        self.updates = []

    def scan(self, **kwargs):
        return {"Items": self.items}

    def transact_write_items(self, **kwargs):
        self.transactions.append(kwargs)

    def update_item(self, **kwargs):
        self.updates.append(kwargs)


def test_unknown_notification_view_masks_recipient_and_counts_channels():
    email = _item()
    whatsapp = _item(channel="whatsapp", outbox_id="notification-2")
    page = _unknown_notification_page(_Dynamo([email, whatsapp]), "core", {})

    assert page["total"] == 2
    assert page["summary"] == {"email": 1, "whatsapp": 1}
    assert page["items"][0]["recipient"] == "a•••@example.com"
    assert page["items"][0]["reason"] == "provider timeout"


def test_retry_creates_a_new_pending_intent_and_keeps_original_auditable():
    source = _item()
    client = _Dynamo([source])

    result = _retry_unknown_notification(client, "core", "notification-1", {"reason": "SES search found no delivery event", "idempotency_key": "review-request-1"}, "admin@example.com")

    assert result["status"] == "queued"
    put = client.transactions[0]["TransactItems"][0]["Put"]
    update = client.transactions[0]["TransactItems"][1]["Update"]
    assert put["Item"]["status"] == {"S": "pending"}
    assert put["Item"]["adminRetryOfOutboxId"] == {"S": "notification-1"}
    assert put["Item"]["notificationDedupeKey"]["S"] != "registration-confirmed-1"
    assert "attribute_not_exists(notificationRetryOutboxId)" in update["ConditionExpression"]


def test_reconcile_marks_unknown_as_sent_without_sending_a_new_job():
    source = _item()
    client = _Dynamo([source])

    result = _reconcile_unknown_notification(client, "core", "notification-1", {"status": "sent", "reason": "SES delivery event confirmed"}, "admin@example.com")

    assert result["status"] == "reconciled"
    assert client.updates[0]["ExpressionAttributeValues"][":status"] == {"S": "sent"}
    assert client.transactions == []


def test_review_view_does_not_expose_notification_variables():
    view = _notification_review_view(_item())

    assert "notificationVariablesJson" not in view
    assert "asha@example.com" not in view["recipient"]


def test_notification_action_routes_normalize_http_api_paths():
    assert _route({"requestContext": {"http": {"method": "POST", "path": "/admin/notifications/notification-1/retry"}}}) == "POST /admin/notifications/{outboxId}/retry"
    assert _route({"requestContext": {"http": {"method": "POST", "path": "/admin/notifications/notification-1/reconcile"}}}) == "POST /admin/notifications/{outboxId}/reconcile"


