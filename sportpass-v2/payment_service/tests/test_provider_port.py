from __future__ import annotations

from payment_service.payment_domain import (
    CheckoutSession,
    PaymentProvider,
    ProviderRefundStatus,
    RefundEvidence,
)


class FakeProvider:
    def create_checkout(self, payment, *, idempotency_key):
        return CheckoutSession("provider-order-1", "https://provider.example/checkout/1", 100, "INR", "account", "sandbox")

    def fetch_capture(self, payment):
        return None

    def verify_webhook(self, raw_body, headers):
        return RefundEvidence("refund-1", "provider-refund-1", ProviderRefundStatus.PENDING, 100, "INR")

    def create_refund(self, payment, *, refund_id, amount_paise, idempotency_key):
        return RefundEvidence(refund_id, "provider-refund-1", ProviderRefundStatus.PENDING, amount_paise, "INR")


def test_provider_port_keeps_provider_specific_details_out_of_domain() -> None:
    provider: PaymentProvider = FakeProvider()
    checkout = provider.create_checkout(object(), idempotency_key="provider-key-123456")

    assert checkout.provider_order_id == "provider-order-1"
    assert provider.fetch_capture(object()) is None
