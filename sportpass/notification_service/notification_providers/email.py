"""Transactional email adapters for Amazon SES and Resend."""

from __future__ import annotations

import json
import os
import base64
from email.message import EmailMessage
from typing import Any, Protocol
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

if __package__ and __package__.startswith("notification_service"):
    from notification_service.notification_domain.errors import ProviderDeliveryError
    from notification_service.notification_domain.templates import RenderedEmail
    from notification_service.secrets import config_environment, resend_environment
else:
    from notification_domain.errors import ProviderDeliveryError
    from notification_domain.templates import RenderedEmail
    from secrets import config_environment, resend_environment


class EmailProvider(Protocol):
    def send(self, *, destination: str, message: RenderedEmail, idempotency_key: str) -> str: ...


class SesEmailProvider:
    def __init__(self, client: Any | None = None) -> None:
        self._client = client

    def send(self, *, destination: str, message: RenderedEmail, idempotency_key: str) -> str:
        client = self._client
        if client is None:
            import boto3

            client = boto3.client("sesv2")
        try:
            environment = config_environment()
            content: dict[str, Any]
            if message.attachments:
                content = {"Raw": {"Data": _raw_message(destination, message, environment, idempotency_key)}}
            else:
                content = {
                    "Simple": {
                        "Subject": {"Data": message.subject, "Charset": "UTF-8"},
                        "Body": {
                            "Text": {"Data": message.text_body, "Charset": "UTF-8"},
                            "Html": {"Data": message.html_body, "Charset": "UTF-8"},
                        },
                        "Headers": [{"Name": "X-SportPass-Notification", "Value": idempotency_key}],
                    }
                }
            response = client.send_email(
                FromEmailAddress=_from_address(environment),
                Destination={"ToAddresses": [destination]},
                ReplyToAddresses=_reply_to_addresses(environment),
                Content=content,
            )
        except Exception as error:  # pragma: no cover - AWS/provider boundary
            code = _aws_error_code(error)
            if code in {"MessageRejected", "InvalidParameterValue", "MailFromDomainNotVerifiedException"}:
                raise ProviderDeliveryError(f"email provider rejected the message ({code})", retryable=False) from error
            if code in {"Throttling", "TooManyRequestsException", "ServiceUnavailableException"}:
                raise ProviderDeliveryError(f"email provider is temporarily unavailable ({code})", retryable=True) from error
            detail = code or type(error).__name__
            raise ProviderDeliveryError(f"email provider outcome is ambiguous ({detail})", retryable=False, ambiguous=True) from error
        message_id = response.get("MessageId") if isinstance(response, dict) else None
        if not isinstance(message_id, str) or not message_id:
            raise ProviderDeliveryError("email provider response is incomplete", retryable=False, ambiguous=True)
        return message_id


class ResendEmailProvider:
    """Resend's HTTPS API adapter using the standard library only."""

    _endpoint = "https://api.resend.com/emails"

    def send(self, *, destination: str, message: RenderedEmail, idempotency_key: str) -> str:
        environment = resend_environment()
        api_key = _required_environment("RESEND_API_KEY", environment)
        payload: dict[str, object] = {
            "from": _resend_from_address(environment),
            "to": [destination],
            "subject": message.subject,
            "text": message.text_body,
            "html": message.html_body,
        }
        if message.attachments:
            payload["attachments"] = [
                {
                    "filename": attachment.filename,
                    "content": base64.b64encode(attachment.content).decode("ascii"),
                }
                for attachment in message.attachments
            ]
        reply_to = _reply_to_addresses(environment)
        if reply_to:
            payload["reply_to"] = reply_to
        request = Request(
            self._endpoint,
            data=json.dumps(payload, separators=(",", ":")).encode("utf-8"),
            headers={
                "authorization": f"Bearer {api_key}",
                "content-type": "application/json",
                "idempotency-key": idempotency_key,
                "x-sportpass-notification": idempotency_key,
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=8) as response:  # noqa: S310 - endpoint is fixed to Resend
                body = json.loads(response.read(32_768).decode("utf-8"))
        except HTTPError as error:  # pragma: no cover - provider boundary
            if error.code == 409 and _error_code(error) == "concurrent_idempotent_requests":
                raise ProviderDeliveryError("email provider is processing the message", retryable=True) from error
            if 400 <= error.code < 500:
                raise ProviderDeliveryError("email provider rejected the message", retryable=False) from error
            raise ProviderDeliveryError("email provider outcome is ambiguous", retryable=False, ambiguous=True) from error
        except (URLError, TimeoutError, OSError) as error:  # pragma: no cover - provider boundary
            raise ProviderDeliveryError("email provider outcome is ambiguous", retryable=False, ambiguous=True) from error
        except (UnicodeDecodeError, json.JSONDecodeError) as error:  # pragma: no cover - provider boundary
            raise ProviderDeliveryError("email provider response is incomplete", retryable=False, ambiguous=True) from error
        message_id = _resend_message_id(body)
        if message_id is None:
            raise ProviderDeliveryError("email provider response is incomplete", retryable=False, ambiguous=True)
        return message_id


def build_email_provider(provider_name: str | None = None) -> EmailProvider:
    """Select one configured provider; never fail over after an uncertain send."""

    configured = (provider_name or os.environ.get("NOTIFICATION_EMAIL_PROVIDER", "")).strip().lower()
    if not configured:
        configured = "resend" if os.environ.get("RESEND_SECRET_NAME", "").strip() else "ses"
    if configured == "ses":
        return SesEmailProvider()
    if configured == "resend":
        return ResendEmailProvider()
    raise RuntimeError("NOTIFICATION_EMAIL_PROVIDER must be ses or resend")


def _required_environment(name: str, environment: dict[str, str] | None = None) -> str:
    values = os.environ if environment is None else environment
    value = values.get(name)
    if not value:
        raise RuntimeError(f"missing required environment setting: {name}")
    return value


def _aws_error_code(error: Exception) -> str | None:
    response = getattr(error, "response", None)
    if not isinstance(response, dict):
        return None
    details = response.get("Error")
    if not isinstance(details, dict):
        return None
    code = details.get("Code")
    return code if isinstance(code, str) and code else None


def _reply_to_addresses(environment: dict[str, str] | None = None) -> list[str]:
    values = os.environ if environment is None else environment
    value = values.get("NOTIFICATION_REPLY_TO_EMAIL")
    return [value] if value else []


def _from_address(environment: dict[str, str]) -> str:
    address = _required_environment("NOTIFICATION_FROM_EMAIL", environment)
    name = environment.get("NOTIFICATION_SENDER_NAME", "").strip()
    if not name:
        return address
    if any(character in name for character in "\r\n<>"):
        raise ProviderDeliveryError("notification sender name is invalid", retryable=False)
    return f"{name} <{address}>"


def _resend_from_address(environment: dict[str, str]) -> str:
    """Return V1-compatible Resend sender syntax from the Resend secret."""

    address = _required_environment("RESEND_FROM_EMAIL", environment)
    if any(character in address for character in "\r\n"):
        raise ProviderDeliveryError("notification sender address is invalid", retryable=False)
    return address


def _error_code(error: HTTPError) -> str | None:
    try:
        body = json.loads(error.read(8_192).decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return body.get("name") if isinstance(body, dict) and isinstance(body.get("name"), str) else None


def _resend_message_id(body: object) -> str | None:
    if not isinstance(body, dict):
        return None
    value = body.get("id")
    return value if isinstance(value, str) and value else None


def _raw_message(destination: str, message: RenderedEmail, environment: dict[str, str], idempotency_key: str) -> bytes:
    raw = EmailMessage()
    raw["From"] = _from_address(environment)
    raw["To"] = destination
    raw["Subject"] = message.subject
    for reply_to in _reply_to_addresses(environment):
        raw["Reply-To"] = reply_to
    raw["X-SportPass-Notification"] = idempotency_key
    raw.set_content(message.text_body)
    raw.add_alternative(message.html_body, subtype="html")
    for attachment in message.attachments:
        maintype, subtype = attachment.content_type.split("/", 1)
        raw.add_attachment(
            attachment.content,
            maintype=maintype,
            subtype=subtype,
            filename=attachment.filename,
        )
    return raw.as_bytes()
