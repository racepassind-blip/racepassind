"""Resend email delivery over HTTPS."""
from __future__ import annotations

import base64
from email.message import Message

import httpx

from app.config import get_settings


class ResendDeliveryError(Exception):
    def __init__(self, message: str, reason: str = "UNKNOWN_ERROR"):
        super().__init__(message)
        self.reason = reason


def resend_api_configured() -> bool:
    settings = get_settings()
    return bool(getattr(settings, "resend_api_key", None) and getattr(settings, "resend_from_email", None))


def send_resend_message(message: Message) -> None:
    settings = get_settings()
    api_key = getattr(settings, "resend_api_key", None)
    from_email = getattr(settings, "resend_from_email", None)
    if not api_key or not from_email:
        raise ResendDeliveryError("Resend is not configured. Set RESEND_API_KEY and RESEND_FROM_EMAIL.", "AUTHENTICATION_FAILED")

    payload: dict = {
        "from": from_email,
        "to": [message.get("To")],
        "subject": message.get("Subject", ""),
    }
    plain_parts: list[str] = []
    html_parts: list[str] = []
    attachments: list[dict] = []
    for part in message.walk():
        if part.is_multipart():
            continue
        disposition = part.get_content_disposition()
        content = part.get_payload(decode=True) or b""
        if disposition == "attachment":
            attachments.append({"filename": part.get_filename() or "attachment", "content": base64.b64encode(content).decode("ascii")})
        elif part.get_content_type() == "text/html":
            html_parts.append(content.decode(part.get_content_charset() or "utf-8", errors="replace"))
        elif part.get_content_type() == "text/plain":
            plain_parts.append(content.decode(part.get_content_charset() or "utf-8", errors="replace"))
    if plain_parts:
        payload["text"] = "\n".join(plain_parts)
    if html_parts:
        payload["html"] = "\n".join(html_parts)
    if attachments:
        payload["attachments"] = attachments

    try:
        with httpx.Client(timeout=8.0) as client:
            response = client.post(
                "https://api.resend.com/emails",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json=payload,
            )
    except httpx.RequestError as exc:
        raise ResendDeliveryError("Could not reach Resend. Check the provider status and retry.", "API_CONNECTION_FAILED") from exc
    if response.status_code in (401, 403):
        raise ResendDeliveryError("Resend authorization failed. Check RESEND_API_KEY and the verified sender domain.", "AUTHENTICATION_FAILED")
    if response.status_code == 429:
        raise ResendDeliveryError("Resend rate limit reached. Try again later.", "PROVIDER_LIMIT_REACHED")
    if not response.is_success:
        raise ResendDeliveryError(f"Resend could not send the email (HTTP {response.status_code}).")
    try:
        data = response.json()
    except ValueError as exc:
        raise ResendDeliveryError("Resend returned an invalid response.") from exc
    if not isinstance(data, dict) or not data.get("id"):
        raise ResendDeliveryError("Resend did not confirm delivery.")
