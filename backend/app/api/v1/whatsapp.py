"""WhatsApp Business Cloud API webhook ingress."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging

from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import PlainTextResponse

from app.config import get_settings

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
