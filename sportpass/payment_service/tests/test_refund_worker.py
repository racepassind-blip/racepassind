from __future__ import annotations

from payment_service.payment_domain import PaymentAggregate, ProviderPermanentError, ProviderRefundStatus, RefundEvidence
from payment_service.payment_persistence.dynamodb_store import StoredRefund
from payment_service.payment_providers.cashfree import CashfreeIPNotWhitelistedError
from payment_service.payment_worker import RefundJob, RefundWorker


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
        refund_available_paise=10_000,
    )


def _refund(status: str = "reserved") -> StoredRefund:
    return StoredRefund(
        payment_id="payment-1",
        refund_id="refund-1",
        product_order_id="order-1",
        amount_paise=5_000,
        currency="INR",
        status=status,
        idempotency_key="refund-key-123456",
    )


class FakeStore:
    def __init__(self, status: str = "reserved") -> None:
        self.payment = _payment()
        self.refund = _refund(status)
        self.applied = []
        self.failed = []

    def get_payment(self, payment_id: str) -> PaymentAggregate:
        assert payment_id == "payment-1"
        return self.payment

    def get_refund(self, payment_id: str, refund_id: str) -> StoredRefund:
        assert (payment_id, refund_id) == ("payment-1", "refund-1")
        return self.refund

    def apply_refund(self, evidence, *, now_epoch=None) -> str:
        self.applied.append(evidence)
        return "RefundConfirmed" if evidence.status == ProviderRefundStatus.CONFIRMED else "RefundNeedsReview"

    def mark_refund_failed(self, payment_id: str, refund_id: str, *, reason: str, now_epoch=None) -> str:
        self.failed.append((payment_id, refund_id, reason))
        self.refund = _refund("failed")
        return "RefundFailed"


class FakeProvider:
    def __init__(self, evidence_status=ProviderRefundStatus.CONFIRMED) -> None:
        self.evidence_status = evidence_status
        self.keys = []

    def create_checkout(self, payment, *, idempotency_key):
        raise NotImplementedError

    def fetch_capture(self, payment):
        raise NotImplementedError

    def verify_webhook(self, raw_body, headers):
        raise NotImplementedError

    def create_refund(self, payment, *, refund_id, amount_paise, idempotency_key):
        self.keys.append(idempotency_key)
        return RefundEvidence(
            refund_id=refund_id,
            provider_refund_id="provider-refund-1",
            status=self.evidence_status,
            amount_paise=amount_paise,
            currency="INR",
            provider_order_id="provider-order-1",
            merchant_account_id="account",
            provider_environment="sandbox",
        )


class PermanentProvider(FakeProvider):
    def create_refund(self, payment, *, refund_id, amount_paise, idempotency_key):
        raise ProviderPermanentError("refund is not eligible")


class IPBlockedProvider(FakeProvider):
    def create_refund(self, payment, *, refund_id, amount_paise, idempotency_key):
        raise CashfreeIPNotWhitelistedError(
            status_code=403,
            provider_message="current ip is 203.0.113.10",
        )


def _job() -> RefundJob:
    return RefundJob("payment-1", "refund-1", 5_000, "refund-key-123456")


def test_refund_worker_submits_with_stable_key_and_applies_evidence() -> None:
    store = FakeStore()
    provider = FakeProvider()

    result = RefundWorker(store, provider).process(_job())

    assert result.status == "RefundConfirmed"
    assert provider.keys == ["refund-key-123456"]
    assert len(store.applied) == 1


def test_refund_worker_releases_reservation_on_permanent_provider_failure() -> None:
    store = FakeStore()

    result = RefundWorker(store, PermanentProvider()).process(_job())

    assert result.status == "failed"
    assert store.failed[0][:2] == ("payment-1", "refund-1")
    assert store.refund.status == "failed"


def test_refund_worker_retains_reservation_for_ip_allowlist_block() -> None:
    store = FakeStore()

    result = RefundWorker(store, IPBlockedProvider()).process(_job())

    assert result.status == "retry"
    assert store.failed == []
    assert store.refund.status == "reserved"


def test_refund_worker_does_not_call_provider_for_completed_refund() -> None:
    store = FakeStore("confirmed")
    provider = FakeProvider()

    result = RefundWorker(store, provider).process(_job())

    assert result.status == "already_complete"
    assert provider.keys == []
