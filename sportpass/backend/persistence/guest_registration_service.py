"""Credential-backed access for guest V2 registrations.

Raw guest secrets are returned only at creation time.  DynamoDB stores their
hashes and expiry metadata, while the guest owner id is a deterministic,
non-PII namespace derived from the idempotency key.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from typing import Any, Protocol

from backend.domain.errors import RegistrationUnavailable

from .keys import order_meta_key, registration_lookup_key, registration_meta_key
from backend.reference_ids import display_registration_reference, resolve_registration_lookup


GUEST_CREDENTIAL_TTL_SECONDS = 7 * 24 * 60 * 60


class GuestRegistrationClient(Protocol):
    def get_item(self, **kwargs: Any) -> dict[str, Any]: ...
    def transact_write_items(self, **kwargs: Any) -> dict[str, Any]: ...


@dataclass(frozen=True, slots=True)
class GuestCredentials:
    confirmation_token: str
    claim_code: str
    confirmation_token_hash: str
    claim_code_hash: str
    expires_at_epoch: int


def guest_owner_id(idempotency_key: str) -> str:
    digest = hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()
    return f"GUEST:{digest}"


def derive_guest_credentials(
    *, secret: bytes, registration_id: str, idempotency_key: str, now_epoch: int
) -> GuestCredentials:
    if not secret:
        raise RuntimeError("guest credential secret is not configured")
    material = f"{registration_id}:{idempotency_key}".encode("utf-8")
    token_digest = hmac.new(secret, b"confirmation:" + material, hashlib.sha256).digest()
    claim_digest = hmac.new(secret, b"claim:" + material, hashlib.sha256).digest()
    token = base64.urlsafe_b64encode(token_digest).decode("ascii").rstrip("=")
    claim = base64.b32encode(claim_digest[:10]).decode("ascii").rstrip("=")
    return GuestCredentials(
        confirmation_token=token,
        claim_code=claim,
        confirmation_token_hash=hashlib.sha256(token.encode("utf-8")).hexdigest(),
        claim_code_hash=hashlib.sha256(claim.encode("utf-8")).hexdigest(),
        expires_at_epoch=now_epoch + GUEST_CREDENTIAL_TTL_SECONDS,
    )


def get_guest_records(
    client: GuestRegistrationClient,
    *,
    core_table_name: str,
    registration_id: str,
    confirmation_token: str,
    now_epoch: int | None = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    resolved = resolve_registration_lookup(client, core_table_name, registration_id)
    if resolved is None:
        raise RegistrationUnavailable("registration is not available")
    registration_id, lookup = resolved
    if _text(lookup, "ownerType") != "guest":
        raise RegistrationUnavailable("registration is not available")
    org_id = _text(lookup, "orgId")
    registration = _get(client, core_table_name, registration_meta_key(org_id, registration_id))
    if registration is None:
        raise RegistrationUnavailable("registration is not available")
    now = int(time.time()) if now_epoch is None else now_epoch
    expires = _number(lookup, "confirmationTokenExpiresAtEpoch")
    stored_hash = _text(lookup, "confirmationTokenHash")
    supplied_hash = hashlib.sha256(confirmation_token.encode("utf-8")).hexdigest()
    if now >= expires or not hmac.compare_digest(stored_hash, supplied_hash):
        raise RegistrationUnavailable("registration is not available")
    order = _get(client, core_table_name, order_meta_key(org_id, _text(lookup, "orderId")))
    if order is None:
        raise RegistrationUnavailable("registration is not available")
    return lookup, registration, order


def get_guest_status(
    client: GuestRegistrationClient,
    *,
    core_table_name: str,
    registration_id: str,
    confirmation_token: str,
    now_epoch: int | None = None,
) -> dict[str, Any]:
    lookup, registration, order = get_guest_records(
        client,
        core_table_name=core_table_name,
        registration_id=registration_id,
        confirmation_token=confirmation_token,
        now_epoch=now_epoch,
    )
    canonical_id = _text(lookup, "registrationId")
    response = {
        "registrationId": canonical_id,
        "registrationReference": _optional_text(registration, "registrationReference") or _optional_text(lookup, "registrationReference") or display_registration_reference(canonical_id),
        "orderId": _text(lookup, "orderId"),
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
    child_statuses = _batch_child_statuses(client, core_table_name, order, _text(lookup, "participantId"))
    if child_statuses:
        response["registrations"] = child_statuses
    return response


def _batch_child_statuses(client: GuestRegistrationClient, table: str, order: dict[str, Any], guest_owner: str) -> list[dict[str, Any]]:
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
        if lookup is None or _text(lookup, "ownerType") != "guest" or _text(lookup, "participantId") != guest_owner:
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


def claim_guest_registration(
    client: GuestRegistrationClient,
    *,
    core_table_name: str,
    registration_id: str,
    participant_id: str,
    claim_code: str,
    now_epoch: int | None = None,
) -> dict[str, str]:
    resolved = resolve_registration_lookup(client, core_table_name, registration_id)
    if resolved is None:
        raise RegistrationUnavailable("registration is not available")
    registration_id, lookup = resolved
    org_id = _text(lookup, "orgId")
    registration = _get(client, core_table_name, registration_meta_key(org_id, registration_id))
    if registration is None:
        raise RegistrationUnavailable("registration is not available")
    current_owner = _text(lookup, "participantId")
    if _text(lookup, "ownerType") != "guest":
        if current_owner == participant_id:
            return {"registrationId": registration_id, "id": registration_id, "registrationReference": display_registration_reference(registration_id, _optional_text(lookup, "registrationReference")), "status": "claimed"}
        raise RegistrationUnavailable("registration is not available")
    now = int(time.time()) if now_epoch is None else now_epoch
    expires = _number(lookup, "claimCodeExpiresAtEpoch")
    supplied_hash = hashlib.sha256(claim_code.upper().encode("utf-8")).hexdigest()
    if now >= expires or not hmac.compare_digest(_text(lookup, "claimCodeHash"), supplied_hash):
        raise RegistrationUnavailable("claim code is invalid or expired")
    lookup_key = registration_lookup_key(registration_id)
    registration_key = registration_meta_key(org_id, registration_id)
    client.transact_write_items(
        TransactItems=[
            {
                "Update": {
                    "TableName": core_table_name,
                    "Key": _typed_key(lookup_key),
                    "UpdateExpression": "SET participantId = :participantId, ownerType = :account REMOVE claimCodeHash, claimCodeExpiresAtEpoch",
                    "ConditionExpression": "ownerType = :guest AND participantId = :guestOwner AND claimCodeHash = :claimCodeHash AND claimCodeExpiresAtEpoch > :now",
                    "ExpressionAttributeValues": {
                        ":participantId": {"S": participant_id},
                        ":account": {"S": "account"},
                        ":guest": {"S": "guest"},
                        ":guestOwner": {"S": current_owner},
                        ":claimCodeHash": {"S": supplied_hash},
                        ":now": {"N": str(now)},
                    },
                }
            },
            {
                "Update": {
                    "TableName": core_table_name,
                    "Key": _typed_key(registration_key),
                    "UpdateExpression": "SET participantId = :participantId, ownerType = :account, G1PK = :g1pk, G1SK = :g1sk",
                    "ConditionExpression": "ownerType = :guest AND participantId = :guestOwner",
                    "ExpressionAttributeValues": {
                        ":participantId": {"S": participant_id},
                        ":account": {"S": "account"},
                        ":guest": {"S": "guest"},
                        ":guestOwner": {"S": current_owner},
                        ":g1pk": {"S": f"USER#{participant_id}"},
                        ":g1sk": {"S": f"REG#{_number(registration, 'createdAtEpoch'):013d}#{registration_id}"},
                    },
                }
            },
        ]
    )
    return {"registrationId": registration_id, "id": registration_id, "registrationReference": display_registration_reference(registration_id, _optional_text(lookup, "registrationReference")), "status": "claimed"}


def _get(client: GuestRegistrationClient, table: str, key: dict[str, str]) -> dict[str, Any] | None:
    response = client.get_item(TableName=table, Key=_typed_key(key), ConsistentRead=True)
    item = response.get("Item") if isinstance(response, dict) else None
    return item if isinstance(item, dict) else None


def _typed_key(key: dict[str, str]) -> dict[str, dict[str, str]]:
    return {name: {"S": value} for name, value in key.items()}


def _text(item: dict[str, Any], name: str) -> str:
    value = item.get(name)
    if not isinstance(value, dict) or not isinstance(value.get("S"), str) or not value["S"]:
        raise RegistrationUnavailable("registration record is incomplete")
    return value["S"]


def _number(item: dict[str, Any], name: str) -> int:
    value = item.get(name)
    try:
        return int(value["N"])
    except (KeyError, TypeError, ValueError) as error:
        raise RegistrationUnavailable("registration record is incomplete") from error


def _number_optional(item: dict[str, Any], name: str, default: int | None) -> int | None:
    value = item.get(name)
    if value is None:
        return default
    return _number(item, name)


def _optional_text(item: dict[str, Any], name: str) -> str | None:
    value = item.get(name)
    if isinstance(value, dict) and isinstance(value.get("S"), str) and value["S"]:
        return value["S"]
    return None
