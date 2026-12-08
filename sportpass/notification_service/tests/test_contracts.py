from __future__ import annotations

import hashlib
import json

import pytest

from notification_service.notification_domain.contracts import NotificationEnvelope, SendNotificationCommand, parse_command
from notification_service.notification_domain.errors import NotificationCommandError, NotificationConflict
from notification_service.notification_domain.templates import render_email, render_whatsapp


def _raw_command() -> dict[str, object]:
    return {
        "template_id": "registration.confirmed",
        "template_version": 1,
        "channel": "email",
        "locale": "en-in",
        "purpose": "transactional",
        "recipient_ref": "user-1",
        "email": "runner@example.com",
        "phone": None,
        "variables": {
            "event_name": "Asha 5K",
            "participant_name": "Asha <Runner>",
            "order_id": "order-1",
            "ticket_url": "https://sportpassindia.com/tickets/reg-1",
        },
        "expires_at_epoch": 2_000_000_000,
        "dedupe_key": "registration-confirmed-reg-1",
    }


def _message() -> dict[str, object]:
    envelope = NotificationEnvelope(
        schema_version=1,
        command_id="command-1",
        product_id="sportpass",
        tenant_id="org-1",
        correlation_id="order-1",
        causation_id="outbox-1",
        occurred_at_epoch=1_700_000_000,
        idempotency_key="notification-command-1",
        payload_digest="0" * 64,
    )
    command = SendNotificationCommand.from_dict(_raw_command(), envelope)
    return {
        "command_type": "SendNotification",
        "envelope": {
            "schema_version": 1,
            "command_id": "command-1",
            "product_id": "sportpass",
            "tenant_id": "org-1",
            "correlation_id": "order-1",
            "causation_id": "outbox-1",
            "occurred_at_epoch": 1_700_000_000,
            "idempotency_key": "notification-command-1",
            "payload_digest": command.payload_digest,
        },
        "command": _raw_command(),
    }


def test_send_notification_contract_is_versioned_and_deterministic():
    first = parse_command(_message())
    second = parse_command(_message())

    assert isinstance(first, SendNotificationCommand)
    assert first.job_id == second.job_id
    assert first.recipient_hash == hashlib.sha256(b"runner@example.com").hexdigest()


def test_email_and_whatsapp_jobs_are_independent_for_same_dedupe_key():
    email = parse_command(_message())
    whatsapp_message = _message()
    whatsapp_command = whatsapp_message["command"]
    assert isinstance(whatsapp_command, dict)
    whatsapp_command.update({"channel": "whatsapp", "email": None, "phone": "+919876543210"})
    provisional_envelope = NotificationEnvelope.from_dict({**whatsapp_message["envelope"], "payload_digest": "0" * 64})
    provisional_command = SendNotificationCommand.from_dict(whatsapp_command, provisional_envelope)
    whatsapp_message["envelope"]["payload_digest"] = provisional_command.payload_digest
    whatsapp = parse_command(whatsapp_message)

    assert isinstance(email, SendNotificationCommand)
    assert isinstance(whatsapp, SendNotificationCommand)
    assert email.job_id != whatsapp.job_id


def test_changed_payload_digest_is_rejected():
    message = _message()
    envelope = message["envelope"]
    assert isinstance(envelope, dict)
    envelope["payload_digest"] = "f" * 64

    with pytest.raises(NotificationCommandError, match="payload digest"):
        parse_command(message)


def test_templates_escape_html_and_reject_untrusted_ticket_hosts():
    command = parse_command(_message())
    assert isinstance(command, SendNotificationCommand)
    email = render_email(command.template_id, command.template_version, command.locale, command.variables)
    assert "&lt;Runner&gt;" in email.html_body
    assert "<Runner>" not in email.html_body
    assert "Your PDF ticket is attached" in email.html_body

    bad_variables = dict(command.variables)
    bad_variables["ticket_url"] = "https://evil.example/ticket"
    with pytest.raises(NotificationCommandError, match="approved HTTPS URL"):
        render_email(command.template_id, command.template_version, command.locale, bad_variables)

    dev_variables = dict(command.variables)
    dev_variables["ticket_url"] = "https://dev.sportpassindia.com/ticket/reg-1#access_token=token"
    dev_email = render_email(command.template_id, command.template_version, command.locale, dev_variables)
    assert "https://dev.sportpassindia.com/ticket/reg-1#access_token=token" in dev_email.html_body


def test_paid_verification_templates_render_approval_and_rejection():
    common = {
        "applicant_name": "Asha <Runner>",
        "organization_name": "Asha Runners",
        "details": "Billing name not matching",
        "setup_url": "https://dev.sportpassindia.com/organizer?tab=organization#paid-verification",
    }
    rejected = render_email("organizer.paid_verification.rejected", 1, "en-in", common)
    assert "needs changes" in rejected.subject
    assert "Billing name not matching" in rejected.text_body
    assert "Organization:" not in rejected.text_body
    assert "org-1" not in rejected.html_body
    assert "Asha &lt;Runner&gt;" in rejected.html_body
    assert "Open payment access" in rejected.html_body

    approved = render_email(
        "organizer.paid_verification.verified",
        1,
        "en-in",
        {**common, "details": "Enabled payment methods: Direct UPI, Cashfree."},
    )
    assert "approved" in approved.subject
    assert "Enabled payment methods" in approved.text_body

    bad_url = {**common, "setup_url": "https://evil.example/organizer"}
    with pytest.raises(NotificationCommandError, match="setup_url is not an approved HTTPS URL"):
        render_email("organizer.paid_verification.rejected", 1, "en-in", bad_url)


def test_refund_review_and_organizer_outcome_templates_render():
    reviewed = render_email(
        "refund.reviewed",
        1,
        "en-in",
        {
            "event_name": "Asha <5K>",
            "participant_name": "Runner",
            "order_id": "order-1",
            "refund_status": "APPROVED",
            "refund_amount_display": "₹1,200.00",
            "reviewer_note": "Approved after review",
        },
    )
    assert "approved" in reviewed.subject
    assert "Asha &lt;5K&gt;" in reviewed.html_body
    assert "Approved after review" in reviewed.text_body

    confirmed = render_email(
        "organizer.refund.confirmed",
        1,
        "en-in",
        {
            "event_name": "Asha 5K",
            "organizer_name": "Organizer",
            "participant_name": "Runner",
            "order_id": "order-1",
            "refund_amount_display": "₹1,200.00",
        },
    )
    assert "completed" in confirmed.subject

    failed = render_email(
        "organizer.refund.failed",
        1,
        "en-in",
        {
            "event_name": "Asha 5K",
            "organizer_name": "Organizer",
            "participant_name": "Runner",
            "order_id": "order-1",
            "refund_status": "NEEDS_REVIEW",
            "refund_amount_display": "₹1,200.00",
        },
    )
    assert "needs attention" in failed.subject
    assert "NEEDS_REVIEW" in failed.text_body


def test_email_ticket_attachment_reference_is_allowlisted():
    raw = _raw_command()
    raw["attachment"] = {
        "bucket": "sportpass-dev-tickets",
        "key": "tickets/org-1/reg-1/ticket-v1.pdf",
        "filename": "sportpass-reg-1.pdf",
        "content_type": "application/pdf",
    }
    envelope = NotificationEnvelope(
        schema_version=1,
        command_id="command-attachment",
        product_id="sportpass",
        tenant_id="org-1",
        correlation_id="order-1",
        causation_id="outbox-1",
        occurred_at_epoch=1_700_000_000,
        idempotency_key="notification-attachment",
        payload_digest="0" * 64,
    )

    command = SendNotificationCommand.from_dict(raw, envelope)

    assert command.attachment is not None
    assert command.attachment.key == "tickets/org-1/reg-1/ticket-v1.pdf"


def test_whatsapp_template_uses_allowlisted_ordered_parameters():
    command = parse_command(_message())
    assert isinstance(command, SendNotificationCommand)
    whatsapp = render_whatsapp(command.template_id, command.template_version, command.locale, command.variables)
    assert whatsapp.template_name == "sportpass_registration_confirmed"
    assert whatsapp.language_code == "en_US"
    assert whatsapp.parameters[0] == "Asha 5K"


def test_email_and_whatsapp_use_saved_reference_and_old_jobs_still_render():
    command = parse_command(_message())
    variables = {**command.variables, "registration_reference": "SP-ABCD-2345"}
    email = render_email(command.template_id, command.template_version, command.locale, variables)
    whatsapp = render_whatsapp(command.template_id, command.template_version, command.locale, variables)
    assert "SP-ABCD-2345" in email.text_body
    assert "SP-ABCD-2345" in email.html_body
    assert whatsapp.parameters[2] == "SP-ABCD-2345"
    assert render_whatsapp(command.template_id, command.template_version, command.locale, command.variables).parameters[2] == command.variables["order_id"]


def test_application_emails_display_organization_name_without_internal_id():
    variables = {"applicant_name": "Asha", "organization_name": "Asha Events", "application_id": "application-long-internal-id", "reason": "Update the billing name", "status_url": "https://dev.sportpassindia.com/signup"}
    for decision in ("approved", "rejected", "changes_requested"):
        email = render_email(f"organizer.application.{decision}", 1, "en-in", variables)
        assert "Asha Events" in email.text_body
        assert "Asha Events" in email.html_body
        assert variables["application_id"] not in email.text_body
        assert variables["application_id"] not in email.html_body
