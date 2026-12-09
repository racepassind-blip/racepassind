"""Scheduled recovery for expired pending registration reservations."""

from __future__ import annotations

import json
import os
import time
from typing import Any

from backend.persistence.registration_hold_expiry import expire_registration_hold


HOLD_WORK_SHARDS = 16


def handler(event: dict[str, Any], context: Any) -> dict[str, int]:
    """Release due holds without depending on a browser remaining open."""

    import boto3

    client = boto3.client("dynamodb")
    table_name = _required_environment("CORE_TABLE_NAME")
    now_epoch = int(time.time())
    counts = {"examined": 0, "expired": 0, "fresh": 0, "settled": 0, "raced": 0, "ignored": 0, "errors": 0}
    for shard in range(HOLD_WORK_SHARDS):
        query = {
            "TableName": table_name,
            "IndexName": "WorkIndex",
            "KeyConditionExpression": "#g3pk = :g3pk AND #g3sk <= :g3sk",
            "ExpressionAttributeNames": {"#g3pk": "G3PK", "#g3sk": "G3SK"},
            "ExpressionAttributeValues": {
                ":g3pk": {"S": f"WORK#REGISTRATION_HOLD#{shard:02d}"},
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
                    result = expire_registration_hold(
                        client,
                        core_table_name=table_name,
                        job=job,
                        now_epoch=now_epoch,
                    )
                except Exception as error:  # Keep other shards recoverable.
                    counts["errors"] += 1
                    print(json.dumps({
                        "event": "registration_hold_expiry_error",
                        "errorType": type(error).__name__,
                        "registrationId": _optional_text(job, "registrationId"),
                    }))
                    continue
                state = result.get("state")
                if state == "expired":
                    counts["expired"] += 1
                    print(json.dumps({
                        "event": "registration_hold_expired",
                        "registrationId": result.get("registrationId"),
                    }))
                elif state == "already_settled":
                    counts["settled"] += 1
                elif state in counts:
                    counts[state] += 1
                else:
                    counts["ignored"] += 1
            last_key = response.get("LastEvaluatedKey")
            if not isinstance(last_key, dict):
                break
            query["ExclusiveStartKey"] = last_key

    print(json.dumps({"event": "registration_hold_expiry_summary", **counts}))
    return counts


def _required_environment(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"missing required environment setting: {name}")
    return value


def _optional_text(item: dict[str, Any], name: str) -> str | None:
    value = item.get(name)
    return value.get("S") if isinstance(value, dict) and isinstance(value.get("S"), str) else None
