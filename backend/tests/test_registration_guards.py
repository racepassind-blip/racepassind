import importlib
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, event as sql_event, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.dialects import postgresql

from db import Base
from models import Order, Ticket
from app.schemas.registrations import RegistrationCreateIn, BatchRegistrationCreateIn, ManualRegistrationCreateIn
from app.services.registration_service import create_guest_registration, create_guest_batch_registration, create_manual_registration
from tests.test_sport_isolation import make_event


@pytest.fixture
def context():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        event, user, _ = make_event(db, "running", quantity=10)
        yield db, event, user
    engine.dispose()


@pytest.mark.parametrize("flow", ["single", "batch", "manual"])
def test_replay_is_bound_to_payload_and_caller(context, flow):
    db, event, user = context
    ticket_id = event.categories[0].tickets[0].id
    if flow == "single":
        payload = RegistrationCreateIn(event_id=event.id, ticket_id=ticket_id,
                                       full_name="Runner", email="runner@example.test")
        send = lambda p, actor: create_guest_registration(db, p, user_id=actor, idempotency_key="retry")[0]
    elif flow == "batch":
        payload = BatchRegistrationCreateIn(event_id=event.id, entries=[{
            "ticket_id": ticket_id, "email": "runner@example.test",
            "participants": [{"responses": {"full_name": "Runner"}}]}])
        send = lambda p, actor: create_guest_batch_registration(db, p, user_id=actor, idempotency_key="retry")[0][0]
    else:
        payload = ManualRegistrationCreateIn(event_id=event.id, ticket_id=ticket_id,
                responses={"full_name": "Runner", "email": "runner@example.test"})
        send = lambda p, actor: create_manual_registration(db, type("Actor", (), {"id": actor, "role": "admin"})(), p, idempotency_key="retry")[0]
    first = send(payload, user.id)
    assert send(payload, user.id).id == first.id
    changed = payload.model_dump(mode="json")
    if flow == "batch":
        changed["entries"][0]["participants"][0]["responses"]["full_name"] = "Different runner"
    elif flow == "manual":
        changed["responses"]["full_name"] = "Different runner"
    else:
        changed["full_name"] = "Different runner"
    with pytest.raises(ValueError, match="Idempotency key"):
        send(type(payload).model_validate(changed), user.id)
    db.rollback()
    with pytest.raises(ValueError, match="Idempotency key"):
        send(payload.model_copy(update={"event_id": uuid4()}), user.id)
    db.rollback()
    with pytest.raises(ValueError, match="Idempotency key"):
        send(payload, uuid4())
    db.rollback()
    # A legacy row must not replay an unverified payload.
    order = db.scalar(select(Order).where(Order.idempotency_key == "retry"))
    order.request_fingerprint = None
    db.commit()
    with pytest.raises(ValueError, match="Idempotency key"):
        send(payload, user.id)


def test_batch_locks_event_before_idempotency_lookup(context):
    db, event, user = context
    statements = []
    def capture(state):
        if state.is_select:
            statements.append(str(state.statement.compile(dialect=postgresql.dialect())))
    sql_event.listen(db, "do_orm_execute", capture)
    payload = BatchRegistrationCreateIn(event_id=event.id, entries=[{
        "ticket_id": event.categories[0].tickets[0].id, "email": "runner@example.test",
        "participants": [{"responses": {"full_name": "Runner"}}]}])
    create_guest_batch_registration(db, payload, idempotency_key="batch")
    lock = next(i for i, sql in enumerate(statements) if "FROM events" in sql and "FOR UPDATE" in sql)
    lookup = next(i for i, sql in enumerate(statements) if "orders.idempotency_key =" in sql)
    assert lock < lookup


@pytest.mark.parametrize("field", ["quantity_total", "quantity_sold", "quantity_reserved"])
def test_negative_inventory_is_rejected(context, field):
    db, event, _ = context
    ticket = db.get(Ticket, event.categories[0].tickets[0].id)
    setattr(ticket, field, -1)
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_migration_upgrade_and_downgrade():
    engine = create_engine("sqlite:///:memory:")
    migration = importlib.import_module("migrations.versions.0103_registration_guards")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE orders (id INTEGER PRIMARY KEY)"))
        connection.execute(text("CREATE TABLE tickets (id INTEGER PRIMARY KEY, quantity_total INTEGER NOT NULL, quantity_sold INTEGER NOT NULL, quantity_reserved INTEGER NOT NULL)"))
        connection.execute(text("INSERT INTO tickets VALUES (1, 1, 2, 0)"))
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
            assert "request_fingerprint" in connection.execute(text("SELECT * FROM orders")).keys()
            # Intentional over-capacity transfer is retained, negatives rejected.
            with pytest.raises(IntegrityError):
                connection.execute(text("UPDATE tickets SET quantity_sold = -1"))
            migration.downgrade()
            assert "request_fingerprint" not in connection.execute(text("SELECT * FROM orders")).keys()
    engine.dispose()
