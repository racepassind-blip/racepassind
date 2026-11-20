from __future__ import annotations

import os

from notification_service.notification_providers.email import SesEmailProvider
from notification_service.notification_domain.templates import RenderedEmail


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
