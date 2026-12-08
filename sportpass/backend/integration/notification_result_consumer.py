"""Reconcile notification delivery evidence back into CoreTable."""

from __future__ import annotations

import json
import os
import time
from typing import Any

from backend.integration.notification_intent import (
    EMAIL_STATUS_FAILED,
    EMAIL_STATUS_NEEDS_REVIEW,
    EMAIL_STATUS_SENT,
    EMAIL_STATUS_SUPPRESSED,
    build_registration_email_status_update,
    is_confirmation_email,
)


_STATUS_BY_EVENT = {
    "NotificationSent": "sent",
    "NotificationFailed": "failed",
    "NotificationNeedsReview": "needs_review",
    "NotificationSuppressed": "suppressed",
}

_EMAIL_STATUS_BY_EVENT = {
    "NotificationSent": EMAIL_STATUS_SENT,
    "NotificationFailed": EMAIL_STATUS_FAILED,
    "NotificationNeedsReview": EMAIL_STATUS_NEEDS_REVIEW,
    "NotificationSuppressed": EMAIL_STATUS_SUPPRESSED,
}


def handler(event: dict[str, Any], context: Any) -> dict[str, list[dict[str, str]]]:
    import boto3

    client = boto3.client("dynamodb")
    failures: list[dict[str, str]] = []
    for record in event.get("Records", []):
        record_id = record.get("messageId", "unknown")
        try:
            _process_record(client, record)
        except Exception as error:  # pragma: no cover - AWS/runtime boundary
            print(json.dumps({"event": "notification_result_reconcile_retry", "recordId": record_id, "errorType": type(error).__name__}))
            failures.append({"itemIdentifier": record_id})
    return {"batchItemFailures": failures}


def _process_record(client: Any, record: dict[str, Any]) -> None:
    body = record.get("body")
    if not isinstance(body, str):
        raise ValueError("notification result body is missing")
    result = json.loads(body)
    if not isinstance(result, dict):
        raise ValueError("notification result is not an object")
    event_type = result.get("event_type")
    causation_id = result.get("causation_id")
    tenant_id = result.get("tenant_id")
    if event_type not in _STATUS_BY_EVENT or not _identifier(causation_id) or not _identifier(tenant_id):
        raise ValueError("notification result is invalid")
    key = {
        "PK": {"S": f"ORG#{tenant_id}#OUTBOX#{causation_id}"},
        "SK": {"S": "META"},
    }
    response = client.get_item(TableName=_required_environment("CORE_TABLE_NAME"), Key=key, ConsistentRead=True)
    item = response.get("Item") if isinstance(response, dict) else None
    # Admin connectivity tests and legacy notification jobs do not have a
    # Core JOB_INTENT. They are still fully recorded by the notification
    # service; there is simply no Core projection to update.
    if not isinstance(item, dict):
        return
    status = _STATUS_BY_EVENT[event_type]
    completed_at = int(time.time())
    values: dict[str, dict[str, Any]] = {
        ":status": {"S": status},
        ":now": {"N": str(completed_at)},
        ":pending": {"S": "pending"},
        ":dispatched": {"S": "dispatched"},
        ":event": {"S": event_type},
    }
    assignments = [
        "#status = :status",
        "notificationResultEventType = :event",
        "notificationCompletedAtEpoch = :now",
    ]
    provider_message_id = _optional_text(result.get("provider_message_id"))
    reason = _optional_text(result.get("reason"))
    if provider_message_id:
        assignments.append("notificationProviderMessageId = :providerMessageId")
        values[":providerMessageId"] = {"S": provider_message_id}
    if reason:
        assignments.append("notificationResultReason = :reason")
        values[":reason"] = {"S": reason}
    try:
        client.update_item(
            TableName=_required_environment("CORE_TABLE_NAME"),
            Key=key,
            UpdateExpression="SET " + ", ".join(assignments),
            ConditionExpression="#status IN (:pending, :dispatched)",
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues=values,
        )
    except Exception as error:
        if not _is_conditional_failure(error):
            raise

    registration_id = _optional_item_text(item, "registrationId")
    template_id = _optional_item_text(item, "notificationTemplateId")
    channel = _optional_item_text(item, "notificationChannel")
    if registration_id and template_id and channel and is_confirmation_email(channel=channel, template_id=template_id):
        status_update = build_registration_email_status_update(
            org_id=tenant_id,
            registration_id=registration_id,
            intent_id=causation_id,
            status=_EMAIL_STATUS_BY_EVENT[event_type],
            now_epoch=completed_at,
            expected_intent_id=causation_id,
        )
        status_update["Update"]["TableName"] = _required_environment("CORE_TABLE_NAME")
        try:
            client.update_item(**status_update["Update"])
        except Exception as error:
            if not _is_conditional_failure(error):
                raise


def _identifier(value: Any) -> bool:
    return isinstance(value, str) and 1 <= len(value) <= 256 and value == value.strip() and all(char.isalnum() or char in "._:-" for char in value)


def _optional_text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _optional_item_text(item: dict[str, Any], name: str) -> str | None:
    value = item.get(name)
    return value.get("S") if isinstance(value, dict) and isinstance(value.get("S"), str) and value["S"] else None


def _required_environment(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"missing required environment setting: {name}")
    return value


def _is_conditional_failure(error: Exception) -> bool:
    response = getattr(error, "response", None)
    return isinstance(response, dict) and response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"
