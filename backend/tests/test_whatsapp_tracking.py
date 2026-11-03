import datetime as dt

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, update, event
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from db import Base
from models import WhatsAppMessage
from app.api.v1.whatsapp import _apply_webhook_status
from app.api.v1.admin_whatsapp import whatsapp_summary, _range_clause


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def message(db, provider_id="wamid.test"):
    row = WhatsAppMessage(recipient_phone="919999999999", status="accepted",
                          provider_message_id=provider_id,
                          accepted_at=dt.datetime.now(dt.timezone.utc))
    db.add(row)
    db.commit()
    return row


def apply(db, status, timestamp="1700000000"):
    _apply_webhook_status(db, {"id": "wamid.test", "status": status, "timestamp": timestamp})
    db.commit()


def test_early_status_requires_retry_then_correlates(db):
    with pytest.raises(HTTPException) as error:
        apply(db, "read")
    assert error.value.status_code == 503
    db.rollback()
    row = message(db)
    apply(db, "read")
    assert row.status == "read"


def test_duplicate_and_out_of_order_statuses_are_monotonic(db):
    row = message(db)
    apply(db, "read")
    original_time = row.read_at
    for status in ["sent", "delivered", "failed", "read"]:
        apply(db, status, "1800000000")
    assert row.status == "read"
    assert row.read_at == original_time
    assert row.failed_at is None


def test_confirmed_delivery_supersedes_failure(db):
    row = message(db)
    apply(db, "failed")
    assert row.failure_stage == "delivery"
    apply(db, "delivered")
    assert row.status == "delivered"
    assert row.failed_at is None
    assert row.provider_error_message is None


def test_status_read_locks_and_refreshes_stale_identity(db):
    row = message(db)
    assert row.status == "accepted"
    db.execute(update(WhatsAppMessage).where(WhatsAppMessage.id == row.id)
               .values(status="read").execution_options(synchronize_session=False))
    statements = []
    def capture(state):
        if state.is_select:
            statements.append(str(state.statement.compile(dialect=postgresql.dialect())))
    event.listen(db, "do_orm_execute", capture)
    _apply_webhook_status(db, {"id": "wamid.test", "status": "sent"})
    assert row.status == "read"
    assert any("FOR UPDATE" in sql for sql in statements)


def test_accepted_summary_is_cumulative(db):
    message(db)
    apply(db, "read")
    db.add(WhatsAppMessage(recipient_phone="919999999999", status="failed"))
    db.commit()
    result = whatsapp_summary(status="all", event_id=None, date_from=None, date_to=None, db=db)
    assert result["total"] == 2
    assert result["accepted"] == 1
    assert result["delivered"] == 1
    assert result["failed"] == 1
    assert result["pending"] == 0


def test_date_range_validation():
    assert _range_clause(None, dt.date.max) == []
    with pytest.raises(HTTPException) as error:
        _range_clause(dt.date(2026, 11, 3), dt.date(2026, 11, 2))
    assert error.value.status_code == 422
