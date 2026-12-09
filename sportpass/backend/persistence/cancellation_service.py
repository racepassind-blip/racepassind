"""Canonical-read orchestration for participant registration cancellation."""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from dataclasses import dataclass
from typing import Any

from backend.domain.cancellation import CancellationPolicy, decide_cancellation_refund
from backend.domain.errors import CancellationUnavailable, IdempotencyConflict, RegistrationUnavailable

from .cancellation_transaction import CancellationTransactionInput, build_cancellation_transaction
from .keys import (
    command_key,
    event_inventory_key,
    event_lookup_key,
    event_meta_key,
    order_meta_key,
    registration_meta_key,
    ticket_inventory_key,
    ticket_meta_key,
)
from .registration_service import (
    DynamoClient,
    _get,
    _get_required,
    _inventory_state,
    _replace_table_name,
)
from backend.reference_ids import display_registration_reference


@dataclass(frozen=True, slots=True)
class CancellationResult:
    registration_id: str
    order_id: str
    refund_id: str
    refund_amount_paise: int
    refund_status: str
    registration_reference: str | None = None
    reused_idempotent_result: bool = False


def cancel_registration(
    client: DynamoClient,
    *,
    core_table_name: str,
    event_id: str,
    registration_id: str,
    caller_id: str,
    idempotency_key: str,
    payload_digest: str,
    reason: str,
    now_epoch: int | None = None,
    allow_organizer: bool = False,
) -> CancellationResult:
    """Cancel a participant-owned registration and enqueue any refund.

    The provider is never called here. The Core transaction revokes admission,
    releases the correct inventory bucket, freezes the policy-derived refund
    amount and writes a durable `REQUEST_REFUND` job when money is due.
    """

    now = int(time.time()) if now_epoch is None else now_epoch
    org_id = _required_text(
        _get_required(client, core_table_name, event_lookup_key(event_id)),
        "orgId",
    )
    command_item = _get(client, core_table_name, command_key(org_id, caller_id, idempotency_key)[0])
    if command_item is not None:
        if _required_text(command_item, "payloadDigest") != payload_digest:
            raise IdempotencyConflict("idempotency key was reused with a different request")
        return CancellationResult(
            registration_id=_required_text(command_item, "resultId"),
            order_id=_required_text(command_item, "resultOrderId"),
            refund_id=_required_text(command_item, "refundId"),
            refund_amount_paise=_required_number(command_item, "refundAmountPaise"),
            refund_status=_required_text(command_item, "refundStatus"),
            registration_reference=_optional_text(command_item, "resultRegistrationReference") or display_registration_reference(_required_text(command_item, "resultId")),
            reused_idempotent_result=True,
        )

    registration = _get_required(
        client,
        core_table_name,
        registration_meta_key(org_id, registration_id),
    )
    if _required_text(registration, "eventId") != event_id:
        raise CancellationUnavailable("registration does not belong to this event")
    if not allow_organizer and _required_text(registration, "participantId") != caller_id:
        raise PermissionError("registration is not owned by this participant")
    registration_status = _required_text(registration, "status")
    if registration_status not in {"pending_payment", "confirmed"}:
        raise CancellationUnavailable("registration cannot be cancelled in its current state")
    if _optional_text(registration, "checkInStatus") in {"checked_in", "completed"}:
        raise CancellationUnavailable("checked-in registrations require admin review before cancellation")

    ticket_id = _required_text(registration, "ticketId")
    order_id = _required_text(registration, "orderId")
    order = _get_required(client, core_table_name, order_meta_key(org_id, order_id))
    if _optional_text(order, "registrationIdsJson"):
        raise CancellationUnavailable(
            "individual cancellation is not available for a multi-entry order; contact the organizer for batch refund assistance"
        )
    if (
        _required_text(order, "registrationId") != registration_id
        or _required_text(order, "eventId") != event_id
        or _required_text(order, "ticketId") != ticket_id
    ):
        raise CancellationUnavailable("registration and order are not bound")
    participant = _get_required(
        client,
        core_table_name,
        registration_meta_key(org_id, registration_id) | {"SK": "PERSON#PRIMARY"},
    )
    payment_status = _required_text(order, "paymentStatus")
    expected_order_status = "awaiting_payment" if registration_status == "pending_payment" else "confirmed"
    if _required_text(order, "status") != expected_order_status:
        raise CancellationUnavailable("order cannot be cancelled in its current state")

    event = _get_required(client, core_table_name, event_meta_key(org_id, event_id))
    ticket = _get_required(client, core_table_name, ticket_meta_key(org_id, event_id, ticket_id))
    event_inventory = _get_required(client, core_table_name, event_inventory_key(org_id, event_id))
    ticket_inventory = _get_required(
        client,
        core_table_name,
        ticket_inventory_key(org_id, event_id, ticket_id),
    )
    policy = CancellationPolicy(
        enabled=_optional_bool(order, "refundPolicyEnabled", False),
        policy_type=_optional_text(order, "refundPolicyType"),
        cutoff_at_epoch=_optional_number(order, "refundCutoffAtEpoch"),
        percentage=_optional_number(order, "refundPercentage"),
        platform_fee_refundable=_optional_bool(order, "platformFeeRefundable", False),
    )
    decision = decide_cancellation_refund(
        policy,
        payment_status=payment_status,
        participant_payable_paise=_required_number(order, "participantPayablePaise"),
        sportpass_fee_paise=_required_number(order, "sportpassFeePaise"),
        fee_bearer=_required_text(order, "feeBearer"),
        now_epoch=now,
    )
    refund_id = f"refund-{order_id}"
    refund_idempotency_key = refund_id
    payment_id = _optional_text(order, "paymentId")
    currency = _required_text(order, "currency")
    refund_payload_digest = _refund_payload_digest(
        order_id=order_id,
        payment_id=payment_id or "",
        refund_id=refund_id,
        amount_paise=decision.refund_amount_paise,
        currency=currency,
        reason=reason,
    )
    transaction = build_cancellation_transaction(
        CancellationTransactionInput(
            org_id=org_id,
            event_id=event_id,
            event_name=_required_text(order, "eventName"),
            ticket_id=ticket_id,
            registration_id=registration_id,
            order_id=order_id,
            command_id=uuid.uuid4().hex,
            outbox_id=uuid.uuid4().hex,
            notification_outbox_id=uuid.uuid4().hex,
            caller_id=caller_id,
            idempotency_key=idempotency_key,
            payload_digest=payload_digest,
            reason=reason,
            event_version=_required_number(event, "version"),
            registration_version=_required_number(registration, "version"),
            order_version=_required_number(order, "version"),
            event_inventory_version=_required_number(event_inventory, "version"),
            ticket_inventory_version=_required_number(ticket_inventory, "version"),
            registration_status=registration_status,
            order_status=expected_order_status,
            payment_status=payment_status,
            participant_count=_required_number(registration, "participantCount"),
            refund_amount_paise=decision.refund_amount_paise,
            refund_status=decision.refund_status,
            refund_id=refund_id,
            refund_idempotency_key=refund_idempotency_key,
            refund_payload_digest=refund_payload_digest,
            payment_id=payment_id,
            participant_name=_required_text(participant, "fullName"),
            participant_email=_required_text(participant, "email"),
            participant_phone=_optional_text(participant, "phone"),
            currency=currency,
            now_epoch=now,
            actor_is_organizer=allow_organizer,
            manual_payment=_optional_bool(order, "manualEntry", False),
            registration_reference=_optional_text(registration, "registrationReference") or display_registration_reference(registration_id),
        )
    )
    client.transact_write_items(
        TransactItems=_replace_table_name(transaction.transact_items, core_table_name)
    )
    return CancellationResult(
        registration_id=registration_id,
        order_id=order_id,
        refund_id=refund_id,
        refund_amount_paise=decision.refund_amount_paise,
        refund_status=decision.refund_status,
        registration_reference=_optional_text(registration, "registrationReference") or display_registration_reference(registration_id),
    )


def canonical_cancellation_digest(*, event_id: str, registration_id: str, reason: str) -> str:
    canonical = json.dumps([event_id, registration_id, reason], separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _refund_payload_digest(
    *,
    order_id: str,
    payment_id: str,
    refund_id: str,
    amount_paise: int,
    currency: str,
    reason: str,
) -> str:
    canonical = json.dumps(
        [order_id, payment_id, refund_id, amount_paise, currency, reason],
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _required_text(item: dict[str, Any], name: str) -> str:
    value = item.get(name)
    if not value or "S" not in value or not value["S"]:
        raise RegistrationUnavailable(f"canonical record is missing {name}")
    return value["S"]


def _optional_text(item: dict[str, Any], name: str) -> str | None:
    value = item.get(name)
    return None if value is None else _required_text(item, name)


def _required_number(item: dict[str, Any], name: str) -> int:
    value = item.get(name)
    if not value or "N" not in value:
        raise RegistrationUnavailable(f"canonical record is missing {name}")
    try:
        return int(value["N"])
    except (TypeError, ValueError) as error:
        raise RegistrationUnavailable(f"canonical record has invalid {name}") from error


def _optional_number(item: dict[str, Any], name: str) -> int | None:
    value = item.get(name)
    return None if value is None else _required_number(item, name)


def _optional_bool(item: dict[str, Any], name: str, default: bool) -> bool:
    value = item.get(name)
    if value is None:
        return default
    if "BOOL" not in value or not isinstance(value["BOOL"], bool):
        raise RegistrationUnavailable(f"canonical record has invalid {name}")
    return value["BOOL"]
