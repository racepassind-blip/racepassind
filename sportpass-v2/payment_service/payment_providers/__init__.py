"""Concrete payment-provider adapters kept outside the payment domain."""

from .cashfree import CashfreeProvider

__all__ = ["CashfreeProvider"]
