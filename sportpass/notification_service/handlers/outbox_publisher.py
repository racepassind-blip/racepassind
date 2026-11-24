"""Publish notification delivery results to the product result queue."""

from __future__ import annotations

import json
import os
import time
from typing import Any


EVENT_TYPES = {"NotificationSent", "NotificationFailed", "NotificationNeedsReview", "NotificationSuppressed"}


def handler(event: dict[str, Any], context: Any) -> dict[str, list[dict[str, str]]]:
    import boto3

    dynamodb = boto3.client("dynamodb")
    sqs = boto3.client("sqs")
    failures: list[dict[str, str]] = []
    for record in event.get("Records", []):
        record_id = record.get("eventID", "unknown")
        try:
            _process_record(dynamodb, sqs, record)
        except Exception as error:  # pragma: no cover - AWS/runtime boundary
            print(json.dumps({"event": "notification_result_publish_retry", "recordId": record_id, "errorType": type(error).__name__}))
            failures.append({"itemIdentifier": record_id})
    return {"batchItemFailures": failures}


def _process_record(dynamodb: Any, sqs: Any, record: dict[str, Any]) -> None:
    if record.get("eventName") != "INSERT":
        return
    stream = record.get("dynamodb")
    image = stream.get("NewImage") if isinstance(stream, dict) else None
    if not isinstance(image, dict) or _text_optional(image, "entityType") != "OUTBOX":
        return
    event_type = _text_optional(image, "eventType")
    if event_type not in EVENT_TYPES or _text_optional(image, "status") != "pending":
        return
    table_name = _required_environment("NOTIFICATIONS_TABLE_NAME")
    event_id = f"{_text(image, 'PK')}:{_text(image, 'SK')}"
    result = {
        "schema_version": _number(image, "schemaVersion", 1),
        "event_id": event_id,
        "event_type": event_type,
        "product_id": _text(image, "productId"),
        "tenant_id": _text(image, "tenantId"),
        "job_id": _text(image, "jobId"),
        "correlation_id": _text(image, "correlationId"),
        "causation_id": _text(image, "causationId"),
        "channel": _text(image, "channel"),
        "template_id": _text(image, "templateId"),
    }
    for source, target in (("providerMessageId", "provider_message_id"), ("reason", "reason")):
        value = _text_optional(image, source)
        if value is not None:
            result[target] = value
    sqs.send_message(
        QueueUrl=_required_environment("NOTIFICATION_RESULT_QUEUE_URL"),
        MessageBody=json.dumps(result, separators=(",", ":")),
    )
    try:
        dynamodb.update_item(
            TableName=table_name,
            Key={"PK": image["PK"], "SK": image["SK"]},
            UpdateExpression="SET #status = :published, publishedAtEpoch = :now",
            ConditionExpression="#status = :pending",
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={":published": _s("published"), ":pending": _s("pending"), ":now": _n(int(time.time()))},
        )
    except Exception as error:
        if not _is_conditional_failure(error):
            raise


def _text(image: dict[str, Any], name: str) -> str:
    value = _text_optional(image, name)
    if value is None:
        raise RuntimeError(f"notification outbox is missing {name}")
    return value


def _text_optional(image: dict[str, Any], name: str) -> str | None:
    value = image.get(name)
    return value.get("S") if isinstance(value, dict) and isinstance(value.get("S"), str) and value["S"] else None


def _number(image: dict[str, Any], name: str, default: int | None = None) -> int:
    value = image.get(name)
    if value is None and default is not None:
        return default
    try:
        return int(value["N"])
    except (KeyError, TypeError, ValueError) as error:
        raise RuntimeError(f"notification outbox has invalid {name}") from error


def _n(value: int) -> dict[str, str]:
    return {"N": str(value)}


def _s(value: str) -> dict[str, str]:
    return {"S": value}


def _required_environment(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"missing required environment setting: {name}")
    return value


def _is_conditional_failure(error: Exception) -> bool:
    response = getattr(error, "response", None)
    return isinstance(response, dict) and response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"
