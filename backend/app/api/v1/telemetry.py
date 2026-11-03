from __future__ import annotations

import re

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import get_client_ip
from app.services.observability_service import record_page_view
from app.services.rate_limit_service import RateLimitExceeded, enforce_telemetry_limit
from db import get_db


router = APIRouter()
_VISITOR_ID = re.compile(r"^[A-Za-z0-9_-]{16,128}$")


class PageViewIn(BaseModel):
    visitorId: str = Field(min_length=16, max_length=128)
    path: str = Field(min_length=1, max_length=240)


@router.post("/page-view", status_code=204, response_class=Response)
def page_view(payload: PageViewIn, request: Request, db: Session = Depends(get_db)) -> Response:
    """Record an anonymous public page view for aggregate visitor reporting."""
    if not _VISITOR_ID.fullmatch(payload.visitorId):
        return Response(status_code=204)
    client_ip = get_client_ip(request)
    try:
        enforce_telemetry_limit(db, client_ip=client_ip)
    except RateLimitExceeded as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc), headers={"Retry-After": str(exc.retry_after_seconds)}) from exc
    path = payload.path.split("?", 1)[0]
    if path.startswith(("/admin", "/organizer", "/dashboard")):
        return Response(status_code=204)
    record_page_view(
        db,
        visitor_token=payload.visitorId,
        path=path,
        client_ip=client_ip,
        user_agent=request.headers.get("user-agent"),
    )
    db.commit()
    return Response(status_code=204)
