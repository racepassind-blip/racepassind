from __future__ import annotations

import json

from notification_service.notification_domain.templates import RenderedEmail
from notification_service.notification_providers import email as email_providers
from notification_service.notification_providers.email import ResendEmailProvider, SesEmailProvider


class FakeSes:
    def __init__(self) -> None:
        self.calls = []

    def send_email(self, **kwargs):
        self.calls.append(kwargs)
        return {"MessageId": "ses-message-1"}


def test_ses_adapter_keeps_provider_call_outside_domain_and_returns_message_id(monkeypatch):
    monkeypatch.setenv("NOTIFICATION_FROM_EMAIL", "noreply@sportpassindia.com")
    client = FakeSes()
    message = RenderedEmail("Subject", "Text", "<p>HTML</p>")

    result = SesEmailProvider(client).send(destination="runner@example.com", message=message, idempotency_key="job-1:1")

    assert result == "ses-message-1"
    assert client.calls[0]["Destination"] == {"ToAddresses": ["runner@example.com"]}


class FakeResendResponse:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, _limit):
        return json.dumps({"id": "resend-message-1"}).encode("utf-8")


def test_resend_uses_v1_api_key_and_separate_from_address(monkeypatch):
    requests = []
    monkeypatch.setattr(
        email_providers,
        "resend_environment",
        lambda: {"RESEND_API_KEY": "re_1234567890", "RESEND_FROM_EMAIL": "SportPass <resend@example.com>"},
    )
    monkeypatch.setattr(
        email_providers,
        "urlopen",
        lambda request, timeout: requests.append((request, timeout)) or FakeResendResponse(),
    )

    result = ResendEmailProvider().send(
        destination="runner@example.com",
        message=RenderedEmail("Subject", "Text", "<p>HTML</p>"),
        idempotency_key="job-1:1:resend",
    )

    request, timeout = requests[0]
    payload = json.loads(request.data)
    assert result == "resend-message-1"
    assert timeout == 8
    assert payload["from"] == "SportPass <resend@example.com>"
    assert payload["to"] == ["runner@example.com"]
    assert request.get_header("Authorization") == "Bearer re_1234567890"
