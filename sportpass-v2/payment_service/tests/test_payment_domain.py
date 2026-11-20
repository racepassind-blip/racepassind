from __future__ import annotations

import pytest
from dataclasses import replace

from payment_service.payment_domain import (
    CaptureEvidence,
    CreatePaymentCommand,
    PaymentMismatch,
    PaymentStatus,
    RefundAggregate,
    RefundUnavailable,
    apply_verified_capture,
    complete_refund,
    create_payment,
    release_refund,
    reserve_refund,
)


def _command() -> CreatePaymentCommand:
    return CreatePaymentCommand(
        product_order_id="order-1",
        amount_paise=52_000,
        currency="INR",
        merchant_account_id="sportpass-main",
        provider_environment="sandbox",
        idempotency_key="payment-key-123456",
        payload_digest="digest-1",
    )


def _payment():
    return create_payment(_command(), payment_id="payment-1", product_id="sportpass", tenant_id="org-1")


def test_payment_starts_pending_with_stable_merchant_reference() -> None:
    payment = _payment()

    assert payment.status == PaymentStatus.PENDING
    assert payment.merchant_reference == "sportpass-payment-1"
    assert payment.amount_paise == 52_000


def test_capture_requires_exact_provider_binding_and_is_idempotent() -> None:
    payment = _payment()
    evidence = CaptureEvidence(
        provider_payment_id="provider-payment-1",
        amount_paise=52_000,
        currency="INR",
        merchant_account_id="sportpass-main",
        provider_environment="sandbox",
        captured_at_epoch=1_700_000_001,
    )

    captured = apply_verified_capture(payment, evidence)
    replayed = apply_verified_capture(captured, evidence)

    assert captured.status == PaymentStatus.CAPTURED
    assert replayed == captured

    with pytest.raises(PaymentMismatch):
        apply_verified_capture(
            payment,
            CaptureEvidence(
                provider_payment_id="provider-payment-2",
                amount_paise=1,
                currency="INR",
                merchant_account_id="sportpass-main",
                provider_environment="sandbox",
                captured_at_epoch=1_700_000_002,
            ),
        )


def test_capture_after_expiry_enters_review_instead_of_reactivating_payment() -> None:
    expired = replace(_payment(), status=PaymentStatus.EXPIRED)
    evidence = CaptureEvidence(
        provider_payment_id="provider-payment-late",
        amount_paise=52_000,
        currency="INR",
        merchant_account_id="sportpass-main",
        provider_environment="sandbox",
        captured_at_epoch=1_700_000_010,
    )

    reviewed = apply_verified_capture(expired, evidence)

    assert reviewed.status == PaymentStatus.NEEDS_REVIEW
    assert reviewed.provider_payment_id == "provider-payment-late"


def test_refund_reservation_enforces_captured_balance() -> None:
    balance = RefundAggregate(payment_id="payment-1", captured_paise=52_000)
    balance, reservation = reserve_refund(balance, refund_id="refund-1", amount_paise=20_000)
    balance = complete_refund(balance, reservation)

    assert balance.refunded_paise == 20_000
    assert balance.refund_reserved_paise == 0

    with pytest.raises(RefundUnavailable):
        reserve_refund(balance, refund_id="refund-2", amount_paise=33_000)


def test_failed_refund_releases_only_its_reservation() -> None:
    balance = RefundAggregate(payment_id="payment-1", captured_paise=52_000)
    balance, reservation = reserve_refund(balance, refund_id="refund-1", amount_paise=20_000)
    released = release_refund(balance, reservation)

    assert released == RefundAggregate(payment_id="payment-1", captured_paise=52_000)
