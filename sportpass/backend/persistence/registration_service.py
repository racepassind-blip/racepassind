"""Canonical-read and transaction orchestration for registration creation."""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from dataclasses import dataclass
from typing import Any, Protocol

from backend.domain.errors import IdempotencyConflict, RegistrationUnavailable
from backend.domain.pricing import OrderPricingInput
from backend.domain.registration import RegistrationRequest, prepare_registration

from .keys import (
    command_key,
    event_inventory_key,
    event_lookup_key,
    event_meta_key,
    ticket_inventory_key,
    ticket_meta_key,
    registration_lookup_key,
)
from .guest_registration_service import derive_guest_credentials
from backend.reference_ids import registration_reference as compact_registration_reference
from .registration_transaction import (
    ParticipantSnapshot,
    RegistrationTransactionInput,
    build_registration_transaction,
)


class DynamoClient(Protocol):
    """Small low-level client surface used by this service and its tests."""

    def get_item(self, **kwargs: Any) -> dict[str, Any]: ...

    def transact_write_items(self, **kwargs: Any) -> dict[str, Any]: ...


@dataclass(frozen=True, slots=True)
class RegistrationResult:
    registration_id: str
    order_id: str
    participant_payable_paise: int
    currency: str
    registration_reference: str | None = None
    reused_idempotent_result: bool = False
    status: str = "pending_payment"
    confirmation_token: str | None = None
    claim_code: str | None = None


def create_registration(
    client: DynamoClient,
    *,
    core_table_name: str,
    event_id: str,
    ticket_id: str,
    caller_id: str,
    idempotency_key: str,
    payload_digest: str,
    participant: ParticipantSnapshot,
    participants: tuple[ParticipantSnapshot, ...] | None = None,
    now_epoch: int | None = None,
    addons_subtotal_paise: int = 0,
    allow_closed_registration: bool = False,
    owner_type: str = "account",
    guest_credential_secret: bytes | None = None,
) -> RegistrationResult:
    """Create one individual registration with an atomic inventory hold.

    Event ownership is resolved from a server-owned lookup item. The caller
    never supplies an organization ID, price, fee, version or DynamoDB key.
    """

    now = int(time.time()) if now_epoch is None else now_epoch
    lookup = _get(client, core_table_name, event_lookup_key(event_id))
    if lookup is None:
        raise RegistrationUnavailable("event is not available")
    org_id = _required_text(lookup, "organizationId" if "organizationId" in lookup else "orgId")

    existing_command_key, _ = command_key(org_id, caller_id, idempotency_key)
    existing = _get(client, core_table_name, existing_command_key)
    if existing is not None:
        if _required_text(existing, "payloadDigest") != payload_digest:
            raise IdempotencyConflict("idempotency key was reused with a different request")
        existing_registration_id = _required_text(existing, "resultId")
        saved_reference = _optional_text(existing, "resultRegistrationReference", "")
        if not saved_reference:
            saved_lookup = _get(client, core_table_name, registration_lookup_key(existing_registration_id)) or {}
            saved_reference = _optional_text(saved_lookup, "registrationReference", "") or existing_registration_id
        existing_result = RegistrationResult(
            registration_id=existing_registration_id,
            order_id=_required_text(existing, "resultOrderId"),
            participant_payable_paise=_required_number(existing, "participantPayablePaise"),
            currency=_required_text(existing, "currency"),
            registration_reference=saved_reference,
            reused_idempotent_result=True,
            status=_optional_text(existing, "resultStatus", "pending_payment"),
        )
        if owner_type == "guest":
            credentials = derive_guest_credentials(
                secret=guest_credential_secret or b"",
                registration_id=existing_result.registration_id,
                idempotency_key=idempotency_key,
                now_epoch=now,
            )
            return RegistrationResult(
                **{field: getattr(existing_result, field) for field in (
                    "registration_id", "order_id", "participant_payable_paise", "currency",
                    "registration_reference", "reused_idempotent_result", "status",
                )},
                confirmation_token=credentials.confirmation_token,
                claim_code=credentials.claim_code,
            )
        return existing_result

    event = _get_required(client, core_table_name, event_meta_key(org_id, event_id))
    ticket = _get_required(client, core_table_name, ticket_meta_key(org_id, event_id, ticket_id))
    event_inventory = _get_required(client, core_table_name, event_inventory_key(org_id, event_id))
    ticket_inventory = _get_required(
        client, core_table_name, ticket_inventory_key(org_id, event_id, ticket_id)
    )

    if allow_closed_registration:
        if _required_text(event, "status") != "published":
            raise RegistrationUnavailable("event is not published")
    else:
        _validate_event(event, now)
    _validate_ticket(ticket)
    event_meta_version = _required_number(event, "version")
    ticket_meta_version = _required_number(ticket, "version")
    ticket_price = _required_number(ticket, "unitPricePaise")
    currency = _required_text(ticket, "currency")
    if currency != "INR":
        raise RegistrationUnavailable("ticket currency is not supported")

    participant_snapshots = participants or (participant,)
    if not participant_snapshots or participant_snapshots[0] != participant:
        raise ValueError("participant must be the primary participant snapshot")
    reservation = prepare_registration(
        RegistrationRequest(
            event_id=event_id,
            ticket_id=ticket_id,
            participant_count=len(participant_snapshots),
            pricing=OrderPricingInput(
                ticket_subtotal_paise=ticket_price,
                addons_subtotal_paise=addons_subtotal_paise,
                sportpass_fee_paise=_optional_number(event, "sportpassFeePaise", 0),
                fee_bearer=_optional_text(event, "feeBearer", "participant"),
                currency=currency,
                policy_id=_required_text(event, "pricingPolicyId"),
                policy_version=_required_number(event, "pricingPolicyVersion"),
            ),
            inventory=_inventory_state(ticket_inventory),
            idempotency_key=idempotency_key,
            now_epoch=now,
            hold_expires_at_epoch=_required_number(event, "holdDurationSeconds") + now,
        )
    )

    for reference_attempt in range(3):
        registration_id = uuid.uuid4().hex
        registration_reference = compact_registration_reference(registration_id)
        order_id = uuid.uuid4().hex
        guest_credentials = None
        if owner_type == "guest":
            guest_credentials = derive_guest_credentials(
                secret=guest_credential_secret or b"",
                registration_id=registration_id,
                idempotency_key=idempotency_key,
                now_epoch=now,
            )
        transaction = build_registration_transaction(
            RegistrationTransactionInput(
                org_id=org_id,
                event_id=event_id,
                event_name=_required_text(event, "name"),
                ticket_id=ticket_id,
                registration_id=registration_id,
                registration_reference=registration_reference,
                order_id=order_id,
                command_id=uuid.uuid4().hex,
                outbox_id=uuid.uuid4().hex,
                caller_id=caller_id,
                idempotency_key=idempotency_key,
                payload_digest=payload_digest,
                event_meta_version=event_meta_version,
                ticket_meta_version=ticket_meta_version,
                event_inventory_version=_required_number(event_inventory, "version"),
                ticket_inventory_version=_required_number(ticket_inventory, "version"),
                event_inventory=_inventory_state(event_inventory),
                ticket_inventory=_inventory_state(ticket_inventory),
                reservation=reservation,
                participant=participant,
                participants=participant_snapshots,
                now_epoch=now,
                refund_policy_enabled=_optional_bool(event, "refundPolicyEnabled", False),
                refund_policy_type=_optional_text(event, "refundPolicyType", "") or None,
                refund_cutoff_at_epoch=_optional_number_or_none(event, "refundCutoffAtEpoch"),
                refund_percentage=_optional_number_or_none(event, "refundPercentage"),
                platform_fee_refundable=_optional_bool(event, "platformFeeRefundable", False),
                allow_closed_registration=allow_closed_registration,
                owner_type=owner_type,
                confirmation_token_hash=guest_credentials.confirmation_token_hash if guest_credentials else None,
                confirmation_token_expires_at_epoch=guest_credentials.expires_at_epoch if guest_credentials else None,
                claim_code_hash=guest_credentials.claim_code_hash if guest_credentials else None,
                claim_code_expires_at_epoch=guest_credentials.expires_at_epoch if guest_credentials else None,
            )
        )
        try:
            client.transact_write_items(
                TransactItems=_replace_table_name(transaction.transact_items, core_table_name)
            )
        except Exception as error:
            # Only a collision on the alias may retry with fresh IDs. Inventory,
            # idempotency, authorization and unknown failures keep their semantics.
            response = getattr(error, "response", {})
            reasons = response.get("CancellationReasons", [])
            alias_collision = (
                response.get("Error", {}).get("Code") == "TransactionCanceledException"
                and len(reasons) == len(transaction.transact_items)
                and reasons[-1].get("Code") == "ConditionalCheckFailed"
                and all(reason.get("Code") in {None, "None"} for reason in reasons[:-1])
            )
            if not alias_collision:
                raise
            if reference_attempt == 2:
                raise RegistrationUnavailable("could not allocate a registration reference; retry checkout") from error
            continue
        break
    return RegistrationResult(
        registration_id=registration_id,
        order_id=order_id,
        participant_payable_paise=reservation.pricing.participant_payable_paise,
        currency=currency,
        registration_reference=registration_reference,
        status="confirmed" if reservation.pricing.participant_payable_paise == 0 else "pending_payment",
        confirmation_token=guest_credentials.confirmation_token if guest_credentials else None,
        claim_code=guest_credentials.claim_code if guest_credentials else None,
    )


def canonical_payload_digest(
    *,
    event_id: str,
    ticket_id: str,
    participant: ParticipantSnapshot,
    participants: tuple[ParticipantSnapshot, ...] | None = None,
    addons_subtotal_paise: int = 0,
) -> str:
    """Create a stable digest without storing the raw participant payload in logs."""

    snapshots = participants or (participant,)
    canonical = json.dumps(
        [
            event_id,
            ticket_id,
            [
                [
                    snapshot.full_name,
                    snapshot.email,
                    snapshot.phone or "",
                    snapshot.date_of_birth or "",
                    snapshot.consent_version,
                    snapshot.responses_json or "",
                    snapshot.selections_json or "",
                ]
                for snapshot in snapshots
            ],
            addons_subtotal_paise,
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _get(client: DynamoClient, table_name: str, key: dict[str, str]) -> dict[str, Any] | None:
    response = client.get_item(
        TableName=table_name,
        Key={name: {"S": value} for name, value in key.items()},
        ConsistentRead=True,
    )
    return response.get("Item")


def _get_required(client: DynamoClient, table_name: str, key: dict[str, str]) -> dict[str, Any]:
    item = _get(client, table_name, key)
    if item is None:
        raise RegistrationUnavailable("event or ticket is not available")
    return item


def _validate_event(item: dict[str, Any], now_epoch: int) -> None:
    if _required_text(item, "status") != "published":
        raise RegistrationUnavailable("event is not published")
    if not _required_bool(item, "registrationOpen"):
        raise RegistrationUnavailable("registration is closed")
    start = _required_number(item, "registrationStartEpoch")
    end = _required_number(item, "registrationEndEpoch")
    if now_epoch < start or now_epoch >= end:
        raise RegistrationUnavailable("registration is outside its allowed window")


def _validate_ticket(item: dict[str, Any]) -> None:
    if _required_text(item, "status") != "active":
        raise RegistrationUnavailable("ticket is not available")


def _inventory_state(item: dict[str, Any]):
    from backend.domain.inventory import InventoryState

    capacity = item.get("capacity")
    return InventoryState(
        capacity=None if capacity is None else int(capacity["N"]),
        held=_required_number(item, "held"),
        confirmed=_required_number(item, "confirmed"),
    )


def _required_text(item: dict[str, Any], name: str) -> str:
    value = item.get(name)
    if not value or "S" not in value or not value["S"]:
        raise RegistrationUnavailable(f"canonical record is missing {name}")
    return value["S"]


def _optional_text(item: dict[str, Any], name: str, default: str) -> str:
    value = item.get(name)
    return default if value is None else _required_text(item, name)


def _required_number(item: dict[str, Any], name: str) -> int:
    value = item.get(name)
    if not value or "N" not in value:
        raise RegistrationUnavailable(f"canonical record is missing {name}")
    try:
        return int(value["N"])
    except (TypeError, ValueError) as error:
        raise RegistrationUnavailable(f"canonical record has invalid {name}") from error


def _optional_number(item: dict[str, Any], name: str, default: int) -> int:
    return default if name not in item else _required_number(item, name)


def _optional_number_or_none(item: dict[str, Any], name: str) -> int | None:
    return None if name not in item else _required_number(item, name)


def _optional_bool(item: dict[str, Any], name: str, default: bool) -> bool:
    value = item.get(name)
    if value is None:
        return default
    if "BOOL" not in value or not isinstance(value["BOOL"], bool):
        raise RegistrationUnavailable(f"canonical record has invalid {name}")
    return value["BOOL"]


def _required_bool(item: dict[str, Any], name: str) -> bool:
    value = item.get(name)
    if not value or "BOOL" not in value or not isinstance(value["BOOL"], bool):
        raise RegistrationUnavailable(f"canonical record is missing {name}")
    return value["BOOL"]


def _replace_table_name(
    actions: tuple[dict[str, Any], ...], table_name: str
) -> tuple[dict[str, Any], ...]:
    replaced: list[dict[str, Any]] = []
    for action in actions:
        action_name, action_payload = next(iter(action.items()))
        cloned_payload = dict(action_payload)
        if "TableName" in cloned_payload:
            cloned_payload["TableName"] = table_name
        replaced.append({action_name: cloned_payload})
    return tuple(replaced)
