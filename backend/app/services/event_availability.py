"""Authoritative event availability rules shared by public registration flows."""

import datetime as dt

from models import Event


IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def _aware(value: dt.datetime) -> dt.datetime:
    return value if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)


def event_has_ended(event: Event, *, now: dt.datetime | None = None) -> bool:
    """Return whether the event's final calendar day has finished in India.

    Events are configured with calendar dates. Treating the stored midnight
    timestamp as an exact end time would close an event at the start of its
    final day, so availability is based on the IST calendar date instead.
    """
    end = event.end_date or event.start_date
    if end is None:
        return False
    current = now or dt.datetime.now(dt.timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=dt.timezone.utc)
    event_end_date = end.date()
    return current.astimezone(IST).date() > event_end_date


def registration_is_closed(event: Event, *, now: dt.datetime | None = None) -> bool:
    current = now or dt.datetime.now(dt.timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=dt.timezone.utc)
    return event.registration_status == "closed" or (
        event.registration_close is not None and _aware(event.registration_close) <= current
    )
