"""Payment and refund transitions independent of any provider SDK."""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import StrEnum

from .contracts import CreatePaymentCommand
from .errors import InvalidPaymentCommand, PaymentMismatch, PaymentStateConflict, RefundUnavailable
from .providers import CheckoutSession


class PaymentStatus(StrEnum):
    PENDING = "pending"
    CAPTURED = "captured"
    FAILED = "failed"
    EXPIRED = "expired"
    NEEDS_REVIEW = "needs_review"


class RefundStatus(StrEnum):
    RESERVED = "reserved"
    SUBMITTING = "submitting"
    PENDING = "pending"
    CONFIRMED = "confirmed"
    FAILED = "failed"
    NEEDS_REVIEW = "needs_review"


@dataclass(frozen=True, slots=True)
class PaymentAggregate:
    payment_id: str
    product_id: str
    tenant_id: str
    product_order_id: str
    amount_paise: int
    currency: str
    merchant_account_id: str
    provider_environment: str
    merchant_reference: str
    version: int = 1
    status: PaymentStatus = PaymentStatus.PENDING
    provider_order_id: str | None = None
    checkout_token: str | None = None
    checkout_url: str | None = None
    provider_payment_id: str | None = None
    captured_at_epoch: int | None = None
    customer_id: str | None = None
    customer_phone: str | None = None
    customer_email: str | None = None
    customer_name: str | None = None
    return_url: str | None = None
    refund_available_paise: int = 0
    checkout_status: str = "pending"
    checkout_failure_code: str | None = None


@dataclass(frozen=True, slots=True)
class CaptureEvidence:
    provider_payment_id: str
    amount_paise: int
    currency: str
    merchant_account_id: str
    provider_environment: str
    captured_at_epoch: int
    provider_order_id: str | None = None


@dataclass(frozen=True, slots=True)
class RefundAggregate:
    payment_id: str
    captured_paise: int
    refunded_paise: int = 0
    refund_reserved_paise: int = 0


@dataclass(frozen=True, slots=True)
class RefundReservation:
    payment_id: str
    refund_id: str
    amount_paise: int
    status: RefundStatus = RefundStatus.RESERVED


def apply_checkout_session(
    payment: PaymentAggregate,
    session: CheckoutSession,
) -> PaymentAggregate:
    """Persist a provider checkout response only after binding its values."""

    if (
        session.amount_paise != payment.amount_paise
        or session.currency != payment.currency
        or session.merchant_account_id != payment.merchant_account_id
        or session.provider_environment != payment.provider_environment
    ):
        raise PaymentMismatch("checkout response does not match the saved payment intent")
    _require_id("provider_order_id", session.provider_order_id)
    _require_id("checkout_token", session.checkout_token)
    if session.checkout_url is not None and not session.checkout_url.startswith("https://"):
        raise PaymentMismatch("checkout URL must use HTTPS")
    if payment.provider_order_id is not None:
        if payment.provider_order_id != session.provider_order_id:
            raise PaymentStateConflict("payment already has a different provider order")
        return payment
    if payment.status != PaymentStatus.PENDING:
        raise PaymentStateConflict("checkout cannot be attached to a terminal payment")
    return replace(
        payment,
        provider_order_id=session.provider_order_id,
        checkout_token=session.checkout_token,
        checkout_url=session.checkout_url,
        checkout_status="ready",
        checkout_failure_code=None,
    )


def create_payment(
    command: CreatePaymentCommand,
    *,
    payment_id: str,
    product_id: str,
    tenant_id: str,
) -> PaymentAggregate:
    """Create a pending intent with a stable provider merchant reference."""

    _require_id("payment_id", payment_id)
    _require_id("product_id", product_id)
    _require_id("tenant_id", tenant_id)
    merchant_reference = f"{product_id}-{payment_id}"
    return PaymentAggregate(
        payment_id=payment_id,
        product_id=product_id,
        tenant_id=tenant_id,
        product_order_id=command.product_order_id,
        amount_paise=command.amount_paise,
        currency=command.currency,
        merchant_account_id=command.merchant_account_id,
        provider_environment=command.provider_environment,
        merchant_reference=merchant_reference,
        customer_id=command.customer_id,
        customer_phone=command.customer_phone,
        customer_email=command.customer_email,
        customer_name=command.customer_name,
        return_url=command.return_url,
        refund_available_paise=command.amount_paise,
    )


def apply_verified_capture(
    payment: PaymentAggregate,
    evidence: CaptureEvidence,
) -> PaymentAggregate:
    """Apply matching provider evidence exactly once.

    Expired intents do not silently become successful registrations. They become
    needs-review so the product can resolve the collected money safely.
    """

    _verify_evidence(payment, evidence)
    if payment.status == PaymentStatus.CAPTURED:
        if payment.provider_payment_id != evidence.provider_payment_id:
            raise PaymentStateConflict("captured payment has a different provider payment")
        return payment
    if payment.status in (PaymentStatus.EXPIRED, PaymentStatus.FAILED):
        return replace(
            payment,
            status=PaymentStatus.NEEDS_REVIEW,
            provider_payment_id=evidence.provider_payment_id,
        )
    if payment.status == PaymentStatus.NEEDS_REVIEW:
        return payment
    return replace(
        payment,
        status=PaymentStatus.CAPTURED,
        provider_payment_id=evidence.provider_payment_id,
        captured_at_epoch=evidence.captured_at_epoch,
    )


def reserve_refund(
    payment: RefundAggregate,
    *,
    refund_id: str,
    amount_paise: int,
) -> tuple[RefundAggregate, RefundReservation]:
    _require_id("refund_id", refund_id)
    if not isinstance(amount_paise, int) or isinstance(amount_paise, bool) or amount_paise < 1:
        raise RefundUnavailable("refund amount must be a positive integer")
    available = payment.captured_paise - payment.refunded_paise - payment.refund_reserved_paise
    if amount_paise > available:
        raise RefundUnavailable("refund exceeds the available captured balance")
    updated = RefundAggregate(
        payment_id=payment.payment_id,
        captured_paise=payment.captured_paise,
        refunded_paise=payment.refunded_paise,
        refund_reserved_paise=payment.refund_reserved_paise + amount_paise,
    )
    return updated, RefundReservation(payment.payment_id, refund_id, amount_paise)


def complete_refund(payment: RefundAggregate, reservation: RefundReservation) -> RefundAggregate:
    _require_refund_reservation(payment, reservation)
    return RefundAggregate(
        payment_id=payment.payment_id,
        captured_paise=payment.captured_paise,
        refunded_paise=payment.refunded_paise + reservation.amount_paise,
        refund_reserved_paise=payment.refund_reserved_paise - reservation.amount_paise,
    )


def release_refund(payment: RefundAggregate, reservation: RefundReservation) -> RefundAggregate:
    _require_refund_reservation(payment, reservation)
    return RefundAggregate(
        payment_id=payment.payment_id,
        captured_paise=payment.captured_paise,
        refunded_paise=payment.refunded_paise,
        refund_reserved_paise=payment.refund_reserved_paise - reservation.amount_paise,
    )


def _verify_evidence(payment: PaymentAggregate, evidence: CaptureEvidence) -> None:
    if (
        evidence.amount_paise != payment.amount_paise
        or evidence.currency != payment.currency
        or evidence.merchant_account_id != payment.merchant_account_id
        or evidence.provider_environment != payment.provider_environment
    ):
        raise PaymentMismatch("provider evidence does not match the saved payment intent")
    if evidence.provider_order_id != payment.provider_order_id:
        raise PaymentMismatch("provider evidence is bound to a different order")
    _require_id("provider_payment_id", evidence.provider_payment_id)


def _require_refund_reservation(payment: RefundAggregate, reservation: RefundReservation) -> None:
    if reservation.payment_id != payment.payment_id or reservation.amount_paise > payment.refund_reserved_paise:
        raise RefundUnavailable("refund reservation is not valid for this payment")


def _require_id(name: str, value: str) -> None:
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        raise InvalidPaymentCommand(f"{name} must be a non-empty bounded string")
