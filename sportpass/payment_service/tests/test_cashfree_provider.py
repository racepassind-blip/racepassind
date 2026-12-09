from __future__ import annotations

import base64
from dataclasses import replace
import hashlib
import hmac
import json
from io import BytesIO
from urllib.error import HTTPError

import pytest

from payment_service.payment_domain import (
    PaymentAggregate,
    PaymentFailureEvidence,
    ProviderPermanentError,
    WebhookEventType,
)
from payment_service.payment_providers.cashfree import CashfreeIPNotWhitelistedError, CashfreeProvider


def _environment() -> dict[str, str]:
    return {
        "CASHFREE_ENVIRONMENT": "sandbox",
        "CASHFREE_CLIENT_ID": "client-1",
        "CASHFREE_CLIENT_SECRET": "secret-1",
        "CASHFREE_API_VERSION": "2026-01-01",
    }


def _payment() -> PaymentAggregate:
    return PaymentAggregate(
        payment_id="pay_12345678901234567890123456789012",
        product_id="sportpass",
        tenant_id="org-1",
        product_order_id="order-1",
        amount_paise=52_000,
        currency="INR",
        merchant_account_id="client-1",
        provider_environment="sandbox",
        merchant_reference="sportpass-order-1",
        customer_phone="9876543210",
        customer_email="runner@example.com",
        return_url="https://sportpass.example/return",
    )


def _signed(body: bytes, secret: str, timestamp: str = "1700000000000") -> dict[str, str]:
    signature = base64.b64encode(
        hmac.new(secret.encode(), timestamp.encode() + body, hashlib.sha256).digest()
    ).decode()
    return {"x-webhook-timestamp": timestamp, "x-webhook-signature": signature}


class _Response:
    def __init__(self, body: object, status: int = 200) -> None:
        self.status = status
        self._body = json.dumps(body).encode()

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_cashfree_webhook_uses_raw_body_signature_and_normalizes_capture() -> None:
    body = json.dumps(
        {
            "type": "PAYMENT_SUCCESS_WEBHOOK",
            "data": {
                "order": {"order_id": "sp_pay_12345678901234567890123456789012"},
                "payment": {
                    "cf_payment_id": "cf-1",
                    "order_id": "sp_pay_12345678901234567890123456789012",
                    "payment_status": "SUCCESS",
                    "payment_amount": 520.0,
                    "payment_currency": "INR",
                    "payment_time": "2026-11-16T10:00:00+05:30",
                },
            },
        },
        separators=(",", ":"),
    ).encode()
    evidence = CashfreeProvider(environment=_environment()).verify_webhook(body, _signed(body, "secret-1"))

    assert evidence.event_type == WebhookEventType.CAPTURE
    assert evidence.capture is not None
    assert evidence.capture.amount_paise == 52_000
    assert evidence.capture.provider_order_id == "sp_pay_12345678901234567890123456789012"

    with pytest.raises(ProviderPermanentError):
        CashfreeProvider(environment=_environment()).verify_webhook(body + b" ", _signed(body, "secret-1"))


def test_cashfree_checkout_returns_session_token_not_fake_url() -> None:
    seen = {}

    def opener(request, timeout):
        seen["request"] = request
        return _Response(
            {
                "order_id": "sp_pay_12345678901234567890123456789012",
                "order_amount": 520.0,
                "order_currency": "INR",
                "payment_session_id": "session-1",
            }
        )

    session = CashfreeProvider(environment=_environment(), opener=opener).create_checkout(
        _payment(), idempotency_key="checkout-key-123456"
    )

    assert session.checkout_token == "session-1"
    assert session.checkout_url is None
    assert json.loads(seen["request"].data)["order_amount"] == 520.0
    assert seen["request"].get_header("X-idempotency-key") == "checkout-key-123456"


def test_cashfree_fetch_capture_accepts_only_matching_success_payment() -> None:
    seen = {}

    def opener(request, timeout):
        seen["request"] = request
        return _Response([
            {
                "order_id": "sp_pay_12345678901234567890123456789012",
                "cf_payment_id": "cf-success-1",
                "payment_status": "SUCCESS",
                "payment_amount": 520.0,
                "payment_currency": "INR",
                "payment_time": "2026-11-16T10:00:00+05:30",
            },
        ])

    evidence = CashfreeProvider(environment=_environment(), opener=opener).fetch_capture(
        replace(_payment(), provider_order_id="sp_pay_12345678901234567890123456789012")
    )

    assert evidence is not None
    assert evidence.provider_payment_id == "cf-success-1"
    assert evidence.amount_paise == 52_000
    assert evidence.provider_order_id == "sp_pay_12345678901234567890123456789012"
    assert seen["request"].method == "GET"
    assert seen["request"].full_url.endswith("/pg/orders/sp_pay_12345678901234567890123456789012/payments")


def test_cashfree_fetch_capture_returns_terminal_failure_only_when_no_attempt_is_pending() -> None:
    def opener(request, timeout):
        return _Response([
            {
                "order_id": "sp_pay_12345678901234567890123456789012",
                "cf_payment_id": "cf-failed-1",
                "payment_status": "USER_DROPPED",
                "payment_time": "2026-11-16T10:00:00+05:30",
            },
        ])

    evidence = CashfreeProvider(environment=_environment(), opener=opener).fetch_capture(
        replace(_payment(), provider_order_id="sp_pay_12345678901234567890123456789012")
    )

    assert isinstance(evidence, PaymentFailureEvidence)
    assert evidence.failure_code == "user_dropped"
    assert evidence.provider_payment_id == "cf-failed-1"


def test_cashfree_fetch_capture_waits_when_a_failed_attempt_is_followed_by_pending() -> None:
    def opener(request, timeout):
        return _Response([
            {
                "order_id": "sp_pay_12345678901234567890123456789012",
                "cf_payment_id": "cf-failed-1",
                "payment_status": "FAILED",
            },
            {
                "order_id": "sp_pay_12345678901234567890123456789012",
                "cf_payment_id": "cf-pending-1",
                "payment_status": "PENDING",
            },
        ])

    evidence = CashfreeProvider(environment=_environment(), opener=opener).fetch_capture(
        replace(_payment(), provider_order_id="sp_pay_12345678901234567890123456789012")
    )

    assert evidence is None


def test_cashfree_ip_allowlist_failure_is_retryable_and_preserves_code() -> None:
    def opener(request, timeout):
        return _Response(
            {
                "code": "ip_not_whitelisted",
                "message": "IP not whitelisted; current ip is 203.0.113.10",
            },
            status=403,
        )

    with pytest.raises(CashfreeIPNotWhitelistedError, match="public IPv4") as error:
        CashfreeProvider(environment=_environment(), opener=opener).create_checkout(
            _payment(), idempotency_key="checkout-key-123456"
        )

    assert error.value.status_code == 403
    assert error.value.provider_code == "ip_not_whitelisted"
    assert "203.0.113.10" in error.value.provider_message


def test_cashfree_http_error_path_preserves_ip_allowlist_code() -> None:
    def opener(request, timeout):
        raise HTTPError(
            request.full_url,
            403,
            "Forbidden",
            hdrs=None,
            fp=BytesIO(json.dumps({"code": "ip_not_whitelisted"}).encode()),
        )

    with pytest.raises(CashfreeIPNotWhitelistedError) as error:
        CashfreeProvider(environment=_environment(), opener=opener).create_checkout(
            _payment(), idempotency_key="checkout-key-123456"
        )

    assert error.value.status_code == 403
    assert error.value.provider_code == "ip_not_whitelisted"
