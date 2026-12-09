"""Cashfree PG adapter for the shared payment service.

Cashfree is deliberately isolated here. The domain receives only normalized
checkout, capture, refund and signed-webhook evidence. The adapter never
accepts a browser callback as proof of payment.
"""

from __future__ import annotations

import base64
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import hmac
import json
import os
import re
from typing import Any, Callable, Mapping
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

try:
    from payment_service.payment_domain.providers import (
        CheckoutSession,
        ProviderPermanentError,
        ProviderRefundStatus,
        ProviderTemporaryError,
        PaymentFailureEvidence,
        RefundEvidence,
        WebhookEventType,
        WebhookEvidence,
    )
    from payment_service.payment_domain.state_machine import (
        CaptureEvidence,
        PaymentAggregate,
    )
except ModuleNotFoundError:  # Serverless packages this directory as the service root.
    from payment_domain.providers import (
        CheckoutSession,
        ProviderPermanentError,
        ProviderRefundStatus,
        ProviderTemporaryError,
        PaymentFailureEvidence,
        RefundEvidence,
        WebhookEventType,
        WebhookEvidence,
    )
    from payment_domain.state_machine import CaptureEvidence, PaymentAggregate


BASE_URLS = {
    "sandbox": "https://sandbox.cashfree.com",
    "production": "https://api.cashfree.com",
}
DEFAULT_API_VERSION = "2026-01-01"
_ORDER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{3,45}$")
IP_NOT_WHITELISTED = "ip_not_whitelisted"


class CashfreeIPNotWhitelistedError(ProviderTemporaryError):
    """Cashfree rejected the call because deployment egress is not allowlisted."""

    def __init__(self, *, status_code: int, provider_message: str | None = None) -> None:
        self.status_code = status_code
        self.provider_code = IP_NOT_WHITELISTED
        self.provider_message = provider_message
        super().__init__(
            "Cashfree server IP is not whitelisted; configure the payment "
            "worker's public IPv4 address and retry."
        )


class CashfreeProvider:
    """Provider implementation using only Python's standard library."""

    def __init__(
        self,
        *,
        environment: Mapping[str, str] | None = None,
        opener: Callable[..., Any] = urlopen,
    ) -> None:
        values = os.environ if environment is None else environment
        self.environment = values.get("CASHFREE_ENVIRONMENT", "sandbox").strip().lower()
        self.client_id = values.get("CASHFREE_CLIENT_ID", "").strip()
        self.client_secret = values.get("CASHFREE_CLIENT_SECRET", "")
        self.api_version = values.get("CASHFREE_API_VERSION", DEFAULT_API_VERSION).strip()
        self.webhook_url = values.get("CASHFREE_WEBHOOK_URL", "").strip()
        self._opener = opener
        if self.environment not in BASE_URLS:
            raise ProviderPermanentError("Cashfree environment must be sandbox or production", code="provider_configuration")
        if not self.client_id or not self.client_secret:
            raise ProviderPermanentError("Cashfree credentials are not configured", code="provider_configuration")
        if not self.api_version:
            raise ProviderPermanentError("Cashfree API version is not configured", code="provider_configuration")

    def create_checkout(
        self,
        payment: PaymentAggregate,
        *,
        idempotency_key: str,
    ) -> CheckoutSession:
        phone = payment.customer_phone
        if phone is None or not phone.isdigit() or len(phone) != 10:
            raise ProviderPermanentError("Cashfree requires a 10-digit customer phone")
        order_id = _order_id(payment)
        customer = {
            "customer_id": payment.customer_id or payment.payment_id,
            "customer_phone": phone,
        }
        if payment.customer_name:
            customer["customer_name"] = payment.customer_name
        if payment.customer_email:
            customer["customer_email"] = payment.customer_email
        order_meta: dict[str, str] = {}
        if payment.return_url:
            order_meta["return_url"] = payment.return_url
        if self.webhook_url:
            order_meta["notify_url"] = self.webhook_url
        body: dict[str, Any] = {
            "order_id": order_id,
            "order_amount": _amount_json(payment.amount_paise),
            "order_currency": payment.currency,
            "customer_details": customer,
        }
        if order_meta:
            body["order_meta"] = order_meta
        response = self._request(
            "POST",
            "/pg/orders",
            body=body,
            idempotency_key=idempotency_key,
        )
        if not isinstance(response, dict):
            raise ProviderTemporaryError("Cashfree returned an invalid order response")
        if (
            response.get("order_id") != order_id
            or response.get("order_currency") != payment.currency
            or _amount_paise(response.get("order_amount")) != payment.amount_paise
            or not isinstance(response.get("payment_session_id"), str)
            or not response["payment_session_id"]
        ):
            raise ProviderPermanentError("Cashfree order response did not match the payment")
        return CheckoutSession(
            provider_order_id=order_id,
            checkout_token=response["payment_session_id"],
            amount_paise=payment.amount_paise,
            currency=payment.currency,
            merchant_account_id=self.client_id,
            provider_environment=self.environment,
        )

    def fetch_capture(self, payment: PaymentAggregate) -> CaptureEvidence | PaymentFailureEvidence | None:
        if payment.provider_order_id is None:
            return None
        if payment.merchant_account_id != self.client_id or payment.provider_environment != self.environment:
            raise ProviderPermanentError("Cashfree account/environment does not match the payment")
        response = self._request("GET", f"/pg/orders/{_path_id(payment.provider_order_id)}/payments")
        if not isinstance(response, list):
            raise ProviderTemporaryError("Cashfree returned an invalid payment list")
        failures: list[PaymentFailureEvidence] = []
        unresolved = False
        for item in response:
            if not isinstance(item, dict) or item.get("order_id") != payment.provider_order_id:
                continue
            status = str(item.get("payment_status") or "").upper()
            if status == "SUCCESS":
                evidence = self._capture_from_payment(item, payment.provider_order_id)
                if evidence is not None:
                    return evidence
                unresolved = True
            elif status in {"FAILED", "USER_DROPPED", "CANCELLED", "CANCELLED_BY_USER"}:
                failure = self._failure_from_payment(item, payment.provider_order_id)
                if failure is not None:
                    failures.append(failure)
            else:
                unresolved = True
        if failures and not unresolved:
            return max(failures, key=lambda item: item.failed_at_epoch)
        return None

    def _failure_from_payment(self, item: Mapping[str, Any], order_id: str) -> PaymentFailureEvidence | None:
        if item.get("order_id") != order_id:
            return None
        provider_payment_id = _optional_text(item, "cf_payment_id")
        if provider_payment_id is None:
            # Without the provider attempt ID, a repeated reconciliation could
            # not distinguish this failure from a later retry of the same order.
            return None
        status = str(item.get("payment_status") or "").upper()
        code = {
            "USER_DROPPED": "user_dropped",
            "CANCELLED": "cancelled",
            "CANCELLED_BY_USER": "cancelled",
        }.get(status, "payment_failed")
        return PaymentFailureEvidence(
            failure_code=code,
            failed_at_epoch=_epoch(item.get("payment_completion_time") or item.get("payment_time")),
            provider_order_id=order_id,
            merchant_account_id=self.client_id,
            provider_environment=self.environment,
            provider_payment_id=provider_payment_id,
        )

    def verify_webhook(
        self,
        raw_body: bytes,
        headers: Mapping[str, str],
    ) -> WebhookEvidence:
        if len(raw_body) > 1_000_000:
            raise ProviderPermanentError("Cashfree webhook body is too large")
        timestamp = _header(headers, "x-webhook-timestamp")
        signature = _header(headers, "x-webhook-signature")
        if not timestamp or not signature or not timestamp.isdigit() or not 10 <= len(timestamp) <= 14:
            raise ProviderPermanentError("Cashfree webhook signature headers are invalid")
        signed = timestamp.encode("ascii") + raw_body
        expected = base64.b64encode(
            hmac.new(self.client_secret.encode("utf-8"), signed, hashlib.sha256).digest()
        ).decode("ascii")
        if not hmac.compare_digest(expected, signature):
            raise ProviderPermanentError("Cashfree webhook signature is invalid")
        try:
            body = json.loads(raw_body)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ProviderPermanentError("Cashfree webhook body is invalid JSON") from error
        if not isinstance(body, dict):
            raise ProviderPermanentError("Cashfree webhook body must be an object")

        event_id = _header(headers, "x-idempotency-header") or hashlib.sha256(raw_body).hexdigest()
        event_type = str(body.get("type") or "")
        data = body.get("data")
        if not isinstance(data, dict):
            raise ProviderPermanentError("Cashfree webhook data is invalid")
        payment = data.get("payment")
        order = data.get("order")
        order_id = _optional_text(order, "order_id") or _optional_text(payment, "order_id")

        if event_type == "PAYMENT_SUCCESS_WEBHOOK":
            if not isinstance(payment, dict) or payment.get("payment_status") != "SUCCESS" or not order_id:
                raise ProviderPermanentError("Cashfree success webhook is incomplete")
            capture = self._capture_from_payment(payment, order_id)
            if capture is None:
                raise ProviderPermanentError("Cashfree success webhook has invalid payment data")
            return WebhookEvidence(
                event_id=event_id,
                event_type=WebhookEventType.CAPTURE,
                provider_order_id=order_id,
                capture=capture,
            )

        refund = data.get("refund")
        if "REFUND" in event_type or isinstance(refund, dict):
            if not isinstance(refund, dict) or not order_id:
                raise ProviderPermanentError("Cashfree refund webhook is incomplete")
            return WebhookEvidence(
                event_id=event_id,
                event_type=WebhookEventType.REFUND,
                provider_order_id=order_id,
                refund=self._refund_from_payload(refund, order_id),
            )

        # Failed/user-dropped and unrelated signed Cashfree events are safe to
        # acknowledge. Reconciliation examines all provider attempts before it
        # records a terminal failed-attempt state.
        return WebhookEvidence(
            event_id=event_id,
            event_type=WebhookEventType.IGNORED,
            provider_order_id=order_id,
        )

    def create_refund(
        self,
        payment: PaymentAggregate,
        *,
        refund_id: str,
        amount_paise: int,
        idempotency_key: str,
    ) -> RefundEvidence:
        if payment.provider_order_id is None:
            raise ProviderPermanentError("cannot refund a payment without a provider order")
        if payment.merchant_account_id != self.client_id or payment.provider_environment != self.environment:
            raise ProviderPermanentError("Cashfree account/environment does not match the payment")
        response = self._request(
            "POST",
            f"/pg/orders/{_path_id(payment.provider_order_id)}/refunds",
            body={
                "refund_amount": _amount_json(amount_paise),
                "refund_id": refund_id,
                "refund_note": "SportPass approved refund",
                "refund_speed": "STANDARD",
            },
            idempotency_key=idempotency_key,
        )
        if isinstance(response, list) and len(response) == 1:
            response = response[0]
        if not isinstance(response, dict):
            raise ProviderTemporaryError("Cashfree returned an invalid refund response")
        return self._refund_from_payload(response, payment.provider_order_id, expected_refund_id=refund_id)

    def _capture_from_payment(self, item: Mapping[str, Any], order_id: str) -> CaptureEvidence | None:
        payment_id = _optional_text(item, "cf_payment_id")
        if not payment_id or item.get("order_id") != order_id:
            return None
        currency = _optional_text(item, "payment_currency")
        amount = _amount_paise(item.get("payment_amount"))
        if currency != "INR" or amount is None:
            return None
        return CaptureEvidence(
            provider_payment_id=payment_id,
            amount_paise=amount,
            currency=currency,
            merchant_account_id=self.client_id,
            provider_environment=self.environment,
            captured_at_epoch=_epoch(item.get("payment_time")),
            provider_order_id=order_id,
        )

    def _refund_from_payload(
        self,
        item: Mapping[str, Any],
        order_id: str,
        *,
        expected_refund_id: str | None = None,
    ) -> RefundEvidence:
        refund_id = _optional_text(item, "refund_id")
        if refund_id is None or (expected_refund_id is not None and refund_id != expected_refund_id):
            raise ProviderPermanentError("Cashfree refund reference did not match")
        if item.get("order_id") != order_id:
            raise ProviderPermanentError("Cashfree refund order did not match")
        amount = _amount_paise(item.get("refund_amount"))
        currency = _optional_text(item, "refund_currency")
        if amount is None or currency != "INR":
            raise ProviderPermanentError("Cashfree refund amount or currency is invalid")
        status = _refund_status(item.get("refund_status"))
        return RefundEvidence(
            refund_id=refund_id,
            provider_refund_id=_optional_text(item, "cf_refund_id"),
            status=status,
            amount_paise=amount,
            currency=currency,
            provider_order_id=order_id,
            merchant_account_id=self.client_id,
            provider_environment=self.environment,
        )

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: Mapping[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> Any:
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "x-api-version": self.api_version,
            "x-client-id": self.client_id,
            "x-client-secret": self.client_secret,
        }
        if idempotency_key:
            headers["x-idempotency-key"] = idempotency_key
        request = Request(
            f"{BASE_URLS[self.environment]}{path}",
            data=None if body is None else json.dumps(body, separators=(",", ":")).encode("utf-8"),
            headers=headers,
            method=method,
        )
        try:
            with self._opener(request, timeout=12) as response:
                raw = response.read()
                status = response.status
        except HTTPError as error:
            try:
                raw = error.read()
            except OSError:
                raw = b""
            _raise_cashfree_http_error(error.code, raw)
        except (OSError, URLError, TimeoutError) as error:
            raise ProviderTemporaryError("Cashfree request could not be completed") from error
        try:
            decoded = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            if status >= 500:
                raise ProviderTemporaryError("Cashfree returned an invalid response") from error
            raise ProviderPermanentError("Cashfree returned an invalid response") from error
        if status >= 400:
            _raise_cashfree_http_error(status, raw)
        return decoded


def _raise_cashfree_http_error(status: int, raw: bytes) -> None:
    """Raise a typed, bounded provider error from an HTTP failure body."""
    provider_code, provider_message = _provider_error_details(raw)
    detail = f"Cashfree request failed ({status})"
    if provider_code:
        detail += f" [{provider_code}]"
    if provider_code == IP_NOT_WHITELISTED:
        raise CashfreeIPNotWhitelistedError(
            status_code=status,
            provider_message=provider_message,
        )
    if status == 429 or status >= 500:
        raise ProviderTemporaryError(detail)
    raise ProviderPermanentError(
        detail,
        code="provider_configuration" if status in {401, 403, 404} else "provider_rejected",
    )


def _provider_error_details(raw: bytes) -> tuple[str | None, str | None]:
    """Extract bounded Cashfree error metadata without retaining the raw body."""
    try:
        body = json.loads(raw)
    except (TypeError, UnicodeDecodeError, json.JSONDecodeError):
        return None, None
    if not isinstance(body, dict):
        return None, None
    raw_code = body.get("code") or body.get("error_code")
    raw_message = body.get("message")
    code = raw_code.strip()[:80] if isinstance(raw_code, str) and raw_code.strip() else None
    message = raw_message[:512] if isinstance(raw_message, str) and raw_message else None
    return code, message


def _order_id(payment: PaymentAggregate) -> str:
    order_id = f"sp_{payment.payment_id}"
    if not _ORDER_ID_RE.fullmatch(order_id):
        raise ProviderPermanentError("payment ID cannot be used as a Cashfree order ID")
    return order_id


def _path_id(value: str) -> str:
    if not isinstance(value, str) or not _ORDER_ID_RE.fullmatch(value):
        raise ProviderPermanentError("provider order ID is invalid")
    return value


def _header(headers: Mapping[str, str], name: str) -> str | None:
    wanted = name.lower()
    for key, value in headers.items():
        if key.lower() == wanted:
            return value.strip() if isinstance(value, str) else None
    return None


def _optional_text(value: Any, key: str) -> str | None:
    if not isinstance(value, Mapping):
        return None
    candidate = value.get(key)
    return candidate if isinstance(candidate, str) and candidate else (str(candidate) if isinstance(candidate, int) else None)


def _amount_json(amount_paise: int) -> float:
    if not isinstance(amount_paise, int) or isinstance(amount_paise, bool) or amount_paise < 100:
        raise ProviderPermanentError("Cashfree amount must be at least one rupee")
    return float(Decimal(amount_paise) / Decimal(100))


def _amount_paise(value: Any) -> int | None:
    try:
        amount = Decimal(str(value)) * 100
    except (InvalidOperation, ValueError, TypeError):
        return None
    if not amount.is_finite() or amount < 0 or amount != amount.to_integral_value():
        return None
    return int(amount)


def _epoch(value: Any) -> int:
    if isinstance(value, (int, float)) and value >= 0:
        return int(value / 1000) if value > 10_000_000_000 else int(value)
    if isinstance(value, str):
        try:
            return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp())
        except ValueError:
            pass
    return int(datetime.now(timezone.utc).timestamp())


def _refund_status(value: Any) -> ProviderRefundStatus:
    status = str(value or "").upper()
    if status in {"SUCCESS", "PROCESSED", "COMPLETED"}:
        return ProviderRefundStatus.CONFIRMED
    if status in {"REJECTED", "CANCELLED", "FAILED"}:
        return ProviderRefundStatus.FAILED
    if status in {"PENDING", "PENDING_APPROVAL", "ONHOLD", "IN_PROGRESS"}:
        return ProviderRefundStatus.PENDING
    return ProviderRefundStatus.UNKNOWN
