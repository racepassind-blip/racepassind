"""Server-owned keys for the Payments table."""

from __future__ import annotations

import hashlib
import json
import re


def payment_key(payment_id: str) -> dict[str, str]:
    return {"PK": f"PAYMENT#{_id(payment_id)}", "SK": "META"}


def command_key(product_id: str, tenant_id: str, idempotency_key: str) -> dict[str, str]:
    digest = hashlib.sha256(
        json.dumps([product_id, tenant_id, idempotency_key], separators=(",", ":")).encode()
    ).hexdigest()
    return {"PK": f"COMMAND#{digest}", "SK": "META"}


def order_lookup_key(product_id: str, tenant_id: str, product_order_id: str) -> dict[str, str]:
    return {
        "PK": f"ORDER#{_id(product_id)}#{_id(tenant_id)}#{_id(product_order_id)}",
        "SK": "PAYMENT",
    }


def provider_reference_key(provider: str, external_reference: str) -> dict[str, str]:
    digest = hashlib.sha256(
        json.dumps([provider, external_reference], separators=(",", ":")).encode()
    ).hexdigest()
    return {"PK": f"EXTERNAL#{digest}", "SK": "CLAIM"}


def outbox_key(payment_id: str) -> dict[str, str]:
    return {"PK": f"PAYMENT#{_id(payment_id)}", "SK": "OUTBOX#CREATE_CHECKOUT"}


def webhook_receipt_key(provider: str, event_id: str) -> dict[str, str]:
    digest = hashlib.sha256(
        json.dumps([provider, event_id], separators=(",", ":")).encode()
    ).hexdigest()
    return {"PK": f"WEBHOOK#{digest}", "SK": "META"}


def provider_order_gsi_key(
    merchant_account_id: str,
    provider_environment: str,
    provider_order_id: str,
    payment_id: str,
) -> dict[str, str]:
    digest = hashlib.sha256(
        json.dumps(
            [merchant_account_id, provider_environment, provider_order_id],
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    return {"G3PK": f"PROVIDER#{digest}", "G3SK": f"PAYMENT#{_id(payment_id)}"}


def payment_event_outbox_key(payment_id: str, event_type: str) -> dict[str, str]:
    return {"PK": f"PAYMENT#{_id(payment_id)}", "SK": f"OUTBOX#{_id(event_type)}"}


def refund_key(payment_id: str, refund_id: str) -> dict[str, str]:
    return {
        "PK": f"PAYMENT#{_id(payment_id)}",
        "SK": f"REFUND#{_id(refund_id)}",
    }


def provider_refund_claim_key(provider: str, provider_refund_id: str) -> dict[str, str]:
    digest = hashlib.sha256(
        json.dumps([provider, provider_refund_id], separators=(",", ":")).encode()
    ).hexdigest()
    return {"PK": f"PROVIDER_REFUND#{digest}", "SK": "CLAIM"}


def _id(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,160}", value):
        raise ValueError("identifier must be a bounded server-safe string")
    return value
