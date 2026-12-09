"""Publish durable Payments outbox events to the product event queue."""

from __future__ import annotations

import json
import os
import time
from typing import Any


EVENT_TYPES = {
    "PaymentSessionReady",
    "PaymentSessionFailed",
    "PaymentFailed",
    "PaymentCaptured",
    "PaymentCaptureNeedsReview",
    "RefundConfirmed",
    "RefundFailed",
    "RefundNeedsReview",
}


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
            print(json.dumps({"event": "payment_event_publish_retry", "recordId": record_id, "errorType": type(error).__name__}))
            failures.append({"itemIdentifier": record_id})
    return {"batchItemFailures": failures}


def _process_record(dynamodb: Any, sqs: Any, record: dict[str, Any]) -> None:
    if record.get("eventName") != "INSERT":
        return
    stream = record.get("dynamodb")
    image = stream.get("NewImage") if isinstance(stream, dict) else None
    if not isinstance(image, dict):
        return
    if _text(image, "entityType") != "OUTBOX":
        return
    event_type = _text_optional(image, "eventType")
    if event_type not in EVENT_TYPES or _text_optional(image, "status") != "pending":
        return
    table_name = _required_environment("PAYMENTS_TABLE_NAME")
    event_id = f"{_text(image, 'PK')}:{_text(image, 'SK')}"
    message = {
        "schema_version": _number(image, "schemaVersion", 1),
        "event_id": event_id,
        "event_type": event_type,
        "product_id": _text(image, "productId"),
        "tenant_id": _text(image, "tenantId"),
        "payment_id": _text(image, "paymentId"),
        "product_order_id": _text(image, "productOrderId"),
        "amount_paise": _number(image, "amountPaise"),
        "currency": _text(image, "currency"),
        "merchant_account_id": _text(image, "merchantAccountId"),
        "provider_environment": _text(image, "providerEnvironment"),
    }
    for source, target in (
        ("providerOrderId", "provider_order_id"),
        ("providerPaymentId", "provider_payment_id"),
        ("checkoutToken", "checkout_token"),
        ("checkoutUrl", "checkout_url"),
        ("checkoutFailureCode", "failure_code"),
        ("checkoutAttemptId", "attempt_id"),
        ("createdAtEpoch", "occurred_at_epoch"),
        ("refundId", "refund_id"),
        ("providerRefundId", "provider_refund_id"),
        ("capturedAtEpoch", "captured_at_epoch"),
        ("checkoutFailureAtEpoch", "failure_at_epoch"),
        ("paymentFailureCode", "failure_code"),
        ("paymentFailureAtEpoch", "failure_at_epoch"),
    ):
        value = _number_optional(image, source) if source.endswith("Epoch") else _text_optional(image, source)
        if value is not None:
            message[target] = value
    sqs.send_message(
        QueueUrl=_required_environment("PAYMENT_RESULT_QUEUE_URL"),
        MessageBody=json.dumps(message, separators=(",", ":")),
    )
    print(json.dumps({
        "event": "payment_result_published",
        "eventId": event_id,
        "eventType": event_type,
        "correlationId": message["product_order_id"],
        "paymentId": message["payment_id"],
    }))
    try:
        dynamodb.update_item(
            TableName=table_name,
            Key={"PK": image["PK"], "SK": image["SK"]},
            UpdateExpression="SET #status = :published, publishedAtEpoch = :now",
            ConditionExpression="#status = :pending",
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={
                ":published": {"S": "published"},
                ":pending": {"S": "pending"},
                ":now": {"N": str(int(time.time()))},
            },
        )
    except Exception as error:
        if not _is_conditional_failure(error):
            raise


def _text(item: dict[str, Any], name: str) -> str:
    value = _text_optional(item, name)
    if value is None:
        raise RuntimeError(f"payment event is missing {name}")
    return value


def _text_optional(item: dict[str, Any], name: str) -> str | None:
    value = item.get(name)
    return value.get("S") if isinstance(value, dict) and isinstance(value.get("S"), str) else None


def _number(item: dict[str, Any], name: str, default: int | None = None) -> int:
    value = item.get(name)
    if value is None and default is not None:
        return default
    try:
        return int(value["N"])
    except (KeyError, TypeError, ValueError) as error:
        raise RuntimeError(f"payment event has invalid {name}") from error


def _number_optional(item: dict[str, Any], name: str) -> int | None:
    value = item.get(name)
    if value is None:
        return None
    try:
        return int(value["N"])
    except (KeyError, TypeError, ValueError) as error:
        raise RuntimeError(f"payment event has invalid {name}") from error


def _required_environment(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"missing required environment setting: {name}")
    return value


def _is_conditional_failure(error: Exception) -> bool:
    response = getattr(error, "response", None)
    return isinstance(response, dict) and response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"
