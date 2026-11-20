"""Amazon SES transactional email adapter."""

from __future__ import annotations

import os
from typing import Any, Protocol

if __package__ and __package__.startswith("notification_service"):
    from notification_service.notification_domain.errors import ProviderDeliveryError
    from notification_service.notification_domain.templates import RenderedEmail
else:
    from notification_domain.errors import ProviderDeliveryError
    from notification_domain.templates import RenderedEmail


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
            response = client.send_email(
                FromEmailAddress=_required_environment("NOTIFICATION_FROM_EMAIL"),
                Destination={"ToAddresses": [destination]},
                ReplyToAddresses=_reply_to_addresses(),
                Content={
                    "Simple": {
                        "Subject": {"Data": message.subject, "Charset": "UTF-8"},
                        "Body": {
                            "Text": {"Data": message.text_body, "Charset": "UTF-8"},
                            "Html": {"Data": message.html_body, "Charset": "UTF-8"},
                        },
                        "Headers": [{"Name": "X-SportPass-Notification", "Value": idempotency_key}],
                    }
                },
            )
        except Exception as error:  # pragma: no cover - AWS/provider boundary
            code = getattr(error, "response", {}).get("Error", {}).get("Code") if hasattr(error, "response") else None
            if code in {"MessageRejected", "InvalidParameterValue", "MailFromDomainNotVerifiedException"}:
                raise ProviderDeliveryError("email provider rejected the message", retryable=False) from error
            if code in {"Throttling", "TooManyRequestsException", "ServiceUnavailableException"}:
                raise ProviderDeliveryError("email provider is temporarily unavailable", retryable=True) from error
            raise ProviderDeliveryError("email provider outcome is ambiguous", retryable=False, ambiguous=True) from error
        message_id = response.get("MessageId") if isinstance(response, dict) else None
        if not isinstance(message_id, str) or not message_id:
            raise ProviderDeliveryError("email provider response is incomplete", retryable=False, ambiguous=True)
        return message_id


def _required_environment(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"missing required environment setting: {name}")
    return value


def _reply_to_addresses() -> list[str]:
    value = os.environ.get("NOTIFICATION_REPLY_TO_EMAIL")
    return [value] if value else []
