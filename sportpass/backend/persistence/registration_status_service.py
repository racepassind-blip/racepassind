"""Participant-scoped registration and payment status reads."""

from __future__ import annotations

import json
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
    response = {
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
    child_statuses = _batch_child_statuses(client, core_table_name, order, caller_id)
    if child_statuses:
        response["registrations"] = child_statuses
    return response


def _batch_child_statuses(client: RegistrationStatusClient, table: str, order: dict[str, Any], caller_id: str) -> list[dict[str, Any]]:
    raw = _optional_text(order, "registrationIdsJson")
    if raw is None:
        return []
    try:
        ids = json.loads(raw)
    except json.JSONDecodeError as error:
        raise RegistrationUnavailable("registration is not available") from error
    if not isinstance(ids, list) or not all(isinstance(item, str) and item for item in ids):
        raise RegistrationUnavailable("registration is not available")
    result = []
    for registration_id in ids:
        lookup = _get(client, table, registration_lookup_key(registration_id))
        if lookup is None or _optional_text(lookup, "participantId") != caller_id:
            raise RegistrationUnavailable("registration is not available")
        org_id = _text(lookup, "orgId")
        registration = _get(client, table, registration_meta_key(org_id, registration_id))
        if registration is None:
            raise RegistrationUnavailable("registration is not available")
        result.append({
            "registrationId": registration_id,
            "registrationReference": _optional_text(registration, "registrationReference") or _optional_text(lookup, "registrationReference") or display_registration_reference(registration_id),
            "status": _text(registration, "status"),
            "paymentStatus": _text(order, "paymentStatus"),
            "participantPayablePaise": _number_optional(registration, "participantPayablePaise", _number(order, "participantPayablePaise")),
            "eventId": _text(registration, "eventId"),
            "ticketId": _text(registration, "ticketId"),
        })
    return result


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
