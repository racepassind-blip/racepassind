"""Publish registration payment jobs from the Core outbox to Payments."""

from __future__ import annotations

import hashlib
import json
import os
import time
from typing import Any

from backend.persistence.keys import order_meta_key, registration_meta_key
from backend.persistence.event_deletion import cancel_job_if_pending, event_deletion_blocks_work


def handler(event: dict[str, Any], context: Any) -> dict[str, list[dict[str, str]]]:
    import boto3

    client = boto3.client("dynamodb")
    failures: list[dict[str, str]] = []
    for record in event.get("Records", []):
        record_id = record.get("eventID", "unknown")
        try:
            _process_record(client, record)
        except Exception as error:  # pragma: no cover - AWS/runtime boundary
            print(json.dumps({
                "event": "payment_command_publish_retry",
                "recordId": record_id,
                "errorType": type(error).__name__,
            }))
            failures.append({"itemIdentifier": record_id})
    return {"batchItemFailures": failures}


def _process_record(client: Any, record: dict[str, Any]) -> None:
    if record.get("eventName") != "INSERT":
        return
    image = record.get("dynamodb", {}).get("NewImage")
    if not isinstance(image, dict) or _text(image, "entityType") != "JOB_INTENT":
        return
    if _text(image, "status") != "pending":
        return

    table_name = _required_environment("CORE_TABLE_NAME")
    if event_deletion_blocks_work(client, table_name, _optional_text(image, "eventId")):
        cancel_job_if_pending(client, table_name, image)
        return
    job_type = _text(image, "jobType")
    if job_type == "REQUEST_REFUND":
        if _refund_mode() == "manual":
            _mark_manual_required(client, table_name, image)
            return
        _publish_refund_command(client, table_name, image)
        return
    if job_type == "RECORD_MANUAL_REFUND":
        _publish_manual_refund_command(client, table_name, image)
        return
    if job_type == "RECONCILE_PAYMENT_STATUS":
        _publish_reconcile_command(client, table_name, image)
        return
    if job_type != "CREATE_PAYMENT_SESSION":
        return
    org_id = _text(image, "orgId")
    order_id = _text(image, "aggregateId")
    order = _get(client, table_name, order_meta_key(org_id, order_id))
    registration_id = _text(order, "registrationId")
    participant = _get(client, table_name, registration_meta_key(org_id, registration_id) | {"SK": "PERSON#PRIMARY"})
    amount_paise = _number(order, "participantPayablePaise")
    currency = _text(order, "currency")
    outbox_id = _text(image, "outboxId")
    idempotency_key = f"payment-{order_id}"
    return_url = _required_environment("PAYMENT_RETURN_URL")
    payload = {
        "orderId": order_id,
        "registrationId": registration_id,
        "amountPaise": amount_paise,
        "currency": currency,
        "merchantAccountId": _required_environment("PAYMENT_MERCHANT_ACCOUNT_ID"),
        "providerEnvironment": _required_environment("PAYMENT_PROVIDER_ENVIRONMENT"),
    }
    digest = hashlib.sha256(
        json.dumps(
            [
                payload,
                _text(participant, "email"),
                participant.get("phone", {}).get("S", ""),
                return_url,
            ],
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    envelope = {
        "schema_version": 1,
        "message_id": f"sportpass-payment-{outbox_id}",
        "product_id": "sportpass",
        "tenant_id": org_id,
        "correlation_id": order_id,
        "causation_id": outbox_id,
        "occurred_at_epoch": int(time.time()),
        "idempotency_key": idempotency_key,
        "payload_digest": digest,
        "payload": payload,
    }
    command = {
        "product_order_id": order_id,
        "amount_paise": amount_paise,
        "currency": currency,
        "merchant_account_id": payload["merchantAccountId"],
        "provider_environment": payload["providerEnvironment"],
        "idempotency_key": idempotency_key,
        "payload_digest": digest,
        "customer_id": registration_id,
        "customer_phone": participant.get("phone", {}).get("S"),
        "customer_email": _text(participant, "email"),
        "customer_name": _text(participant, "fullName"),
        "return_url": return_url,
    }
    import boto3

    boto3.client("sqs").send_message(
        QueueUrl=_required_environment("PAYMENT_COMMAND_QUEUE_URL"),
        MessageBody=json.dumps({"envelope": envelope, "command": command}, separators=(",", ":")),
    )
    print(json.dumps({
        "event": "payment_command_published",
        "correlationId": order_id,
        "causationId": outbox_id,
        "tenantId": org_id,
        "messageType": "CreatePayment",
    }))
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


def _publish_refund_command(client: Any, table_name: str, image: dict[str, Any]) -> None:
    org_id = _text(image, "orgId")
    order_id = _text(image, "aggregateId")
    order = _get(client, table_name, order_meta_key(org_id, order_id))
    payment_id = _text(image, "paymentId")
    if _optional_text(order, "paymentId") != payment_id:
        raise RuntimeError("refund job does not match the order payment")
    amount_paise = _number(image, "amountPaise")
    currency = _text(image, "currency")
    refund_id = _text(image, "refundId")
    refund_key = _text(image, "refundIdempotencyKey")
    payload_digest = _text(image, "payloadDigest")
    reason = _text(image, "reason")
    registration_id = _text(image, "registrationId")
    envelope = {
        "schema_version": 1,
        "message_id": f"sportpass-refund-{_text(image, 'outboxId')}",
        "product_id": "sportpass",
        "tenant_id": org_id,
        "correlation_id": order_id,
        "causation_id": _text(image, "outboxId"),
        "occurred_at_epoch": int(time.time()),
        "idempotency_key": refund_key,
        "payload_digest": payload_digest,
        "payload": {
            "orderId": order_id,
            "registrationId": registration_id,
            "refundId": refund_id,
            "amountPaise": amount_paise,
            "currency": currency,
            "reason": reason,
        },
    }
    command = {
        "payment_id": payment_id,
        "product_order_id": order_id,
        "refund_id": refund_id,
        "amount_paise": amount_paise,
        "currency": currency,
        "idempotency_key": refund_key,
        "payload_digest": payload_digest,
        "reason": reason,
    }
    import boto3

    boto3.client("sqs").send_message(
        QueueUrl=_required_environment("PAYMENT_COMMAND_QUEUE_URL"),
        MessageBody=json.dumps(
            {"command_type": "RequestRefund", "envelope": envelope, "command": command},
            separators=(",", ":"),
        ),
    )
    _mark_dispatched(client, table_name, image)


def _publish_manual_refund_command(client: Any, table_name: str, image: dict[str, Any]) -> None:
    org_id = _text(image, "orgId")
    order_id = _text(image, "aggregateId")
    order = _get(client, table_name, order_meta_key(org_id, order_id))
    payment_id = _text(image, "paymentId")
    if _optional_text(order, "paymentId") != payment_id:
        raise RuntimeError("manual refund job does not match the order payment")
    amount_paise = _number(image, "amountPaise")
    currency = _text(image, "currency")
    refund_id = _text(image, "refundId")
    provider_refund_id = _text(image, "providerRefundId")
    idempotency_key = _text(image, "manualRefundIdempotencyKey")
    payload_digest = _text(image, "manualRefundPayloadDigest")
    reason = _text(image, "reason")
    envelope = {
        "schema_version": 1,
        "message_id": f"sportpass-manual-refund-{_text(image, 'outboxId')}",
        "product_id": "sportpass",
        "tenant_id": org_id,
        "correlation_id": order_id,
        "causation_id": _text(image, "outboxId"),
        "occurred_at_epoch": int(time.time()),
        "idempotency_key": idempotency_key,
        "payload_digest": payload_digest,
        "payload": {
            "orderId": order_id,
            "refundId": refund_id,
            "providerRefundId": provider_refund_id,
            "amountPaise": amount_paise,
            "currency": currency,
            "reason": reason,
        },
    }
    command = {
        "payment_id": payment_id,
        "product_order_id": order_id,
        "refund_id": refund_id,
        "amount_paise": amount_paise,
        "currency": currency,
        "provider_refund_id": provider_refund_id,
        "idempotency_key": idempotency_key,
        "payload_digest": payload_digest,
        "reason": reason,
    }
    import boto3

    boto3.client("sqs").send_message(
        QueueUrl=_required_environment("PAYMENT_COMMAND_QUEUE_URL"),
        MessageBody=json.dumps(
            {"command_type": "RecordManualRefund", "envelope": envelope, "command": command},
            separators=(",", ":"),
        ),
    )
    _mark_dispatched(client, table_name, image)


def _publish_reconcile_command(client: Any, table_name: str, image: dict[str, Any]) -> None:
    """Ask Payments to query Cashfree for an existing provider order."""

    org_id = _text(image, "orgId")
    order_id = _text(image, "aggregateId")
    order = _get(client, table_name, order_meta_key(org_id, order_id))
    payment_id = _text(image, "paymentId")
    if _optional_text(order, "paymentId") != payment_id:
        raise RuntimeError("reconcile job does not match the order payment")
    provider_order_id = _text(image, "providerOrderId")
    if _optional_text(order, "providerOrderId") != provider_order_id:
        raise RuntimeError("reconcile job does not match the provider order")
    amount_paise = _number(image, "amountPaise")
    currency = _text(image, "currency")
    registration_id = _text(image, "registrationId")
    outbox_id = _text(image, "outboxId")
    payload = {
        "orderId": order_id,
        "registrationId": registration_id,
        "paymentId": payment_id,
        "providerOrderId": provider_order_id,
        "amountPaise": amount_paise,
        "currency": currency,
    }
    payload_digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    envelope = {
        "schema_version": 1,
        "message_id": f"sportpass-payment-reconcile-{outbox_id}",
        "product_id": "sportpass",
        "tenant_id": org_id,
        "correlation_id": order_id,
        "causation_id": outbox_id,
        "occurred_at_epoch": int(time.time()),
        "idempotency_key": f"reconcile-{payment_id}-{outbox_id}",
        "payload_digest": payload_digest,
        "payload": payload,
    }
    command = {
        "payment_id": payment_id,
        "product_order_id": order_id,
        "amount_paise": amount_paise,
        "currency": currency,
    }
    import boto3

    boto3.client("sqs").send_message(
        QueueUrl=_required_environment("PAYMENT_COMMAND_QUEUE_URL"),
        MessageBody=json.dumps(
            {"command_type": "ReconcilePayment", "envelope": envelope, "command": command},
            separators=(",", ":"),
        ),
    )
    print(json.dumps({
        "event": "payment_reconcile_command_published",
        "correlationId": order_id,
        "paymentId": payment_id,
        "causationId": outbox_id,
    }))
    _mark_dispatched(client, table_name, image)


def _mark_manual_required(client: Any, table_name: str, image: dict[str, Any]) -> None:
    try:
        client.update_item(
            TableName=table_name,
            Key={"PK": image["PK"], "SK": image["SK"]},
            UpdateExpression=(
                "SET #status = :manual, manualRequiredAtEpoch = :now, "
                "attempts = attempts + :one"
            ),
            ConditionExpression="#status = :pending",
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={
                ":manual": {"S": "manual_required"},
                ":pending": {"S": "pending"},
                ":now": {"N": str(int(time.time()))},
                ":one": {"N": "1"},
            },
        )
    except Exception as error:
        if not _is_conditional_failure(error):
            raise


def _refund_mode() -> str:
    value = os.environ.get("PAYMENT_REFUND_MODE", "manual").strip().lower()
    return value if value in {"manual", "automatic"} else "manual"


def _mark_dispatched(client: Any, table_name: str, image: dict[str, Any]) -> None:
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


def _get(client: Any, table_name: str, key: dict[str, str]) -> dict[str, Any]:
    item = client.get_item(TableName=table_name, Key={name: {"S": value} for name, value in key.items()}, ConsistentRead=True).get("Item")
    if not isinstance(item, dict):
        raise RuntimeError("payment command source record is missing")
    return item


def _text(item: dict[str, Any], name: str) -> str:
    value = item.get(name)
    if not isinstance(value, dict) or not isinstance(value.get("S"), str) or not value["S"]:
        raise RuntimeError(f"payment command source is missing {name}")
    return value["S"]


def _optional_text(item: dict[str, Any], name: str) -> str | None:
    value = item.get(name)
    if value is None:
        return None
    return _text(item, name)


def _number(item: dict[str, Any], name: str) -> int:
    value = item.get(name)
    try:
        return int(value["N"])
    except (KeyError, TypeError, ValueError) as error:
        raise RuntimeError(f"payment command source has invalid {name}") from error


def _required_environment(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"missing required environment setting: {name}")
    return value


def _is_conditional_failure(error: Exception) -> bool:
    response = getattr(error, "response", None)
    return isinstance(response, dict) and response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"
