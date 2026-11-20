from __future__ import annotations

import base64
import hashlib
import hmac
import json
from io import BytesIO

import pytest

from payment_service.payment_domain import (
    PaymentAggregate,
    ProviderPermanentError,
    WebhookEventType,
)
from payment_service.payment_providers.cashfree import CashfreeProvider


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
    status = 200

    def __init__(self, body: object) -> None:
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
