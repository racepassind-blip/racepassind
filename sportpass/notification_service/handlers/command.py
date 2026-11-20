"""Accept authenticated notification commands from the command queue."""

from __future__ import annotations

import json
import os
import time
from typing import Any

if __package__ and __package__.startswith("notification_service"):
    from notification_service.notification_domain.contracts import CancelNotificationCommand, SendNotificationCommand, SuppressRecipientCommand, parse_command
    from notification_service.notification_domain.errors import NotificationCommandError
    from notification_service.notification_persistence.store import NotificationStore
else:
    from notification_domain.contracts import CancelNotificationCommand, SendNotificationCommand, SuppressRecipientCommand, parse_command
    from notification_domain.errors import NotificationCommandError
    from notification_persistence.store import NotificationStore


def handler(event: dict[str, Any], context: Any) -> dict[str, list[dict[str, str]]]:
    import boto3

    dynamodb = boto3.client("dynamodb")
    sqs = boto3.client("sqs")
    store = NotificationStore(dynamodb, _required_environment("NOTIFICATIONS_TABLE_NAME"))
    failures: list[dict[str, str]] = []
    for record in event.get("Records", []):
        message_id = record.get("messageId", "unknown")
        try:
            _process_record(store, sqs, record)
        except NotificationCommandError as error:
            print(json.dumps({"event": "notification_command_rejected", "messageId": message_id, "errorType": type(error).__name__}))
            failures.append({"itemIdentifier": message_id})
        except Exception as error:  # pragma: no cover - AWS/runtime boundary
            print(json.dumps({"event": "notification_command_retry", "messageId": message_id, "errorType": type(error).__name__}))
            failures.append({"itemIdentifier": message_id})
    return {"batchItemFailures": failures}


def _process_record(store: NotificationStore, sqs: Any, record: dict[str, Any]) -> None:
    body = record.get("body")
    if not isinstance(body, str):
        raise NotificationCommandError("queue message body is missing")
    try:
        command = parse_command(json.loads(body))
    except (json.JSONDecodeError, TypeError) as error:
        raise NotificationCommandError("queue message body is not valid JSON") from error
    now = int(time.time())
    if isinstance(command, SendNotificationCommand):
        acceptance = store.accept(command, now_epoch=now)
        if acceptance.status in {"sent", "failed", "unknown", "suppressed", "cancelled"}:
            return
        sqs.send_message(
            QueueUrl=_required_environment("NOTIFICATION_DELIVERY_QUEUE_URL"),
            MessageBody=json.dumps({"job_id": command.job_id}, separators=(",", ":")),
        )
        return
    if isinstance(command, SuppressRecipientCommand):
        store.suppress(command, now_epoch=now)
        return
    if isinstance(command, CancelNotificationCommand):
        store.mark_cancelled(command.job_id, now_epoch=now, reason=command.reason)
        return
    raise NotificationCommandError("unsupported notification command")


def _required_environment(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"missing required environment setting: {name}")
    return value
