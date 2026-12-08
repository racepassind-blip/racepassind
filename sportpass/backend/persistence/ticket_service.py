"""Participant-owned ticket access and short-lived ticket artifact URLs."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time
from typing import Any, Protocol

from backend.domain.errors import RegistrationUnavailable
from backend.ticket_pdf import render_ticket_qr_png, signed_ticket_token

from .keys import issued_ticket_key, order_meta_key, registration_lookup_key, registration_meta_key
from .guest_registration_service import get_guest_records
from backend.reference_ids import display_registration_reference


TICKET_ACCESS_TTL_SECONDS = 30 * 24 * 60 * 60


def new_ticket_access_token() -> str:
    """Create a high-entropy bearer token for an emailed ticket link."""

    return secrets.token_urlsafe(32)


def ticket_access_token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def ticket_access_expires_at(now_epoch: int | None = None) -> int:
    now = int(time.time()) if now_epoch is None else now_epoch
    return now + TICKET_ACCESS_TTL_SECONDS


class TicketAccessClient(Protocol):
    def get_item(self, **kwargs: Any) -> dict[str, Any]: ...


class TicketObjectClient(Protocol):
    def generate_presigned_url(self, **kwargs: Any) -> str: ...


def get_ticket_access(
    client: TicketAccessClient,
    object_client: TicketObjectClient,
    *,
    core_table_name: str,
    ticket_bucket: str,
    caller_id: str,
    registration_id: str,
    ticket_signing_secret: str,
    url_expiration_seconds: int = 300,
) -> dict[str, Any]:
    lookup = _get(client, core_table_name, registration_lookup_key(registration_id))
    if lookup is None or _text(lookup, "participantId") != caller_id:
        raise RegistrationUnavailable("registration is not available")
    org_id = _text(lookup, "orgId")
    registration = _get(client, core_table_name, registration_meta_key(org_id, registration_id))
    order = _get(client, core_table_name, order_meta_key(org_id, _text(lookup, "orderId")))
    ticket = _get(client, core_table_name, issued_ticket_key(org_id, registration_id))
    if registration is None or order is None or ticket is None:
        raise RegistrationUnavailable("ticket is still being prepared")
    if _text(registration, "status") != "confirmed" or _text(ticket, "status") != "ready":
        raise RegistrationUnavailable("ticket is not available")
    object_key = _text(ticket, "objectKey")
    download_url = object_client.generate_presigned_url(
        ClientMethod="get_object",
        Params={"Bucket": ticket_bucket, "Key": object_key},
        ExpiresIn=url_expiration_seconds,
    )
    result = {
        "registrationId": registration_id,
        "registrationReference": _optional_text(registration, "registrationReference") or _optional_text(lookup, "registrationReference") or display_registration_reference(registration_id),
        "ticketId": _text(ticket, "ticketId"),
        "orderId": _text(order, "orderId"),
        "status": _text(ticket, "status"),
        "issuedAtEpoch": _number(ticket, "issuedAtEpoch"),
        "downloadUrl": download_url,
        "downloadUrlExpiresInSeconds": url_expiration_seconds,
    }
    result["qrDataUrl"] = _ticket_qr_data_url(ticket, registration_id, ticket_signing_secret)
    # Keep the legacy field during the API rollout. It is now an in-memory data
    # URI rather than a presigned S3 URL, so no standalone QR object is needed.
    result["qrUrl"] = result["qrDataUrl"]
    return result


def get_guest_ticket_access(
    client: TicketAccessClient,
    object_client: TicketObjectClient,
    *,
    core_table_name: str,
    ticket_bucket: str,
    registration_id: str,
    confirmation_token: str,
    ticket_signing_secret: str,
    url_expiration_seconds: int = 300,
    now_epoch: int | None = None,
) -> dict[str, Any]:
    lookup, registration, order = get_guest_records(
        client,
        core_table_name=core_table_name,
        registration_id=registration_id,
        confirmation_token=confirmation_token,
        now_epoch=now_epoch,
    )
    registration_id = _text(lookup, "registrationId")
    org_id = _text(lookup, "orgId")
    ticket = _get(client, core_table_name, issued_ticket_key(org_id, registration_id))
    if ticket is None:
        raise RegistrationUnavailable("ticket is still being prepared")
    if _text(registration, "status") != "confirmed" or _text(ticket, "status") != "ready":
        raise RegistrationUnavailable("ticket is not available")
    object_key = _text(ticket, "objectKey")
    download_url = object_client.generate_presigned_url(
        ClientMethod="get_object",
        Params={"Bucket": ticket_bucket, "Key": object_key},
        ExpiresIn=url_expiration_seconds,
    )
    result = {
        "registrationId": registration_id,
        "registrationReference": _optional_text(registration, "registrationReference") or _optional_text(lookup, "registrationReference") or display_registration_reference(registration_id),
        "ticketId": _text(ticket, "ticketId"),
        "orderId": _text(order, "orderId"),
        "status": _text(ticket, "status"),
        "issuedAtEpoch": _number(ticket, "issuedAtEpoch"),
        "downloadUrl": download_url,
        "downloadUrlExpiresInSeconds": url_expiration_seconds,
    }
    result["qrDataUrl"] = _ticket_qr_data_url(ticket, registration_id, ticket_signing_secret)
    result["qrUrl"] = result["qrDataUrl"]
    return result


def get_public_ticket_access(
    client: TicketAccessClient,
    object_client: TicketObjectClient,
    *,
    core_table_name: str,
    ticket_bucket: str,
    registration_id: str,
    access_token: str,
    ticket_signing_secret: str,
    url_expiration_seconds: int = 300,
    now_epoch: int | None = None,
) -> dict[str, Any]:
    """Resolve an expiring email bearer token without exposing registration data."""

    lookup = _get(client, core_table_name, registration_lookup_key(registration_id))
    if lookup is None or _optional_number(lookup, "erasedAtEpoch") is not None or _optional_number(lookup, "deletedAtEpoch") is not None:
        raise RegistrationUnavailable("ticket is not available")
    org_id = _text(lookup, "orgId")
    registration = _get(client, core_table_name, registration_meta_key(org_id, registration_id))
    order = _get(client, core_table_name, order_meta_key(org_id, _text(lookup, "orderId")))
    ticket = _get(client, core_table_name, issued_ticket_key(org_id, registration_id))
    if registration is None or order is None or ticket is None:
        raise RegistrationUnavailable("ticket is still being prepared")
    stored_hash = _optional_text(ticket, "ticketAccessTokenHash")
    expires_at = _optional_number(ticket, "ticketAccessTokenExpiresAtEpoch")
    now = int(time.time()) if now_epoch is None else now_epoch
    if not stored_hash or expires_at is None or now >= expires_at or not hmac.compare_digest(stored_hash, ticket_access_token_hash(access_token)):
        raise RegistrationUnavailable("ticket is not available")
    if _text(registration, "status") != "confirmed" or _text(ticket, "status") != "ready":
        raise RegistrationUnavailable("ticket is not available")
    object_key = _text(ticket, "objectKey")
    result = {
        "registrationId": registration_id,
        "registrationReference": _optional_text(registration, "registrationReference") or _optional_text(lookup, "registrationReference") or display_registration_reference(registration_id),
        "ticketId": _text(ticket, "ticketId"),
        "orderId": _text(order, "orderId"),
        "status": _text(ticket, "status"),
        "issuedAtEpoch": _number(ticket, "issuedAtEpoch"),
        "downloadUrl": object_client.generate_presigned_url(
            ClientMethod="get_object",
            Params={"Bucket": ticket_bucket, "Key": object_key},
            ExpiresIn=url_expiration_seconds,
        ),
        "downloadUrlExpiresInSeconds": url_expiration_seconds,
    }
    result["qrDataUrl"] = _ticket_qr_data_url(ticket, registration_id, ticket_signing_secret)
    result["qrUrl"] = result["qrDataUrl"]
    return result


def _get(client: TicketAccessClient, table_name: str, key: dict[str, str]) -> dict[str, Any] | None:
    response = client.get_item(
        TableName=table_name,
        Key={name: {"S": value} for name, value in key.items()},
        ConsistentRead=True,
    )
    item = response.get("Item") if isinstance(response, dict) else None
    return item if isinstance(item, dict) else None


def _text(item: dict[str, Any], name: str) -> str:
    value = item.get(name)
    if not isinstance(value, dict) or not isinstance(value.get("S"), str) or not value["S"]:
        raise RegistrationUnavailable("ticket record is incomplete")
    return value["S"]


def _optional_text(item: dict[str, Any], name: str) -> str | None:
    value = item.get(name)
    if isinstance(value, dict) and isinstance(value.get("S"), str) and value["S"]:
        return value["S"]
    return None


def _number(item: dict[str, Any], name: str) -> int:
    value = item.get(name)
    try:
        return int(value["N"])
    except (KeyError, TypeError, ValueError) as error:
        raise RegistrationUnavailable("ticket record is incomplete") from error


def _optional_number(item: dict[str, Any], name: str) -> int | None:
    value = item.get(name)
    if value is None:
        return None
    return _number(item, name)


def _ticket_qr_data_url(ticket: dict[str, Any], registration_id: str, secret: str) -> str:
    token = signed_ticket_token(
        ticket_id=_text(ticket, "ticketId"),
        registration_id=registration_id,
        version=_number(ticket, "version"),
        secret=secret,
    )
    encoded = base64.b64encode(render_ticket_qr_png(token)).decode("ascii")
    return f"data:image/png;base64,{encoded}"
