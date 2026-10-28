from __future__ import annotations

import datetime as dt
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import get_client_ip, get_current_user, get_optional_current_user, require_csrf, require_roles
from app.services.privacy_service import (
    create_privacy_request,
    erase_guest_registration,
    guest_erasure_preview,
    list_user_privacy_requests,
)
from app.services.rate_limit_service import RateLimitExceeded, enforce_confirmation_lookup_limit, enforce_privacy_request_limit
from db import get_db
from models import PrivacyRequest, User

router = APIRouter(prefix="/privacy", tags=["privacy"])


class GuestPrivacyVerificationIn(BaseModel):
    registration_reference: str = Field(min_length=3, max_length=160)
    confirmation_token: str = Field(min_length=16, max_length=256)
    email: str = Field(min_length=3, max_length=320)


class GuestErasureIn(GuestPrivacyVerificationIn):
    confirmation: Literal["DELETE"]
    acknowledge: Literal[True]


class PrivacyRequestIn(BaseModel):
    request_type: Literal["access", "correction", "erasure", "withdrawal", "grievance"]
    email: str | None = Field(default=None, min_length=3, max_length=320)
    registration_reference: str | None = Field(default=None, max_length=160)
    details: str | None = Field(default=None, max_length=4000)


class PrivacyRequestResolutionIn(BaseModel):
    status: Literal["under_review", "resolved", "rejected"]
    resolution_note: str = Field(min_length=3, max_length=2000)


def _serialize_request(request: PrivacyRequest) -> dict:
    return {
        "id": str(request.id),
        "requestType": request.request_type,
        "status": request.status,
        "registrationReference": request.registration_reference,
        "verificationMethod": request.verification_method,
        "requestedAt": request.requested_at.isoformat() if request.requested_at else None,
        "resolvedAt": request.resolved_at.isoformat() if request.resolved_at else None,
        "resolutionNote": request.resolution_note,
    }


def _check_guest_attempt(db: Session, request: Request, token: str) -> None:
    try:
        enforce_confirmation_lookup_limit(db, confirmation_token=token, client_ip=get_client_ip(request))
        db.commit()
    except RateLimitExceeded as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc), headers={"Retry-After": str(exc.retry_after_seconds)}) from exc


def _check_privacy_request_attempt(db: Session, request: Request, email: str) -> None:
    try:
        enforce_privacy_request_limit(db, email=email, client_ip=get_client_ip(request))
        db.commit()
    except RateLimitExceeded as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc), headers={"Retry-After": str(exc.retry_after_seconds)}) from exc


@router.post("/guest/preview")
def preview_guest_erasure(
    payload: GuestPrivacyVerificationIn,
    request: Request,
    _: None = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict:
    _check_guest_attempt(db, request, payload.confirmation_token)
    try:
        return guest_erasure_preview(
            db,
            registration_reference=payload.registration_reference,
            confirmation_token=payload.confirmation_token,
            email=payload.email,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post("/guest/erase", status_code=status.HTTP_200_OK)
def erase_guest(
    payload: GuestErasureIn,
    request: Request,
    _: None = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict:
    _check_guest_attempt(db, request, payload.confirmation_token)
    try:
        privacy_request = erase_guest_registration(
            db,
            registration_reference=payload.registration_reference,
            confirmation_token=payload.confirmation_token,
            email=payload.email,
            request_ip=get_client_ip(request),
        )
        db.commit()
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return {
        "status": "completed",
        "requestId": str(privacy_request.id),
        "message": "The guest registration's personal data has been erased. Payment and audit records may be retained where required; this does not issue a refund.",
    }


@router.post("/requests", status_code=status.HTTP_201_CREATED)
def submit_privacy_request(
    payload: PrivacyRequestIn,
    request: Request,
    _: None = Depends(require_csrf),
    user: User | None = Depends(get_optional_current_user),
    db: Session = Depends(get_db),
) -> dict:
    _check_privacy_request_attempt(db, request, payload.email or (user.email if user else ""))
    try:
        item = create_privacy_request(
            db,
            user=user,
            request_type=payload.request_type,
            email=payload.email,
            details=payload.details,
            registration_reference=payload.registration_reference,
            request_ip=get_client_ip(request),
        )
        db.commit()
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    return {
        "requestId": str(item.id),
        "status": item.status,
        "message": "Your privacy request was recorded. We will review it and respond through the contact details you provided.",
    }


@router.get("/requests/me")
def my_privacy_requests(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> list[dict]:
    return [_serialize_request(item) for item in list_user_privacy_requests(db, user)]


@router.get("/admin/requests")
def admin_privacy_requests(
    _: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> list[dict]:
    return [_serialize_request(item) for item in db.query(PrivacyRequest).order_by(PrivacyRequest.requested_at.desc()).limit(200).all()]


@router.patch("/admin/requests/{request_id}")
def resolve_privacy_request(
    request_id: UUID,
    payload: PrivacyRequestResolutionIn,
    _: None = Depends(require_csrf),
    admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> dict:
    item = db.get(PrivacyRequest, request_id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Privacy request not found")
    item.status = payload.status
    item.resolution_note = payload.resolution_note.strip()
    item.resolved_at = None if payload.status == "under_review" else dt.datetime.now(dt.timezone.utc)
    from app.services.audit_service import record_audit
    record_audit(db, actor_user_id=admin.id, action="privacy_request_status_changed", resource_type="privacy_request", resource_id=item.id, metadata={"status": item.status})
    db.commit()
    return _serialize_request(item)
