"""WhatsApp Business Cloud API webhook ingress."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import PlainTextResponse
from sqlalchemy.orm import Session

from app.api.deps import get_authorized_event, require_csrf, require_roles
from app.config import get_settings
from app.services.registration_service import registration_query
from app.services.ticket_pdf_service import build_ticket_pdf
from app.services.ticket_service import verified_ticket_qr_payload
from app.services.whatsapp_service import WhatsAppError, WhatsAppProviderError, normalize_whatsapp_recipient, send_ticket_document
from db import get_db
from models import Registration, User

router = APIRouter()
logger = logging.getLogger(__name__)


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


@router.post("/whatsapp/webhook", include_in_schema=False)
async def receive_whatsapp_webhook(request: Request):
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

    # Acknowledge quickly. Delivery-status persistence and ticket retries belong
    # in a subsequent outbox/message-log implementation, not in Meta's request.
    logger.info("whatsapp_webhook_received", extra={"entry_count": len(payload.get("entry", []))})
    return {"received": True}


def _registration_phone(registration: Registration) -> str | None:
    responses = registration.responses or {}
    return (
        registration.participant.phone
        or responses.get("phone")
        or responses.get("whatsapp")
        or responses.get("guardian_phone")
    )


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
    try:
        pdf = build_ticket_pdf(registration, event, qr_payload)
        reference = registration.registration_reference or str(registration.id)
        filename = f"sportpass-ticket-{reference}.pdf"
        result = send_ticket_document(
            recipient=normalized_recipient,
            filename=filename,
            pdf=pdf,
            caption=f"Your SportPass India ticket for {event.name} ({reference})",
        )
    except WhatsAppError as exc:
        detail = str(exc)
        if isinstance(exc, WhatsAppProviderError) and exc.code:
            detail = f"WhatsApp rejected the message (Meta error {exc.code}): {detail}"
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=detail) from exc
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="The ticket could not be generated") from exc

    message_id = None
    messages = result.get("messages") if isinstance(result, dict) else None
    if isinstance(messages, list) and messages and isinstance(messages[0], dict):
        message_id = messages[0].get("id")
    return {"status": "sent", "messageId": message_id, "recipient": normalized_recipient}
