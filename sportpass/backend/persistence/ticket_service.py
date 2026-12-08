"""Participant-owned ticket access and short-lived ticket artifact URLs."""

from __future__ import annotations

import base64

from typing import Any, Protocol

from backend.domain.errors import RegistrationUnavailable
from backend.ticket_pdf import render_ticket_qr_png, signed_ticket_token

from .keys import issued_ticket_key, order_meta_key, registration_lookup_key, registration_meta_key
from .guest_registration_service import get_guest_records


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
        "ticketId": _text(ticket, "ticketId"),
        "orderId": _text(order, "orderId"),
        "status": _text(ticket, "status"),
        "issuedAtEpoch": _number(ticket, "issuedAtEpoch"),
        "downloadUrl": download_url,
        "downloadUrlExpiresInSeconds": url_expiration_seconds,
    }
    qr_object_key = _optional_text(ticket, "qrObjectKey")
    if qr_object_key:
        result["qrUrl"] = object_client.generate_presigned_url(
            ClientMethod="get_object",
            Params={"Bucket": ticket_bucket, "Key": qr_object_key},
            ExpiresIn=url_expiration_seconds,
        )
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


def _ticket_qr_data_url(ticket: dict[str, Any], registration_id: str, secret: str) -> str:
    token = signed_ticket_token(
        ticket_id=_text(ticket, "ticketId"),
        registration_id=registration_id,
        version=_number(ticket, "version"),
        secret=secret,
    )
    encoded = base64.b64encode(render_ticket_qr_png(token)).decode("ascii")
    return f"data:image/png;base64,{encoded}"
