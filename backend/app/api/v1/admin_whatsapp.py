"""Admin-only WhatsApp message usage and delivery reporting."""
from __future__ import annotations

import datetime as dt
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import require_roles
from db import get_db
from models import Event, User, WhatsAppMessage

router = APIRouter(prefix="/whatsapp")


def _range_clause(date_from: dt.date | None, date_to: dt.date | None):
    if date_from and date_to and date_from > date_to:
        raise HTTPException(status_code=422, detail="From date must not be after To date")
    clauses = []
    if date_from:
        clauses.append(WhatsAppMessage.created_at >= dt.datetime.combine(date_from, dt.time.min, tzinfo=dt.timezone.utc))
    if date_to and date_to < dt.date.max:
        end = dt.datetime.combine(date_to + dt.timedelta(days=1), dt.time.min, tzinfo=dt.timezone.utc)
        clauses.append(WhatsAppMessage.created_at < end)
    return clauses


def _filters(status: str, event_id: UUID | None, date_from: dt.date | None, date_to: dt.date | None):
    clauses = _range_clause(date_from, date_to)
    if status != "all":
        clauses.append(WhatsAppMessage.status == status)
    if event_id:
        clauses.append(WhatsAppMessage.event_id == event_id)
    return clauses


@router.get("/summary")
def whatsapp_summary(
    status: str = Query(default="all", max_length=24), event_id: UUID | None = None,
    date_from: dt.date | None = None, date_to: dt.date | None = None,
    _: User = Depends(require_roles("admin")), db: Session = Depends(get_db),
) -> dict:
    clauses = _filters(status, event_id, date_from, date_to)
    rows = db.execute(
        select(WhatsAppMessage.status, func.count(WhatsAppMessage.id))
        .where(*clauses).group_by(WhatsAppMessage.status)
    ).all()
    counts = {str(key): int(value) for key, value in rows}
    total = sum(counts.values())
    failed = counts.get("failed", 0)
    delivered = counts.get("delivered", 0) + counts.get("read", 0)
    return {
        "total": total,
        "queued": counts.get("queued", 0),
        "accepted": db.scalar(select(func.count(WhatsAppMessage.id)).where(
            *clauses, WhatsAppMessage.accepted_at.is_not(None)
        )) or 0,
        "sent": counts.get("sent", 0),
        "delivered": delivered,
        "read": counts.get("read", 0),
        "failed": failed,
        "pending": counts.get("queued", 0) + counts.get("accepted", 0) + counts.get("sent", 0),
        "deliveryRate": round(delivered * 100 / total, 1) if total else 0,
        "failureRate": round(failed * 100 / total, 1) if total else 0,
        "byStatus": counts,
    }


@router.get("/messages")
def whatsapp_messages(
    status: str = Query(default="all", max_length=24), event_id: UUID | None = None,
    date_from: dt.date | None = None, date_to: dt.date | None = None,
    page: int = Query(default=1, ge=1), page_size: int = Query(default=25, ge=1, le=100),
    _: User = Depends(require_roles("admin")), db: Session = Depends(get_db),
) -> dict:
    clauses = _filters(status, event_id, date_from, date_to)
    total = db.scalar(select(func.count(WhatsAppMessage.id)).where(*clauses)) or 0
    rows = db.execute(
        select(WhatsAppMessage, Event.name.label("event_name"), User.name.label("triggered_by"))
        .outerjoin(Event, Event.id == WhatsAppMessage.event_id)
        .outerjoin(User, User.id == WhatsAppMessage.triggered_by_user_id)
        .where(*clauses)
        .order_by(WhatsAppMessage.created_at.desc())
        .offset((page - 1) * page_size).limit(page_size)
    ).all()
    return {
        "items": [
            {
                "id": str(message.id), "eventId": str(message.event_id) if message.event_id else None,
                "eventName": event_name, "recipient": message.recipient_phone,
                "messageType": message.message_type, "status": message.status,
                "providerMessageId": message.provider_message_id,
                "errorCode": message.provider_error_code, "errorMessage": message.provider_error_message,
                "failureStage": message.failure_stage, "triggeredBy": triggered_by,
                "createdAt": message.created_at, "acceptedAt": message.accepted_at,
                "deliveredAt": message.delivered_at, "readAt": message.read_at, "failedAt": message.failed_at,
            }
            for message, event_name, triggered_by in rows
        ],
        "total": int(total), "page": page, "pageSize": page_size,
    }


@router.get("/events")
def whatsapp_events(_: User = Depends(require_roles("admin")), db: Session = Depends(get_db)) -> dict:
    rows = db.execute(
        select(Event.id, Event.name).join(WhatsAppMessage, WhatsAppMessage.event_id == Event.id)
        .distinct().order_by(Event.name)
    ).all()
    return {"items": [{"id": str(event_id), "name": name} for event_id, name in rows]}
