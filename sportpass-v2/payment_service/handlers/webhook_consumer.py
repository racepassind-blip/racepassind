"""Apply normalized, signed payment webhook evidence from SQS."""

from __future__ import annotations

import json
import os
from typing import Any

try:
    from payment_service.payment_domain.errors import InvalidPaymentCommand, PaymentMismatch, PaymentStateConflict
    from payment_service.payment_domain.providers import (
        ProviderTemporaryError,
        RefundEvidence,
        ProviderRefundStatus,
    )
    from payment_service.payment_domain.state_machine import CaptureEvidence
    from payment_service.payment_persistence.dynamodb_store import DynamoPaymentStore
except ModuleNotFoundError:  # Serverless packages this directory as the service root.
    from payment_domain.errors import InvalidPaymentCommand, PaymentMismatch, PaymentStateConflict
    from payment_domain.providers import ProviderRefundStatus, ProviderTemporaryError, RefundEvidence
    from payment_domain.state_machine import CaptureEvidence
    from payment_persistence.dynamodb_store import DynamoPaymentStore


def handler(event: dict[str, Any], context: Any) -> dict[str, list[dict[str, str]]]:
    import boto3

    store = DynamoPaymentStore(
        boto3.client("dynamodb"),
        _required_environment("PAYMENTS_TABLE_NAME"),
    )
    failures: list[dict[str, str]] = []
    for record in event.get("Records", []):
        message_id = record.get("messageId", "unknown")
        try:
            _process_record(store, record)
        except ProviderTemporaryError as error:
            print(json.dumps({"event": "payment_webhook_retry", "messageId": message_id, "errorType": type(error).__name__}))
            failures.append({"itemIdentifier": message_id})
        except (InvalidPaymentCommand, PaymentMismatch, PaymentStateConflict) as error:
            # The signed delivery is retained as a receipt. A binding mismatch
            # must not be retried as if it were a transport failure.
            print(json.dumps({"event": "payment_webhook_review", "messageId": message_id, "errorType": type(error).__name__}))
            event_id = _event_id(record)
            if event_id is not None:
                store.mark_webhook_processed("cashfree", event_id, "needs_review")
        except Exception as error:  # pragma: no cover - AWS/runtime boundary
            print(json.dumps({"event": "payment_webhook_retry", "messageId": message_id, "errorType": type(error).__name__}))
            failures.append({"itemIdentifier": message_id})
    return {"batchItemFailures": failures}


def _process_record(store: DynamoPaymentStore, record: dict[str, Any]) -> None:
    body = record.get("body")
    if not isinstance(body, str):
        raise InvalidPaymentCommand("webhook queue body must be JSON")
    try:
        message = json.loads(body)
    except json.JSONDecodeError as error:
        raise InvalidPaymentCommand("webhook queue body must be valid JSON") from error
    if not isinstance(message, dict) or message.get("provider") != "cashfree":
        raise InvalidPaymentCommand("webhook queue message is invalid")
    event_id = _required_text(message, "event_id")
    event_type = message.get("event_type")
    if event_type == "capture":
        evidence = _capture(message.get("capture"))
        result = store.apply_capture(evidence)
    elif event_type == "refund":
        evidence = _refund(message.get("refund"))
        result = store.apply_refund(evidence)
    else:
        raise InvalidPaymentCommand("webhook queue event type is unsupported")
    store.mark_webhook_processed("cashfree", event_id, result)


def _capture(value: Any) -> CaptureEvidence:
    if not isinstance(value, dict):
        raise InvalidPaymentCommand("capture evidence is missing")
    return CaptureEvidence(
        provider_payment_id=_required_text(value, "provider_payment_id"),
        amount_paise=_required_int(value, "amount_paise"),
        currency=_required_text(value, "currency"),
        merchant_account_id=_required_text(value, "merchant_account_id"),
        provider_environment=_required_text(value, "provider_environment"),
        captured_at_epoch=_required_int(value, "captured_at_epoch"),
        provider_order_id=_required_text(value, "provider_order_id"),
    )


def _refund(value: Any) -> RefundEvidence:
    if not isinstance(value, dict):
        raise InvalidPaymentCommand("refund evidence is missing")
    try:
        status = ProviderRefundStatus(_required_text(value, "status"))
    except ValueError as error:
        raise InvalidPaymentCommand("refund status is invalid") from error
    return RefundEvidence(
        refund_id=_required_text(value, "refund_id"),
        provider_refund_id=value.get("provider_refund_id"),
        status=status,
        amount_paise=_required_int(value, "amount_paise"),
        currency=_required_text(value, "currency"),
        provider_order_id=_required_text(value, "provider_order_id"),
        merchant_account_id=_required_text(value, "merchant_account_id"),
        provider_environment=_required_text(value, "provider_environment"),
    )


def _required_text(value: Any, key: str) -> str:
    candidate = value.get(key) if isinstance(value, dict) else None
    if not isinstance(candidate, str) or not candidate.strip() or len(candidate) > 256:
        raise InvalidPaymentCommand(f"{key} must be a bounded string")
    return candidate


def _event_id(record: dict[str, Any]) -> str | None:
    body = record.get("body")
    if not isinstance(body, str):
        return None
    try:
        message = json.loads(body)
    except json.JSONDecodeError:
        return None
    event_id = message.get("event_id") if isinstance(message, dict) else None
    return event_id if isinstance(event_id, str) and event_id else None


def _required_int(value: Any, key: str) -> int:
    candidate = value.get(key) if isinstance(value, dict) else None
    if not isinstance(candidate, int) or isinstance(candidate, bool) or candidate < 0:
        raise InvalidPaymentCommand(f"{key} must be a non-negative integer")
    return candidate


def _required_environment(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"missing required environment setting: {name}")
    return value
