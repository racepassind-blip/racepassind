"""Signed payment-provider webhook ingress.

This Lambda acknowledges a valid provider webhook only after it has placed a
small normalized message on the durable queue. It does not update product
state inline and it never logs the raw provider payload.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import time
from typing import Any, Mapping

try:
    from payment_service.payment_domain.providers import (
        ProviderPermanentError,
        ProviderTemporaryError,
        WebhookEventType,
        WebhookEvidence,
    )
    from payment_service.payment_providers.cashfree import CashfreeProvider
    from payment_service.payment_persistence.keys import webhook_receipt_key
    from payment_service.secrets import SecretManagerError, cashfree_environment
except ModuleNotFoundError:  # Serverless packages this directory as the service root.
    from payment_domain.providers import (
        ProviderPermanentError,
        ProviderTemporaryError,
        WebhookEventType,
        WebhookEvidence,
    )
    from payment_providers.cashfree import CashfreeProvider
    from payment_persistence.keys import webhook_receipt_key
    from secrets import SecretManagerError, cashfree_environment


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    provider_name = _provider_name(event)
    if provider_name != "cashfree":
        return _response(404, {"accepted": False, "error": "unknown provider"})
    try:
        raw_body = _raw_body(event)
        evidence = CashfreeProvider(environment=cashfree_environment()).verify_webhook(
            raw_body,
            event.get("headers") or {},
        )
    except SecretManagerError:
        return _response(503, {"accepted": False, "error": "webhook temporarily unavailable"})
    except ProviderPermanentError:
        # Do not reveal whether the signature, body or event shape failed.
        return _response(401, {"accepted": False, "error": "webhook verification failed"})
    except ProviderTemporaryError:
        return _response(503, {"accepted": False, "error": "webhook temporarily unavailable"})

    if evidence.event_type == WebhookEventType.IGNORED:
        return _response(200, {"accepted": True, "ignored": True})

    import boto3

    try:
        dynamodb = boto3.client("dynamodb")
        receipt_key = webhook_receipt_key("cashfree", evidence.event_id)
        try:
            dynamodb.put_item(
                TableName=_required_environment("PAYMENTS_TABLE_NAME"),
                Item={
                    **_attribute_key(receipt_key),
                    "entityType": {"S": "WEBHOOK_RECEIPT"},
                    "schemaVersion": {"N": "1"},
                    "provider": {"S": "cashfree"},
                    "eventId": {"S": evidence.event_id},
                    "eventType": {"S": evidence.event_type.value},
                    "status": {"S": "received"},
                    "payloadDigest": {"S": hashlib.sha256(raw_body).hexdigest()},
                    "receivedAtEpoch": {"N": str(int(time.time()))},
                    **({"providerOrderId": {"S": evidence.provider_order_id}}
                       if evidence.provider_order_id else {}),
                },
                ConditionExpression="attribute_not_exists(PK)",
            )
        except Exception as error:
            if not _is_conditional_failure(error):
                raise
            existing = dynamodb.get_item(
                TableName=_required_environment("PAYMENTS_TABLE_NAME"),
                Key=_attribute_key(receipt_key),
                ConsistentRead=True,
            ).get("Item")
            if isinstance(existing, dict) and existing.get("status") == {"S": "queued"}:
                return _response(200, {"accepted": True, "duplicate": True})

        sqs = boto3.client("sqs")
        sqs.send_message(
            QueueUrl=_required_environment("PAYMENT_WEBHOOK_QUEUE_URL"),
            MessageBody=json.dumps(_queue_message(evidence), separators=(",", ":")),
        )
        dynamodb.update_item(
            TableName=_required_environment("PAYMENTS_TABLE_NAME"),
            Key=_attribute_key(receipt_key),
            UpdateExpression="SET #status = :queued, queuedAtEpoch = :queuedAt",
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={
                ":queued": {"S": "queued"},
                ":queuedAt": {"N": str(int(time.time()))},
            },
        )
    except Exception as error:  # pragma: no cover - AWS/runtime boundary
        print(json.dumps({"event": "payment_webhook_enqueue_failed", "errorType": type(error).__name__}))
        return _response(503, {"accepted": False, "error": "webhook temporarily unavailable"})
    return _response(200, {"accepted": True})


def _raw_body(event: Mapping[str, Any]) -> bytes:
    body = event.get("body")
    if not isinstance(body, str):
        raise ProviderPermanentError("webhook body is missing")
    if event.get("isBase64Encoded"):
        try:
            return base64.b64decode(body, validate=True)
        except (ValueError, base64.binascii.Error) as error:
            raise ProviderPermanentError("webhook body encoding is invalid") from error
    return body.encode("utf-8")


def _provider_name(event: Mapping[str, Any]) -> str:
    parameters = event.get("pathParameters")
    value = parameters.get("provider") if isinstance(parameters, Mapping) else None
    return value.strip().lower() if isinstance(value, str) else ""


def _queue_message(evidence: WebhookEvidence) -> dict[str, Any]:
    message: dict[str, Any] = {
        "schema_version": 1,
        "provider": "cashfree",
        "event_id": evidence.event_id,
        "event_type": evidence.event_type.value,
        "provider_order_id": evidence.provider_order_id,
    }
    if evidence.capture is not None:
        message["capture"] = {
            "provider_payment_id": evidence.capture.provider_payment_id,
            "amount_paise": evidence.capture.amount_paise,
            "currency": evidence.capture.currency,
            "merchant_account_id": evidence.capture.merchant_account_id,
            "provider_environment": evidence.capture.provider_environment,
            "captured_at_epoch": evidence.capture.captured_at_epoch,
            "provider_order_id": evidence.capture.provider_order_id,
        }
    if evidence.refund is not None:
        message["refund"] = {
            "refund_id": evidence.refund.refund_id,
            "provider_refund_id": evidence.refund.provider_refund_id,
            "status": evidence.refund.status.value,
            "amount_paise": evidence.refund.amount_paise,
            "currency": evidence.refund.currency,
            "provider_order_id": evidence.refund.provider_order_id,
            "merchant_account_id": evidence.refund.merchant_account_id,
            "provider_environment": evidence.refund.provider_environment,
        }
    return message


def _required_environment(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"missing required environment setting: {name}")
    return value


def _attribute_key(key: Mapping[str, str]) -> dict[str, dict[str, str]]:
    return {name: {"S": value} for name, value in key.items()}


def _is_conditional_failure(error: Exception) -> bool:
    response = getattr(error, "response", None)
    return isinstance(response, dict) and response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"


def _response(status_code: int, body: dict[str, Any]) -> dict[str, Any]:
    return {
        "statusCode": status_code,
        "headers": {"content-type": "application/json", "cache-control": "no-store"},
        "body": json.dumps(body, separators=(",", ":")),
    }
