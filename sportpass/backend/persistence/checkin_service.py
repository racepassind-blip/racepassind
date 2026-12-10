"""Organizer-scoped QR/manual admission verification."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Protocol

from backend.domain.errors import RegistrationUnavailable
from backend.ticket_pdf import verify_ticket_token

from .checkin_transaction import build_checkin_transaction
from .event_operations_service import load_operation_version
from .keys import (
    checkin_key,
    event_lookup_key,
    event_meta_key,
    issued_ticket_key,
    order_meta_key,
    registration_lookup_key,
    registration_meta_key,
    ticket_lookup_key,
)
from backend.reference_ids import resolve_registration_lookup


class CheckInClient(Protocol):
    def get_item(self, **kwargs: Any) -> dict[str, Any]: ...

    def transact_write_items(self, **kwargs: Any) -> dict[str, Any]: ...


@dataclass(frozen=True, slots=True)
class CheckInResult:
    registration_id: str
    ticket_id: str
    checkpoint_id: str
    status: str
    checked_in_at_epoch: int
    duplicate: bool = False


def check_in_registration(
    client: CheckInClient,
    *,
    core_table_name: str,
    organization_id: str,
    event_id: str,
    actor_id: str,
    registration_id: str | None = None,
    qr_token: str | None = None,
    ticket_signing_secret: str | None = None,
    checkpoint_id: str = "START",
    device_id: str | None = None,
    now_epoch: int | None = None,
) -> CheckInResult:
    """Admit one confirmed registration exactly once.

    QR payloads are only a signed locator. Canonical event, ticket, order and
    registration records are read and checked before the conditional write.
    """

    now = int(time.time()) if now_epoch is None else now_epoch
    if (registration_id is None) == (qr_token is None):
        raise ValueError("provide exactly one of registration_id or qr_token")
    if qr_token is not None:
        if not ticket_signing_secret:
            raise ValueError("ticket signing secret is required for QR check-in")
        payload = verify_ticket_token(qr_token, secret=ticket_signing_secret)
        if not _valid_token_payload(payload):
            raise RegistrationUnavailable("ticket is not valid")
        registration_id = payload["registrationId"]
        token_ticket_id = payload["ticketId"]
    else:
        token_ticket_id = None

    if registration_id is None:
        raise ValueError("registration_id is required")
    resolved = resolve_registration_lookup(client, core_table_name, registration_id)
    if resolved is None:
        raise RegistrationUnavailable("registration is not available")
    registration_id, lookup = resolved
    if _text(lookup, "orgId") != organization_id or _text(lookup, "eventId") != event_id:
        raise RegistrationUnavailable("registration is not available")
    org_id = _text(lookup, "orgId")
    registration = _get(client, core_table_name, registration_meta_key(org_id, registration_id))
    order = _get(client, core_table_name, order_meta_key(org_id, _text(lookup, "orderId")))
    event = _get(client, core_table_name, event_meta_key(org_id, event_id))
    if registration is None or order is None or event is None:
        raise RegistrationUnavailable("registration is not available")
    if _text(registration, "eventId") != event_id or _text(order, "eventId") != event_id:
        raise RegistrationUnavailable("registration is not available")
    issued_ticket = _get(client, core_table_name, issued_ticket_key(org_id, registration_id))
    if issued_ticket is None:
        raise RegistrationUnavailable("ticket is not available")
    issued_ticket_id = _text(issued_ticket, "ticketId")
    if token_ticket_id is not None and token_ticket_id != issued_ticket_id:
        raise RegistrationUnavailable("ticket is not valid for this registration")
    ticket = _get(client, core_table_name, ticket_lookup_key(issued_ticket_id))
    if (
        ticket is None
        or _text(ticket, "registrationId") != registration_id
        or _text(ticket, "orgId") != org_id
        or _text(ticket, "eventId") != event_id
    ):
        raise RegistrationUnavailable("ticket is not available")
    if _text(issued_ticket, "status") != "ready":
        raise RegistrationUnavailable("ticket is not available")
    if qr_token is not None and _number(issued_ticket, "version") != _token_version(payload):
        raise RegistrationUnavailable("ticket has been replaced")
    if _text(registration, "status") != "confirmed" or _text(order, "status") != "confirmed":
        raise RegistrationUnavailable("registration is not eligible for admission")
    if _text(event, "status") != "published" or now > _number(event, "endsAtEpoch"):
        raise RegistrationUnavailable("event is not accepting check-ins")

    existing = _get(client, core_table_name, checkin_key(org_id, registration_id, checkpoint_id))
    if existing is not None:
        return _existing_result(existing, registration_id, issued_ticket_id, checkpoint_id)

    registration_version = _number(registration, "version")
    event_version = _number(event, "version")
    registration_already_checked_in = _text_optional(registration, "checkInStatus") == "checked_in"
    allocation_version: int | None = None
    allocation_state_exists = False
    operations_version = event.get("operationsStorageVersion")
    if isinstance(operations_version, dict) and operations_version.get("N"):
        try:
            if int(operations_version["N"]) >= 2:
                allocation_version, allocation_state_exists = load_operation_version(
                    client,
                    table_name=core_table_name,
                    organization_id=org_id,
                    event_id=event_id,
                    kind="allocations",
                )
        except (TypeError, ValueError):
            allocation_version = None
    try:
        client.transact_write_items(
            TransactItems=build_checkin_transaction(
                registration_reference=_text_optional(registration, "registrationReference"),
                core_table_name=core_table_name,
                org_id=org_id,
                event_id=event_id,
                registration_id=registration_id,
                ticket_id=issued_ticket_id,
                checkpoint_id=checkpoint_id,
                actor_id=actor_id,
                device_id=device_id,
                event_version=event_version,
                registration_version=registration_version,
                now_epoch=now,
                registration_already_checked_in=registration_already_checked_in,
                allocation_version=allocation_version,
                allocation_state_exists=allocation_state_exists,
            )
        )
    except Exception as error:
        # A concurrent scan may have won the conditional transaction. Re-read
        # the unique admission item so retries become a safe duplicate result.
        if type(error).__name__ != "TransactionCanceledException":
            raise
        existing = _get(client, core_table_name, checkin_key(org_id, registration_id, checkpoint_id))
        if existing is not None:
            return _existing_result(existing, registration_id, issued_ticket_id, checkpoint_id)
        raise
    return CheckInResult(
        registration_id=registration_id,
        ticket_id=issued_ticket_id,
        checkpoint_id=checkpoint_id,
        status="checked_in",
        checked_in_at_epoch=now,
    )


def _existing_result(item: dict[str, Any], registration_id: str, ticket_id: str, checkpoint_id: str) -> CheckInResult:
    return CheckInResult(
        registration_id=registration_id,
        ticket_id=ticket_id,
        checkpoint_id=checkpoint_id,
        status="already_checked_in",
        checked_in_at_epoch=_number(item, "checkedInAtEpoch"),
        duplicate=True,
    )


def _valid_token_payload(payload: dict[str, Any] | None) -> bool:
    return (
        isinstance(payload, dict)
        and isinstance(payload.get("registrationId"), str)
        and isinstance(payload.get("ticketId"), str)
        and isinstance(payload.get("version"), int)
        and not isinstance(payload.get("version"), bool)
    )


def _token_version(payload: dict[str, Any]) -> int:
    version = payload.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise RegistrationUnavailable("ticket is not valid")
    return version


def _get(client: CheckInClient, table_name: str, key: dict[str, str]) -> dict[str, Any] | None:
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
        raise RegistrationUnavailable("canonical record is incomplete")
    return value["S"]


def _text_optional(item: dict[str, Any], name: str) -> str | None:
    value = item.get(name)
    return value.get("S") if isinstance(value, dict) and isinstance(value.get("S"), str) else None


def _number(item: dict[str, Any], name: str) -> int:
    value = item.get(name)
    try:
        return int(value["N"])
    except (KeyError, TypeError, ValueError) as error:
        raise RegistrationUnavailable("canonical record is incomplete") from error
