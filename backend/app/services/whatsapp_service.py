"""Outbound WhatsApp Cloud API integration."""
from __future__ import annotations

import logging
import re

import httpx

from app.config import Settings, get_settings

logger = logging.getLogger(__name__)


class WhatsAppError(RuntimeError):
    """Base class for safe, user-facing WhatsApp integration failures."""


class WhatsAppNotConfigured(WhatsAppError):
    """Raised when the server has not been given outbound API credentials."""


class WhatsAppProviderError(WhatsAppError):
    """Raised when Meta rejects a request or cannot be reached."""

    def __init__(self, message: str, *, code: object | None = None) -> None:
        super().__init__(message)
        self.code = str(code) if code is not None else None


def normalize_whatsapp_recipient(value: str | None, *, default_country_code: str = "91") -> str:
    """Return an E.164 recipient as digits, as required by Meta's API."""
    candidate = str(value or "").strip()
    if candidate.startswith("+"):
        candidate = candidate[1:]
    digits = re.sub(r"\D", "", candidate)
    country_code = re.sub(r"\D", "", default_country_code)
    if len(digits) == 10 and len(country_code) >= 1:
        digits = country_code + digits
    if not 8 <= len(digits) <= 15:
        raise ValueError("A valid WhatsApp phone number with country code is required")
    return digits


class WhatsAppCloudClient:
    def __init__(self, settings: Settings | None = None) -> None:
        settings = settings or get_settings()
        if not settings.whatsapp_access_token or not settings.whatsapp_phone_number_id:
            raise WhatsAppNotConfigured("WhatsApp outbound messaging is not configured")
        version = settings.whatsapp_graph_api_version.strip().strip("/")
        if not version or not re.fullmatch(r"v\d+\.\d+", version):
            raise WhatsAppNotConfigured("WHATSAPP_GRAPH_API_VERSION is invalid")
        self.base_url = f"https://graph.facebook.com/{version}"
        self.phone_number_id = settings.whatsapp_phone_number_id
        self.default_country_code = settings.whatsapp_default_country_code
        self.ticket_template_name = settings.whatsapp_ticket_template_name
        self.ticket_template_language = settings.whatsapp_ticket_template_language
        self.ticket_template_variable_name = settings.whatsapp_ticket_template_variable_name
        self.headers = {
            "Authorization": f"Bearer {settings.whatsapp_access_token}",
            "Accept": "application/json",
        }

    def _request(self, method: str, path: str, *, json_body: dict | None = None, data: dict | None = None, files=None) -> dict:
        try:
            with httpx.Client(base_url=self.base_url, timeout=15.0) as client:
                response = client.request(
                    method,
                    path,
                    headers=self.headers,
                    json=json_body,
                    data=data,
                    files=files,
                )
        except httpx.HTTPError as exc:
            logger.warning("whatsapp_provider_transport_error error_type=%s", type(exc).__name__)
            raise WhatsAppProviderError("WhatsApp is temporarily unavailable") from exc

        try:
            body = response.json()
        except ValueError as exc:
            logger.warning("whatsapp_provider_invalid_response status=%s", response.status_code)
            raise WhatsAppProviderError("WhatsApp returned an invalid response") from exc
        if response.status_code >= 400:
            error = body.get("error") if isinstance(body, dict) else None
            code = error.get("code") if isinstance(error, dict) else None
            provider_message = error.get("message") if isinstance(error, dict) else None
            logger.warning(
                "whatsapp_provider_rejected status=%s code=%s message=%s",
                response.status_code,
                code,
                provider_message or "unknown",
            )
            detail = provider_message if isinstance(provider_message, str) and provider_message else "WhatsApp rejected the message"
            raise WhatsAppProviderError(detail, code=code)
        if not isinstance(body, dict):
            raise WhatsAppProviderError("WhatsApp returned an invalid response")
        return body

    def upload_pdf(self, *, filename: str, pdf: bytes) -> str:
        body = self._request(
            "POST",
            f"/{self.phone_number_id}/media",
            data={"messaging_product": "whatsapp", "type": "application/pdf"},
            files={"file": (filename, pdf, "application/pdf")},
        )
        media_id = body.get("id")
        if not isinstance(media_id, str) or not media_id:
            raise WhatsAppProviderError("WhatsApp did not return a media ID")
        return media_id

    def send_document(self, *, recipient: str, media_id: str, filename: str, caption: str) -> dict:
        return self._request(
            "POST",
            f"/{self.phone_number_id}/messages",
            json_body={
                "messaging_product": "whatsapp",
                "recipient_type": "individual",
                "to": normalize_whatsapp_recipient(recipient, default_country_code=self.default_country_code),
                "type": "document",
                "document": {"id": media_id, "filename": filename, "caption": caption},
            },
        )

    def send_ticket_template(self, *, recipient: str, media_id: str, filename: str, reference: str) -> dict:
        """Send a ticket using an approved utility template.

        A document message is only valid inside an active 24-hour customer
        service window. Ticket sends are organizer-initiated, so production
        sends must use an approved template with a document header and one
        body variable containing the registration reference.
        """
        if not self.ticket_template_name:
            raise WhatsAppNotConfigured(
                "WHATSAPP_TICKET_TEMPLATE_NAME must name an approved Meta template"
            )
        if not self.ticket_template_language:
            raise WhatsAppNotConfigured("WHATSAPP_TICKET_TEMPLATE_LANGUAGE is required")
        return self.send_template(
            recipient=recipient,
            template_name=self.ticket_template_name,
            language=self.ticket_template_language,
            header_document={"id": media_id, "filename": filename},
            body_values=[reference],
            body_parameter_names=[self.ticket_template_variable_name],
        )

    def send_template(
        self,
        *,
        recipient: str,
        template_name: str,
        language: str,
        header_document: dict | None = None,
        body_values: list[str] | None = None,
        body_parameter_names: list[str] | None = None,
    ) -> dict:
        """Send a configured WhatsApp template message."""
        if not template_name:
            raise WhatsAppNotConfigured("A WhatsApp template name is required")
        if not language:
            raise WhatsAppNotConfigured("A WhatsApp template language is required")
        if body_parameter_names:
            invalid_names = [
                name for name in body_parameter_names
                if name and (len(name) > 20 or not re.fullmatch(r"[a-z0-9_]+", name))
            ]
            if invalid_names:
                raise WhatsAppNotConfigured(
                    "WhatsApp template variable names must use lowercase letters, numbers, "
                    "or underscores and be at most 20 characters"
                )
        components = []
        if header_document is not None:
            components.append({
                "type": "header",
                "parameters": [{"type": "document", "document": header_document}],
            })
        if body_values:
            components.append({
                "type": "body",
                "parameters": [
                    {
                        "type": "text",
                        "text": value,
                        **({"parameter_name": body_parameter_names[index]} if body_parameter_names and index < len(body_parameter_names) and body_parameter_names[index] else {}),
                    }
                    for index, value in enumerate(body_values)
                ],
            })
        template = {"name": template_name, "language": {"code": language}}
        if components:
            template["components"] = components
        return self._request(
            "POST",
            f"/{self.phone_number_id}/messages",
            json_body={
                "messaging_product": "whatsapp",
                "recipient_type": "individual",
                "to": normalize_whatsapp_recipient(recipient, default_country_code=self.default_country_code),
                "type": "template",
                "template": template,
            },
        )


def send_ticket_document(*, recipient: str, filename: str, pdf: bytes, reference: str) -> dict:
    client = WhatsAppCloudClient()
    media_id = client.upload_pdf(filename=filename, pdf=pdf)
    return client.send_ticket_template(
        recipient=recipient,
        media_id=media_id,
        filename=filename,
        reference=reference,
    )
