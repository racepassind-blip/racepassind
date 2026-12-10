"""Canonical event setup, publication and public projection reads."""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass
from dataclasses import asdict, is_dataclass
from typing import Any, Protocol

from backend.domain.errors import EventConflict, EventUnavailable, IdempotencyConflict, InvalidPricing
from backend.domain.pricing import OrderPricingInput, calculate_order_pricing

from .keys import (
    event_inventory_key,
    event_lookup_key,
    event_meta_key,
    public_event_projection_key,
    ticket_inventory_key,
    ticket_meta_key,
)


class EventDynamoClient(Protocol):
    def get_item(self, **kwargs: Any) -> dict[str, Any]: ...

    def query(self, **kwargs: Any) -> dict[str, Any]: ...

    def transact_write_items(self, **kwargs: Any) -> dict[str, Any]: ...


@dataclass(frozen=True, slots=True)
class EventDraft:
    name: str
    sport: str
    starts_at_epoch: int
    ends_at_epoch: int
    registration_start_epoch: int
    registration_end_epoch: int
    capacity: int
    ticket_name: str
    ticket_price_paise: int
    currency: str = "INR"
    hold_duration_seconds: int = 900
    refund_policy_type: str | None = None
    refund_cutoff_at_epoch: int | None = None
    refund_percentage: int | None = None
    # Presentation metadata used by the V1-compatible organizer/public views.
    # The canonical V2 event fields above remain the source of truth for
    # registration and pricing invariants.
    compatibility: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class EventResult:
    event_id: str
    ticket_id: str
    organization_id: str
    name: str
    status: str
    version: int
    reused_idempotent_result: bool = False


@dataclass(frozen=True, slots=True)
class EventPublicView:
    event_id: str
    organization_id: str
    name: str
    sport: str
    starts_at_epoch: int
    ends_at_epoch: int
    registration_start_epoch: int
    registration_end_epoch: int
    registration_open: bool
    capacity: int
    ticket_id: str
    ticket_name: str
    ticket_price_paise: int
    sportpass_fee_paise: int
    fee_bearer: str
    participant_payable_paise: int
    currency: str
    status: str
    version: int
    confirmed_participants: int = 0
    compatibility: dict[str, Any] | None = None
    operations_storage_version: int = 1


@dataclass(frozen=True, slots=True)
class PublicEventPage:
    events: list[EventPublicView]
    next_key: dict[str, str] | None


def create_event(
    client: EventDynamoClient,
    *,
    core_table_name: str,
    organization_id: str,
    actor_id: str,
    draft: EventDraft,
    sportpass_fee_paise: int,
    fee_bearer: str,
    pricing_policy_id: str,
    pricing_policy_version: int,
    idempotency_key: str,
    now_epoch: int | None = None,
) -> EventResult:
    now = int(time.time()) if now_epoch is None else now_epoch
    organization_id = _identifier(organization_id, "organization_id")
    actor_id = _identifier(actor_id, "actor_id")
    key = _idempotency_key(idempotency_key)
    _validate_draft(draft, now)
    if isinstance(sportpass_fee_paise, bool) or not isinstance(sportpass_fee_paise, int) or sportpass_fee_paise < 0:
        raise EventUnavailable("SportPass fee is invalid")
    if isinstance(pricing_policy_version, bool) or not isinstance(pricing_policy_version, int) or pricing_policy_version < 1:
        raise EventUnavailable("pricing policy version is invalid")
    if not isinstance(fee_bearer, str) or fee_bearer not in {"participant", "organizer"}:
        raise EventUnavailable("fee bearer is invalid")
    if not isinstance(pricing_policy_id, str) or not 1 <= len(pricing_policy_id) <= 80:
        raise EventUnavailable("pricing policy id is invalid")
    try:
        pricing = calculate_order_pricing(
            OrderPricingInput(
                ticket_subtotal_paise=draft.ticket_price_paise,
                sportpass_fee_paise=sportpass_fee_paise,
                fee_bearer=fee_bearer,  # type: ignore[arg-type]
                currency=draft.currency,
                policy_id=pricing_policy_id,
                policy_version=pricing_policy_version,
            )
        )
    except InvalidPricing as error:
        raise EventUnavailable(str(error)) from error

    event_id = _deterministic_id(organization_id, key)
    ticket_id = f"ticket-{event_id}"
    payload_digest = _digest([organization_id, actor_id, draft, sportpass_fee_paise, fee_bearer, pricing_policy_id, pricing_policy_version])
    lookup = _get(client, core_table_name, event_lookup_key(event_id))
    if lookup is not None:
        if _text(lookup, "commandDigest") == payload_digest:
            return EventResult(event_id, ticket_id, organization_id, _text(lookup, "name"), _text(lookup, "status"), _number(lookup, "version"), True)
        raise IdempotencyConflict("idempotency key was reused with a different request")

    meta_key = event_meta_key(organization_id, event_id)
    ticket_key = ticket_meta_key(organization_id, event_id, ticket_id)
    event_inventory = event_inventory_key(organization_id, event_id)
    ticket_inventory = ticket_inventory_key(organization_id, event_id, ticket_id)
    lookup_item = {
        **_key(event_lookup_key(event_id)),
        "entityType": {"S": "EVENT_LOOKUP"},
        "schemaVersion": {"N": "1"},
        "version": {"N": "1"},
        "eventId": {"S": event_id},
        "organizationId": {"S": organization_id},
        "name": {"S": draft.name},
        "status": {"S": "draft"},
        "commandDigest": {"S": payload_digest},
        "createdAtEpoch": {"N": str(now)},
    }
    event_item = {
        **_key(meta_key),
        "entityType": {"S": "EVENT"},
        "schemaVersion": {"N": "1"},
        "version": {"N": "1"},
        "eventId": {"S": event_id},
        "organizationId": {"S": organization_id},
        "name": {"S": draft.name},
        "sport": {"S": draft.sport},
        "status": {"S": "draft"},
        "registrationOpen": {"BOOL": False},
        "startsAtEpoch": {"N": str(draft.starts_at_epoch)},
        "endsAtEpoch": {"N": str(draft.ends_at_epoch)},
        "registrationStartEpoch": {"N": str(draft.registration_start_epoch)},
        "registrationEndEpoch": {"N": str(draft.registration_end_epoch)},
        "capacity": {"N": str(draft.capacity)},
        "ticketId": {"S": ticket_id},
        "sportpassFeePaise": {"N": str(sportpass_fee_paise)},
        "feeBearer": {"S": fee_bearer},
        "pricingPolicyId": {"S": pricing_policy_id},
        "pricingPolicyVersion": {"N": str(pricing_policy_version)},
        "holdDurationSeconds": {"N": str(draft.hold_duration_seconds)},
        "refundPolicyEnabled": {"BOOL": draft.refund_policy_type not in {None, "no_refund"}},
        "refundPolicyType": {"S": draft.refund_policy_type or ""},
        "refundCutoffAtEpoch": {"N": str(draft.refund_cutoff_at_epoch or 0)},
        "refundPercentage": {"N": str(draft.refund_percentage or 0)},
        "platformFeeRefundable": {"BOOL": False},
        "createdBy": {"S": actor_id},
        "createdAtEpoch": {"N": str(now)},
        "updatedAtEpoch": {"N": str(now)},
        # Operational rosters are stored outside compatibilityJson for new
        # events. Older records without this attribute remain readable through
        # the compatibility fallback in the event API.
        "operationsStorageVersion": {"N": "2"},
        "G1PK": {"S": f"ORG#{organization_id}#EVENTS"},
        "G1SK": {"S": f"{draft.starts_at_epoch:013d}#{event_id}"},
    }
    if draft.compatibility:
        # New events use the normalized operation records below. Do not let a
        # caller accidentally seed another growing allocations/start-list
        # document inside event metadata.
        compatibility = dict(draft.compatibility)
        compatibility.pop("allocations", None)
        compatibility.pop("startList", None)
        if compatibility:
            event_item["compatibilityJson"] = {"S": json.dumps(compatibility, ensure_ascii=False, separators=(",", ":"))}
    ticket_item = {
        **_key(ticket_key),
        "entityType": {"S": "TICKET"},
        "schemaVersion": {"N": "1"},
        "version": {"N": "1"},
        "eventId": {"S": event_id},
        "organizationId": {"S": organization_id},
        "ticketId": {"S": ticket_id},
        "name": {"S": draft.ticket_name},
        "status": {"S": "active"},
        "unitPricePaise": {"N": str(draft.ticket_price_paise)},
        "currency": {"S": draft.currency},
        "createdAtEpoch": {"N": str(now)},
        "updatedAtEpoch": {"N": str(now)},
    }
    event_inventory_item = {
        **_key(event_inventory),
        "entityType": {"S": "EVENT_INVENTORY"},
        "schemaVersion": {"N": "1"},
        "version": {"N": "1"},
        "capacity": {"N": str(draft.capacity)},
        "available": {"N": str(draft.capacity)},
        "held": {"N": "0"},
        "confirmed": {"N": "0"},
        "createdAtEpoch": {"N": str(now)},
        "updatedAtEpoch": {"N": str(now)},
    }
    ticket_inventory_item = {
        **_key(ticket_inventory),
        "entityType": {"S": "TICKET_INVENTORY"},
        "schemaVersion": {"N": "1"},
        "version": {"N": "1"},
        "capacity": {"N": str(draft.capacity)},
        "available": {"N": str(draft.capacity)},
        "held": {"N": "0"},
        "confirmed": {"N": "0"},
        "createdAtEpoch": {"N": str(now)},
        "updatedAtEpoch": {"N": str(now)},
    }
    client.transact_write_items(
        TransactItems=[
            _put(core_table_name, lookup_item),
            _put(core_table_name, event_item),
            _put(core_table_name, ticket_item),
            _put(core_table_name, event_inventory_item),
            _put(core_table_name, ticket_inventory_item),
        ],
        ClientRequestToken=_client_request_token(organization_id, key),
    )
    return EventResult(event_id, ticket_id, organization_id, draft.name, "draft", 1)


def list_organization_events(
    client: EventDynamoClient,
    *,
    core_table_name: str,
    organization_id: str,
) -> list[dict[str, Any]]:
    organization_id = _identifier(organization_id, "organization_id")
    response = client.query(
        TableName=core_table_name,
        IndexName="OwnerIndex",
        KeyConditionExpression="#g1pk = :g1pk",
        ExpressionAttributeNames={"#g1pk": "G1PK"},
        ExpressionAttributeValues={":g1pk": {"S": f"ORG#{organization_id}#EVENTS"}},
        ScanIndexForward=True,
        Limit=50,
    )
    items = response.get("Items") if isinstance(response, dict) else None
    if not isinstance(items, list):
        return []
    summaries: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        summary = _event_summary(item, organization_id)
        ticket_id = _optional_text(item, "ticketId")
        ticket = _get(client, core_table_name, ticket_meta_key(organization_id, _text(item, "eventId"), ticket_id)) if ticket_id else None
        inventory = _get(client, core_table_name, event_inventory_key(organization_id, _text(item, "eventId")))
        if ticket is not None and ticket_id is not None:
            summary["ticket"] = {
                "ticketId": ticket_id,
                "name": _text(ticket, "name"),
                "pricePaise": _number(ticket, "unitPricePaise"),
                "currency": _text(ticket, "currency"),
            }
        if inventory is not None:
            summary["inventory"] = {
                "capacity": _number(inventory, "capacity"),
                "held": _number(inventory, "held"),
                "confirmed": _number(inventory, "confirmed"),
            }
        summaries.append(summary)
    return summaries


def publish_event(
    client: EventDynamoClient,
    *,
    core_table_name: str,
    organization_id: str,
    event_id: str,
    now_epoch: int | None = None,
) -> EventResult:
    now = int(time.time()) if now_epoch is None else now_epoch
    organization_id = _identifier(organization_id, "organization_id")
    event_id = _identifier(event_id, "event_id")
    lookup = _get(client, core_table_name, event_lookup_key(event_id))
    meta = _get(client, core_table_name, event_meta_key(organization_id, event_id))
    if lookup is None or meta is None or _text(lookup, "organizationId") != organization_id:
        raise EventUnavailable("event is not available")
    status = _text(meta, "status")
    if status == "published":
        return EventResult(event_id, _text(meta, "ticketId"), organization_id, _text(meta, "name"), status, _number(meta, "version"), True)
    if status != "draft":
        raise EventConflict("event cannot be published from its current state")
    current_version = _number(meta, "version")
    next_version = current_version + 1
    ticket = _get(client, core_table_name, ticket_meta_key(organization_id, event_id, _text(meta, "ticketId")))
    if ticket is None:
        raise EventUnavailable("event ticket is not available")
    public_projection = {
        **_key(public_event_projection_key(event_id)),
        "entityType": {"S": "EVENT_PUBLIC"},
        "schemaVersion": {"N": "1"},
        "version": {"N": str(next_version)},
        "eventId": {"S": event_id},
        "organizationId": {"S": organization_id},
        "name": {"S": _text(meta, "name")},
        "sport": {"S": _text(meta, "sport")},
        "status": {"S": "published"},
        "registrationOpen": {"BOOL": True},
        "startsAtEpoch": {"N": str(_number(meta, "startsAtEpoch"))},
        "endsAtEpoch": {"N": str(_number(meta, "endsAtEpoch"))},
        "registrationStartEpoch": {"N": str(_number(meta, "registrationStartEpoch"))},
        "registrationEndEpoch": {"N": str(_number(meta, "registrationEndEpoch"))},
        "capacity": {"N": str(_number(meta, "capacity"))},
        "ticketId": {"S": _text(meta, "ticketId")},
        "ticketName": {"S": _text(ticket, "name")},
        "ticketPricePaise": {"N": str(_number(ticket, "unitPricePaise"))},
        "currency": {"S": _text(ticket, "currency")},
        "sportpassFeePaise": {"N": str(_number(meta, "sportpassFeePaise"))},
        "feeBearer": {"S": _text(meta, "feeBearer")},
        "pricingPolicyId": {"S": _text(meta, "pricingPolicyId")},
        "pricingPolicyVersion": {"N": str(_number(meta, "pricingPolicyVersion"))},
        "G2PK": {"S": "PUBLIC#EVENTS"},
        "G2SK": {"S": f"{_number(meta, 'startsAtEpoch'):013d}#{event_id}"},
    }
    if "operationsStorageVersion" in meta:
        public_projection["operationsStorageVersion"] = meta["operationsStorageVersion"]
    if "compatibilityJson" in meta:
        public_projection["compatibilityJson"] = meta["compatibilityJson"]
    client.transact_write_items(
        TransactItems=[
            {
                "Update": {
                    "TableName": core_table_name,
                    "Key": _key(event_meta_key(organization_id, event_id)),
                    "UpdateExpression": "SET #status = :published, registrationOpen = :open, #version = :next, updatedAtEpoch = :now",
                    "ConditionExpression": "#status = :draft AND #version = :current",
                    "ExpressionAttributeNames": {"#status": "status", "#version": "version"},
                    "ExpressionAttributeValues": {
                        ":published": {"S": "published"},
                        ":open": {"BOOL": True},
                        ":draft": {"S": "draft"},
                        ":current": {"N": str(current_version)},
                        ":next": {"N": str(next_version)},
                        ":now": {"N": str(now)},
                    },
                }
            },
            {
                "Update": {
                    "TableName": core_table_name,
                    "Key": _key(event_lookup_key(event_id)),
                    "UpdateExpression": "SET #status = :published, #version = :next",
                    "ConditionExpression": "#status = :draft AND #version = :current",
                    "ExpressionAttributeNames": {"#status": "status", "#version": "version"},
                    "ExpressionAttributeValues": {
                        ":published": {"S": "published"},
                        ":draft": {"S": "draft"},
                        ":current": {"N": str(current_version)},
                        ":next": {"N": str(next_version)},
                    },
                }
            },
            {
                "Put": {
                    "TableName": core_table_name,
                    "Item": public_projection,
                    "ConditionExpression": "attribute_not_exists(PK)",
                }
            },
        ],
        ClientRequestToken=_client_request_token(organization_id, f"publish-{event_id}-{current_version}"),
    )
    return EventResult(event_id, _text(meta, "ticketId"), organization_id, _text(meta, "name"), "published", next_version)


def get_public_event(client: EventDynamoClient, *, core_table_name: str, event_id: str) -> EventPublicView:
    event_id = _identifier(event_id, "event_id")
    lookup = _get(client, core_table_name, event_lookup_key(event_id))
    if lookup is None or _text(lookup, "status") != "published":
        raise EventUnavailable("event is not available")
    organization_id = _text(lookup, "organizationId")
    meta = _get(client, core_table_name, event_meta_key(organization_id, event_id))
    if meta is None or _text(meta, "status") != "published":
        raise EventUnavailable("event is not available")
    ticket_id = _text(meta, "ticketId")
    ticket = _get(client, core_table_name, ticket_meta_key(organization_id, event_id, ticket_id))
    if ticket is None:
        raise EventUnavailable("event ticket is not available")
    inventory = _get(client, core_table_name, event_inventory_key(organization_id, event_id))
    return _public_view_from_meta(meta, ticket, confirmed_participants=_number(inventory, "confirmed") if inventory else 0)


def list_public_events(
    client: EventDynamoClient,
    *,
    core_table_name: str,
    limit: int = 24,
    start_key: dict[str, str] | None = None,
    now_epoch: int | None = None,
) -> PublicEventPage:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 48:
        raise ValueError("public event limit is invalid")
    now = int(time.time()) if now_epoch is None else now_epoch
    query: dict[str, Any] = {
        "TableName": core_table_name,
        "IndexName": "EventIndex",
        "KeyConditionExpression": "#g2pk = :g2pk AND #g2sk >= :g2sk",
        "ExpressionAttributeNames": {"#g2pk": "G2PK", "#g2sk": "G2SK"},
        "ExpressionAttributeValues": {
            ":g2pk": {"S": "PUBLIC#EVENTS"},
            ":g2sk": {"S": f"{now:013d}"},
        },
        "ScanIndexForward": True,
        "Limit": limit,
    }
    if start_key is not None:
        query["ExclusiveStartKey"] = _key(start_key)
    response = client.query(**query)
    items = response.get("Items") if isinstance(response, dict) else None
    events = []
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict) and _text(item, "status") == "published":
            inventory = _get(client, core_table_name, event_inventory_key(_text(item, "organizationId"), _text(item, "eventId")))
            events.append(_public_view_from_projection(item, confirmed_participants=_number(inventory, "confirmed") if inventory else 0))
    return PublicEventPage(events=events, next_key=_plain_key(response.get("LastEvaluatedKey")) if isinstance(response, dict) else None)


def _public_view_from_meta(
    meta: dict[str, Any],
    ticket: dict[str, Any],
    *,
    confirmed_participants: int = 0,
) -> EventPublicView:
    price = _number(ticket, "unitPricePaise")
    fee = _number(meta, "sportpassFeePaise")
    bearer = _text(meta, "feeBearer")
    pricing = calculate_order_pricing(
        OrderPricingInput(
            ticket_subtotal_paise=price,
            sportpass_fee_paise=fee,
            fee_bearer=bearer,  # type: ignore[arg-type]
            currency=_text(ticket, "currency"),
            policy_id=_text(meta, "pricingPolicyId"),
            policy_version=_number(meta, "pricingPolicyVersion"),
        )
    )
    return EventPublicView(
        event_id=_text(meta, "eventId"),
        organization_id=_text(meta, "organizationId"),
        name=_text(meta, "name"),
        sport=_text(meta, "sport"),
        starts_at_epoch=_number(meta, "startsAtEpoch"),
        ends_at_epoch=_number(meta, "endsAtEpoch"),
        registration_start_epoch=_number(meta, "registrationStartEpoch"),
        registration_end_epoch=_number(meta, "registrationEndEpoch"),
        registration_open=_bool(meta, "registrationOpen"),
        capacity=_number(meta, "capacity"),
        ticket_id=_text(meta, "ticketId"),
        ticket_name=_text(ticket, "name"),
        ticket_price_paise=price,
        sportpass_fee_paise=fee,
        fee_bearer=bearer,
        participant_payable_paise=pricing.participant_payable_paise,
        currency=_text(ticket, "currency"),
        status=_text(meta, "status"),
        version=_number(meta, "version"),
        confirmed_participants=confirmed_participants,
        compatibility=_json_object(meta, "compatibilityJson"),
        operations_storage_version=_number(meta, "operationsStorageVersion", 1),
    )


def _public_view_from_projection(item: dict[str, Any], *, confirmed_participants: int = 0) -> EventPublicView:
    price = _number(item, "ticketPricePaise")
    fee = _number(item, "sportpassFeePaise")
    bearer = _text(item, "feeBearer")
    currency = _text(item, "currency")
    pricing = calculate_order_pricing(
        OrderPricingInput(
            ticket_subtotal_paise=price,
            sportpass_fee_paise=fee,
            fee_bearer=bearer,  # type: ignore[arg-type]
            currency=currency,
            policy_id=_text(item, "pricingPolicyId"),
            policy_version=_number(item, "pricingPolicyVersion"),
        )
    )
    return EventPublicView(
        event_id=_text(item, "eventId"),
        organization_id=_text(item, "organizationId"),
        name=_text(item, "name"),
        sport=_text(item, "sport"),
        starts_at_epoch=_number(item, "startsAtEpoch"),
        ends_at_epoch=_number(item, "endsAtEpoch"),
        registration_start_epoch=_number(item, "registrationStartEpoch"),
        registration_end_epoch=_number(item, "registrationEndEpoch"),
        registration_open=_bool(item, "registrationOpen"),
        capacity=_number(item, "capacity"),
        ticket_id=_text(item, "ticketId"),
        ticket_name=_text(item, "ticketName"),
        ticket_price_paise=price,
        sportpass_fee_paise=fee,
        fee_bearer=bearer,
        participant_payable_paise=pricing.participant_payable_paise,
        currency=currency,
        status=_text(item, "status"),
        version=_number(item, "version"),
        confirmed_participants=confirmed_participants,
        compatibility=_json_object(item, "compatibilityJson"),
        operations_storage_version=_number(item, "operationsStorageVersion", 1),
    )


def _validate_draft(draft: EventDraft, now_epoch: int) -> None:
    if not isinstance(draft.name, str) or not 2 <= len(draft.name.strip()) <= 160:
        raise EventUnavailable("event name is invalid")
    if not isinstance(draft.ticket_name, str) or not 2 <= len(draft.ticket_name.strip()) <= 120:
        raise EventUnavailable("ticket name is invalid")
    if not isinstance(draft.sport, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,39}", draft.sport):
        raise EventUnavailable("sport is invalid")
    if not isinstance(draft.currency, str) or draft.currency != "INR":
        raise EventUnavailable("only INR events are supported")
    integer_fields = (
        "starts_at_epoch", "ends_at_epoch", "registration_start_epoch",
        "registration_end_epoch", "capacity", "ticket_price_paise", "hold_duration_seconds",
    )
    for field_name in integer_fields:
        value = getattr(draft, field_name)
        if isinstance(value, bool) or not isinstance(value, int):
            raise EventUnavailable(f"{field_name} is invalid")
    if draft.starts_at_epoch <= now_epoch or draft.ends_at_epoch <= draft.starts_at_epoch:
        raise EventUnavailable("event dates are invalid")
    if not draft.registration_start_epoch < draft.registration_end_epoch <= draft.starts_at_epoch:
        raise EventUnavailable("registration dates are invalid")
    if not 1 <= draft.capacity <= 1_000_000:
        raise EventUnavailable("capacity is invalid")
    if not 0 <= draft.ticket_price_paise <= 1_000_000_000:
        raise EventUnavailable("ticket price is invalid")
    if not 60 <= draft.hold_duration_seconds <= 86_400:
        raise EventUnavailable("hold duration is invalid")
    if draft.refund_policy_type is not None and draft.refund_policy_type not in {"full_refund", "partial_refund", "no_refund", "organizer_approval"}:
        raise EventUnavailable("refund policy is invalid")
    if draft.refund_policy_type in {"full_refund", "partial_refund", "organizer_approval"} and draft.refund_cutoff_at_epoch is None:
        raise EventUnavailable("refund cutoff is required")
    if draft.refund_cutoff_at_epoch is not None and (
        isinstance(draft.refund_cutoff_at_epoch, bool)
        or not isinstance(draft.refund_cutoff_at_epoch, int)
        or draft.refund_cutoff_at_epoch < 1
    ):
        raise EventUnavailable("refund cutoff is invalid")
    if draft.refund_policy_type == "partial_refund" and draft.refund_percentage is None:
        raise EventUnavailable("refund percentage is required")
    if draft.refund_policy_type in {"full_refund", "no_refund", "organizer_approval", None} and draft.refund_percentage is not None:
        raise EventUnavailable("refund percentage is not valid for this policy")
    if draft.refund_percentage is not None and not 1 <= draft.refund_percentage <= 100:
        raise EventUnavailable("refund percentage is invalid")


def _event_summary(item: dict[str, Any], organization_id: str | None = None) -> dict[str, Any]:
    summary = {
        "eventId": _text(item, "eventId"),
        "organizationId": _optional_text(item, "organizationId") or organization_id or "",
        "name": _text(item, "name"),
        "sport": _text(item, "sport"),
        "status": _text(item, "status"),
        "startsAtEpoch": _number(item, "startsAtEpoch"),
        "endsAtEpoch": _number(item, "endsAtEpoch"),
        "version": _number(item, "version"),
    }
    compatibility = _json_object(item, "compatibilityJson")
    if compatibility:
        summary["compatibility"] = compatibility
    for name in ("registrationOpen", "registrationStartEpoch", "registrationEndEpoch", "capacity", "ticketId"):
        if name in item:
            summary[name] = _plain_value(item[name])
    return summary


def _json_object(item: dict[str, Any], name: str) -> dict[str, Any] | None:
    raw = item.get(name)
    if not isinstance(raw, dict) or not isinstance(raw.get("S"), str):
        return None
    try:
        value = json.loads(raw["S"])
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def _plain_value(value: Any) -> Any:
    if not isinstance(value, dict):
        return None
    if "S" in value:
        return value["S"]
    if "N" in value:
        try:
            return int(value["N"])
        except (TypeError, ValueError):
            return None
    if "BOOL" in value:
        return value["BOOL"]
    return None


def _get(client: EventDynamoClient, table_name: str, key: dict[str, str]) -> dict[str, Any] | None:
    response = client.get_item(TableName=table_name, Key=_key(key), ConsistentRead=True)
    item = response.get("Item") if isinstance(response, dict) else None
    return item if isinstance(item, dict) else None


def _put(table_name: str, item: dict[str, Any]) -> dict[str, Any]:
    return {"Put": {"TableName": table_name, "Item": item, "ConditionExpression": "attribute_not_exists(PK)"}}


def _key(key: dict[str, str]) -> dict[str, dict[str, str]]:
    return {name: {"S": value} for name, value in key.items()}


def _plain_key(value: Any) -> dict[str, str] | None:
    if not isinstance(value, dict):
        return None
    result: dict[str, str] = {}
    for name, attribute in value.items():
        if not isinstance(name, str) or not isinstance(attribute, dict) or not isinstance(attribute.get("S"), str):
            return None
        result[name] = attribute["S"]
    return result or None


def _text(item: dict[str, Any], name: str) -> str:
    value = item.get(name)
    if not isinstance(value, dict) or not isinstance(value.get("S"), str) or not value["S"]:
        raise EventUnavailable(f"record is missing {name}")
    return value["S"]


def _optional_text(item: dict[str, Any], name: str) -> str | None:
    value = item.get(name)
    if isinstance(value, dict) and isinstance(value.get("S"), str) and value["S"]:
        return value["S"]
    return None


def _number(item: dict[str, Any], name: str, default: int | None = None) -> int:
    value = item.get(name)
    if not isinstance(value, dict) or not isinstance(value.get("N"), str):
        if default is not None:
            return default
        raise EventUnavailable(f"record is missing {name}")
    try:
        return int(value["N"])
    except ValueError as error:
        if default is not None:
            return default
        raise EventUnavailable(f"record has invalid {name}") from error


def _bool(item: dict[str, Any], name: str) -> bool:
    value = item.get(name)
    if not isinstance(value, dict) or not isinstance(value.get("BOOL"), bool):
        raise EventUnavailable(f"record is missing {name}")
    return value["BOOL"]


def _identifier(value: str, field: str) -> str:
    if not isinstance(value, str) or value.strip() != value or not re.fullmatch(r"[A-Za-z0-9._:-]{1,160}", value):
        raise EventUnavailable(f"{field} is invalid")
    return value


def _idempotency_key(value: str) -> str:
    if not isinstance(value, str) or value.strip() != value or not 16 <= len(value) <= 128:
        raise EventUnavailable("idempotency key is invalid")
    return value


def _digest(values: list[Any]) -> str:
    canonical = json.dumps(
        [asdict(value) if is_dataclass(value) else value for value in values],
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _deterministic_id(organization_id: str, idempotency_key: str) -> str:
    return hashlib.sha256(f"{organization_id}\x00{idempotency_key}".encode("utf-8")).hexdigest()[:32]


def _client_request_token(organization_id: str, key: str) -> str:
    return hashlib.sha256(f"{organization_id}\x00{key}".encode("utf-8")).hexdigest()[:36]
