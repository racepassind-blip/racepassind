"""Stable payment-domain failures for transport and provider adapters."""


class PaymentDomainError(Exception):
    """Base class for expected payment business failures."""


class InvalidPaymentCommand(PaymentDomainError):
    """A payment command failed server-side validation."""


class PaymentMismatch(PaymentDomainError):
    """Provider evidence does not match the saved payment intent."""


class PaymentStateConflict(PaymentDomainError):
    """An event cannot advance the payment from its current state."""


class RefundUnavailable(PaymentDomainError):
    """The requested refund exceeds the verified available balance."""
