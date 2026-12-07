from backend.api.event import _allocation_history_rows


def test_batch_allocation_history_preserves_previous_numbers():
    history = _allocation_history_rows(
        "organizer-1",
        [{"id": "registration-1"}, {"id": "registration-2"}],
        [
            {"registration_id": "registration-1", "allocation_number": 34},
            {"registration_id": "registration-2", "allocation_number": 35},
        ],
        {"items": {}},
        {"registration-1": 12, "registration-2": None},
    )

    assert [(item["old_number"], item["new_number"]) for item in history] == [(12, 34), (None, 35)]
