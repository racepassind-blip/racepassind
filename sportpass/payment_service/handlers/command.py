"""SQS command consumer for payments and manual refund evidence."""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from typing import Any

try:
    from payment_service.payment_domain.contracts import CreatePaymentCommand, ReconcilePaymentCommand, RecordManualRefundCommand, RequestRefundCommand, ServiceEnvelope
    from payment_service.payment_domain.errors import InvalidPaymentCommand, PaymentMismatch
    from payment_service.payment_domain.providers import ProviderPermanentError, ProviderTemporaryError
    from payment_service.payment_persistence.dynamodb_store import DynamoPaymentStore
    from payment_service.payment_providers.cashfree import CashfreeProvider
    from payment_service.payment_worker import CheckoutJob, CheckoutWorker, ReconcileJob, ReconcileWorker, RefundJob, RefundWorker
    from payment_service.secrets import SecretConfigurationError, SecretManagerError, cashfree_environment
except ModuleNotFoundError:  # Serverless packages this directory as the service root.
    from payment_domain.contracts import CreatePaymentCommand, ReconcilePaymentCommand, RecordManualRefundCommand, RequestRefundCommand, ServiceEnvelope
    from payment_domain.errors import InvalidPaymentCommand, PaymentMismatch
    from payment_domain.providers import ProviderPermanentError, ProviderTemporaryError
    from payment_persistence.dynamodb_store import DynamoPaymentStore
    from payment_providers.cashfree import CashfreeProvider
    from payment_worker import CheckoutJob, CheckoutWorker, ReconcileJob, ReconcileWorker, RefundJob, RefundWorker
    from secrets import SecretConfigurationError, SecretManagerError, cashfree_environment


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
        except InvalidPaymentCommand as error:
            # Invalid producer input is permanent; allow the queue message to
            # leave the retry loop and retain only a sanitized diagnostic.
            print(json.dumps({
                "event": "payment_command_rejected",
                "messageId": message_id,
                "errorType": type(error).__name__,
            }))
        except PaymentMismatch as error:
            print(json.dumps({
                "event": "payment_command_review",
                "messageId": message_id,
                "errorType": type(error).__name__,
            }))
        except ProviderPermanentError as error:
            # The payment intent/outbox remains durable for operator or
            # reconciliation recovery; do not retry a permanently invalid
            # provider configuration or request forever.
            print(json.dumps({
                "event": "payment_provider_rejected",
                "messageId": message_id,
                "errorType": type(error).__name__,
            }))
        except Exception as error:  # pragma: no cover - AWS/runtime boundary
            print(json.dumps({
                "event": "payment_command_retry",
                "messageId": message_id,
                "errorType": type(error).__name__,
                **_aws_error_details(error),
            }))
            failures.append({"itemIdentifier": message_id})
    return {"batchItemFailures": failures}


def _process_record(store: DynamoPaymentStore, record: dict[str, Any]) -> None:
    body = record.get("body")
    if not isinstance(body, str):
        raise InvalidPaymentCommand("SQS message body must be JSON")
    try:
        decoded = json.loads(body)
    except json.JSONDecodeError as error:
        raise InvalidPaymentCommand("SQS message body must be valid JSON") from error
    if not isinstance(decoded, dict):
        raise InvalidPaymentCommand("SQS message body must be an object")
    envelope = _envelope(decoded.get("envelope"))
    command_type = decoded.get("command_type", "CreatePayment")
    if command_type == "RequestRefund":
        _process_refund_record(store, envelope, decoded.get("command"))
        return
    if command_type == "RecordManualRefund":
        _process_manual_refund_record(store, envelope, decoded.get("command"))
        return
    if command_type == "ReconcilePayment":
        _process_reconcile_record(store, envelope, decoded.get("command"))
        return
    if command_type != "CreatePayment":
        raise InvalidPaymentCommand("unsupported payment command type")
    command = _command(decoded.get("command"))

    existing = store.get_command_result(envelope)
    if existing is not None:
        payment_id = existing
        payment = store.get_payment(payment_id)
    else:
        existing_order = store.get_order_claim(envelope, command.product_order_id)
        if existing_order is not None:
            raise InvalidPaymentCommand("product order already has a payment")

        payment_id = _deterministic_payment_id(envelope)
        try:
            payment = store.create_intent(
                envelope,
                command,
                payment_id=payment_id,
                now_epoch=int(time.time()),
            )
        except Exception:
            # A concurrent duplicate may have committed the command while this
            # consumer was running. Re-read before allowing SQS to retry.
            committed = store.get_command_result(envelope)
            if committed is None:
                raise
            payment_id = committed
            payment = store.get_payment(payment_id)

    if payment.provider_order_id is not None:
        store.replay_checkout_session(
            payment,
            replay_key=envelope.causation_id,
            now_epoch=int(time.time()),
        )
        print(json.dumps({
            "event": "payment_session_ready_replay_requested",
            "correlationId": payment.product_order_id,
            "paymentId": payment.payment_id,
            "causationId": envelope.causation_id,
        }))
        return
    try:
        result = CheckoutWorker(store, _provider()).process(
            CheckoutJob(payment_id, command.idempotency_key, payment.version, envelope.causation_id)
        )
    except ProviderTemporaryError:
        receive_count = _receive_count(record)
        if receive_count >= _max_checkout_receives():
            store.mark_checkout_failed(
                payment_id,
                expected_version=payment.version,
                failure_code="provider_unavailable",
                attempt_id=envelope.causation_id,
                now_epoch=int(time.time()),
            )
            print(json.dumps({
                "event": "payment_checkout_failed_after_retries",
                "paymentId": payment_id,
                "productOrderId": payment.product_order_id,
                "causationId": envelope.causation_id,
                "attempts": receive_count,
            }))
            return
        print(json.dumps({
            "event": "payment_checkout_retry",
            "paymentId": payment_id,
            "productOrderId": payment.product_order_id,
            "causationId": envelope.causation_id,
            "attempts": receive_count,
        }))
        raise
    except (ProviderPermanentError, PaymentMismatch) as error:
        # Permanent provider/configuration errors are durable product state,
        # not a reason to leave Core in session_pending forever.  The failure
        # event carries only the safe code; the provider message stays in logs.
        store.mark_checkout_failed(
            payment_id,
            expected_version=payment.version,
            failure_code=getattr(error, "code", "provider_rejected"),
            attempt_id=envelope.causation_id,
            now_epoch=int(time.time()),
        )
        return
    if result.status == "retry":
        raise ProviderTemporaryError("provider checkout requires queue retry")


def _receive_count(record: dict[str, Any]) -> int:
    attributes = record.get("attributes")
    raw = attributes.get("ApproximateReceiveCount") if isinstance(attributes, dict) else None
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        return 1


def _max_checkout_receives() -> int:
    raw = os.environ.get("PAYMENT_COMMAND_MAX_RECEIVES", "5")
    try:
        return max(1, int(raw))
    except ValueError:
        return 5


def _aws_error_details(error: Exception) -> dict[str, str]:
    """Return safe AWS metadata without logging provider or customer data."""

    response = getattr(error, "response", None)
    if not isinstance(response, dict):
        return {}
    error_info = response.get("Error")
    metadata = response.get("ResponseMetadata")
    if not isinstance(error_info, dict):
        error_info = {}
    if not isinstance(metadata, dict):
        metadata = {}
    details: dict[str, str] = {}
    code = _safe_log_value(error_info.get("Code"))
    message = _safe_log_message(error_info.get("Message"))
    operation = _safe_log_value(
        error_info.get("Operation")
        or response.get("Operation")
        or getattr(error, "operation_name", None)
    )
    request_id = _safe_log_value(metadata.get("RequestId"))
    if code:
        details["awsErrorCode"] = code
    if message:
        details["awsErrorMessage"] = message
    if operation:
        details["awsOperation"] = operation
    if request_id:
        details["awsRequestId"] = request_id
    return details


def _safe_log_value(value: Any) -> str | None:
    """Keep only bounded identifier-like values suitable for structured logs."""

    if not isinstance(value, str) or not value:
        return None
    value = value[:128]
    return value if re.fullmatch(r"[A-Za-z0-9._:-]+", value) else None


def _safe_log_message(value: Any) -> str | None:
    """Keep a bounded, single-line AWS diagnostic without logging payloads."""

    if not isinstance(value, str) or not value:
        return None
    value = re.sub(r"\s+", " ", value).strip()[:512]
    return value or None


def _process_refund_record(
    store: DynamoPaymentStore,
    envelope: ServiceEnvelope,
    value: Any,
) -> None:
    if _refund_mode() == "manual":
        # Core normally holds these jobs before they reach this queue. This
        # guard protects the provider boundary during rollout and prevents
        # stale or replayed messages from submitting a refund.
        print(json.dumps({"event": "automatic_refund_disabled", "refundMode": "manual"}))
        return
    command = _refund_command(value)
    existing = store.get_command_result(envelope)
    if existing is None:
        try:
            refund_id = store.create_refund_request(
                envelope,
                command,
                now_epoch=int(time.time()),
            )
        except Exception:
            # A concurrent retry may have committed the reservation. Re-read
            # the idempotency record before allowing the message to retry.
            refund_id = store.get_command_result(envelope)
            if refund_id is None:
                raise
    else:
        refund_id = existing

    refund = store.get_refund(command.payment_id, refund_id)
    if refund is None or refund.refund_id != command.refund_id:
        raise InvalidPaymentCommand("refund idempotency record does not match the refund")
    if (
        refund.payment_id != command.payment_id
        or refund.product_order_id != command.product_order_id
        or refund.amount_paise != command.amount_paise
        or refund.currency != command.currency
    ):
        raise InvalidPaymentCommand("refund idempotency record does not match the command")
    try:
        provider = _provider()
    except ProviderPermanentError as error:
        store.mark_refund_failed(
            command.payment_id,
            refund.refund_id,
            reason=str(error) or type(error).__name__,
            now_epoch=int(time.time()),
        )
        return
    result = RefundWorker(store, provider).process(
        RefundJob(
            payment_id=command.payment_id,
            refund_id=refund.refund_id,
            amount_paise=refund.amount_paise,
            idempotency_key=command.idempotency_key,
        )
    )
    if result.status == "retry":
        raise ProviderTemporaryError("provider refund requires queue retry")


def _process_reconcile_record(
    store: DynamoPaymentStore,
    envelope: ServiceEnvelope,
    value: Any,
) -> None:
    command = _reconcile_command(value)
    payment = store.get_payment(command.payment_id)
    if (
        payment.product_id != envelope.product_id
        or payment.tenant_id != envelope.tenant_id
        or payment.product_order_id != command.product_order_id
        or payment.amount_paise != command.amount_paise
        or payment.currency != command.currency
    ):
        raise PaymentMismatch("reconcile command does not match the saved payment")
    try:
        provider = _provider()
    except ProviderPermanentError:
        # Configuration errors are surfaced through logs and the next explicit
        # status request. They must not cause an unbounded SQS retry loop.
        raise
    result = ReconcileWorker(store, provider).process(
        ReconcileJob(
            payment_id=command.payment_id,
            product_order_id=command.product_order_id,
            amount_paise=command.amount_paise,
            currency=command.currency,
            replay_key=envelope.causation_id,
        )
    )
    print(json.dumps({
        "event": "payment_reconcile_result",
        "correlationId": payment.product_order_id,
        "paymentId": payment.payment_id,
        "result": result.status,
    }))


def _process_manual_refund_record(
    store: DynamoPaymentStore,
    envelope: ServiceEnvelope,
    value: Any,
) -> None:
    command = _manual_refund_command(value)
    existing = store.get_command_result(envelope)
    if existing is not None:
        return
    store.record_manual_refund(envelope, command, now_epoch=int(time.time()))


def _provider():
    provider_name = os.environ.get("PAYMENT_PROVIDER", "cashfree").strip().lower()
    if provider_name != "cashfree":
        raise ProviderPermanentError("unsupported payment provider", code="provider_configuration")
    try:
        return CashfreeProvider(environment=cashfree_environment())
    except SecretConfigurationError as error:
        raise ProviderPermanentError("Cashfree configuration is unavailable", code="provider_configuration") from error
    except SecretManagerError as error:
        raise ProviderTemporaryError("Cashfree secret is temporarily unavailable") from error


def _refund_mode() -> str:
    value = os.environ.get("PAYMENT_REFUND_MODE", "manual").strip().lower()
    return value if value in {"manual", "automatic"} else "manual"


def _envelope(value: Any) -> ServiceEnvelope:
    if not isinstance(value, dict):
        raise InvalidPaymentCommand("envelope must be an object")
    return ServiceEnvelope(
        schema_version=value.get("schema_version"),
        message_id=value.get("message_id"),
        product_id=value.get("product_id"),
        tenant_id=value.get("tenant_id"),
        correlation_id=value.get("correlation_id"),
        causation_id=value.get("causation_id"),
        occurred_at_epoch=value.get("occurred_at_epoch"),
        idempotency_key=value.get("idempotency_key"),
        payload_digest=value.get("payload_digest"),
        payload=value.get("payload", {}),
    )


def _command(value: Any) -> CreatePaymentCommand:
    if not isinstance(value, dict):
        raise InvalidPaymentCommand("command must be an object")
    return CreatePaymentCommand(
        product_order_id=value.get("product_order_id"),
        amount_paise=value.get("amount_paise"),
        currency=value.get("currency"),
        merchant_account_id=value.get("merchant_account_id"),
        provider_environment=value.get("provider_environment"),
        idempotency_key=value.get("idempotency_key"),
        payload_digest=value.get("payload_digest"),
        customer_id=value.get("customer_id"),
        customer_phone=value.get("customer_phone"),
        customer_email=value.get("customer_email"),
        customer_name=value.get("customer_name"),
        return_url=value.get("return_url"),
    )


def _reconcile_command(value: Any) -> ReconcilePaymentCommand:
    if not isinstance(value, dict):
        raise InvalidPaymentCommand("command must be an object")
    return ReconcilePaymentCommand(
        payment_id=value.get("payment_id"),
        product_order_id=value.get("product_order_id"),
        amount_paise=value.get("amount_paise"),
        currency=value.get("currency"),
    )


def _refund_command(value: Any) -> RequestRefundCommand:
    if not isinstance(value, dict):
        raise InvalidPaymentCommand("command must be an object")
    return RequestRefundCommand(
        payment_id=value.get("payment_id"),
        product_order_id=value.get("product_order_id"),
        refund_id=value.get("refund_id"),
        amount_paise=value.get("amount_paise"),
        currency=value.get("currency"),
        idempotency_key=value.get("idempotency_key"),
        payload_digest=value.get("payload_digest"),
        reason=value.get("reason"),
    )


def _manual_refund_command(value: Any) -> RecordManualRefundCommand:
    if not isinstance(value, dict):
        raise InvalidPaymentCommand("command must be an object")
    return RecordManualRefundCommand(
        payment_id=value.get("payment_id"),
        product_order_id=value.get("product_order_id"),
        refund_id=value.get("refund_id"),
        amount_paise=value.get("amount_paise"),
        currency=value.get("currency"),
        provider_refund_id=value.get("provider_refund_id"),
        idempotency_key=value.get("idempotency_key"),
        payload_digest=value.get("payload_digest"),
        reason=value.get("reason"),
    )


def _deterministic_payment_id(envelope: ServiceEnvelope) -> str:
    digest = hashlib.sha256(
        f"{envelope.product_id}\x00{envelope.tenant_id}\x00{envelope.idempotency_key}".encode()
    ).hexdigest()
    return f"pay_{digest[:32]}"


def _required_environment(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"missing required environment setting: {name}")
    return value
