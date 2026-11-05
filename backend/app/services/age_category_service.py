"""Age-category eligibility rules shared by registration flows."""

from __future__ import annotations

import datetime as dt


def age_on_date(date_of_birth: dt.date, event_date: dt.date) -> int:
    return event_date.year - date_of_birth.year - (
        (event_date.month, event_date.day) < (date_of_birth.month, date_of_birth.day)
    )


def validate_category_age(category, event_date: dt.date, date_of_birth: dt.date | None) -> None:
    """Validate one participant against a category's inclusive age bounds."""
    if category is None or (category.age_min is None and category.age_max is None):
        return
    if date_of_birth is None:
        raise ValueError(f"Date of birth is required for the {category.name} category")
    if date_of_birth > min(dt.date.today(), event_date):
        raise ValueError("Date of birth cannot be in the future")
    age = age_on_date(date_of_birth, event_date)
    if category.age_min is not None and age < category.age_min:
        raise ValueError(f"This participant is too young for the {category.name} category")
    if category.age_max is not None and age > category.age_max:
        raise ValueError(f"This participant is too old for the {category.name} category")


def validate_category_members(category, event_date: dt.date, member_responses: list[dict]) -> None:
    for responses in member_responses:
        raw_dob = responses.get("date_of_birth")
        try:
            date_of_birth = raw_dob if isinstance(raw_dob, dt.date) else dt.date.fromisoformat(str(raw_dob)) if raw_dob else None
        except (TypeError, ValueError) as exc:
            raise ValueError("Enter a valid date of birth") from exc
        validate_category_age(category, event_date, date_of_birth)
