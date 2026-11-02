from __future__ import annotations

import datetime as dt

import pytest

from app.services.registration_service import _validate_minor_requirements
from models import Event


def _event(*, allow_under_18: bool) -> Event:
    return Event(
        name="Kids Run",
        description="Test event",
        category="running",
        location_name="Mysuru",
        country="India",
        max_participants=20,
        status="published",
        distance="2 km",
        participants=0,
        rules=[],
        start_date=dt.datetime(2026, 10, 31),
        allow_under_18=allow_under_18,
    )


def test_under_18_requires_dob_when_event_allows_children():
    with pytest.raises(ValueError, match="Date of birth is required"):
        _validate_minor_requirements(_event(allow_under_18=True), [{"full_name": "Child"}], user_id=None)


def test_under_18_requires_guardian_declaration():
    with pytest.raises(ValueError, match="consent is required"):
        _validate_minor_requirements(
            _event(allow_under_18=True),
            [{"full_name": "Child", "date_of_birth": "2015-04-01"}],
            user_id=None,
        )

    with pytest.raises(ValueError, match="full name is required"):
        _validate_minor_requirements(
            _event(allow_under_18=True),
            [{"full_name": "Child", "date_of_birth": "2015-04-01", "guardian_consent_accepted": True}],
            user_id=None,
        )

    with pytest.raises(ValueError, match="consent is required"):
        _validate_minor_requirements(
            _event(allow_under_18=True),
            [{"full_name": "Child", "date_of_birth": "2015-04-01", "guardian_consent_accepted": False}],
            user_id=None,
        )

    assert _validate_minor_requirements(
        _event(allow_under_18=True),
        [{
            "full_name": "Child",
            "date_of_birth": "2015-04-01",
            "guardian_consent_accepted": True,
            "guardian_name": "Parent Name",
            "guardian_relationship": "Parent",
            "guardian_email": "parent@example.test",
        }],
        user_id=None,
    ) == [0]


def test_adult_in_mixed_event_does_not_need_guardian_consent():
    assert _validate_minor_requirements(
        _event(allow_under_18=True),
        [{"full_name": "Adult", "date_of_birth": "1990-04-01"}],
        user_id=None,
    ) == []


def test_adult_only_event_rejects_minor_by_dob():
    with pytest.raises(ValueError, match="only open to participants aged 18"):
        _validate_minor_requirements(
            _event(allow_under_18=False),
            [{"full_name": "Child", "date_of_birth": "2015-04-01"}],
            user_id="guardian-user",
        )
