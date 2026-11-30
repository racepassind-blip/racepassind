import datetime as dt
from copy import deepcopy
from uuid import UUID

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, selectinload

from app.api.v1.events import create_event, update_event
from app.schemas.events import OrganizerEventCreateV1, OrganizerEventUpdateV1
from db import Base
from models import Event, EventCategory, Organization, User


def _payload(organization_id):
    return {
        "organization_id": organization_id,
        "name": "Ordered Event",
        "description": "An event used to verify organizer ordering.",
        "sport": "running",
        "event_date": (dt.date.today() + dt.timedelta(days=30)).isoformat(),
        "location_name": "Bengaluru",
        "country": "India",
        "max_participants": 100,
        "categories": [
            {"name": "First category", "distance": "5 KM", "tickets": [
                {"name": "First ticket", "price_rupees": 0, "quantity": 10},
                {"name": "Second ticket", "price_rupees": 0, "quantity": 10},
            ]},
            {"name": "Second category", "distance": "10 KM", "tickets": [
                {"name": "Only ticket", "price_rupees": 0, "quantity": 10},
            ]},
        ],
    }


def test_category_and_ticket_order_persists_through_update():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        organization = Organization(name="Ordering Events", status="active")
        user = User(
            name="Organizer",
            email="ordering@example.test",
            normalized_email="ordering@example.test",
            password_hash="test",
            role="admin",
            is_active=True,
        )
        db.add_all([organization, user])
        db.flush()

        payload = _payload(organization.id)
        created = create_event(OrganizerEventCreateV1.model_validate(payload), user=user, db=db, storage=None)
        event_id = UUID(created["id"])
        event = db.scalar(select(Event).options(selectinload(Event.categories).selectinload(EventCategory.tickets)).where(Event.id == event_id))
        assert [category.name for category in event.categories] == ["First category", "Second category"]
        assert [ticket.name for ticket in event.categories[0].tickets] == ["First ticket", "Second ticket"]

        reordered = deepcopy(payload)
        reordered.pop("organization_id")
        first, second = event.categories
        reordered["categories"] = [
            {**reordered["categories"][1], "id": str(second.id)},
            {
                **reordered["categories"][0],
                "id": str(first.id),
                "tickets": [
                    {**reordered["categories"][0]["tickets"][1], "id": str(first.tickets[1].id)},
                    {**reordered["categories"][0]["tickets"][0], "id": str(first.tickets[0].id)},
                ],
            },
        ]
        update_event(event_id, OrganizerEventUpdateV1.model_validate(reordered), user=user, db=db, storage=None)
        db.expire_all()
        event = db.scalar(select(Event).options(selectinload(Event.categories).selectinload(EventCategory.tickets)).where(Event.id == event_id))
        assert [category.name for category in event.categories] == ["Second category", "First category"]
        assert [ticket.name for ticket in event.categories[1].tickets] == ["Second ticket", "First ticket"]
    engine.dispose()
