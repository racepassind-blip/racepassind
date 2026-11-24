"""Meta WhatsApp Cloud API adapter with a fixed provider destination."""

from __future__ import annotations

import json
import os
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

if __package__ and __package__.startswith("notification_service"):
    from notification_service.notification_domain.errors import ProviderDeliveryError
    from notification_service.notification_domain.templates import RenderedWhatsApp
    from notification_service.secrets import whatsapp_environment
else:
    from notification_domain.errors import ProviderDeliveryError
    from notification_domain.templates import RenderedWhatsApp
    from secrets import whatsapp_environment


class WhatsAppProvider:
    def send(self, *, destination: str, message: RenderedWhatsApp, idempotency_key: str) -> str: ...


class MetaWhatsAppProvider:
    def send(self, *, destination: str, message: RenderedWhatsApp, idempotency_key: str) -> str:
        environment = whatsapp_environment()
        token = _required_environment("WHATSAPP_ACCESS_TOKEN", environment)
        phone_number_id = _required_environment("WHATSAPP_PHONE_NUMBER_ID", environment)
        version = _required_environment(
            "WHATSAPP_GRAPH_API_VERSION",
            environment,
            aliases=("WHATSAPP_GRAPH_VERSION",),
        )
        url = f"https://graph.facebook.com/{version}/{phone_number_id}/messages"
        payload = {
            "messaging_product": "whatsapp",
            "to": destination,
            "type": "template",
            "template": {
                "name": message.template_name,
                "language": {"code": message.language_code},
                "components": [{"type": "body", "parameters": [{"type": "text", "text": value} for value in message.parameters]}],
            },
        }
        request = Request(
            url,
            data=json.dumps(payload, separators=(",", ":")).encode("utf-8"),
            headers={
                "authorization": f"Bearer {token}",
                "content-type": "application/json",
                "x-sportpass-notification": idempotency_key,
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=8) as response:  # noqa: S310 - URL is fixed to Meta's allowlisted origin
                body = json.loads(response.read(32_768).decode("utf-8"))
        except HTTPError as error:  # pragma: no cover - provider boundary
            if 400 <= error.code < 500:
                raise ProviderDeliveryError("WhatsApp provider rejected the message", retryable=False) from error
            raise ProviderDeliveryError("WhatsApp provider outcome is ambiguous", retryable=False, ambiguous=True) from error
        except (URLError, TimeoutError, OSError) as error:  # pragma: no cover - provider boundary
            raise ProviderDeliveryError("WhatsApp provider outcome is ambiguous", retryable=False, ambiguous=True) from error
        message_id = _message_id(body)
        if message_id is None:
            raise ProviderDeliveryError("WhatsApp provider response is incomplete", retryable=False, ambiguous=True)
        return message_id


def _required_environment(name: str, environment: dict[str, str], *, aliases: tuple[str, ...] = ()) -> str:
    value = environment.get(name)
    if not value:
        value = next((environment.get(alias) for alias in aliases if environment.get(alias)), None)
    if not value:
        raise RuntimeError(f"missing required environment setting: {name}")
    return value


def _message_id(body: object) -> str | None:
    if not isinstance(body, dict):
        return None
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages or not isinstance(messages[0], dict):
        return None
    value = messages[0].get("id")
    return value if isinstance(value, str) and value else None
