from __future__ import annotations

import json

from botocore.exceptions import ClientError
import pytest

from payment_service.handlers import command as command_handler
from payment_service.payment_domain import CaptureEvidence, PaymentAggregate, ProviderPermanentError, ProviderTemporaryError, ProviderRefundStatus, RefundEvidence
from payment_service.payment_persistence.dynamodb_store import StoredRefund


def _payment() -> PaymentAggregate:
    return PaymentAggregate(
        payment_id="payment-1",
        product_id="sportpass",
        tenant_id="org-1",
        product_order_id="order-1",
        amount_paise=10_000,
        currency="INR",
        merchant_account_id="account",
        provider_environment="sandbox",
        merchant_reference="sportpass-payment-1",
        status="captured",
        provider_order_id="provider-order-1",
        refund_available_paise=5_000,
    )


class FakeStore:
    def __init__(self) -> None:
        self.command_result = None
        self.created = None
        self.applied = None
        self.manual = None

    def get_command_result(self, envelope):
        return self.command_result

    def create_refund_request(self, envelope, command, *, now_epoch):
        self.created = command
        self.command_result = command.refund_id
        return command.refund_id

    def get_refund(self, payment_id, refund_id):
        return StoredRefund(
            payment_id=payment_id,
            refund_id=refund_id,
            product_order_id="order-1",
            amount_paise=5_000,
            currency="INR",
            status="reserved",
            idempotency_key="refund-key-123456",
        )

    def get_payment(self, payment_id):
        return _payment()

    def apply_refund(self, evidence, *, now_epoch=None):
        self.applied = evidence
        return "RefundConfirmed"

    def mark_refund_failed(self, payment_id, refund_id, *, reason, now_epoch=None):
        raise AssertionError("the provider should not fail")

    def record_manual_refund(self, envelope, command, *, now_epoch):
        self.manual = command
        self.command_result = command.refund_id
        return command.refund_id


class FakeProvider:
    def create_refund(self, payment, *, refund_id, amount_paise, idempotency_key):
        return RefundEvidence(
            refund_id=refund_id,
            provider_refund_id="provider-refund-1",
            status=ProviderRefundStatus.CONFIRMED,
            amount_paise=amount_paise,
            currency="INR",
            provider_order_id=payment.provider_order_id,
            merchant_account_id=payment.merchant_account_id,
            provider_environment=payment.provider_environment,
        )


class CheckoutFailureStore:
    def __init__(self) -> None:
        self.failure = None

    def get_command_result(self, envelope):
        return "payment-1"

    def get_payment(self, payment_id):
        return PaymentAggregate(
            payment_id=payment_id,
            product_id="sportpass",
            tenant_id="org-1",
            product_order_id="order-1",
            amount_paise=10_000,
            currency="INR",
            merchant_account_id="account",
            provider_environment="sandbox",
            merchant_reference="sportpass-payment-1",
        )

    def mark_checkout_failed(self, payment_id, *, expected_version, failure_code, attempt_id, now_epoch):
        self.failure = (payment_id, expected_version, failure_code)
        self.attempt_id = attempt_id


class ReadyReplayStore(CheckoutFailureStore):
    def get_payment(self, payment_id):
        return PaymentAggregate(
            payment_id=payment_id,
            product_id="sportpass",
            tenant_id="org-1",
            product_order_id="order-1",
            amount_paise=10_000,
            currency="INR",
            merchant_account_id="account",
            provider_environment="sandbox",
            merchant_reference="sportpass-payment-1",
            provider_order_id="provider-order-1",
            checkout_token="session-1",
        )

    def replay_checkout_session(self, payment, *, replay_key, now_epoch):
        self.replay = (payment.payment_id, replay_key)
        return "replayed"


class ReconcileStore:
    def __init__(self) -> None:
        self.payment = PaymentAggregate(
            payment_id="payment-1",
            product_id="sportpass",
            tenant_id="org-1",
            product_order_id="order-1",
            amount_paise=2_000,
            currency="INR",
            merchant_account_id="account",
            provider_environment="sandbox",
            merchant_reference="sportpass-payment-1",
            provider_order_id="sp-payment-1",
        )
        self.evidence = None

    def get_payment(self, payment_id):
        assert payment_id == "payment-1"
        return self.payment

    def apply_capture(self, evidence, *, now_epoch=None):
        self.evidence = evidence
        return "PaymentCaptured"


class ReconcileProvider:
    def fetch_capture(self, payment):
        return CaptureEvidence(
            provider_payment_id="cf-payment-1",
            amount_paise=2_000,
            currency="INR",
            merchant_account_id="account",
            provider_environment="sandbox",
            captured_at_epoch=1_700_000_000,
            provider_order_id="sp-payment-1",
        )


def test_command_handler_durably_records_permanent_checkout_provider_failure(monkeypatch) -> None:
    store = CheckoutFailureStore()
    monkeypatch.setattr(
        command_handler,
        "_provider",
        lambda: (_ for _ in ()).throw(ProviderPermanentError("missing credentials", code="provider_configuration")),
    )
    digest = "checkout-digest-1"
    body = {
        "envelope": {
            "schema_version": 1,
            "message_id": "checkout-message-1",
            "product_id": "sportpass",
            "tenant_id": "org-1",
            "correlation_id": "order-1",
            "causation_id": "outbox-1",
            "occurred_at_epoch": 1_700_000_000,
            "idempotency_key": "payment-order-123",
            "payload_digest": digest,
        },
        "command": {
            "product_order_id": "order-1",
            "amount_paise": 10_000,
            "currency": "INR",
            "merchant_account_id": "account",
            "provider_environment": "sandbox",
            "idempotency_key": "payment-order-123",
            "payload_digest": digest,
            "customer_id": "registration-1",
            "customer_phone": "9876543210",
            "customer_email": "runner@example.com",
            "customer_name": "Runner",
            "return_url": "https://sportpass.example/payment-return",
        },
    }

    command_handler._process_record(store, {"body": json.dumps(body)})

    assert store.failure == ("payment-1", 1, "provider_configuration")
    assert store.attempt_id == "outbox-1"


def _checkout_body() -> dict[str, object]:
    digest = "checkout-digest-1"
    return {
        "envelope": {
            "schema_version": 1, "message_id": "checkout-message-1", "product_id": "sportpass",
            "tenant_id": "org-1", "correlation_id": "order-1", "causation_id": "outbox-1",
            "occurred_at_epoch": 1_700_000_000, "idempotency_key": "payment-order-123", "payload_digest": digest,
        },
        "command": {
            "product_order_id": "order-1", "amount_paise": 10_000, "currency": "INR",
            "merchant_account_id": "account", "provider_environment": "sandbox",
            "idempotency_key": "payment-order-123", "payload_digest": digest,
            "customer_id": "registration-1", "customer_phone": "9876543210",
            "customer_email": "runner@example.com", "customer_name": "Runner",
            "return_url": "https://sportpass.example/payment-return",
        },
    }


def test_command_handler_replays_ready_session_for_duplicate_command(monkeypatch) -> None:
    store = ReadyReplayStore()
    command_handler._process_record(store, {"body": json.dumps(_checkout_body())})
    assert store.replay == ("payment-1", "outbox-1")


def test_command_handler_reconciles_existing_payment_from_provider(monkeypatch) -> None:
    store = ReconcileStore()
    monkeypatch.setattr(command_handler, "_provider", lambda: ReconcileProvider())
    body = {
        "command_type": "ReconcilePayment",
        "envelope": {
            "schema_version": 1, "message_id": "reconcile-message-1", "product_id": "sportpass",
            "tenant_id": "org-1", "correlation_id": "order-1", "causation_id": "reconcile-1",
            "occurred_at_epoch": 1_700_000_000, "idempotency_key": "reconcile-payment-1-reconcile-1",
            "payload_digest": "reconcile-digest-1",
        },
        "command": {
            "payment_id": "payment-1", "product_order_id": "order-1",
            "amount_paise": 2_000, "currency": "INR",
        },
    }

    command_handler._process_record(store, {"body": json.dumps(body)})

    assert store.evidence is not None
    assert store.evidence.provider_payment_id == "cf-payment-1"


def test_temporary_provider_failure_becomes_durable_after_queue_limit(monkeypatch) -> None:
    store = CheckoutFailureStore()
    monkeypatch.setattr(
        command_handler,
        "_provider",
        lambda: (_ for _ in ()).throw(ProviderTemporaryError("secret service unavailable")),
    )

    command_handler._process_record(
        store,
        {"body": json.dumps(_checkout_body()), "attributes": {"ApproximateReceiveCount": "5"}},
    )

    assert store.failure == ("payment-1", 1, "provider_unavailable")


def test_temporary_provider_failure_is_retried_before_queue_limit(monkeypatch) -> None:
    store = CheckoutFailureStore()
    monkeypatch.setattr(
        command_handler,
        "_provider",
        lambda: (_ for _ in ()).throw(ProviderTemporaryError("secret service unavailable")),
    )

    with pytest.raises(ProviderTemporaryError):
        command_handler._process_record(
            store,
            {"body": json.dumps(_checkout_body()), "attributes": {"ApproximateReceiveCount": "4"}},
        )
    assert store.failure is None


def test_aws_error_details_are_safe_and_actionable() -> None:
    error = ClientError(
        {
            "Error": {
                "Code": "AccessDeniedException",
                    "Message": "access denied\ninternal detail",
            },
            "ResponseMetadata": {"RequestId": "request-123"},
        },
        "TransactWriteItems",
    )

    assert command_handler._aws_error_details(error) == {
        "awsErrorCode": "AccessDeniedException",
        "awsErrorMessage": "access denied internal detail",
        "awsOperation": "TransactWriteItems",
        "awsRequestId": "request-123",
    }
    assert "\n" not in json.dumps(command_handler._aws_error_details(error))


def test_command_handler_accepts_provider_neutral_request_refund(monkeypatch) -> None:
    store = FakeStore()
    monkeypatch.setenv("PAYMENT_REFUND_MODE", "automatic")
    monkeypatch.setattr(command_handler, "_provider", lambda: FakeProvider())
    digest = "refund-digest-1"
    body = {
        "command_type": "RequestRefund",
        "envelope": {
            "schema_version": 1,
            "message_id": "message-refund-1",
            "product_id": "sportpass",
            "tenant_id": "org-1",
            "correlation_id": "correlation-refund-1",
            "causation_id": "causation-refund-1",
            "occurred_at_epoch": 1_700_000_000,
            "idempotency_key": "refund-key-123456",
            "payload_digest": digest,
        },
        "command": {
            "payment_id": "payment-1",
            "product_order_id": "order-1",
            "refund_id": "refund-1",
            "amount_paise": 5_000,
            "currency": "INR",
            "idempotency_key": "refund-key-123456",
            "payload_digest": digest,
            "reason": "participant cancellation",
        },
    }

    command_handler._process_record(store, {"body": json.dumps(body)})

    assert store.created.refund_id == "refund-1"
    assert store.applied.refund_id == "refund-1"


def test_command_handler_drops_stale_automatic_refund_in_manual_mode(monkeypatch) -> None:
    store = FakeStore()
    monkeypatch.setenv("PAYMENT_REFUND_MODE", "manual")
    monkeypatch.setattr(command_handler, "_provider", lambda: (_ for _ in ()).throw(AssertionError("provider must not be called")))
    command_handler._process_record(
        store,
        {
            "body": json.dumps(
                {
                    "command_type": "RequestRefund",
                    "envelope": {
                        "schema_version": 1,
                        "message_id": "stale-refund-message",
                        "product_id": "sportpass",
                        "tenant_id": "org-1",
                        "correlation_id": "order-1",
                        "causation_id": "outbox-1",
                        "occurred_at_epoch": 1_700_000_000,
                        "idempotency_key": "stale-refund-key-1234",
                        "payload_digest": "stale-refund-digest",
                    },
                }
            ),
        },
    )
    assert store.created is None
    assert store.applied is None


def test_command_handler_records_manual_refund_evidence_without_provider_call(monkeypatch) -> None:
    store = FakeStore()
    monkeypatch.setenv("PAYMENT_REFUND_MODE", "manual")
    digest = "manual-refund-digest-1"
    body = {
        "command_type": "RecordManualRefund",
        "envelope": {
            "schema_version": 1,
            "message_id": "message-manual-refund-1",
            "product_id": "sportpass",
            "tenant_id": "org-1",
            "correlation_id": "order-1",
            "causation_id": "outbox-1",
            "occurred_at_epoch": 1_700_000_000,
            "idempotency_key": "manual-refund-key-1234",
            "payload_digest": digest,
        },
        "command": {
            "payment_id": "payment-1",
            "product_order_id": "order-1",
            "refund_id": "refund-1",
            "amount_paise": 5_000,
            "currency": "INR",
            "provider_refund_id": "cashfree-refund-1",
            "idempotency_key": "manual-refund-key-1234",
            "payload_digest": digest,
            "reason": "manual dashboard refund",
        },
    }

    command_handler._process_record(store, {"body": json.dumps(body)})

    assert store.manual.provider_refund_id == "cashfree-refund-1"
