from __future__ import annotations

from dataclasses import replace

from payment_service.payment_domain import CheckoutSession, PaymentFailureEvidence, PaymentProvider, ProviderTemporaryError
from payment_service.payment_domain.state_machine import PaymentAggregate, PaymentStatus
from payment_service.payment_worker import CheckoutJob, CheckoutWorker


def _payment() -> PaymentAggregate:
    return PaymentAggregate(
        payment_id="payment-1",
        product_id="sportpass",
        tenant_id="org-1",
        product_order_id="order-1",
        amount_paise=100,
        currency="INR",
        merchant_account_id="account",
        provider_environment="sandbox",
        merchant_reference="sportpass-payment-1",
    )


class FakeStore:
    def __init__(self) -> None:
        self.payment = _payment()
        self.saved = None

    def get_payment(self, payment_id: str) -> PaymentAggregate:
        assert payment_id == self.payment.payment_id
        return self.payment

    def save_checkout_session(self, payment_id: str, expected_version: int, payment: PaymentAggregate, now_epoch=None, attempt_id=None) -> None:
        self.saved = (payment_id, expected_version, payment, attempt_id)
        self.payment = payment


class FakeProvider:
    def __init__(self) -> None:
        self.keys: list[str] = []

    def create_checkout(self, payment, *, idempotency_key):
        self.keys.append(idempotency_key)
        return CheckoutSession("provider-order-1", "https://provider.example/checkout/1", 100, "INR", "account", "sandbox")

    def fetch_capture(self, payment):
        return None

    def verify_webhook(self, raw_body, headers):
        raise NotImplementedError

    def create_refund(self, payment, *, refund_id, amount_paise, idempotency_key):
        raise NotImplementedError


class TimeoutProvider(FakeProvider):
    def create_checkout(self, payment, *, idempotency_key):
        self.keys.append(idempotency_key)
        raise ProviderTemporaryError("ambiguous")


class FailedAttemptProvider(FakeProvider):
    def fetch_capture(self, payment):
        return PaymentFailureEvidence(
            failure_code="user_dropped",
            failed_at_epoch=1_700_000_001,
            provider_order_id="provider-order-1",
            merchant_account_id="account",
            provider_environment="sandbox",
            provider_payment_id="provider-payment-1",
        )


class ReconcileFailureStore:
    def __init__(self) -> None:
        self.payment = replace(_payment(), provider_order_id="provider-order-1")
        self.failure = None

    def get_payment(self, payment_id):
        return self.payment

    def apply_capture(self, evidence, *, now_epoch=None):
        raise AssertionError("a failed provider attempt must not be treated as capture")

    def apply_payment_failure(self, evidence, *, now_epoch=None):
        self.failure = evidence
        return "PaymentFailed"


def test_worker_saves_bound_checkout_response_once() -> None:
    store = FakeStore()
    provider = FakeProvider()
    worker = CheckoutWorker(store, provider)

    result = worker.process(CheckoutJob("payment-1", "checkout-key-123456", 1))
    replay = worker.process(CheckoutJob("payment-1", "checkout-key-123456", 2))

    assert result.status == "ready"
    assert replay.status == "already_ready"
    assert provider.keys == ["checkout-key-123456"]
    assert store.saved[1] == 1
    assert store.saved[3] is None


def test_provider_timeout_requests_retry_with_same_key() -> None:
    store = FakeStore()
    provider = TimeoutProvider()
    worker = CheckoutWorker(store, provider)
    job = CheckoutJob("payment-1", "checkout-key-123456", 1)

    first = worker.process(job)
    second = worker.process(job)

    assert first.status == "retry"
    assert second.status == "retry"
    assert provider.keys == ["checkout-key-123456", "checkout-key-123456"]
    assert store.saved is None


def test_reconcile_persists_provider_failure_without_treating_it_as_capture() -> None:
    from payment_service.payment_worker import ReconcileJob, ReconcileWorker

    store = ReconcileFailureStore()
    result = ReconcileWorker(store, FailedAttemptProvider()).process(
        ReconcileJob("payment-1", "order-1", 100, "INR")
    )

    assert result.status == "PaymentFailed"
    assert store.failure.failure_code == "user_dropped"


class CapturedReplayStore:
    def __init__(self) -> None:
        self.payment = replace(
            _payment(),
            status=PaymentStatus.CAPTURED,
            provider_order_id="provider-order-1",
            provider_payment_id="provider-payment-1",
            captured_at_epoch=1_700_000_001,
        )
        self.replay = None

    def get_payment(self, payment_id):
        return self.payment

    def replay_capture_event(self, payment, *, replay_key, now_epoch=None):
        self.replay = (payment.payment_id, replay_key)
        return "replayed"


def test_reconcile_replays_capture_event_for_already_captured_payment() -> None:
    from payment_service.payment_worker import ReconcileJob, ReconcileWorker

    store = CapturedReplayStore()
    result = ReconcileWorker(store, FakeProvider()).process(
        ReconcileJob("payment-1", "order-1", 100, "INR", replay_key="outbox-1")
    )

    assert result.status == "replayed"
    assert store.replay == ("payment-1", "outbox-1")
