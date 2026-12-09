"""Recover payment-session outbox jobs that stopped making progress."""

from __future__ import annotations

import json
import os
import time
from typing import Any

from backend.persistence.payment_session_service import recover_stale_payment_session


PAYMENT_WORK_SHARDS = 16
PAYMENT_WORK_BUCKET_LOOKBACK = 10


def handler(event: dict[str, Any], context: Any) -> dict[str, int]:
    """Requeue stale Core payment jobs without depending on a browser session."""

    import boto3

    client = boto3.client("dynamodb")
    table_name = _required_environment("CORE_TABLE_NAME")
    now_epoch = int(time.time())
    counts = {"examined": 0, "queued": 0, "fresh": 0, "ignored": 0, "raced": 0, "errors": 0}
    current_bucket = now_epoch // 60

    for bucket in range(current_bucket - PAYMENT_WORK_BUCKET_LOOKBACK + 1, current_bucket + 1):
        for shard in range(PAYMENT_WORK_SHARDS):
            query = {
                "TableName": table_name,
                "IndexName": "WorkIndex",
                "KeyConditionExpression": "#g3pk = :g3pk AND #g3sk <= :g3sk",
                "ExpressionAttributeNames": {"#g3pk": "G3PK", "#g3sk": "G3SK"},
                "ExpressionAttributeValues": {
                    ":g3pk": {"S": f"WORK#PAYMENT#{bucket}#{shard:02d}"},
                    ":g3sk": {"S": f"{now_epoch}#\uffff"},
                },
                "ScanIndexForward": False,
                "Limit": 100,
            }
            while True:
                response = client.query(**query)
                for job in response.get("Items", []):
                    if not isinstance(job, dict):
                        continue
                    counts["examined"] += 1
                    try:
                        result = recover_stale_payment_session(
                            client,
                            core_table_name=table_name,
                            job=job,
                            now_epoch=now_epoch,
                        )
                    except Exception as error:  # Keep other shards recoverable.
                        counts["errors"] += 1
                        print(json.dumps({
                            "event": "payment_session_recovery_error",
                            "errorType": type(error).__name__,
                            "jobType": _optional_text(job, "jobType"),
                        }))
                        continue
                    state = result.get("retryState")
                    if result.get("retryQueued"):
                        counts["queued"] += 1
                        print(json.dumps({
                            "event": "payment_session_recovered",
                            "registrationId": result.get("registrationId"),
                            "retryState": state,
                        }))
                    elif state in counts:
                        counts[state] += 1
                    else:
                        counts["ignored"] += 1
                last_key = response.get("LastEvaluatedKey")
                if not isinstance(last_key, dict):
                    break
                query["ExclusiveStartKey"] = last_key

    print(json.dumps({"event": "payment_session_recovery_summary", **counts}))
    return counts


def _optional_text(item: dict[str, Any], name: str) -> str | None:
    value = item.get(name)
    return value.get("S") if isinstance(value, dict) and isinstance(value.get("S"), str) else None


def _required_environment(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"missing required environment setting: {name}")
    return value
