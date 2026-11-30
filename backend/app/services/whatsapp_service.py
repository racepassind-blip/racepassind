"""Outbound WhatsApp Cloud API integration."""
from __future__ import annotations

import datetime as dt
import logging
import re

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.config import Settings, get_settings
from app.services.ticket_pdf_service import build_ticket_pdf
from app.services.ticket_service import verified_ticket_qr_payload
from models import Event, Registration, WhatsAppMessage, EmailLog

# Reuse the server's console handler so INFO lifecycle events are visible
# alongside Uvicorn access logs without enabling verbose HTTP-client logging.
logger = logging.getLogger("uvicorn.error.whatsapp")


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
                "whatsapp_provider_rejected status=%s code=%s",
                response.status_code,
                code,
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


def _registration_phone(registration: Registration) -> str | None:
    responses = registration.responses or {}
    participant_phone = registration.participant.phone if registration.participant is not None else None
    return (
        participant_phone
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


def send_registration_confirmation_whatsapp(db: Session, registration: Registration) -> bool:
    # Serialize the durable claim on the registration before contacting Meta.
    db.scalar(select(Registration).where(Registration.id == registration.id).with_for_update())
    existing = db.scalar(select(WhatsAppMessage).where(
        WhatsAppMessage.registration_id == registration.id,
        WhatsAppMessage.message_type == "auto_confirmation",
    ).limit(1))
    if existing is not None:
        logger.info("whatsapp_confirmation_existing registration_id=%s attempt_id=%s status=%s", registration.id, existing.id, existing.status)
        db.commit()
        return True  # The recovery worker owns this attempt, including fallback.
    if registration.status not in {"confirmed", "checked_in"}:
        db.commit()
        return False
    message = WhatsAppMessage(registration_id=registration.id, event_id=registration.event_id,
        message_type="auto_confirmation", recipient_phone="", status="queued")
    db.add(message)
    db.commit()
    logger.info("whatsapp_confirmation_started registration_id=%s attempt_id=%s", registration.id, message.id)
    try:
        accepted = _send_registration_confirmation_whatsapp(db, registration, message)
        if not accepted and message.status != "uncertain":
            message.status = "failed"
            message.failed_at = dt.datetime.now(dt.timezone.utc)
            db.commit()
        return True  # Durable workflow owns email fallback as well.
    except Exception as exc:
        db.rollback()
        logger.warning("whatsapp_confirmation_uncertain registration_id=%s error_type=%s", registration.id, type(exc).__name__)
        # A crash/unknown response is recovered after the delivery deadline.
        return True


def _send_registration_confirmation_whatsapp(db: Session, registration: Registration, message) -> bool:
    """Try to send a confirmed registration ticket through WhatsApp.

    The message is recorded before the Meta request and moved to ``accepted``
    only after Meta returns a provider message ID. Any configuration,
    generation, normalization, or provider failure returns ``False`` so the
    caller can use the email fallback. Delivery/read/failure webhooks continue
    to update the persisted WhatsApp message after acceptance.
    """
    if registration.status not in {"confirmed", "checked_in"}:
        return False

    event = db.scalar(
        select(Event)
        .options(selectinload(Event.organization))
        .where(Event.id == registration.event_id)
    )
    if event is None:
        logger.warning("whatsapp_confirmation_skipped registration_id=%s reason=event_missing", registration.id)
        return False

    settings = get_settings()
    if not settings.whatsapp_ticket_template_name:
        logger.warning("whatsapp_confirmation_skipped registration_id=%s reason=template_not_configured", registration.id)
        return False
    try:
        WhatsAppCloudClient(settings)
    except WhatsAppError:
        logger.warning("whatsapp_confirmation_skipped registration_id=%s reason=credentials_or_api_version_invalid", registration.id)
        return False

    try:
        recipient = normalize_whatsapp_recipient(
            _registration_phone(registration),
            default_country_code=settings.whatsapp_default_country_code,
        )
    except ValueError:
        logger.warning("whatsapp_confirmation_skipped registration_id=%s reason=phone_missing_or_invalid", registration.id)
        return False

    try:
        qr_payload = verified_ticket_qr_payload(registration)
    except (RuntimeError, ValueError):
        logger.warning("whatsapp_confirmation_skipped registration_id=%s reason=ticket_signing_unavailable", registration.id)
        # A missing/invalid ticket credential should use the email path rather
        # than blocking the registration confirmation.
        return False
    if not qr_payload:
        logger.warning("whatsapp_confirmation_skipped registration_id=%s reason=ticket_credential_unavailable", registration.id)
        return False

    message.recipient_phone = recipient
    db.commit()

    try:
        pdf = build_ticket_pdf(registration, event, qr_payload)
        reference = registration.registration_reference or str(registration.id)
        result = send_ticket_document(
            recipient=recipient,
            filename=f"sportpass-ticket-{reference}.pdf",
            pdf=pdf,
            reference=reference,
        )
        message_id = _message_id(result)
    except WhatsAppError as exc:
        message.status = "uncertain" if isinstance(exc, WhatsAppProviderError) and exc.code is None else "failed"
        logger.warning("whatsapp_confirmation_provider_result registration_id=%s attempt_id=%s status=%s error_type=%s", registration.id, message.id, message.status, type(exc).__name__)
        message.failure_stage = "provider"
        message.failed_at = dt.datetime.now(dt.timezone.utc)
        if isinstance(exc, WhatsAppProviderError):
            message.provider_error_code = exc.code
            message.provider_error_message = "WhatsApp provider rejected or could not confirm the request"
        db.commit()
        return False
    except (RuntimeError, ValueError):
        message.status = "failed"
        logger.warning("whatsapp_confirmation_failed registration_id=%s attempt_id=%s reason=ticket_generation", registration.id, message.id)
        message.failure_stage = "generation"
        message.provider_error_message = "Ticket generation failed"
        message.failed_at = dt.datetime.now(dt.timezone.utc)
        db.commit()
        return False
    except Exception as exc:
        # Keep the notification fallback resilient to unexpected PDF or client
        # errors without exposing provider details in logs or persisted state.
        logger.warning(
            "registration_whatsapp_send_failed registration_id=%s error_type=%s",
            registration.id,
            type(exc).__name__,
        )
        message.status = "failed"
        message.failure_stage = "generation"
        message.provider_error_message = "Ticket generation or delivery failed"
        message.failed_at = dt.datetime.now(dt.timezone.utc)
        db.commit()
        return False

    message.provider_message_id = message_id
    message.status = "accepted"
    message.accepted_at = dt.datetime.now(dt.timezone.utc)
    db.commit()
    logger.info("whatsapp_confirmation_accepted registration_id=%s attempt_id=%s", registration.id, message.id)
    return True


def recover_confirmation_fallbacks(session_factory):
    """Recover failed or unconfirmed automatic sends after ten minutes.

    A late WhatsApp delivery can still overlap email; never retry an ambiguous
    WhatsApp submission. Email provider ambiguity keeps its existing safeguards.
    """
    from app.services.email_service import _deliver_existing_log
    now = dt.datetime.now(dt.timezone.utc)
    cutoff = now - dt.timedelta(minutes=10)
    with session_factory() as db:
        ids = list(db.scalars(select(WhatsAppMessage.id).where(
            WhatsAppMessage.message_type == "auto_confirmation",
            WhatsAppMessage.status.notin_(["delivered", "read", "fallback_done"]),
            (WhatsAppMessage.status == "failed") | (WhatsAppMessage.created_at <= cutoff),
        ).order_by(WhatsAppMessage.created_at).limit(100)))
    for identifier in ids:
        with session_factory() as db:
            try:
                message = db.get(WhatsAppMessage, identifier)
                registration = db.scalar(select(Registration).where(
                    Registration.id == message.registration_id).with_for_update())
                db.refresh(message)
                if message.status in {"delivered", "read", "fallback_done"}:
                    continue
                if registration is None or registration.status not in {"confirmed", "checked_in"}:
                    continue
                recipient = (registration.responses or {}).get("email") or (registration.participant.email if registration.participant else None)
                if not recipient:
                    continue
                log = db.scalar(select(EmailLog).where(
                    EmailLog.reference_type == "REGISTRATION",
                    EmailLog.reference_id == str(registration.id),
                    EmailLog.email_type.in_(["REGISTRATION_CONFIRMATION", "REGISTRATION_APPROVED"]),
                ).order_by(EmailLog.created_at.desc()).limit(1))
                if log is None:
                    log = EmailLog(recipient=recipient, event_id=registration.event_id,
                        subject="Your registration ticket", email_type="REGISTRATION_CONFIRMATION",
                        reference_type="REGISTRATION", reference_id=str(registration.id), status="pending_limit")
                    db.add(log)
                elif log.status in {"skipped_whatsapp", "skipped_disabled"}:
                    log.status = "pending_limit"
                elif log.status != "pending_limit":
                    message.status = "fallback_done"
                    db.commit()
                    continue
                db.commit()
                result = _deliver_existing_log(db, log)
                logger.info("whatsapp_email_fallback_result registration_id=%s attempt_id=%s email_status=%s", registration.id, message.id, result.status)
                registration.email_status = result.status
                if log.status in {"sent", "failed"}:
                    message.status = "fallback_done"
                db.commit()
            except Exception as exc:
                db.rollback()
                logger.warning("confirmation_fallback_failed error_type=%s", type(exc).__name__)
