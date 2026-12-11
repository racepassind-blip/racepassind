import csv
from io import StringIO

from backend.api.event import _allocation_csv
from backend.domain.allocation import allocation_change_error, allocation_reconciliation, build_auto_assignments


def _row(registration_id, name, created_at, *, category="General", age=None, gender=None, status="confirmed"):
    return {
        "id": registration_id,
        "participant_name": name,
        "created_at": created_at,
        "category_name": category,
        "age": age,
        "gender": gender,
        "status": status,
    }


def test_auto_assign_preserves_existing_numbers_and_uses_first_free_number():
    rows = [
        _row("r-new", "Zoya", "2026-01-02T00:00:00+00:00"),
        _row("r-existing", "Asha", "2026-01-01T00:00:00+00:00"),
    ]
    saved = {"r-existing": {"allocationNumber": 2, "status": "published"}}

    result = build_auto_assignments(rows, saved, start_number=1, end_number=3, rule="registration_date")

    assert result["assignments"] == [{"registration_id": "r-new", "allocation_number": 1}]
    assert {item["reason"] for item in result["skipped"]} == {"already_assigned"}
    assert result["preserved_existing"] is True


def test_auto_assign_sorts_by_name_and_reports_exhausted_range():
    rows = [
        _row("r-b", "Beta", "2026-01-01T00:00:00+00:00"),
        _row("r-a", "Alpha", "2026-01-02T00:00:00+00:00"),
    ]

    result = build_auto_assignments(rows, {}, start_number=10, end_number=10, rule="name")

    assert result["assignments"] == [{"registration_id": "r-a", "allocation_number": 10}]
    assert result["skipped"] == [{"registration_id": "r-b", "participant_name": "Beta", "reason": "range_exhausted"}]


def test_auto_assign_does_not_reuse_withdrawn_number():
    rows = [_row("r-new", "New participant", "2026-01-01T00:00:00+00:00")]
    saved = {"r-withdrawn": {"allocationNumber": 1, "status": "withdrawn"}}

    result = build_auto_assignments(rows, saved, start_number=1, end_number=2)

    assert result["assignments"] == [{"registration_id": "r-new", "allocation_number": 1}]


def test_auto_assign_does_not_reuse_retired_number_from_published_no_show():
    rows = [_row("r-new", "New participant", "2026-01-01T00:00:00+00:00")]
    saved = {"r-withdrawn": {"allocationNumber": None, "retiredNumber": 1, "status": "withdrawn"}}

    result = build_auto_assignments(rows, saved, start_number=1, end_number=2)

    assert result["assignments"] == [{"registration_id": "r-new", "allocation_number": 2}]


def test_auto_assign_ignores_stale_number_on_unassigned_record():
    rows = [_row("r-new", "New participant", "2026-01-01T00:00:00+00:00")]
    saved = {"r-old": {"allocationNumber": 1, "status": "unassigned"}}

    result = build_auto_assignments(rows, saved, start_number=1, end_number=1)

    assert result["assignments"] == [{"registration_id": "r-new", "allocation_number": 1}]


def test_auto_assign_can_be_limited_to_visible_registration_ids():
    rows = [
        _row("r-a", "Asha", "2026-01-01T00:00:00+00:00"),
        _row("r-b", "Bala", "2026-01-02T00:00:00+00:00"),
    ]

    result = build_auto_assignments(rows, {}, start_number=1, end_number=2, registration_ids={"r-b"})

    assert result["assignments"] == [{"registration_id": "r-b", "allocation_number": 1}]


def test_checked_in_participants_cannot_be_withdrawn_or_renumbered():
    assert allocation_change_error(check_in_status="checked_in", current_number=8, requested_status="withdrawn")
    assert allocation_change_error(check_in_status="checked_in", current_number=8, new_number=9)
    assert allocation_change_error(check_in_status="checked_in", current_number=8, new_number=8) is None
    assert allocation_change_error(check_in_status="completed", current_number=8, new_number=9)
    assert allocation_change_error(check_in_status="not_checked_in", registration_status="confirmed", current_number=8, new_number=9) is None


def test_reconciliation_surfaces_unassigned_duplicates_and_range_conflicts():
    rows = [
        _row("r-1", "Asha", "2026-01-01T00:00:00+00:00"),
        _row("r-2", "Bala", "2026-01-02T00:00:00+00:00"),
        _row("r-3", "Chet", "2026-01-03T00:00:00+00:00"),
        _row("r-4", "Dina", "2026-01-04T00:00:00+00:00"),
    ]
    saved = {
        "r-1": {"allocationNumber": 7, "status": "draft"},
        "r-2": {"allocationNumber": 7, "status": "draft"},
        "r-3": {"allocationNumber": 12, "status": "published"},
        "r-4": {"allocationNumber": None, "status": "unassigned"},
    }

    result = allocation_reconciliation(rows, saved, plan={"startNumber": 1, "endNumber": 10, "rule": "name"})

    assert result["counts"] == {
        "total": 4,
        "assigned": 3,
        "unassigned": 1,
        "draft": 2,
        "published": 1,
        "withdrawn": 0,
        "duplicate_numbers": 1,
        "out_of_range": 1,
    }
    assert result["ready_for_publish"] is False
    assert {issue["type"] for issue in result["issues"]} == {"unassigned", "duplicate_number", "out_of_range"}


def test_reconciliation_excludes_withdrawn_participants_from_publish_readiness():
    rows = [_row("r-1", "Asha", "2026-01-01T00:00:00+00:00"), _row("r-2", "Bala", "2026-01-02T00:00:00+00:00")]
    saved = {"r-1": {"allocationNumber": None, "status": "withdrawn"}, "r-2": {"allocationNumber": 2, "status": "published"}}

    result = allocation_reconciliation(rows, saved)

    assert result["counts"]["withdrawn"] == 1
    assert result["counts"]["unassigned"] == 0
    assert result["ready_for_publish"] is True


def test_reconciliation_treats_stale_unassigned_number_as_unassigned():
    rows = [_row("r-1", "Asha", "2026-01-01T00:00:00+00:00")]
    saved = {"r-1": {"allocationNumber": 7, "status": "unassigned"}}

    result = allocation_reconciliation(rows, saved)

    assert result["counts"]["assigned"] == 0
    assert result["counts"]["unassigned"] == 1
    assert result["issues"][0]["type"] == "unassigned"


def test_allocation_csv_is_sorted_and_neutralizes_spreadsheet_formulas():
    csv_text = _allocation_csv([
        {"participant_name": "Zed", "allocation_number": None, "allocation_status": "unassigned", "status": "confirmed"},
        {"participant_name": "=SUM(1,1)", "allocation_number": 2, "allocation_status": "published", "status": "confirmed"},
        {"participant_name": "Asha", "allocation_number": 1, "allocation_status": "published", "status": "confirmed"},
    ], event_name="Asha 5K", event_date="2026-12-12", event_location="Mysore, Karnataka")

    rows = list(csv.reader(StringIO(csv_text)))
    assert rows[0] == ["SportPass India"]
    assert rows[2] == ["Event", "Asha 5K"]
    assert rows[4] == ["Location", "Mysore, Karnataka"]
    header_index = next(index for index, row in enumerate(rows) if row and row[0] == "registration_reference")
    assert [row[1] for row in rows[header_index + 1:]] == ["Asha", "'=SUM(1,1)", "Zed"]
