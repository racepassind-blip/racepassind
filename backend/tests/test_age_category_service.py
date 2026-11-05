import datetime as dt

import pytest

from app.services.age_category_service import age_on_date, validate_category_age
from schemas import TicketTierOut


class Category:
    name = "Under 16"
    age_min = 14
    age_max = 16


def test_age_on_event_date_respects_birthday_boundary():
    assert age_on_date(dt.date(2010, 12, 31), dt.date(2026, 12, 31)) == 16
    assert age_on_date(dt.date(2009, 12, 31), dt.date(2026, 12, 31)) == 17


def test_category_age_is_inclusive():
    validate_category_age(Category(), dt.date(2026, 12, 31), dt.date(2010, 12, 31))


@pytest.mark.parametrize("date_of_birth", [dt.date(2009, 12, 31), dt.date(2013, 1, 1)])
def test_category_age_rejects_outside_bounds(date_of_birth):
    with pytest.raises(ValueError, match="category"):
        validate_category_age(Category(), dt.date(2026, 12, 31), date_of_birth)


def test_category_age_requires_dob():
    with pytest.raises(ValueError, match="Date of birth"):
        validate_category_age(Category(), dt.date(2026, 12, 31), None)


def test_public_ticket_schema_preserves_age_guidance():
    tier = TicketTierOut(
        id="11111111-1111-1111-1111-111111111111",
        name="Under 18 Boys · General",
        price=0,
        description="",
        available=50,
        categoryName="Under 18 Boys",
        ageMax=18,
    )
    assert tier.ageMax == 18
    assert tier.categoryName == "Under 18 Boys"
