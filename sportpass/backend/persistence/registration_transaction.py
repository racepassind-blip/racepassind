"""DynamoDB transaction shape for an individual registration reservation.

This module creates native DynamoDB request maps but performs no network I/O.
The handler/repository must read canonical event and ticket records first, then
submit this bounded transaction. The conditional writes remain authoritative if
another checkout changes the same inventory between the read and the commit.
"""

from __future__ import annotations

from dataclasses import dataclass
from copy import deepcopy
import hashlib
import json
from typing import Any

from backend.domain.errors import InvalidRegistrationCommand
from backend.domain.inventory import InventoryState
from backend.domain.registration import RegistrationReservation
from backend.integration.ticket_intent import build_ticket_intent

from .keys import (
    command_key,
    event_inventory_key,
    event_meta_key,
    registration_lookup_key,
    registration_reference_key,
    registration_meta_key,
    ticket_inventory_key,
)
from backend.reference_ids import registration_reference as compact_registration_reference


@dataclass(frozen=True, slots=True)
class ParticipantSnapshot:
    """Validated participant data written to the private registration item."""

    full_name: str
    email: str
    consent_version: str
    phone: str | None = None
    date_of_birth: str | None = None
    responses_json: str | None = None
    selections_json: str | None = None

    def __post_init__(self) -> None:
        _require_text("full_name", self.full_name, 1, 120)
        _require_text("email", self.email, 3, 320)
        if "@" not in self.email or any(character.isspace() for character in self.email):
            raise ValueError("email must be a valid normalized address")
        _require_text("consent_version", self.consent_version, 1, 80)
        if self.phone is not None:
            _require_text("phone", self.phone, 3, 32)
        if self.date_of_birth is not None:
            _require_text("date_of_birth", self.date_of_birth, 10, 10)
        for name, value, maximum in (
            ("responses_json", self.responses_json, 32_000),
            ("selections_json", self.selections_json, 16_000),
        ):
            if value is not None:
                _require_text(name, value, 2, maximum)
                try:
                    parsed = json.loads(value)
                except json.JSONDecodeError as error:
                    raise ValueError(f"{name} must contain valid JSON") from error
                if not isinstance(parsed, dict):
                    raise ValueError(f"{name} must contain a JSON object")


@dataclass(frozen=True, slots=True)
class RegistrationTransactionInput:
    """Canonical server-side values required to create a registration."""

    org_id: str
    event_id: str
    event_name: str
    ticket_id: str
    registration_id: str
    order_id: str
    command_id: str
    outbox_id: str
    caller_id: str
    idempotency_key: str
    payload_digest: str
    event_meta_version: int
    ticket_meta_version: int
    event_inventory_version: int
    ticket_inventory_version: int
    event_inventory: InventoryState
    ticket_inventory: InventoryState
    reservation: RegistrationReservation
    participant: ParticipantSnapshot
    now_epoch: int
    refund_policy_enabled: bool = False
    refund_policy_type: str | None = None
    refund_cutoff_at_epoch: int | None = None
    refund_percentage: int | None = None
    platform_fee_refundable: bool = False
    allow_closed_registration: bool = False
    participants: tuple[ParticipantSnapshot, ...] | None = None
    owner_type: str = "account"
    registration_reference: str | None = None
    confirmation_token_hash: str | None = None
    confirmation_token_expires_at_epoch: int | None = None
    claim_code_hash: str | None = None
    claim_code_expires_at_epoch: int | None = None


@dataclass(frozen=True, slots=True)
class RegistrationTransaction:
    """Low-level request passed to a DynamoDB client adapter."""

    transact_items: tuple[dict[str, Any], ...]


def build_batch_registration_transaction(
    values: tuple[RegistrationTransactionInput, ...],
    *,
    parent_idempotency_key: str,
    parent_payload_digest: str,
    parent_command_id: str,
) -> RegistrationTransaction:
    """Build one atomic order for several individual event entries.

    Each entry still gets its own registration, participant snapshot, reference
    and eventual ticket.  The order and payment hold are shared, while the
    event/ticket inventory updates are aggregated so the reservation cannot be
    partially committed.
    """

    if not 1 <= len(values) <= 15:
        raise InvalidRegistrationCommand("batch registration must contain between 1 and 15 entries")
    if len({value.org_id for value in values}) != 1 or len({value.event_id for value in values}) != 1:
        raise InvalidRegistrationCommand("batch entries must belong to one event")
    if len({value.order_id for value in values}) != 1:
        raise InvalidRegistrationCommand("batch entries must share one order")

    child_transactions = [build_registration_transaction(value) for value in values]
    aggregate_participants = sum(value.reservation.participant_count for value in values)
    aggregate_pricing = {
        field: sum(getattr(value.reservation.pricing, field) for value in values)
        for field in (
            "participant_payable_paise",
            "organizer_entitlement_paise",
            "ticket_subtotal_paise",
            "addons_subtotal_paise",
            "discount_paise",
            "sportpass_fee_paise",
        )
    }
    paid_checkout = aggregate_pricing["participant_payable_paise"] > 0
    registration_ids = [value.registration_id for value in values]
    registration_references = [value.registration_reference or compact_registration_reference(value.registration_id) for value in values]
    ticket_quantities: dict[str, int] = {}
    for value in values:
        ticket_quantities[value.ticket_id] = ticket_quantities.get(value.ticket_id, 0) + 1

    actions: list[dict[str, Any]] = []
    seen_conditions: set[tuple[str, str]] = set()
    seen_event_update = False
    seen_ticket_updates: set[str] = set()
    order_action: dict[str, Any] | None = None
    paid_outbox: dict[str, Any] | None = None
    paid_hold: dict[str, Any] | None = None

    for index, transaction in enumerate(child_transactions):
        for original in transaction.transact_items:
            action = deepcopy(original)
            action_name, payload = next(iter(action.items()))
            if action_name == "ConditionCheck":
                key = payload.get("Key", {})
                logical_key = tuple(sorted((name, value.get("S")) for name, value in key.items() if isinstance(value, dict)))
                if logical_key in seen_conditions:
                    continue
                seen_conditions.add(logical_key)
                actions.append(action)
                continue
            if action_name == "Update":
                key = payload.get("Key", {})
                sort_key = key.get("SK", {}).get("S") if isinstance(key.get("SK"), dict) else None
                if sort_key == "INVENTORY#EVENT":
                    if seen_event_update:
                        continue
                    seen_event_update = True
                    payload["ExpressionAttributeValues"][":participants"] = {"N": str(aggregate_participants)}
                    actions.append(action)
                    continue
                if isinstance(sort_key, str) and sort_key.startswith("INVENTORY#TICKET#"):
                    ticket_id = values[index].ticket_id
                    if ticket_id in seen_ticket_updates:
                        continue
                    seen_ticket_updates.add(ticket_id)
                    quantity = ticket_quantities[ticket_id]
                    expression = payload["UpdateExpression"]
                    expression = expression.replace("#available = #available - :one", "#available = #available - :entries")
                    expression = expression.replace("#held = #held + :one", "#held = #held + :entries")
                    expression = expression.replace("#confirmed = #confirmed + :one", "#confirmed = #confirmed + :entries")
                    expression = expression.replace("#available >= :one", "#available >= :entries")
                    payload["UpdateExpression"] = expression
                    payload["ExpressionAttributeValues"][":entries"] = {"N": str(quantity)}
                    actions.append(action)
                    continue
                actions.append(action)
                continue
            if action_name != "Put":
                actions.append(action)
                continue

            item = payload.get("Item", {})
            entity_type = item.get("entityType", {}).get("S") if isinstance(item.get("entityType"), dict) else None
            if entity_type == "ORDER":
                if order_action is None:
                    order_action = action
                continue
            if entity_type == "JOB_INTENT":
                job_type = item.get("jobType", {}).get("S") if isinstance(item.get("jobType"), dict) else None
                if job_type == "CREATE_PAYMENT_SESSION":
                    paid_outbox = action
                    continue
                if job_type == "EXPIRE_REGISTRATION_HOLD":
                    paid_hold = action
                    continue
            if entity_type == "TICKET_INTENT" and paid_checkout:
                # Free child builders create a ticket immediately. In a mixed
                # batch every entry must wait for the shared payment capture.
                continue
            actions.append(action)

    if order_action is None:
        raise InvalidRegistrationCommand("batch transaction is missing its order")
    order_item = order_action["Put"]["Item"]
    primary = values[0]
    order_item.update({
        "registrationId": _s(primary.registration_id),
        "registrationReference": _s(registration_references[0]),
        "ticketId": _s(primary.ticket_id),
        "status": _s("awaiting_payment" if paid_checkout else "confirmed"),
        "paymentStatus": _s("pending" if paid_checkout else "free"),
        "participantPayablePaise": _n(aggregate_pricing["participant_payable_paise"]),
        "organizerEntitlementPaise": _n(aggregate_pricing["organizer_entitlement_paise"]),
        "ticketSubtotalPaise": _n(aggregate_pricing["ticket_subtotal_paise"]),
        "addonsSubtotalPaise": _n(aggregate_pricing["addons_subtotal_paise"]),
        "discountPaise": _n(aggregate_pricing["discount_paise"]),
        "sportpassFeePaise": _n(aggregate_pricing["sportpass_fee_paise"]),
        "batchSize": _n(len(values)),
        "participantCount": _n(aggregate_participants),
        "registrationIdsJson": _s(json.dumps(registration_ids, separators=(",", ":"))),
        "registrationReferencesJson": _s(json.dumps(registration_references, separators=(",", ":"))),
        "ticketQuantitiesJson": _s(json.dumps(ticket_quantities, separators=(",", ":"), sort_keys=True)),
    })
    # A free first entry can be the template even when another entry is paid.
    # Add the payment-session fields required by the publisher in that case.
    if paid_checkout:
        payment_outbox_id = (
            paid_outbox["Put"]["Item"].get("outboxId", {}).get("S")
            if paid_outbox is not None
            else primary.outbox_id
        )
        order_item.setdefault("paymentSessionStatus", _s("pending"))
        order_item.setdefault("paymentSessionAttemptId", _s(payment_outbox_id or primary.outbox_id))
        order_item.setdefault("paymentSessionPendingSinceEpoch", _n(primary.now_epoch))
        order_item.setdefault("paymentSessionUpdatedAtEpoch", _n(primary.now_epoch))
    else:
        for field in ("paymentSessionStatus", "paymentSessionAttemptId", "paymentSessionPendingSinceEpoch", "paymentSessionUpdatedAtEpoch"):
            order_item.pop(field, None)
    actions.append(order_action)

    # Registration items retain each child amount and are all pending until a
    # shared capture confirms the order.
    for action in actions:
        if action.get("Put", {}).get("Item", {}).get("entityType", {}).get("S") != "REGISTRATION":
            continue
        registration_id = action["Put"]["Item"].get("registrationId", {}).get("S")
        child = next((value for value in values if value.registration_id == registration_id), None)
        if child is None:
            continue
        action["Put"]["Item"]["participantPayablePaise"] = _n(child.reservation.pricing.participant_payable_paise)
        action["Put"]["Item"]["currency"] = _s(child.reservation.pricing.currency)
        if paid_checkout:
            action["Put"]["Item"]["status"] = _s("pending_payment")
            action["Put"]["Item"]["paymentStatus"] = _s("pending")

    if paid_checkout:
        if paid_outbox is None or paid_hold is None:
            raise InvalidRegistrationCommand("paid batch transaction is missing payment jobs")
        outbox_item = paid_outbox["Put"]["Item"]
        outbox_item.update({
            "registrationId": _s(primary.registration_id),
            "ticketId": _s(primary.ticket_id),
            "registrationIdsJson": _s(json.dumps(registration_ids, separators=(",", ":"))),
            "ticketQuantitiesJson": _s(json.dumps(ticket_quantities, separators=(",", ":"), sort_keys=True)),
            "participantCount": _n(aggregate_participants),
        })
        hold_item = paid_hold["Put"]["Item"]
        hold_item.update({
            "registrationId": _s(primary.registration_id),
            "ticketId": _s(primary.ticket_id),
            "participantCount": _n(aggregate_participants),
            "registrationIdsJson": _s(json.dumps(registration_ids, separators=(",", ":"))),
            "ticketQuantitiesJson": _s(json.dumps(ticket_quantities, separators=(",", ":"), sort_keys=True)),
        })
        actions.extend([paid_outbox, paid_hold])
    else:
        # The individual free ticket intents were retained above.
        pass

    parent_key, parent_hash = command_key(primary.org_id, primary.caller_id, parent_idempotency_key)
    parent_item = {
        **_item_key(parent_key),
        "entityType": _s("COMMAND"),
        "schemaVersion": _n(1),
        "callerId": _s(primary.caller_id),
        "payloadDigest": _s(parent_payload_digest),
        "idempotencyKeyHash": _s(parent_hash),
        "commandId": _s(parent_command_id),
        "flow": _s("registration.create"),
        "status": _s("completed"),
        "resultType": _s("registration_batch"),
        "resultId": _s(primary.registration_id),
        "resultOrderId": _s(primary.order_id),
        "resultRegistrationReference": _s(registration_references[0]),
        "resultIdsJson": _s(json.dumps(registration_ids, separators=(",", ":"))),
        "resultRegistrationReferencesJson": _s(json.dumps(registration_references, separators=(",", ":"))),
        "batchSize": _n(len(values)),
        "participantPayablePaise": _n(aggregate_pricing["participant_payable_paise"]),
        "currency": _s(primary.reservation.pricing.currency),
        "resultStatus": _s("pending_payment" if paid_checkout else "confirmed"),
        "paymentStatus": _s("pending" if paid_checkout else "free"),
        "createdAtEpoch": _n(primary.now_epoch),
    }
    actions.append({"Put": {"TableName": "__CORE_TABLE_NAME__", "Item": parent_item, "ConditionExpression": "attribute_not_exists(PK)"}})
    if len(actions) > 100:
        raise InvalidRegistrationCommand("batch registration exceeds the atomic transaction item limit")
    return RegistrationTransaction(transact_items=tuple(actions))


def build_registration_transaction(
    values: RegistrationTransactionInput,
) -> RegistrationTransaction:
    """Build one atomic hold/order/registration/outbox transaction."""

    _validate_input(values)
    command_item_key, idempotency_hash = command_key(
        values.org_id, values.caller_id, values.idempotency_key
    )
    registration_reference = values.registration_reference or compact_registration_reference(values.registration_id)
    event_key = event_inventory_key(values.org_id, values.event_id)
    ticket_key = ticket_inventory_key(values.org_id, values.event_id, values.ticket_id)
    order_key = {
        "PK": f"ORG#{values.org_id}#ORDER#{values.order_id}",
        "SK": "META",
    }
    registration_key = registration_meta_key(values.org_id, values.registration_id)
    participant_snapshots = values.participants or (values.participant,)
    participant_puts = []
    for index, snapshot in enumerate(participant_snapshots):
        participant_key = {
            "PK": f"ORG#{values.org_id}#REG#{values.registration_id}",
            "SK": "PERSON#PRIMARY" if index == 0 else f"PERSON#{index + 1}",
        }
        participant_item = {
            **_item_key(participant_key),
            "entityType": _s("PARTICIPANT_SNAPSHOT"),
            "schemaVersion": _n(1),
            "participantIndex": _n(index),
            "fullName": _s(snapshot.full_name),
            "email": _s(snapshot.email),
            "consentVersion": _s(snapshot.consent_version),
            **_optional_string("phone", snapshot.phone),
            **_optional_string("dateOfBirth", snapshot.date_of_birth),
            **_optional_string("responsesJson", snapshot.responses_json),
            **_optional_string("selectionsJson", snapshot.selections_json),
        }
        participant_puts.append({"Put": {"TableName": "__CORE_TABLE_NAME__", "Item": participant_item, "ConditionExpression": "attribute_not_exists(PK)"}})
    outbox_key = {
        "PK": f"ORG#{values.org_id}#OUTBOX#{values.outbox_id}",
        "SK": "META",
    }
    registration_lookup_item = {
        **_item_key(registration_lookup_key(values.registration_id)),
        "entityType": _s("REGISTRATION_LOOKUP"),
        "schemaVersion": _n(1),
        "registrationId": _s(values.registration_id),
        "registrationReference": _s(registration_reference),
        "participantId": _s(values.caller_id),
        "ownerType": _s(values.owner_type),
        "orgId": _s(values.org_id),
        "eventId": _s(values.event_id),
        "orderId": _s(values.order_id),
        "createdAtEpoch": _n(values.now_epoch),
        **_optional_string("confirmationTokenHash", values.confirmation_token_hash),
        **_optional_number("confirmationTokenExpiresAtEpoch", values.confirmation_token_expires_at_epoch),
        **_optional_string("claimCodeHash", values.claim_code_hash),
        **_optional_number("claimCodeExpiresAtEpoch", values.claim_code_expires_at_epoch),
    }

    participant_count = values.reservation.participant_count
    pricing = values.reservation.pricing
    free_checkout = pricing.participant_payable_paise == 0
    common_values = {
        ":one": _n(1),
        ":participants": _n(participant_count),
        ":eventMetaVersion": _n(values.event_meta_version),
        ":ticketMetaVersion": _n(values.ticket_meta_version),
        ":eventInventoryVersion": _n(values.event_inventory_version),
        ":ticketInventoryVersion": _n(values.ticket_inventory_version),
        ":published": _s("published"),
        ":true": _bool(True),
        ":now": _n(values.now_epoch),
    }

    if values.allow_closed_registration:
        event_condition_expression = "#status = :published AND #version = :eventMetaVersion"
        event_condition_names = {"#status": "status", "#version": "version"}
        event_condition_values = {
            ":published": common_values[":published"],
            ":eventMetaVersion": common_values[":eventMetaVersion"],
        }
    else:
        event_condition_expression = (
            "#status = :published AND #registrationOpen = :true "
            "AND #version = :eventMetaVersion AND #registrationStart <= :now "
            "AND (attribute_not_exists(#registrationEnd) OR #registrationEnd > :now)"
        )
        event_condition_names = {
            "#status": "status",
            "#registrationOpen": "registrationOpen",
            "#version": "version",
            "#registrationStart": "registrationStartEpoch",
            "#registrationEnd": "registrationEndEpoch",
        }
        event_condition_values = {
            ":published": common_values[":published"],
            ":true": common_values[":true"],
            ":eventMetaVersion": common_values[":eventMetaVersion"],
            ":now": common_values[":now"],
        }

    event_meta_condition = {
        "ConditionCheck": {
            "TableName": "__CORE_TABLE_NAME__",
            "Key": _item_key(event_meta_key(values.org_id, values.event_id)),
            "ConditionExpression": event_condition_expression,
            "ExpressionAttributeNames": event_condition_names,
            "ExpressionAttributeValues": event_condition_values,
        }
    }

    ticket_meta_condition = {
        "ConditionCheck": {
            "TableName": "__CORE_TABLE_NAME__",
            "Key": _item_key({
                "PK": f"ORG#{values.org_id}#EVENT#{values.event_id}",
                "SK": f"TICKET#{values.ticket_id}",
            }),
            "ConditionExpression": "#status = :active AND #version = :ticketMetaVersion",
            "ExpressionAttributeNames": {
                "#status": "status",
                "#version": "version",
            },
            "ExpressionAttributeValues": {
                ":active": _s("active"),
                ":ticketMetaVersion": _n(values.ticket_meta_version),
            },
        }
    }

    event_inventory_update_expression = (
        "SET #available = #available - :participants, "
        "#confirmed = #confirmed + :participants, #version = #version + :one"
        if free_checkout
        else "SET #available = #available - :participants, "
        "#held = #held + :participants, #version = #version + :one"
    )
    event_inventory_names = {
        "#available": "available",
        "#version": "version",
        "#confirmed" if free_checkout else "#held": "confirmed" if free_checkout else "held",
    }
    event_inventory_update = {
        "Update": {
            "TableName": "__CORE_TABLE_NAME__",
            "Key": _item_key(event_key),
            "UpdateExpression": event_inventory_update_expression,
            "ConditionExpression": "#version = :eventInventoryVersion AND #available >= :participants",
            "ExpressionAttributeNames": event_inventory_names,
            "ExpressionAttributeValues": {
                name: common_values[name]
                for name in (":one", ":participants", ":eventInventoryVersion")
            },
        }
    }

    ticket_values = {
        ":one": _n(1),
        ":ticketInventoryVersion": _n(values.ticket_inventory_version),
    }
    ticket_inventory_expression = (
        "SET #available = #available - :one, #confirmed = #confirmed + :one, #version = #version + :one"
        if free_checkout
        else "SET #available = #available - :one, #held = #held + :one, #version = #version + :one"
    )
    ticket_inventory_names = {
        "#available": "available",
        "#version": "version",
        "#confirmed" if free_checkout else "#held": "confirmed" if free_checkout else "held",
    }
    ticket_inventory_update = {
        "Update": {
            "TableName": "__CORE_TABLE_NAME__",
            "Key": _item_key(ticket_key),
            "UpdateExpression": ticket_inventory_expression,
            "ConditionExpression": "#version = :ticketInventoryVersion AND #available >= :one",
            "ExpressionAttributeNames": ticket_inventory_names,
            "ExpressionAttributeValues": ticket_values,
        }
    }

    order_item = {
        **_item_key(order_key),
        "entityType": _s("ORDER"),
        "schemaVersion": _n(1),
        "version": _n(1),
        "orgId": _s(values.org_id),
        "eventId": _s(values.event_id),
        "eventName": _s(values.event_name),
        "registrationId": _s(values.registration_id),
        "registrationReference": _s(registration_reference),
        "orderId": _s(values.order_id),
        "ticketId": _s(values.ticket_id),
        "status": _s("confirmed" if free_checkout else "awaiting_payment"),
        "paymentStatus": _s("free" if free_checkout else "pending"),
        "participantPayablePaise": _n(pricing.participant_payable_paise),
        "organizerEntitlementPaise": _n(pricing.organizer_entitlement_paise),
        "ticketSubtotalPaise": _n(pricing.ticket_subtotal_paise),
        "addonsSubtotalPaise": _n(pricing.addons_subtotal_paise),
        "discountPaise": _n(pricing.discount_paise),
        "sportpassFeePaise": _n(pricing.sportpass_fee_paise),
        "capturedPaise": _n(0),
        "refundedPaise": _n(0),
        "refundReservedPaise": _n(0),
        **_optional_string("paymentSessionStatus", None if free_checkout else "pending"),
        # Keep the initial payment attempt identifiable so a delayed failure
        # cannot overwrite a newer browser/server retry.  These timestamps are
        # operational state only; the frozen order amount remains authoritative.
        **_optional_string("paymentSessionAttemptId", None if free_checkout else values.outbox_id),
        **_optional_number("paymentSessionPendingSinceEpoch", None if free_checkout else values.now_epoch),
        **_optional_number("paymentSessionUpdatedAtEpoch", None if free_checkout else values.now_epoch),
        "refundPolicyEnabled": _bool(values.refund_policy_enabled),
        **_optional_string("refundPolicyType", values.refund_policy_type),
        **_optional_number("refundCutoffAtEpoch", values.refund_cutoff_at_epoch),
        **_optional_number("refundPercentage", values.refund_percentage),
        "platformFeeRefundable": _bool(values.platform_fee_refundable),
        "feeBearer": _s(pricing.fee_bearer),
        "currency": _s(pricing.currency),
        "pricingPolicyId": _s(pricing.policy_id),
        "pricingPolicyVersion": _n(pricing.policy_version),
        "holdExpiresAtEpoch": _n(values.reservation.hold_expires_at_epoch),
        "createdAtEpoch": _n(values.now_epoch),
    }
    order_put = {
        "Put": {
            "TableName": "__CORE_TABLE_NAME__",
            "Item": order_item,
            "ConditionExpression": "attribute_not_exists(PK)",
        }
    }

    registration_item = {
        **_item_key(registration_key),
        "entityType": _s("REGISTRATION"),
        "schemaVersion": _n(1),
        "version": _n(1),
        "orgId": _s(values.org_id),
        "registrationId": _s(values.registration_id),
        "registrationReference": _s(registration_reference),
        "eventId": _s(values.event_id),
        "ticketId": _s(values.ticket_id),
        "orderId": _s(values.order_id),
        "participantId": _s(values.caller_id),
        "ownerType": _s(values.owner_type),
        "status": _s("confirmed" if free_checkout else "pending_payment"),
        "paymentStatus": _s("free" if free_checkout else "pending"),
        "participantCount": _n(participant_count),
        "createdAtEpoch": _n(values.now_epoch),
        "G2PK": _s(f"ORG#{values.org_id}#EVENT#{values.event_id}#REGS"),
        "G2SK": _s(f"{values.now_epoch:013d}#{values.registration_id}"),
    }
    if values.owner_type == "account":
        # OwnerIndex is the participant's registration history index. Guest
        # registrations intentionally do not enter it until a claim succeeds.
        registration_item.update({
            "G1PK": _s(f"USER#{values.caller_id}"),
            "G1SK": _s(f"REG#{values.now_epoch:013d}#{values.registration_id}"),
        })
    registration_put = {
        "Put": {
            "TableName": "__CORE_TABLE_NAME__",
            "Item": registration_item,
            "ConditionExpression": "attribute_not_exists(PK)",
        }
    }

    registration_reference_put = {
        "Put": {
            "TableName": "__CORE_TABLE_NAME__",
            "Item": {
                **_item_key(registration_reference_key(registration_reference)),
                "entityType": _s("REGISTRATION_REFERENCE_LOOKUP"),
                "schemaVersion": _n(1),
                "registrationReference": _s(registration_reference),
                "registrationId": _s(values.registration_id),
                "orgId": _s(values.org_id),
                "eventId": _s(values.event_id),
                "orderId": _s(values.order_id),
                "createdAtEpoch": _n(values.now_epoch),
            },
            "ConditionExpression": "attribute_not_exists(PK)",
        }
    }

    command_put = {
        "Put": {
            "TableName": "__CORE_TABLE_NAME__",
            "Item": {
                **_item_key(command_item_key),
                "entityType": _s("COMMAND"),
                "schemaVersion": _n(1),
                "callerId": _s(values.caller_id),
                "payloadDigest": _s(values.payload_digest),
                "idempotencyKeyHash": _s(idempotency_hash),
                "commandId": _s(values.command_id),
                "flow": _s("registration.create"),
                "status": _s("completed"),
                "resultType": _s("registration"),
                "resultId": _s(values.registration_id),
                "resultOrderId": _s(values.order_id),
                "resultRegistrationReference": _s(registration_reference),
                "participantPayablePaise": _n(pricing.participant_payable_paise),
                "currency": _s(pricing.currency),
                "resultStatus": _s("confirmed" if free_checkout else "pending_payment"),
                "paymentStatus": _s("free" if free_checkout else "pending"),
                "createdAtEpoch": _n(values.now_epoch),
            },
            "ConditionExpression": "attribute_not_exists(PK)",
        }
    }

    outbox_put = {
        "Put": {
            "TableName": "__CORE_TABLE_NAME__",
            "Item": {
                **_item_key(outbox_key),
                "entityType": _s("JOB_INTENT"),
                "schemaVersion": _n(1),
                "jobType": _s("CREATE_PAYMENT_SESSION"),
                "aggregateType": _s("ORDER"),
                "aggregateId": _s(values.order_id),
                "outboxId": _s(values.outbox_id),
                "orgId": _s(values.org_id),
                "eventId": _s(values.event_id),
                "registrationId": _s(values.registration_id),
                "ticketId": _s(values.ticket_id),
                "status": _s("pending"),
                "attempts": _n(0),
                "availableAtEpoch": _n(values.now_epoch),
                "createdAtEpoch": _n(values.now_epoch),
                "G2PK": _s(f"ORG#{values.org_id}#EVENT#{values.event_id}#JOBS"),
                "G2SK": _s(f"{values.now_epoch:013d}#{values.outbox_id}"),
                "G3PK": _s(_payment_work_partition(values.outbox_id, values.now_epoch)),
                "G3SK": _s(f"{values.now_epoch}#{values.outbox_id}"),
            },
            "ConditionExpression": "attribute_not_exists(PK)",
        }
    }

    hold_expiry_job_id = f"registration-hold-expiry-{values.registration_id}"
    hold_expiry_key = {
        "PK": f"ORG#{values.org_id}#OUTBOX#{hold_expiry_job_id}",
        "SK": "META",
    }
    hold_expiry_put = {
        "Put": {
            "TableName": "__CORE_TABLE_NAME__",
            "Item": {
                **_item_key(hold_expiry_key),
                "entityType": _s("JOB_INTENT"),
                "schemaVersion": _n(1),
                "jobType": _s("EXPIRE_REGISTRATION_HOLD"),
                "aggregateType": _s("REGISTRATION"),
                "aggregateId": _s(values.registration_id),
                "outboxId": _s(hold_expiry_job_id),
                "orgId": _s(values.org_id),
                "eventId": _s(values.event_id),
                "registrationId": _s(values.registration_id),
                "orderId": _s(values.order_id),
                "ticketId": _s(values.ticket_id),
                "participantCount": _n(participant_count),
                "holdExpiresAtEpoch": _n(values.reservation.hold_expires_at_epoch),
                "status": _s("pending"),
                "attempts": _n(0),
                "availableAtEpoch": _n(values.reservation.hold_expires_at_epoch),
                "createdAtEpoch": _n(values.now_epoch),
                "G2PK": _s(f"ORG#{values.org_id}#EVENT#{values.event_id}#JOBS"),
                "G2SK": _s(f"{values.now_epoch:013d}#{hold_expiry_job_id}"),
                "G3PK": _s(_registration_hold_work_partition(hold_expiry_job_id, values.reservation.hold_expires_at_epoch)),
                "G3SK": _s(f"{values.reservation.hold_expires_at_epoch}#{hold_expiry_job_id}"),
            },
            "ConditionExpression": "attribute_not_exists(PK)",
        }
    }

    ticket_put = build_ticket_intent(
        registration_reference=registration_reference,
        org_id=values.org_id,
        event_id=values.event_id,
        registration_id=values.registration_id,
        order_id=values.order_id,
        outbox_id=values.outbox_id,
        now_epoch=values.now_epoch,
    )

    actions: list[dict[str, Any]] = [
            event_meta_condition,
            ticket_meta_condition,
            event_inventory_update,
            ticket_inventory_update,
            order_put,
            registration_put,
            *participant_puts,
            command_put,
            {"Put": {"TableName": "__CORE_TABLE_NAME__", "Item": registration_lookup_item, "ConditionExpression": "attribute_not_exists(PK)"}},
            registration_reference_put,
        ]
    if not free_checkout:
        actions.insert(-1, outbox_put)
        actions.insert(-1, hold_expiry_put)
    else:
        actions.insert(-1, ticket_put)
    if len(actions) > 100:
        raise InvalidRegistrationCommand("registration exceeds the atomic transaction item limit")
    return RegistrationTransaction(transact_items=tuple(actions))


def _validate_input(values: RegistrationTransactionInput) -> None:
    identifiers = (
        ("org_id", values.org_id),
        ("event_id", values.event_id),
        ("event_name", values.event_name),
        ("ticket_id", values.ticket_id),
        ("registration_id", values.registration_id),
        ("order_id", values.order_id),
        ("command_id", values.command_id),
        ("outbox_id", values.outbox_id),
        ("caller_id", values.caller_id),
        ("payload_digest", values.payload_digest),
    )
    for name, value in identifiers:
        if not isinstance(value, str) or not value.strip() or len(value) > 256:
            raise InvalidRegistrationCommand(f"{name} must be a non-empty bounded string")
    if values.owner_type not in {"account", "guest"}:
        raise InvalidRegistrationCommand("owner_type is invalid")
    if values.registration_reference is not None and values.registration_reference != compact_registration_reference(values.registration_id):
        raise InvalidRegistrationCommand("registration_reference is invalid")
    if values.owner_type == "guest":
        if not values.caller_id.startswith("GUEST:"):
            raise InvalidRegistrationCommand("guest registrations require a guest owner")
        if not all((values.confirmation_token_hash, values.claim_code_hash)):
            raise InvalidRegistrationCommand("guest credentials are incomplete")
        if values.confirmation_token_expires_at_epoch is None or values.claim_code_expires_at_epoch is None:
            raise InvalidRegistrationCommand("guest credential expiry is incomplete")
    if values.reservation.event_id != values.event_id or values.reservation.ticket_id != values.ticket_id:
        raise InvalidRegistrationCommand("reservation identifiers do not match command identifiers")
    participants = values.participants or (values.participant,)
    if not participants or len(participants) != values.reservation.participant_count:
        raise InvalidRegistrationCommand("participant snapshots do not match participant count")
    if values.event_inventory.capacity is not None and values.event_inventory.available is None:
        raise InvalidRegistrationCommand("event inventory capacity is invalid")
    if values.ticket_inventory.capacity is not None and values.ticket_inventory.available is None:
        raise InvalidRegistrationCommand("ticket inventory capacity is invalid")
    if values.event_inventory.available is not None and values.event_inventory.available < values.reservation.participant_count:
        raise InvalidRegistrationCommand("event inventory is already unavailable")
    if values.ticket_inventory.available is not None and values.ticket_inventory.available < 1:
        raise InvalidRegistrationCommand("ticket inventory is already unavailable")
    for name, version in (
        ("event_meta_version", values.event_meta_version),
        ("ticket_meta_version", values.ticket_meta_version),
        ("event_inventory_version", values.event_inventory_version),
        ("ticket_inventory_version", values.ticket_inventory_version),
    ):
        if not isinstance(version, int) or version < 1:
            raise InvalidRegistrationCommand(f"{name} must be positive")
    if not isinstance(values.now_epoch, int) or values.now_epoch < 0:
        raise InvalidRegistrationCommand("now_epoch must be non-negative")


def _require_text(name: str, value: str, minimum: int, maximum: int) -> None:
    if not isinstance(value, str) or not minimum <= len(value) <= maximum or value.strip() != value:
        raise ValueError(f"{name} must be a trimmed string of length {minimum} to {maximum}")


def _s(value: str) -> dict[str, str]:
    return {"S": value}


def _n(value: int) -> dict[str, str]:
    return {"N": str(value)}


def _bool(value: bool) -> dict[str, bool]:
    return {"BOOL": value}


def _optional_string(name: str, value: str | None) -> dict[str, dict[str, str]]:
    return {} if value is None else {name: _s(value)}


def _optional_number(name: str, value: int | None) -> dict[str, dict[str, str]]:
    return {} if value is None else {name: _n(value)}


def _item_key(key: dict[str, str]) -> dict[str, dict[str, str]]:
    """Convert a logical key into low-level DynamoDB Item attributes."""
    return {name: _s(value) for name, value in key.items()}


def _payment_work_partition(outbox_id: str, now_epoch: int) -> str:
    bucket = now_epoch // 60
    shard = int(hashlib.sha256(outbox_id.encode("utf-8")).hexdigest()[:2], 16) % 16
    return f"WORK#PAYMENT#{bucket}#{shard:02d}"


def _registration_hold_work_partition(job_id: str, hold_expires_at_epoch: int) -> str:
    shard = int(hashlib.sha256(job_id.encode("utf-8")).hexdigest()[:2], 16) % 16
    # Unlike payment-session recovery, hold expiry must also recover holds
    # that outlived a scheduler outage.  The due timestamp remains the GSI sort
    # key, while the shard stays stable until the job is completed and removed.
    return f"WORK#REGISTRATION_HOLD#{shard:02d}"
