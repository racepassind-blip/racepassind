from __future__ import annotations

import json
from email import policy
from email.parser import BytesParser
import base64
from types import SimpleNamespace

import pytest

from notification_service.notification_domain.templates import RenderedEmail
from notification_service.notification_domain.templates import EmailAttachment
from notification_service.handlers.delivery import _load_attachments, _provider_idempotency_key
from notification_service.notification_providers import email as email_providers
from notification_service.notification_providers.email import ResendEmailProvider, SesEmailProvider
from notification_service.notification_domain.errors import ProviderDeliveryError


class FakeSes:
    def __init__(self) -> None:
        self.calls = []

    def send_email(self, **kwargs):
        self.calls.append(kwargs)
        return {"MessageId": "ses-message-1"}


def test_ses_adapter_keeps_provider_call_outside_domain_and_returns_message_id(monkeypatch):
    monkeypatch.setenv("NOTIFICATION_FROM_EMAIL", "noreply@sportpassindia.com")
    monkeypatch.delenv("NOTIFICATION_CONFIG_SECRET_NAME", raising=False)
    client = FakeSes()
    message = RenderedEmail("Subject", "Text", "<p>HTML</p>")

    result = SesEmailProvider(client).send(destination="runner@example.com", message=message, idempotency_key="job-1:1")

    assert result == "ses-message-1"
    assert client.calls[0]["Destination"] == {"ToAddresses": ["runner@example.com"]}


def test_ses_attachment_uses_multipart_raw_message(monkeypatch):
    monkeypatch.setenv("NOTIFICATION_FROM_EMAIL", "noreply@sportpassindia.com")
    monkeypatch.delenv("NOTIFICATION_CONFIG_SECRET_NAME", raising=False)
    client = FakeSes()
    message = RenderedEmail(
        "Subject",
        "Text",
        "<p>HTML</p>",
        attachments=(EmailAttachment("sportpass-reg-1.pdf", "application/pdf", b"%PDF-1.7 ticket"),),
    )

    result = SesEmailProvider(client).send(destination="runner@example.com", message=message, idempotency_key="job-attachment")

    parsed = BytesParser(policy=policy.default).parsebytes(client.calls[0]["Content"]["Raw"]["Data"])
    attachment = next(part for part in parsed.iter_attachments())
    assert result == "ses-message-1"
    assert parsed["X-SportPass-Notification"] == "job-attachment"
    assert attachment.get_filename() == "sportpass-reg-1.pdf"
    assert attachment.get_content_type() == "application/pdf"
    assert attachment.get_payload(decode=True) == b"%PDF-1.7 ticket"


def test_ses_provider_keeps_safe_error_code_in_delivery_state(monkeypatch):
    monkeypatch.setenv("NOTIFICATION_FROM_EMAIL", "noreply@sportpassindia.com")
    monkeypatch.delenv("NOTIFICATION_CONFIG_SECRET_NAME", raising=False)

    class RejectedSes:
        def send_email(self, **_kwargs):
            error = RuntimeError("provider rejected")
            error.response = {"Error": {"Code": "MessageRejected"}}
            raise error

    with pytest.raises(ProviderDeliveryError, match=r"rejected the message \(MessageRejected\)"):
        SesEmailProvider(RejectedSes()).send(
            destination="runner@example.com",
            message=RenderedEmail("Subject", "Text", "<p>HTML</p>"),
            idempotency_key="job-rejected",
        )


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
        message=RenderedEmail(
            "Subject",
            "Text",
            "<p>HTML</p>",
            attachments=(EmailAttachment("sportpass-reg-1.pdf", "application/pdf", b"%PDF-1.7 ticket"),),
        ),
        idempotency_key="job-1:1:resend",
    )

    request, timeout = requests[0]
    payload = json.loads(request.data)
    assert result == "resend-message-1"
    assert timeout == 8
    assert payload["from"] == "SportPass <resend@example.com>"
    assert payload["to"] == ["runner@example.com"]
    assert payload["attachments"][0]["filename"] == "sportpass-reg-1.pdf"
    assert base64.b64decode(payload["attachments"][0]["content"]) == b"%PDF-1.7 ticket"
    assert request.get_header("Authorization") == "Bearer re_1234567890"


def test_provider_idempotency_key_does_not_change_between_retries():
    first = _provider_idempotency_key("notif-job-1", "ses")
    retry = _provider_idempotency_key("notif-job-1", "ses")

    assert first == retry == "notif-job-1:ses"


def test_ticket_attachment_is_loaded_only_from_the_configured_private_bucket(monkeypatch):
    class Body:
        def read(self, _limit):
            return b"%PDF-1.7 ticket"

    class FakeS3:
        def get_object(self, **kwargs):
            assert kwargs == {"Bucket": "sportpass-dev-tickets", "Key": "tickets/org-1/reg-1/ticket-v1.pdf"}
            return {"Body": Body()}

    monkeypatch.setenv("TICKETS_BUCKET", "sportpass-dev-tickets")
    claim = SimpleNamespace(
        attachment_bucket="sportpass-dev-tickets",
        attachment_key="tickets/org-1/reg-1/ticket-v1.pdf",
        attachment_filename="sportpass-reg-1.pdf",
        attachment_content_type="application/pdf",
    )

    attachments = _load_attachments(claim, FakeS3())

    assert attachments[0].filename == "sportpass-reg-1.pdf"
    assert attachments[0].content == b"%PDF-1.7 ticket"
