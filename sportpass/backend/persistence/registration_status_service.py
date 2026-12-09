"""Participant-scoped registration and payment status reads."""

from __future__ import annotations

from typing import Any, Protocol

from backend.domain.errors import RegistrationUnavailable

from .keys import order_meta_key, registration_lookup_key, registration_meta_key
from backend.reference_ids import display_registration_reference, resolve_registration_lookup


class RegistrationStatusClient(Protocol):
    def get_item(self, **kwargs: Any) -> dict[str, Any]: ...


def get_registration_status(
    client: RegistrationStatusClient,
    *,
    core_table_name: str,
    caller_id: str,
    registration_id: str,
) -> dict[str, Any]:
    resolved = resolve_registration_lookup(client, core_table_name, registration_id)
    if resolved is None:
        raise RegistrationUnavailable("registration is not available")
    canonical_id, lookup = resolved
    if _text(lookup, "participantId") != caller_id:
        # Do not reveal whether another participant's registration exists.
        raise RegistrationUnavailable("registration is not available")
    org_id = _text(lookup, "orgId")
    registration = _get(client, core_table_name, registration_meta_key(org_id, canonical_id))
    order_id = _text(lookup, "orderId")
    order = _get(client, core_table_name, order_meta_key(org_id, order_id))
    if registration is None or order is None:
        raise RegistrationUnavailable("registration is not available")
    return {
        "registrationId": canonical_id,
        "registrationReference": _optional_text(registration, "registrationReference") or _optional_text(lookup, "registrationReference") or display_registration_reference(canonical_id),
        "orderId": order_id,
        "eventId": _text(registration, "eventId"),
        "ticketId": _text(registration, "ticketId"),
        "status": _text(registration, "status"),
        "paymentStatus": _text(order, "paymentStatus"),
        "participantPayablePaise": _number(order, "participantPayablePaise"),
        "capturedPaise": _number_optional(order, "capturedPaise", 0),
        "currency": _text(order, "currency"),
        "checkoutToken": _optional_text(order, "checkoutToken"),
        "checkoutUrl": _optional_text(order, "checkoutUrl"),
        "paymentProviderEnvironment": _optional_text(order, "paymentProviderEnvironment"),
        "paymentSessionStatus": _optional_text(order, "paymentSessionStatus"),
        "paymentSessionFailureCode": _optional_text(order, "paymentSessionFailureCode"),
        "paymentSessionPendingSinceEpoch": _number_optional(order, "paymentSessionPendingSinceEpoch", None),
        "paymentSessionUpdatedAtEpoch": _number_optional(order, "paymentSessionUpdatedAtEpoch", None),
        "paymentSessionRetryCount": _number_optional(order, "paymentSessionRetryCount", 0),
        "paymentAttemptStatus": _optional_text(order, "paymentAttemptStatus"),
        "paymentAttemptFailureCode": _optional_text(order, "paymentAttemptFailureCode"),
        "paymentId": _optional_text(order, "paymentId"),
        "refundStatus": _optional_text(order, "refundStatus"),
        "refundedPaise": _number_optional(order, "refundedPaise", 0),
    }


def _get(client: RegistrationStatusClient, table_name: str, key: dict[str, str]) -> dict[str, Any] | None:
    response = client.get_item(
        TableName=table_name,
        Key={name: {"S": value} for name, value in key.items()},
        ConsistentRead=True,
    )
    item = response.get("Item") if isinstance(response, dict) else None
    return item if isinstance(item, dict) else None


def _text(item: dict[str, Any], name: str) -> str:
    value = _optional_text(item, name)
    if value is None:
        raise RegistrationUnavailable(f"registration record is missing {name}")
    return value


def _optional_text(item: dict[str, Any], name: str) -> str | None:
    value = item.get(name)
    if isinstance(value, dict) and isinstance(value.get("S"), str) and value["S"]:
        return value["S"]
    return None


def _number(item: dict[str, Any], name: str) -> int:
    value = item.get(name)
    if not isinstance(value, dict) or not isinstance(value.get("N"), str):
        raise RegistrationUnavailable(f"registration record is missing {name}")
    try:
        return int(value["N"])
    except ValueError as error:
        raise RegistrationUnavailable(f"registration record has invalid {name}") from error


def _number_optional(item: dict[str, Any], name: str, default: int | None) -> int | None:
    value = item.get(name)
    if value is None:
        return default
    return _number(item, name)
