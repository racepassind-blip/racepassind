"""Reconcile historical confirmation-email status into Core registrations.

This utility is intentionally dry-run by default. It is limited to the dev
stage and requires ``--apply`` before it can write registration projections.
"""

from __future__ import annotations

import argparse
import json
import os
from typing import Any


STATUS_BY_INTENT = {
    "pending": "QUEUED",
    "dispatched": "QUEUED",
    "sent": "SENT",
    "failed": "FAILED",
    "needs_review": "NEEDS_REVIEW",
    "suppressed": "SUPPRESSED",
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=("dev",), default="dev")
    parser.add_argument("--table-name", default=os.environ.get("CORE_TABLE_NAME"))
    parser.add_argument("--org-id")
    parser.add_argument("--registration-id")
    parser.add_argument("--max-items", type=int, default=1000)
    parser.add_argument("--apply", action="store_true", help="Apply missing projections; omitted means dry-run")
    args = parser.parse_args(argv)
    if not args.table_name:
        parser.error("--table-name or CORE_TABLE_NAME is required")
    if args.max_items < 1:
        parser.error("--max-items must be positive")

    import boto3

    client = boto3.client("dynamodb")
    intents = _scan_intents(
        client,
        table_name=args.table_name,
        org_id=args.org_id,
        registration_id=args.registration_id,
        max_items=args.max_items,
    )
    latest: dict[str, dict[str, Any]] = {}
    for item in intents:
        registration_id = _text(item, "registrationId")
        current = latest.get(registration_id)
        if current is None or _intent_sort_key(item) > _intent_sort_key(current):
            latest[registration_id] = item

    applied = 0
    skipped = 0
    for registration_id, item in sorted(latest.items()):
        intent_id = _text(item, "outboxId")
        status = STATUS_BY_INTENT[_text(item, "status")]
        projection = {
            "registrationId": registration_id,
            "intentId": intent_id,
            "intentStatus": _text(item, "status"),
            "emailStatus": status,
            "action": "would_apply" if not args.apply else "apply",
        }
        if args.apply:
            try:
                client.update_item(
                    TableName=args.table_name,
                    Key={"PK": {"S": f"ORG#{_text(item, 'orgId')}#REG#{registration_id}"}, "SK": {"S": "META"}},
                    UpdateExpression="SET emailStatus = :status, emailStatusIntentId = :intentId, emailStatusUpdatedAtEpoch = :updatedAt",
                    ConditionExpression="attribute_exists(PK) AND attribute_not_exists(emailStatusIntentId)",
                    ExpressionAttributeValues={
                        ":status": {"S": status},
                        ":intentId": {"S": intent_id},
                        ":updatedAt": {"N": _number(item, "createdAtEpoch")},
                    },
                )
                applied += 1
            except Exception as error:
                if not _is_conditional_failure(error):
                    raise
                projection["action"] = "skipped_existing_projection"
                skipped += 1
        print(json.dumps(projection, sort_keys=True))

    summary = {
        "mode": "apply" if args.apply else "dry_run",
        "stage": args.stage,
        "candidateIntents": len(intents),
        "registrations": len(latest),
        "applied": applied,
        "skipped": skipped,
    }
    print(json.dumps(summary, sort_keys=True))
    return 0


def _scan_intents(
    client: Any,
    *,
    table_name: str,
    org_id: str | None,
    registration_id: str | None,
    max_items: int,
) -> list[dict[str, Any]]:
    names = {
        "#entity": "entityType",
        "#aggregate": "aggregateType",
        "#channel": "notificationChannel",
        "#template": "notificationTemplateId",
        "#status": "status",
    }
    values: dict[str, dict[str, str]] = {
        ":job": {"S": "JOB_INTENT"},
        ":registration": {"S": "REGISTRATION"},
        ":email": {"S": "email"},
        ":confirmed": {"S": "registration.confirmed"},
        ":receipt": {"S": "payment.receipt"},
    }
    filters = ["#entity = :job", "#aggregate = :registration", "#channel = :email", "#template IN (:confirmed, :receipt)"]
    if org_id:
        filters.append("begins_with(PK, :orgPrefix)")
        values[":orgPrefix"] = {"S": f"ORG#{org_id}#"}
    if registration_id:
        filters.append("registrationId = :registrationId")
        values[":registrationId"] = {"S": registration_id}

    found: list[dict[str, Any]] = []
    start_key: dict[str, Any] | None = None
    while len(found) < max_items:
        request: dict[str, Any] = {
            "TableName": table_name,
            "FilterExpression": " AND ".join(filters),
            "ExpressionAttributeNames": names,
            "ExpressionAttributeValues": values,
            "Limit": min(100, max_items - len(found)),
        }
        if start_key:
            request["ExclusiveStartKey"] = start_key
        response = client.scan(**request)
        found.extend(item for item in response.get("Items", []) if isinstance(item, dict) and _text_optional(item, "status") in STATUS_BY_INTENT)
        start_key = response.get("LastEvaluatedKey")
        if not isinstance(start_key, dict):
            break
    return found[:max_items]


def _intent_sort_key(item: dict[str, Any]) -> tuple[int, str]:
    return (int(_number(item, "createdAtEpoch")), _text(item, "outboxId"))


def _text(item: dict[str, Any], name: str) -> str:
    value = _text_optional(item, name)
    if value is None:
        raise ValueError(f"notification intent is missing {name}")
    return value


def _text_optional(item: dict[str, Any], name: str) -> str | None:
    value = item.get(name)
    return value.get("S") if isinstance(value, dict) and isinstance(value.get("S"), str) and value["S"] else None


def _number(item: dict[str, Any], name: str) -> str:
    value = item.get(name)
    if not isinstance(value, dict) or not isinstance(value.get("N"), str):
        raise ValueError(f"notification intent has invalid {name}")
    return value["N"]


def _is_conditional_failure(error: Exception) -> bool:
    response = getattr(error, "response", None)
    return isinstance(response, dict) and response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"


if __name__ == "__main__":
    raise SystemExit(main())
