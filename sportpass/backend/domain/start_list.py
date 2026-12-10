"""Pure start-list ordering and validation rules.

Start-list order is deliberately separate from bib/number allocation.  The
same registration can keep its stable bib while moving between groups or
positions in a draft start list.
"""

from __future__ import annotations

from functools import cmp_to_key
from typing import Any


START_LIST_FIELDS = {
    "category",
    "gender",
    "age",
    "registration_date",
    "bib",
    "name",
}
START_LIST_DIRECTIONS = {"asc", "desc"}


def normalize_sort_rules(raw_rules: Any) -> list[dict[str, str]]:
    """Return a bounded, allow-listed rule list with deterministic defaults."""

    if raw_rules is None or not isinstance(raw_rules, list):
        return [
            {"field": "category", "direction": "asc"},
            {"field": "registration_date", "direction": "asc"},
            {"field": "name", "direction": "asc"},
        ]
    if not raw_rules:
        # An explicit empty list means the organizer wants to keep the manual
        # order rather than regenerate it with the default rules.
        return []
    rules: list[dict[str, str]] = []
    seen: set[str] = set()
    for raw in raw_rules[:6]:
        if not isinstance(raw, dict):
            continue
        field = raw.get("field")
        direction = raw.get("direction", "asc")
        if field not in START_LIST_FIELDS or direction not in START_LIST_DIRECTIONS or field in seen:
            continue
        rules.append({"field": field, "direction": direction})
        seen.add(field)
    return rules or normalize_sort_rules(None)


def _category(row: dict[str, Any]) -> str:
    return str(row.get("categoryName") or row.get("category_name") or "General admission")


def _name(row: dict[str, Any]) -> str:
    return str(row.get("participantName") or row.get("participant_name") or "Participant")


def _value(row: dict[str, Any], allocation: dict[str, Any], field: str) -> Any:
    if field == "category":
        return _category(row).casefold()
    if field == "gender":
        return str(row.get("gender") or "Not specified").casefold()
    if field == "age":
        age = row.get("age")
        return age if isinstance(age, int) and not isinstance(age, bool) else None
    if field == "registration_date":
        return str(row.get("createdAt") or row.get("created_at") or "")
    if field == "bib":
        number = allocation.get("allocationNumber") if isinstance(allocation, dict) else None
        return number if isinstance(number, int) else None
    return _name(row).casefold()


def sort_start_list_rows(
    rows: list[dict[str, Any]],
    allocations: dict[str, dict[str, Any]],
    rules: list[dict[str, str]] | None = None,
) -> list[dict[str, Any]]:
    """Sort registrations by a stable, organizer-selected rule stack.

    Missing values always sort after populated values so an unknown age, bib,
    or gender never hides a participant at the beginning of a start group.
    """

    normalized = normalize_sort_rules(rules)

    def compare(left: dict[str, Any], right: dict[str, Any]) -> int:
        left_allocation = allocations.get(str(left.get("registrationId") or left.get("id")), {})
        right_allocation = allocations.get(str(right.get("registrationId") or right.get("id")), {})
        for rule in normalized:
            left_value = _value(left, left_allocation, rule["field"])
            right_value = _value(right, right_allocation, rule["field"])
            left_missing = left_value is None or left_value == ""
            right_missing = right_value is None or right_value == ""
            if left_missing != right_missing:
                return 1 if left_missing else -1
            if left_missing:
                continue
            if left_value == right_value:
                continue
            result = -1 if left_value < right_value else 1
            if rule["direction"] == "desc":
                result *= -1
            return result
        left_id = str(left.get("registrationId") or left.get("id") or "")
        right_id = str(right.get("registrationId") or right.get("id") or "")
        return -1 if left_id < right_id else 1 if left_id > right_id else 0

    return sorted(rows, key=cmp_to_key(compare))


def category_group_id(row: dict[str, Any]) -> str:
    category_id = row.get("categoryId") or row.get("category_id") or "general"
    return f"category:{category_id}"


def build_start_list_draft(
    rows: list[dict[str, Any]],
    allocations: dict[str, dict[str, Any]],
    rules: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Build the default category-grouped start-list draft."""

    active_rows = [
        row for row in rows
        if allocations.get(str(row.get("registrationId")), {}).get("status") != "withdrawn"
    ]
    normalized_rules = normalize_sort_rules(rules)
    sorted_rows = sort_start_list_rows(active_rows, allocations, normalized_rules)
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in sorted_rows:
        grouped.setdefault(category_group_id(row), []).append(row)
    category_rule = next((rule for rule in normalized_rules if rule["field"] == "category"), None)
    group_ids = sorted(
        grouped,
        key=lambda group_id: _category(grouped[group_id][0]).casefold(),
        reverse=bool(category_rule and category_rule["direction"] == "desc"),
    )
    groups = [
        {
            "id": group_id,
            "label": _category(grouped[group_id][0]),
            "categoryId": grouped[group_id][0].get("categoryId"),
            "position": index + 1,
        }
        for index, group_id in enumerate(group_ids)
    ]
    entries: list[dict[str, Any]] = []
    for group_id in group_ids:
        for position, row in enumerate(grouped[group_id], start=1):
            entries.append({
                "registrationId": row.get("registrationId") or row.get("id"),
                "groupId": group_id,
                "position": position,
            })
    return {"sortRules": normalized_rules, "groups": groups, "entries": entries}


def validate_start_list_entries(
    rows: list[dict[str, Any]],
    allocations: dict[str, dict[str, Any]],
    entries: list[dict[str, Any]],
) -> list[str]:
    """Return user-facing validation errors for a draft or publication."""

    active_ids = {
        str(row.get("registrationId"))
        for row in rows
        if allocations.get(str(row.get("registrationId")), {}).get("status") != "withdrawn"
    }
    rows_by_id = {
        str(row.get("registrationId")): row
        for row in rows
        if isinstance(row.get("registrationId"), str)
    }
    seen: set[str] = set()
    groups: dict[str, set[int]] = {}
    errors: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            errors.append("each start-list entry must be an object")
            continue
        registration_id = entry.get("registrationId", entry.get("registration_id"))
        if not isinstance(registration_id, str) or registration_id not in active_ids:
            errors.append(f"registration {registration_id or 'unknown'} is not active")
            continue
        if registration_id in seen:
            errors.append(f"registration {registration_id} appears more than once")
        seen.add(registration_id)
        group_id = entry.get("groupId", entry.get("group_id"))
        position = entry.get("position")
        if not isinstance(group_id, str) or not group_id:
            errors.append(f"registration {registration_id} is missing a group")
        elif group_id != category_group_id(rows_by_id[registration_id]):
            errors.append(f"registration {registration_id} is in the wrong category group")
        if isinstance(position, bool) or not isinstance(position, int) or position < 1:
            errors.append(f"registration {registration_id} has an invalid position")
        elif isinstance(group_id, str):
            positions = groups.setdefault(group_id, set())
            if position in positions:
                errors.append(f"group {group_id} has duplicate position {position}")
            positions.add(position)
    missing = active_ids - seen
    if missing:
        errors.append(f"{len(missing)} active participant(s) are missing from the start list")
    return errors
