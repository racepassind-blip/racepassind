"""Pure allocation rules used by the organizer bib-management workflow.

The API adapter owns authorization and persistence.  These functions deliberately
operate on plain dictionaries so they can be tested without DynamoDB and reused by
future import/onsite allocation adapters.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Iterable

ALLOCATION_RULES = {
    "registration_date",
    "name",
    "age",
    "gender",
    "sequential",
}


def allocation_change_error(
    *,
    check_in_status: str | None = None,
    registration_status: str | None = None,
    current_number: int | None,
    requested_status: str | None = None,
    new_number: int | None = None,
) -> str | None:
    """Return a stable safety error for an allocation mutation, if any."""

    # Check-in is stored independently from the registration/payment status.
    # Keep ``registration_status`` as a compatibility alias for older callers,
    # but never infer check-in from the registration lifecycle state.
    effective_check_in_status = check_in_status if check_in_status is not None else registration_status
    if effective_check_in_status not in {"checked_in", "completed"}:
        return None
    if requested_status in {"withdrawn", "unassigned"}:
        return "checked-in or completed registrations cannot be withdrawn or cleared"
    if new_number is not None and current_number != new_number:
        return "checked-in or completed registrations cannot be renumbered"
    return None


def _saved_number(saved: Any) -> int | None:
    if not isinstance(saved, dict):
        return None
    number = saved.get("allocationNumber")
    return number if isinstance(number, int) and not isinstance(number, bool) else None


def _saved_status(saved: Any) -> str:
    if not isinstance(saved, dict):
        return "unassigned"
    status = saved.get("status")
    return status if isinstance(status, str) else "unassigned"


def _saved_retired_number(saved: Any) -> int | None:
    if not isinstance(saved, dict):
        return None
    number = saved.get("retiredNumber")
    return number if isinstance(number, int) and not isinstance(number, bool) else None


def _row_id(row: dict[str, Any]) -> str | None:
    value = row.get("id") or row.get("registrationId")
    return value if isinstance(value, str) and value else None


def _sort_key(row: dict[str, Any], rule: str) -> tuple[Any, ...]:
    registration_id = _row_id(row) or ""
    name = str(row.get("participant_name") or row.get("participantName") or "").casefold()
    created_at = str(row.get("created_at") or row.get("createdAt") or "")
    if rule in {"name", "sequential"}:
        return (name, created_at, registration_id) if rule == "name" else (created_at, registration_id)
    if rule == "age":
        age = row.get("age")
        return (age is None, age if isinstance(age, int) and not isinstance(age, bool) else 10**9, name, registration_id)
    if rule == "gender":
        return (str(row.get("gender") or "").casefold(), name, created_at, registration_id)
    return (created_at, registration_id)


def build_auto_assignments(
    rows: Iterable[dict[str, Any]],
    saved_items: dict[str, dict[str, Any]],
    *,
    start_number: int,
    end_number: int,
    rule: str = "registration_date",
    category_name: str | None = None,
    registration_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Build safe assignments for unassigned registrations only.

    Existing draft/published numbers are always preserved.  The returned
    assignments contain no persistence side effects, making the function safe to
    preview and straightforward to unit test.
    """

    if start_number < 1 or end_number < start_number:
        raise ValueError("number range is invalid")
    if rule not in ALLOCATION_RULES:
        raise ValueError("unsupported allocation rule")

    row_list = [row for row in rows if isinstance(row, dict)]
    used_numbers = {
        number
        for saved in saved_items.values()
        for number in ([_saved_number(saved)] if _saved_status(saved) in {"draft", "published"} else []) + [_saved_retired_number(saved)]
        if number is not None
    }
    candidates: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for row in row_list:
        registration_id = _row_id(row)
        if not registration_id:
            continue
        if registration_ids is not None and registration_id not in registration_ids:
            continue
        if category_name and (row.get("category_name") or row.get("categoryName")) != category_name:
            continue
        saved = saved_items.get(registration_id, {})
        status = _saved_status(saved)
        if status == "withdrawn":
            skipped.append({"registration_id": registration_id, "reason": "withdrawn"})
            continue
        if _saved_number(saved) is not None:
            skipped.append({"registration_id": registration_id, "reason": "already_assigned"})
            continue
        row_status = row.get("status")
        if row_status not in {"confirmed", "checked_in"}:
            skipped.append({"registration_id": registration_id, "reason": "registration_not_confirmed"})
            continue
        candidates.append(row)

    candidates.sort(key=lambda row: _sort_key(row, rule))
    available_numbers = [number for number in range(start_number, end_number + 1) if number not in used_numbers]
    assignments: list[dict[str, Any]] = []
    for index, row in enumerate(candidates):
        registration_id = _row_id(row)
        if registration_id is None:
            continue
        if index >= len(available_numbers):
            skipped.append({
                "registration_id": registration_id,
                "participant_name": row.get("participant_name") or row.get("participantName"),
                "reason": "range_exhausted",
            })
            continue
        assignments.append({"registration_id": registration_id, "allocation_number": available_numbers[index]})

    return {
        "assignments": assignments,
        "skipped": skipped,
        "rule": rule,
        "start_number": start_number,
        "end_number": end_number,
        "category_name": category_name,
        "registration_ids": sorted(registration_ids) if registration_ids is not None else None,
        "preserved_existing": True,
    }


def allocation_reconciliation(
    rows: Iterable[dict[str, Any]],
    saved_items: dict[str, dict[str, Any]],
    *,
    plan: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return operator-facing allocation counts and actionable conflicts."""

    counts = {
        "total": 0,
        "assigned": 0,
        "unassigned": 0,
        "draft": 0,
        "published": 0,
        "withdrawn": 0,
        "duplicate_numbers": 0,
        "out_of_range": 0,
    }
    issues: list[dict[str, Any]] = []
    number_owners: defaultdict[int, list[str]] = defaultdict(list)
    range_start = plan.get("startNumber") if isinstance(plan, dict) else None
    range_end = plan.get("endNumber") if isinstance(plan, dict) else None
    plan_category = plan.get("categoryName") if isinstance(plan, dict) and isinstance(plan.get("categoryName"), str) else None
    has_range = isinstance(range_start, int) and isinstance(range_end, int) and range_start >= 1 and range_end >= range_start

    for row in rows:
        if not isinstance(row, dict):
            continue
        registration_id = _row_id(row)
        if not registration_id:
            continue
        counts["total"] += 1
        saved = saved_items.get(registration_id, {})
        status = _saved_status(saved)
        number = _saved_number(saved) if status in {"draft", "published"} else None
        if status == "withdrawn":
            counts["withdrawn"] += 1
            continue
        if number is None:
            counts["unassigned"] += 1
            if len(issues) < 200:
                issues.append({"type": "unassigned", "registration_id": registration_id, "participant_name": row.get("participant_name")})
            continue
        counts["assigned"] += 1
        if status in {"draft", "published"}:
            counts[status] += 1
        number_owners[number].append(registration_id)
        row_category = row.get("category_name") or row.get("categoryName")
        in_plan_scope = plan_category is None or row_category == plan_category
        if has_range and in_plan_scope and not (range_start <= number <= range_end):
            counts["out_of_range"] += 1
            if len(issues) < 200:
                issues.append({"type": "out_of_range", "registration_id": registration_id, "number": number, "participant_name": row.get("participant_name")})

    for number, registration_ids in number_owners.items():
        if len(registration_ids) < 2:
            continue
        counts["duplicate_numbers"] += len(registration_ids) - 1
        if len(issues) < 200:
            issues.append({"type": "duplicate_number", "number": number, "registration_ids": registration_ids})

    return {
        "counts": counts,
        "issues": issues,
        "ready_for_publish": counts["unassigned"] == 0 and counts["duplicate_numbers"] == 0 and counts["out_of_range"] == 0,
        "plan": plan or None,
    }
