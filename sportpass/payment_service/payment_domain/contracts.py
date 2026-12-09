"""Versioned messages exchanged with product deployments."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Mapping

from .errors import InvalidPaymentCommand


class PaymentEventType(StrEnum):
    PAYMENT_SESSION_READY = "PaymentSessionReady"
    PAYMENT_SESSION_FAILED = "PaymentSessionFailed"
    PAYMENT_CAPTURED = "PaymentCaptured"
    PAYMENT_FAILED = "PaymentFailed"
    REFUND_CONFIRMED = "RefundConfirmed"
    REFUND_FAILED = "RefundFailed"


@dataclass(frozen=True, slots=True)
class ServiceEnvelope:
    """Authenticated, deduplicated command/event envelope."""

    schema_version: int
    message_id: str
    product_id: str
    tenant_id: str
    correlation_id: str
    causation_id: str
    occurred_at_epoch: int
    idempotency_key: str
    payload_digest: str
    payload: Mapping[str, Any]

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version < 1:
            raise InvalidPaymentCommand("schema_version must be positive")
        for name in (
            "message_id",
            "product_id",
            "tenant_id",
            "correlation_id",
            "causation_id",
            "idempotency_key",
            "payload_digest",
        ):
            _require_text(name, getattr(self, name), 1, 256)
        if not isinstance(self.occurred_at_epoch, int) or self.occurred_at_epoch < 0:
            raise InvalidPaymentCommand("occurred_at_epoch must be a non-negative integer")


@dataclass(frozen=True, slots=True)
class CreatePaymentCommand:
    """Trusted product-side payment intent input.

    The amount is supplied by the product's frozen order snapshot over an
    authenticated backend channel. Browsers never call this contract directly.
    """

    product_order_id: str
    amount_paise: int
    currency: str
    merchant_account_id: str
    provider_environment: str
    idempotency_key: str
    payload_digest: str
    # Provider-neutral checkout context. A product may omit fields that its
    # selected provider does not need; an adapter validates its own minimums.
    customer_id: str | None = None
    customer_phone: str | None = None
    customer_email: str | None = None
    customer_name: str | None = None
    return_url: str | None = None

    def __post_init__(self) -> None:
        for name in (
            "product_order_id",
            "currency",
            "merchant_account_id",
            "provider_environment",
            "idempotency_key",
            "payload_digest",
        ):
            _require_text(name, getattr(self, name), 1, 256)
        if not isinstance(self.amount_paise, int) or isinstance(self.amount_paise, bool) or self.amount_paise < 1:
            raise InvalidPaymentCommand("amount_paise must be a positive integer")
        if self.currency != "INR":
            raise InvalidPaymentCommand("only INR payment intents are enabled")
        if not 16 <= len(self.idempotency_key) <= 128:
            raise InvalidPaymentCommand("idempotency_key must contain 16 to 128 characters")
        for name in ("customer_id", "customer_phone", "customer_email", "customer_name", "return_url"):
            value = getattr(self, name)
            if value is not None:
                _require_text(name, value, 1, 512)


@dataclass(frozen=True, slots=True)
class ReconcilePaymentCommand:
    """Ask the provider for the authoritative result of an existing payment."""

    payment_id: str
    product_order_id: str
    amount_paise: int
    currency: str

    def __post_init__(self) -> None:
        for name in ("payment_id", "product_order_id", "currency"):
            _require_text(name, getattr(self, name), 1, 256)
        if not isinstance(self.amount_paise, int) or isinstance(self.amount_paise, bool) or self.amount_paise < 1:
            raise InvalidPaymentCommand("amount_paise must be a positive integer")
        if self.currency != "INR":
            raise InvalidPaymentCommand("only INR payment intents are enabled")


@dataclass(frozen=True, slots=True)
class RequestRefundCommand:
    """Trusted product-side request to reserve and submit a refund."""

    payment_id: str
    product_order_id: str
    refund_id: str
    amount_paise: int
    currency: str
    idempotency_key: str
    payload_digest: str
    reason: str

    def __post_init__(self) -> None:
        for name in (
            "payment_id",
            "product_order_id",
            "refund_id",
            "currency",
            "idempotency_key",
            "payload_digest",
            "reason",
        ):
            _require_text(name, getattr(self, name), 1, 512)
        if not isinstance(self.amount_paise, int) or isinstance(self.amount_paise, bool) or self.amount_paise < 1:
            raise InvalidPaymentCommand("amount_paise must be a positive integer")
        if self.currency != "INR":
            raise InvalidPaymentCommand("only INR refund commands are enabled")
        if not 16 <= len(self.idempotency_key) <= 128:
            raise InvalidPaymentCommand("idempotency_key must contain 16 to 128 characters")


@dataclass(frozen=True, slots=True)
class RecordManualRefundCommand:
    """Record a successful provider refund initiated outside the API."""

    payment_id: str
    product_order_id: str
    refund_id: str
    amount_paise: int
    currency: str
    provider_refund_id: str
    idempotency_key: str
    payload_digest: str
    reason: str

    def __post_init__(self) -> None:
        for name in (
            "payment_id",
            "product_order_id",
            "refund_id",
            "currency",
            "provider_refund_id",
            "idempotency_key",
            "payload_digest",
            "reason",
        ):
            _require_text(name, getattr(self, name), 1, 512)
        if not isinstance(self.amount_paise, int) or isinstance(self.amount_paise, bool) or self.amount_paise < 1:
            raise InvalidPaymentCommand("amount_paise must be a positive integer")
        if self.currency != "INR":
            raise InvalidPaymentCommand("only INR refunds are enabled")
        if not 16 <= len(self.idempotency_key) <= 128:
            raise InvalidPaymentCommand("idempotency_key must contain 16 to 128 characters")


@dataclass(frozen=True, slots=True)
class PaymentEvent:
    event_type: PaymentEventType
    payment_id: str
    product_order_id: str
    product_id: str
    tenant_id: str
    amount_paise: int
    currency: str
    merchant_account_id: str
    provider_environment: str
    provider_payment_id: str | None = None
    failure_code: str | None = None
    attempt_id: str | None = None


def _require_text(name: str, value: str, minimum: int, maximum: int) -> None:
    if not isinstance(value, str) or not minimum <= len(value) <= maximum or value.strip() != value:
        raise InvalidPaymentCommand(f"{name} must be a trimmed bounded string")
