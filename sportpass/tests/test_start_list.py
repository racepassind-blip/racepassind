from backend.api.event import _start_list_payload
from backend.domain.start_list import build_start_list_draft, normalize_sort_rules, sort_start_list_rows, validate_start_list_entries


def _row(registration_id, name, category, created_at, *, gender=None, age=None):
    return {
        "registrationId": registration_id,
        "participantName": name,
        "categoryId": category.lower().replace(" ", "-"),
        "categoryName": category,
        "createdAt": created_at,
        "gender": gender,
        "age": age,
    }


def test_start_list_defaults_to_category_groups_and_registration_order():
    rows = [
        _row("r-2", "Bala", "10K", "2026-01-02T00:00:00+00:00"),
        _row("r-1", "Asha", "5K", "2026-01-01T00:00:00+00:00"),
        _row("r-3", "Chet", "10K", "2026-01-01T00:00:00+00:00"),
    ]

    draft = build_start_list_draft(rows, {})

    assert [group["label"] for group in draft["groups"]] == ["10K", "5K"]
    assert [entry["registrationId"] for entry in draft["entries"]] == ["r-3", "r-2", "r-1"]
    assert [entry["position"] for entry in draft["entries"]] == [1, 2, 1]


def test_start_list_can_reverse_category_group_order():
    rows = [
        _row("r-1", "Asha", "5K", "2026-01-01T00:00:00+00:00"),
        _row("r-2", "Bala", "10K", "2026-01-02T00:00:00+00:00"),
    ]

    draft = build_start_list_draft(rows, {}, [{"field": "category", "direction": "desc"}])

    assert [group["label"] for group in draft["groups"]] == ["5K", "10K"]


def test_start_list_can_persist_manual_order_without_sort_rules():
    assert normalize_sort_rules([]) == []


def test_start_list_supports_multiple_rules_and_missing_values_last():
    rows = [
        _row("r-1", "Zed", "Open", "2026-01-01T00:00:00+00:00", gender="M", age=None),
        _row("r-2", "Asha", "Open", "2026-01-02T00:00:00+00:00", gender="F", age=20),
        _row("r-3", "Bala", "Open", "2026-01-03T00:00:00+00:00", gender="M", age=18),
    ]
    allocations = {"r-1": {"allocationNumber": 9}, "r-2": {"allocationNumber": 7}, "r-3": {"allocationNumber": 8}}

    ordered = sort_start_list_rows(rows, allocations, [{"field": "gender", "direction": "asc"}, {"field": "age", "direction": "asc"}])

    assert [row["registrationId"] for row in ordered] == ["r-2", "r-3", "r-1"]


def test_start_list_validation_rejects_duplicates_and_missing_participants():
    rows = [_row("r-1", "Asha", "Open", "2026-01-01T00:00:00+00:00"), _row("r-2", "Bala", "Open", "2026-01-02T00:00:00+00:00")]
    errors = validate_start_list_entries(
        rows,
        {},
        [
            {"registrationId": "r-1", "groupId": "category:open", "position": 1},
            {"registrationId": "r-1", "groupId": "category:open", "position": 2},
        ],
    )

    assert any("appears more than once" in error for error in errors)
    assert any("missing from the start list" in error for error in errors)


def test_start_list_validation_rejects_cross_category_moves():
    rows = [_row("r-1", "Asha", "Open", "2026-01-01T00:00:00+00:00")]

    errors = validate_start_list_entries(rows, {}, [{"registrationId": "r-1", "groupId": "category:junior", "position": 1}])

    assert any("wrong category group" in error for error in errors)


def test_start_list_payload_marks_bib_changes_as_needing_republish():
    rows = [_row("r-1", "Asha", "Open", "2026-01-01T00:00:00+00:00")]
    state = {
        "draft": {
            "version": 1,
            "sortRules": [{"field": "name", "direction": "asc"}],
            "groups": [{"id": "category:open", "label": "Open", "categoryId": "open", "position": 1}],
            "entries": [{"registrationId": "r-1", "groupId": "category:open", "position": 1}],
        },
        "published": {
            "version": 1,
            "groups": [{"id": "category:open", "label": "Open", "categoryId": "open", "position": 1}],
            "entries": [{"registrationId": "r-1", "groupId": "category:open", "position": 1, "participantName": "Asha", "categoryName": "Open", "bibNumber": 4}],
        },
        "history": [],
    }

    payload = _start_list_payload(
        rows=rows,
        allocations={"r-1": {"allocationNumber": 7, "status": "published"}},
        state=state,
        event_name="Asha 5K",
        event_date="2026-12-12",
        event_location="Mysore",
        number_label="Bib number",
    )

    assert payload["status"] == "needs_republish"
    assert payload["published"]["entries"][0]["bibNumber"] == 4


def test_start_list_payload_drops_withdrawn_rows_from_saved_draft():
    rows = [
        _row("r-1", "Asha", "Open", "2026-01-01T00:00:00+00:00"),
        _row("r-2", "Bala", "Open", "2026-01-02T00:00:00+00:00"),
    ]
    state = {
        "draft": {
            "version": 1,
            "sortRules": [],
            "groups": [{"id": "category:open", "label": "Open", "categoryId": "open", "position": 1}],
            "entries": [
                {"registrationId": "r-1", "groupId": "category:open", "position": 1},
                {"registrationId": "r-2", "groupId": "category:open", "position": 2},
            ],
        },
        "history": [],
    }

    payload = _start_list_payload(
        rows=rows,
        allocations={
            "r-1": {"allocationNumber": 1, "status": "published"},
            "r-2": {"allocationNumber": 2, "status": "withdrawn"},
        },
        state=state,
        event_name="Open race",
        event_date="2026-12-12",
        event_location="Mysore",
        number_label="Bib number",
    )

    assert [entry["registrationId"] for entry in payload["draft"]["entries"]] == ["r-1"]
    assert payload["validation"]["errors"] == []
