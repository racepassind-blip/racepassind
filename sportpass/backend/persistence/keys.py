"""Server-owned DynamoDB key builders.

Callers provide identifiers only after authorization. No browser value is ever
accepted as an organization key or a DynamoDB expression fragment.
"""

from __future__ import annotations

import hashlib
import re


def event_lookup_key(event_id: str) -> dict[str, str]:
    return {"PK": f"UNIQUE#EVENT#{_identifier(event_id)}", "SK": "OWNER"}


def event_deletion_state_key(event_id: str) -> dict[str, str]:
    """Return the durable, non-event-partition deletion workflow marker."""

    return {"PK": f"EVENT_DELETE#{_identifier(event_id)}", "SK": "STATE"}


def public_event_projection_key(event_id: str) -> dict[str, str]:
    return {"PK": f"PUBLIC#EVENT#{_identifier(event_id)}", "SK": "META"}


def user_profile_key(user_id: str) -> dict[str, str]:
    return {"PK": f"USER#{_identifier(user_id)}", "SK": "PROFILE"}


def user_membership_key(user_id: str, organization_id: str) -> dict[str, str]:
    return {
        "PK": f"USER#{_identifier(user_id)}",
        "SK": f"MEMBER#{_identifier(organization_id)}",
    }


def organization_profile_key(organization_id: str) -> dict[str, str]:
    return {"PK": f"ORG#{_identifier(organization_id)}", "SK": "PROFILE"}


def organization_member_key(organization_id: str, user_id: str) -> dict[str, str]:
    return {
        "PK": f"ORG#{_identifier(organization_id)}",
        "SK": f"MEMBER#{_identifier(user_id)}",
    }


def organization_slug_key(slug: str) -> dict[str, str]:
    return {"PK": f"UNIQUE#ORG_SLUG#{_identifier(slug)}", "SK": "OWNER"}


def event_meta_key(org_id: str, event_id: str) -> dict[str, str]:
    return _event_key(org_id, event_id, "META")


def event_inventory_key(org_id: str, event_id: str) -> dict[str, str]:
    return _event_key(org_id, event_id, "INVENTORY#EVENT")


def ticket_meta_key(org_id: str, event_id: str, ticket_id: str) -> dict[str, str]:
    return _event_key(org_id, event_id, f"TICKET#{_identifier(ticket_id)}")


def ticket_inventory_key(org_id: str, event_id: str, ticket_id: str) -> dict[str, str]:
    return _event_key(org_id, event_id, f"INVENTORY#TICKET#{_identifier(ticket_id)}")


def event_checkpoint_key(org_id: str, event_id: str, checkpoint_id: str) -> dict[str, str]:
    """Return the canonical event-scoped checkpoint record key."""

    return _event_key(org_id, event_id, f"CHECKPOINT#{_identifier(checkpoint_id)}")


def event_operations_key(org_id: str, event_id: str, suffix: str) -> dict[str, str]:
    """Return an event-owned key for bounded operational snapshots."""

    if not isinstance(suffix, str) or not re.fullmatch(r"[A-Z0-9_#-]{1,120}", suffix):
        raise ValueError("operation key suffix is invalid")
    return _event_key(org_id, event_id, f"OPERATIONS#{suffix}")


def event_operations_state_key(org_id: str, event_id: str, kind: str) -> dict[str, str]:
    normalized = _identifier(kind).upper()
    if normalized not in {"ALLOCATIONS", "START_LIST"}:
        raise ValueError("operation state kind is invalid")
    return event_operations_key(org_id, event_id, f"{normalized}#STATE")


def event_operations_history_key(org_id: str, event_id: str, kind: str) -> dict[str, str]:
    normalized = _identifier(kind).upper()
    if normalized not in {"ALLOCATIONS", "START_LIST"}:
        raise ValueError("operation history kind is invalid")
    return event_operations_key(org_id, event_id, f"{normalized}#HISTORY")


def registration_meta_key(org_id: str, registration_id: str) -> dict[str, str]:
    identifier = _identifier(registration_id)
    return {"PK": f"ORG#{_identifier(org_id)}#REG#{identifier}", "SK": "META"}


def registration_lookup_key(registration_id: str) -> dict[str, str]:
    return {"PK": f"UNIQUE#REGISTRATION#{_identifier(registration_id)}", "SK": "OWNER"}


def registration_reference_key(reference: str) -> dict[str, str]:
    return {"PK": f"UNIQUE#REGISTRATION_REFERENCE#{_identifier(reference)}", "SK": "OWNER"}


def issued_ticket_key(org_id: str, registration_id: str) -> dict[str, str]:
    return {"PK": registration_meta_key(org_id, registration_id)["PK"], "SK": "TICKET#META"}


def ticket_lookup_key(ticket_id: str) -> dict[str, str]:
    return {"PK": f"UNIQUE#TICKET#{_identifier(ticket_id)}", "SK": "OWNER"}


def checkin_key(org_id: str, registration_id: str, checkpoint_id: str = "START") -> dict[str, str]:
    """Return the unique event-day admission record for a registration/checkpoint."""

    return {
        "PK": registration_meta_key(org_id, registration_id)["PK"],
        "SK": f"CHECKIN#{_identifier(checkpoint_id)}",
    }


def order_meta_key(org_id: str, order_id: str) -> dict[str, str]:
    return {"PK": f"ORG#{_identifier(org_id)}#ORDER#{_identifier(order_id)}", "SK": "META"}


def refund_meta_key(org_id: str, order_id: str, refund_id: str) -> dict[str, str]:
    return {
        "PK": f"ORG#{_identifier(org_id)}#ORDER#{_identifier(order_id)}",
        "SK": f"REFUND#{_identifier(refund_id)}",
    }


def payment_event_key(org_id: str, event_id: str) -> dict[str, str]:
    digest = hashlib.sha256(f"{_identifier(org_id)}\x00{event_id}".encode("utf-8")).hexdigest()
    return {"PK": f"ORG#{_identifier(org_id)}#PAYMENT_EVENT#{digest}", "SK": "META"}


def command_key(org_id: str, caller_id: str, idempotency_key: str) -> tuple[dict[str, str], str]:
    """Return the durable idempotency key and a non-secret lookup hash."""

    caller = _identifier(caller_id)
    digest = hashlib.sha256(f"{caller}\x00{idempotency_key}".encode("utf-8")).hexdigest()
    return (
        {"PK": f"ORG#{_identifier(org_id)}#COMMAND#{digest}", "SK": "META"},
        digest,
    )


def _event_key(org_id: str, event_id: str, suffix: str) -> dict[str, str]:
    return {
        "PK": f"ORG#{_identifier(org_id)}#EVENT#{_identifier(event_id)}",
        "SK": suffix,
    }


def _identifier(value: str) -> str:
    if (
        not isinstance(value, str)
        or not re.fullmatch(r"[A-Za-z0-9._:-]{1,160}", value)
        or value.strip() != value
    ):
        raise ValueError("identifier must be a trimmed string of at most 160 characters")
    return value
