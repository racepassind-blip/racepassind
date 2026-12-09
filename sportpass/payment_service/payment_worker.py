"""Retry-safe provider checkout worker boundary."""

from __future__ import annotations

from dataclasses import dataclass
import json
import time
from typing import Protocol

try:
    from payment_service.payment_domain.providers import (
        PaymentProvider,
        PaymentFailureEvidence,
        ProviderPermanentError,
        ProviderTemporaryError,
    )
    from payment_service.payment_domain.errors import PaymentMismatch, PaymentStateConflict
    from payment_service.payment_domain.state_machine import (
        PaymentAggregate,
        apply_checkout_session,
    )
    from payment_service.payment_persistence.dynamodb_store import StoredRefund
except ModuleNotFoundError:  # Serverless packages this directory as the service root.
    from payment_domain.providers import PaymentFailureEvidence, PaymentProvider, ProviderPermanentError, ProviderTemporaryError
    from payment_domain.errors import PaymentMismatch, PaymentStateConflict
    from payment_domain.state_machine import PaymentAggregate, apply_checkout_session
    from payment_persistence.dynamodb_store import StoredRefund


class PaymentStore(Protocol):
    def get_payment(self, payment_id: str) -> PaymentAggregate: ...

    def save_checkout_session(
        self,
        payment_id: str,
        expected_version: int,
        payment: PaymentAggregate,
        now_epoch: int | None = None,
        attempt_id: str | None = None,
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class CheckoutJob:
    payment_id: str
    idempotency_key: str
    expected_version: int
    attempt_id: str | None = None


@dataclass(frozen=True, slots=True)
class CheckoutWorkResult:
    status: str
    payment: PaymentAggregate


@dataclass(frozen=True, slots=True)
class ReconcileJob:
    payment_id: str
    product_order_id: str
    amount_paise: int
    currency: str
    replay_key: str | None = None


@dataclass(frozen=True, slots=True)
class ReconcileWorkResult:
    status: str
    evidence: object | None = None


class ReconcileWorker:
    """Query the provider after a browser return or missed webhook.

    A provider success is still passed through the existing payment store and
    state machine. The browser can request this work, but it can never supply
    the capture evidence itself.
    """

    def __init__(self, store: "ReconcileStore", provider: PaymentProvider) -> None:
        self._store = store
        self._provider = provider

    def process(self, job: ReconcileJob) -> ReconcileWorkResult:
        payment = self._store.get_payment(job.payment_id)
        if (
            payment.product_order_id != job.product_order_id
            or payment.amount_paise != job.amount_paise
            or payment.currency != job.currency
        ):
            raise PaymentMismatch("reconcile command does not match the saved payment")
        if payment.status.value == "captured":
            # A previous capture may have been committed while its product
            # event was lost, rejected, or moved to a dead-letter queue. A
            # status check must repair delivery without touching the provider
            # or creating another charge.
            result = self._store.replay_capture_event(
                payment,
                replay_key=job.replay_key or f"reconcile:{job.payment_id}:{job.product_order_id}",
                now_epoch=int(time.time()),
            )
            return ReconcileWorkResult(result)
        evidence = self._provider.fetch_capture(payment)
        if evidence is None:
            return ReconcileWorkResult("pending")
        if isinstance(evidence, PaymentFailureEvidence):
            result = self._store.apply_payment_failure(evidence, now_epoch=int(time.time()))
            return ReconcileWorkResult(result, evidence)
        result = self._store.apply_capture(evidence, now_epoch=int(time.time()))
        return ReconcileWorkResult(result, evidence)


class ReconcileStore(PaymentStore, Protocol):
    def replay_capture_event(
        self,
        payment: PaymentAggregate,
        *,
        replay_key: str,
        now_epoch: int | None = None,
    ) -> str: ...

    def apply_capture(self, evidence, *, now_epoch: int | None = None) -> str: ...

    def apply_payment_failure(self, evidence: PaymentFailureEvidence, *, now_epoch: int | None = None) -> str: ...


class CheckoutWorker:
    """Provider call outside the DB transaction, with safe replay semantics."""

    def __init__(self, store: PaymentStore, provider: PaymentProvider) -> None:
        self._store = store
        self._provider = provider

    def process(self, job: CheckoutJob) -> CheckoutWorkResult:
        payment = self._store.get_payment(job.payment_id)
        if payment.provider_order_id is not None:
            return CheckoutWorkResult("already_ready", payment)

        print(json.dumps({
            "event": "payment_provider_checkout_start",
            "correlationId": payment.product_order_id,
            "paymentId": payment.payment_id,
        }))

        try:
            session = self._provider.create_checkout(
                payment,
                idempotency_key=job.idempotency_key,
            )
        except ProviderTemporaryError:
            # The queue retries the same job with the same provider key. The
            # adapter must recover the original order instead of creating one.
            return CheckoutWorkResult("retry", payment)

        updated = apply_checkout_session(payment, session)
        self._store.save_checkout_session(
            job.payment_id,
            expected_version=job.expected_version,
            payment=updated,
            now_epoch=int(time.time()),
            attempt_id=job.attempt_id,
        )
        print(json.dumps({
            "event": "payment_provider_checkout_ready",
            "correlationId": payment.product_order_id,
            "paymentId": payment.payment_id,
        }))
        return CheckoutWorkResult("ready", updated)


class RefundStore(PaymentStore, Protocol):
    def get_refund(self, payment_id: str, refund_id: str) -> StoredRefund | None: ...

    def apply_refund(self, evidence, *, now_epoch: int | None = None) -> str: ...

    def mark_refund_failed(
        self,
        payment_id: str,
        refund_id: str,
        *,
        reason: str,
        now_epoch: int | None = None,
    ) -> str: ...


@dataclass(frozen=True, slots=True)
class RefundJob:
    payment_id: str
    refund_id: str
    amount_paise: int
    idempotency_key: str


@dataclass(frozen=True, slots=True)
class RefundWorkResult:
    status: str
    evidence: object | None = None


class RefundWorker:
    """Submit a reserved refund exactly once and normalize its result."""

    def __init__(self, store: RefundStore, provider: PaymentProvider) -> None:
        self._store = store
        self._provider = provider

    def process(self, job: RefundJob) -> RefundWorkResult:
        refund = self._store.get_refund(job.payment_id, job.refund_id)
        if refund is None:
            raise PaymentStateConflict("refund was not found")
        if refund.amount_paise != job.amount_paise:
            raise PaymentMismatch("refund job amount does not match the reserved refund")
        if refund.status == "confirmed":
            return RefundWorkResult("already_complete")
        if refund.status == "failed":
            return RefundWorkResult("already_failed")
        if refund.status in {"pending", "needs_review"}:
            return RefundWorkResult(refund.status)

        payment = self._store.get_payment(job.payment_id)
        try:
            evidence = self._provider.create_refund(
                payment,
                refund_id=job.refund_id,
                amount_paise=job.amount_paise,
                idempotency_key=job.idempotency_key,
            )
            if (
                evidence.refund_id != job.refund_id
                or evidence.amount_paise != job.amount_paise
                or evidence.currency != refund.currency
            ):
                raise PaymentMismatch("provider refund response does not match the reservation")
            result = self._store.apply_refund(evidence, now_epoch=int(time.time()))
            return RefundWorkResult(result, evidence)
        except ProviderTemporaryError:
            return RefundWorkResult("retry")
        except (ProviderPermanentError, PaymentMismatch) as error:
            self._store.mark_refund_failed(
                job.payment_id,
                job.refund_id,
                reason=str(error) or type(error).__name__,
                now_epoch=int(time.time()),
            )
            return RefundWorkResult("failed")
