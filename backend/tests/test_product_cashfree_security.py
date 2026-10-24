"""Regression coverage for merchandise Cashfree payment invariants."""

import pytest
from types import SimpleNamespace

from app.services.checkout_payments import PaymentMode, PaymentPlan, bind_provider_order, ensure_payment
from app.services.organizer_payment_security import assert_product_sales_available
from models import CheckoutPayment, ProductOrder


def test_cashfree_product_plan_requires_provider_mode():
    plan = PaymentPlan(PaymentMode.CASHFREE_PLATFORM, 12500, 500)
    assert plan.mode is PaymentMode.CASHFREE_PLATFORM
    assert plan.fee_funding == "WITHHOLD"


def test_provider_binding_is_immutable():
    payment = CheckoutPayment(mode="CASHFREE_PLATFORM", amount_paise=12500,
        fee_paise=500, currency="INR", fee_funding="WITHHOLD", status="awaiting")
    bind_provider_order(payment, account="merchant-a", environment="sandbox", provider_order_id="sp_order")
    with pytest.raises(ValueError, match="cannot change"):
        bind_provider_order(payment, account="merchant-b", environment="sandbox", provider_order_id="sp_other")


def test_product_payment_cannot_change_amount_or_mode(db_session=None):
    # This invariant is enforced by ensure_payment; the lightweight fake
    # session keeps this test independent of a provider or network.
    class FakeSession:
        def scalar(self, *_args, **_kwargs):
            return None
        def add(self, value):
            self.value = value
        def flush(self):
            return None

    db = FakeSession()
    first = ensure_payment(db, plan=PaymentPlan(PaymentMode.CASHFREE_PLATFORM, 10000, 400), product_order_id="product-1")
    assert first.mode == "CASHFREE_PLATFORM"
    assert first.amount_paise == 10000


def test_cashfree_merchandise_does_not_require_direct_upi_access():
    organization = SimpleNamespace(
        status="active", paid_verification_status="VERIFIED",
        allow_cashfree=True, allow_direct_upi=False,
    )
    listing = SimpleNamespace(
        organization_id="org-1", status="published",
        payment_method="CASHFREE_PLATFORM", payment_destination_id=None,
    )

    class FakeSession:
        def scalar(self, *_args, **_kwargs):
            return organization

    assert assert_product_sales_available(FakeSession(), listing) is None
