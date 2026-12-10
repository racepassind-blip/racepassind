"""Small shared guard for event-owned asynchronous work.

The deletion marker intentionally lives outside the event partition. It must
survive partial deletion so publishers and workers can stop queued work and a
later admin retry can resume safely.
"""

from __future__ import annotations

import time
from typing import Any

from backend.persistence.keys import event_deletion_state_key


BLOCKING_STATUSES = frozenset({"in_progress", "failed", "completed"})


def event_deletion_status(client: Any, table_name: str, event_id: str) -> str | None:
    get_item = getattr(client, "get_item", None)
    if not callable(get_item):
        return None
    response = get_item(
        TableName=table_name,
        Key={
            "PK": {"S": event_deletion_state_key(event_id)["PK"]},
            "SK": {"S": "STATE"},
        },
        ConsistentRead=True,
    )
    item = response.get("Item") if isinstance(response, dict) else None
    value = item.get("status") if isinstance(item, dict) else None
    status = value.get("S") if isinstance(value, dict) else None
    return status if isinstance(status, str) else None


def event_deletion_blocks_work(client: Any, table_name: str, event_id: str | None) -> bool:
    if not event_id:
        return False
    return event_deletion_status(client, table_name, event_id) in BLOCKING_STATUSES


def cancel_job_if_pending(client: Any, table_name: str, image: dict[str, Any], reason: str = "event_deletion") -> bool:
    pk = image.get("PK")
    sk = image.get("SK")
    if not isinstance(pk, dict) or not isinstance(sk, dict):
        return False
    try:
        client.update_item(
            TableName=table_name,
            Key={"PK": pk, "SK": sk},
            UpdateExpression="SET #status = :cancelled, cancellationReason = :reason, updatedAtEpoch = :now",
            ConditionExpression="#status = :pending",
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={
                ":cancelled": {"S": "cancelled"},
                ":pending": {"S": "pending"},
                ":reason": {"S": reason},
                ":now": {"N": str(int(time.time()))},
            },
        )
        return True
    except Exception as error:
        response = getattr(error, "response", None)
        if isinstance(response, dict) and response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return False
        if type(error).__name__ == "ConditionalCheckFailedException":
            return False
        raise
