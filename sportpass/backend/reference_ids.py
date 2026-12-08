"""Stable, human-friendly references derived from canonical identifiers."""

from __future__ import annotations

import hashlib
import re
from typing import Any


_REFERENCE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


def display_registration_reference(registration_id: str, *stored_values: str | None) -> str:
    """Use only a persisted reference; legacy IDs stay usable until migrated."""

    return next((value for value in stored_values if value), registration_id)


def registration_reference(registration_id: str) -> str:
    """Return a compact display reference without replacing the canonical ID."""

    if not isinstance(registration_id, str) or not registration_id.strip():
        raise ValueError("registration_id must be a non-empty string")
    digest = hashlib.sha256(f"sportpass:registration:{registration_id}".encode("utf-8")).digest()
    value = int.from_bytes(digest[:8], "big")
    encoded: list[str] = []
    for _ in range(8):
        value, remainder = divmod(value, len(_REFERENCE_ALPHABET))
        encoded.append(_REFERENCE_ALPHABET[remainder])
    compact = "".join(reversed(encoded))
    return f"SP-{compact[:4]}-{compact[4:]}"


def resolve_registration_lookup(
    client: Any,
    table_name: str,
    supplied_id_or_reference: str,
) -> tuple[str, dict[str, Any]] | None:
    """Resolve a canonical registration id from either supported identifier."""

    # Importing key builders lazily keeps this utility independent from the
    # persistence package's compatibility exports and avoids an import cycle
    # with notification intents.
    from backend.persistence.keys import registration_lookup_key, registration_reference_key

    supplied_id_or_reference = supplied_id_or_reference.strip()
    lookup = _get(client, table_name, registration_lookup_key(supplied_id_or_reference))
    if lookup is not None:
        return supplied_id_or_reference, lookup
    normalized = supplied_id_or_reference.upper()
    if not re.fullmatch(r"SP-[A-HJKMNPQRSTUVWXYZ23456789]{4}-[A-HJKMNPQRSTUVWXYZ23456789]{4}", normalized):
        return None
    reference = _get(client, table_name, registration_reference_key(normalized))
    if reference is None:
        return None
    registration_id = _optional_text(reference, "registrationId")
    if not registration_id:
        return None
    lookup = _get(client, table_name, registration_lookup_key(registration_id))
    if lookup is None or _optional_text(lookup, "registrationReference") != normalized:
        return None
    return registration_id, lookup


def _get(client: Any, table_name: str, key: dict[str, str]) -> dict[str, Any] | None:
    response = client.get_item(
        TableName=table_name,
        Key={name: {"S": value} for name, value in key.items()},
        ConsistentRead=True,
    )
    item = response.get("Item") if isinstance(response, dict) else None
    return item if isinstance(item, dict) else None


def _optional_text(item: dict[str, Any], name: str) -> str | None:
    value = item.get(name)
    if isinstance(value, dict) and isinstance(value.get("S"), str) and value["S"]:
        return value["S"]
    return None
