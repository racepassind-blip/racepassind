"""WhatsApp Business Cloud API webhook ingress."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import datetime as dt
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import PlainTextResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_authorized_event, require_csrf, require_roles
from app.config import get_settings
from app.services.registration_service import registration_query
from app.services.ticket_pdf_service import build_ticket_pdf
from app.services.ticket_service import verified_ticket_qr_payload
from app.services.whatsapp_service import WhatsAppCloudClient, WhatsAppError, WhatsAppProviderError, normalize_whatsapp_recipient, send_ticket_document
from db import get_db
from models import Registration, User, WhatsAppMessage

router = APIRouter()
logger = logging.getLogger("uvicorn.error.whatsapp.webhook")


def verify_meta_signature(raw_body: bytes, signature: str | None, app_secret: str | None) -> bool:
    """Verify Meta's X-Hub-Signature-256 header against the raw request body."""
    if not signature or not app_secret or not signature.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(
        app_secret.encode("utf-8"), raw_body, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, signature)


@router.get("/whatsapp/webhook", include_in_schema=False)
def verify_whatsapp_webhook(
    mode: str | None = Query(default=None, alias="hub.mode"),
    verify_token: str | None = Query(default=None, alias="hub.verify_token"),
    challenge: str | None = Query(default=None, alias="hub.challenge"),
):
    """Complete Meta's webhook subscription challenge."""
    configured_token = get_settings().whatsapp_webhook_verify_token
    if (
        mode != "subscribe"
        or not challenge
        or not configured_token
        or not verify_token
        or not hmac.compare_digest(verify_token, configured_token)
    ):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Webhook verification failed")
    return PlainTextResponse(challenge)


_STATUS_RANK = {"queued": 0, "accepted": 1, "sent": 2, "failed": 3, "delivered": 4, "read": 5}


def _webhook_time(value: object) -> dt.datetime:
    try:
        return dt.datetime.fromtimestamp(int(str(value)), tz=dt.timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return dt.datetime.now(dt.timezone.utc)


def _apply_webhook_status(db: Session, status_payload: dict) -> None:
    provider_id = status_payload.get("id")
    next_status = status_payload.get("status")
    if not isinstance(provider_id, str) or not provider_id or not isinstance(next_status, str) or next_status not in {"sent", "delivered", "read", "failed"}:
        return
    # Serialize competing notifications and refresh any cached ORM instance.
    message = db.scalar(select(WhatsAppMessage).where(
        WhatsAppMessage.provider_message_id == provider_id
    ).with_for_update().execution_options(populate_existing=True))
    if message is None:
        # The send response may not have committed its ID yet. Do not ACK and
        # permanently lose the notification; allow the provider to retry.
        raise HTTPException(status_code=503, detail="Message correlation pending", headers={"Retry-After": "5"})
    # Meta can retry or deliver notifications out of order; never move a
    # successfully read/delivered message backwards because of a stale retry.
    if _STATUS_RANK[next_status] <= _STATUS_RANK.get(message.status, 0):
        return
    event_time = _webhook_time(status_payload.get("timestamp"))
    if next_status == "failed":
        errors = status_payload.get("errors")
        error = errors[0] if isinstance(errors, list) and errors and isinstance(errors[0], dict) else {}
        message.provider_error_code = str(error.get("code")) if error.get("code") is not None else None
        message.provider_error_message = "WhatsApp delivery failed"
        message.failure_stage = "delivery"
        message.failed_at = event_time
    elif next_status == "delivered":
        message.delivered_at = event_time
    elif next_status == "read":
        message.read_at = event_time
    if next_status in {"delivered", "read"}:
        message.provider_error_code = None
        message.provider_error_message = None
        message.failure_stage = None
        message.failed_at = None
    if _STATUS_RANK.get(next_status, 0) >= _STATUS_RANK.get(message.status, 0):
        message.status = next_status
        logger.info("whatsapp_delivery_update attempt_id=%s registration_id=%s status=%s", message.id, message.registration_id, next_status)


@router.post("/whatsapp/webhook", include_in_schema=False)
async def receive_whatsapp_webhook(request: Request, db: Session = Depends(get_db)):
    """Authenticate and acknowledge WhatsApp delivery/status notifications."""
    raw_body = await request.body()
    settings = get_settings()
    if not verify_meta_signature(
        raw_body,
        request.headers.get("x-hub-signature-256"),
        settings.whatsapp_app_secret,
    ):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Webhook signature verification failed")

    try:
        payload = json.loads(raw_body)
    except (TypeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid webhook payload") from exc
    if not isinstance(payload, dict) or payload.get("object") != "whatsapp_business_account":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid WhatsApp webhook payload")

    entries = payload.get("entry") or []
    if not isinstance(entries, list):
        raise HTTPException(status_code=400, detail="Invalid webhook entries")
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        for change in entry.get("changes") or []:
            value = change.get("value", {}) if isinstance(change, dict) else {}
            for status_payload in (value.get("statuses") or []) if isinstance(value, dict) else []:
                if isinstance(status_payload, dict):
                    _apply_webhook_status(db, status_payload)
    db.commit()
    logger.info("whatsapp_webhook_received", extra={"entry_count": len(entries)})
    return {"received": True}


def _registration_phone(registration: Registration) -> str | None:
    responses = registration.responses or {}
    return (
        registration.participant.phone
        or responses.get("phone")
        or responses.get("whatsapp")
        or responses.get("guardian_phone")
    )


def _message_id(result: dict) -> str:
    messages = result.get("messages") if isinstance(result, dict) else None
    value = messages[0].get("id") if isinstance(messages, list) and messages and isinstance(messages[0], dict) else None
    if not isinstance(value, str) or not value:
        raise WhatsAppProviderError("WhatsApp did not return a message ID")
    return value


@router.post("/whatsapp/registrations/{registration_id}/ticket")
def send_registration_ticket(
    registration_id: UUID,
    user: User = Depends(require_roles("organizer", "admin")),
    _: None = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict:
    """Generate and send one confirmed ticket PDF through WhatsApp Cloud API."""
    registration = db.scalar(registration_query().where(Registration.id == registration_id))
    if registration is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Registration not found")
    event = get_authorized_event(db, user, registration.event_id)
    if registration.status not in {"confirmed", "checked_in"}:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Only a confirmed ticket can be sent")

    recipient = _registration_phone(registration)
    try:
        normalized_recipient = normalize_whatsapp_recipient(
            recipient,
            default_country_code=get_settings().whatsapp_default_country_code,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

    qr_payload = verified_ticket_qr_payload(registration)
    if not qr_payload:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="The ticket credential is temporarily unavailable")
    message = WhatsAppMessage(
        registration_id=registration.id,
        event_id=registration.event_id,
        triggered_by_user_id=user.id,
        message_type="template_document",
        recipient_phone=normalized_recipient,
        status="queued",
    )
    db.add(message)
    db.commit()
    try:
        pdf = build_ticket_pdf(registration, event, qr_payload)
        reference = registration.registration_reference or str(registration.id)
        filename = f"sportpass-ticket-{reference}.pdf"
        result = send_ticket_document(
            recipient=normalized_recipient,
            filename=filename,
            pdf=pdf,
            reference=reference,
        )
        message_id = _message_id(result)
    except WhatsAppError as exc:
        message.status = "failed"
        message.failure_stage = "provider"
        message.failed_at = dt.datetime.now(dt.timezone.utc)
        if isinstance(exc, WhatsAppProviderError):
            message.provider_error_code = exc.code
            message.provider_error_message = "WhatsApp provider rejected or could not confirm the request"
        db.commit()
        detail = str(exc)
        if isinstance(exc, WhatsAppProviderError) and exc.code:
            detail = f"WhatsApp rejected the message (Meta error {exc.code}): {detail}"
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=detail) from exc
    except (RuntimeError, ValueError) as exc:
        message.status = "failed"
        message.failure_stage = "generation"
        message.provider_error_message = "Ticket generation failed"
        message.failed_at = dt.datetime.now(dt.timezone.utc)
        db.commit()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="The ticket could not be generated") from exc

    message.provider_message_id = message_id
    message.status = "accepted"
    message.accepted_at = dt.datetime.now(dt.timezone.utc)
    db.commit()
    return {"status": "accepted", "messageId": message_id, "recipient": normalized_recipient}


@router.post("/whatsapp/registrations/{registration_id}/test-template")
def send_registration_test_template(
    registration_id: UUID,
    user: User = Depends(require_roles("organizer", "admin")),
    __: None = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict:
    """Send Meta's configured text-only test template to a registration phone."""
    registration = db.scalar(registration_query().where(Registration.id == registration_id))
    if registration is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Registration not found")
    get_authorized_event(db, user, registration.event_id)
    if registration.status not in {"confirmed", "checked_in"}:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Only a confirmed registration can be tested")
    template_name = get_settings().whatsapp_test_template_name
    if not template_name:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="WHATSAPP_TEST_TEMPLATE_NAME is not configured")
    try:
        normalized_recipient = normalize_whatsapp_recipient(
            _registration_phone(registration),
            default_country_code=get_settings().whatsapp_default_country_code,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

    message = WhatsAppMessage(
        registration_id=registration.id,
        event_id=registration.event_id,
        triggered_by_user_id=user.id,
        message_type="test_template",
        recipient_phone=normalized_recipient,
        status="queued",
    )
    db.add(message)
    db.commit()
    try:
        result = WhatsAppCloudClient().send_template(
            recipient=normalized_recipient,
            template_name=template_name,
            language=get_settings().whatsapp_ticket_template_language,
        )
        message_id = _message_id(result)
    except WhatsAppError as exc:
        message.status = "failed"
        message.failure_stage = "provider"
        message.failed_at = dt.datetime.now(dt.timezone.utc)
        if isinstance(exc, WhatsAppProviderError):
            message.provider_error_code = exc.code
            message.provider_error_message = "WhatsApp provider rejected or could not confirm the request"
        db.commit()
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc

    message.provider_message_id = message_id
    message.status = "accepted"
    message.accepted_at = dt.datetime.now(dt.timezone.utc)
    db.commit()
    return {
        "status": "accepted",
        "messageId": message_id,
        "recipient": normalized_recipient,
        "template": template_name,
    }
