"""Provider port used by the shared payment service.

Concrete adapters translate provider SDK responses into these small types. The
domain never imports a gateway SDK or trusts browser redirect data.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Mapping, Protocol

if TYPE_CHECKING:
    from .state_machine import CaptureEvidence, PaymentAggregate


@dataclass(frozen=True, slots=True)
class CheckoutSession:
    provider_order_id: str
    checkout_token: str
    amount_paise: int
    currency: str
    merchant_account_id: str
    provider_environment: str
    checkout_url: str | None = None


class ProviderRefundStatus(StrEnum):
    PENDING = "pending"
    CONFIRMED = "confirmed"
    FAILED = "failed"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class RefundEvidence:
    refund_id: str
    provider_refund_id: str | None
    status: ProviderRefundStatus
    amount_paise: int
    currency: str
    provider_order_id: str | None = None
    merchant_account_id: str | None = None
    provider_environment: str | None = None


@dataclass(frozen=True, slots=True)
class PaymentFailureEvidence:
    """Provider-confirmed failure of a payment attempt, not a capture."""

    failure_code: str
    failed_at_epoch: int
    provider_order_id: str
    merchant_account_id: str
    provider_environment: str
    provider_payment_id: str | None = None


class WebhookEventType(StrEnum):
    CAPTURE = "capture"
    REFUND = "refund"
    IGNORED = "ignored"


@dataclass(frozen=True, slots=True)
class WebhookEvidence:
    """Authenticated, provider-normalized webhook data."""

    event_id: str
    event_type: WebhookEventType
    provider_order_id: str | None = None
    capture: CaptureEvidence | None = None
    refund: RefundEvidence | None = None


class PaymentProvider(Protocol):
    """Minimal boundary required from a hosted payment provider."""

    def create_checkout(
        self,
        payment: PaymentAggregate,
        *,
        idempotency_key: str,
    ) -> CheckoutSession:
        """Create or recover a hosted checkout session for the same reference."""

    def fetch_capture(
        self,
        payment: PaymentAggregate,
    ) -> CaptureEvidence | PaymentFailureEvidence | None:
        """Reconcile the stable merchant reference after timeout or missed webhook."""

    def verify_webhook(
        self,
        raw_body: bytes,
        headers: Mapping[str, str],
    ) -> WebhookEvidence:
        """Verify a raw signed body and return normalized provider evidence."""

    def create_refund(
        self,
        payment: PaymentAggregate,
        *,
        refund_id: str,
        amount_paise: int,
        idempotency_key: str,
    ) -> RefundEvidence:
        """Submit or recover a refund using the same stable refund reference."""


class ProviderTemporaryError(Exception):
    """The provider call is ambiguous or retryable with the same key."""


class ProviderPermanentError(Exception):
    """The provider rejected the request without an automatic retry.

    ``code`` is deliberately a small, sanitized vocabulary.  It is safe to
    persist and send back across the product boundary; the exception message
    remains an operator diagnostic only.
    """

    def __init__(self, message: str, *, code: str = "provider_rejected") -> None:
        super().__init__(message)
        self.code = code
