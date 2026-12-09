"""Recover queued notification jobs if stream or SQS publication was lost."""

from __future__ import annotations

import json
import os
import time
from typing import Any

if __package__ and __package__.startswith("notification_service"):
    from notification_service.notification_persistence.store import NotificationStore
else:
    from notification_persistence.store import NotificationStore


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    import boto3

    dynamodb = boto3.client("dynamodb")
    sqs = boto3.client("sqs")
    store = NotificationStore(dynamodb, _required_environment("NOTIFICATIONS_TABLE_NAME"))
    unknown = 0
    for job_id in store.expired_sending_jobs(now_epoch=int(time.time()), limit=50):
        if store.mark_expired_sending_unknown(job_id, now_epoch=int(time.time())):
            unknown += 1
    count = 0
    for job_id in store.due_jobs(now_epoch=int(time.time()), limit=50):
        sqs.send_message(
            QueueUrl=_required_environment("NOTIFICATION_DELIVERY_QUEUE_URL"),
            MessageBody=json.dumps({"job_id": job_id}, separators=(",", ":")),
        )
        count += 1
    return {"requeued": count, "markedUnknown": unknown}


def _required_environment(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"missing required environment setting: {name}")
    return value
