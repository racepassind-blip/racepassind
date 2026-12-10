"""Publish Core ticket-issuance intents to the ticket worker queue."""

from __future__ import annotations

import json
import os
import time
from typing import Any

from backend.persistence.event_deletion import cancel_job_if_pending, event_deletion_blocks_work


def handler(event: dict[str, Any], context: Any) -> dict[str, list[dict[str, str]]]:
    import boto3

    client = boto3.client("dynamodb")
    sqs = boto3.client("sqs")
    failures: list[dict[str, str]] = []
    for record in event.get("Records", []):
        record_id = record.get("eventID", "unknown")
        try:
            _process_record(client, sqs, record)
        except Exception as error:  # pragma: no cover - AWS/runtime boundary
            print(json.dumps({"event": "ticket_command_publish_retry", "recordId": record_id, "errorType": type(error).__name__}))
            failures.append({"itemIdentifier": record_id})
    return {"batchItemFailures": failures}


def _process_record(client: Any, sqs: Any, record: dict[str, Any]) -> None:
    if record.get("eventName") != "INSERT":
        return
    image = record.get("dynamodb", {}).get("NewImage")
    if not isinstance(image, dict) or _text_optional(image, "entityType") != "JOB_INTENT":
        return
    if _text_optional(image, "jobType") != "ISSUE_TICKET" or _text_optional(image, "status") != "pending":
        return
    table_name = _required_environment("CORE_TABLE_NAME")
    if event_deletion_blocks_work(client, table_name, _text_optional(image, "eventId")):
        cancel_job_if_pending(client, table_name, image)
        return
    payload = {
        "outbox_id": _text(image, "outboxId"),
        "org_id": _text(image, "orgId"),
        "event_id": _text(image, "eventId"),
        "registration_id": _text(image, "registrationId"),
        "order_id": _text(image, "orderId"),
    }
    sqs.send_message(
        QueueUrl=_required_environment("TICKET_QUEUE_URL"),
        MessageBody=json.dumps(payload, separators=(",", ":")),
    )
    try:
        client.update_item(
            TableName=table_name,
            Key={"PK": image["PK"], "SK": image["SK"]},
            UpdateExpression="SET #status = :dispatched, dispatchedAtEpoch = :now, attempts = attempts + :one",
            ConditionExpression="#status = :pending",
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={
                ":dispatched": {"S": "dispatched"},
                ":pending": {"S": "pending"},
                ":now": {"N": str(int(time.time()))},
                ":one": {"N": "1"},
            },
        )
    except Exception as error:
        if not _is_conditional_failure(error):
            raise


def _text(image: dict[str, Any], name: str) -> str:
    value = _text_optional(image, name)
    if value is None:
        raise RuntimeError(f"ticket intent is missing {name}")
    return value


def _text_optional(image: dict[str, Any], name: str) -> str | None:
    value = image.get(name)
    return value.get("S") if isinstance(value, dict) and isinstance(value.get("S"), str) and value["S"] else None


def _required_environment(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"missing required environment setting: {name}")
    return value


def _is_conditional_failure(error: Exception) -> bool:
    response = getattr(error, "response", None)
    return isinstance(response, dict) and response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"
