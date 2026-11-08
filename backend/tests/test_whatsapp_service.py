from __future__ import annotations

from dataclasses import replace
from unittest.mock import patch

import pytest

from app.config import get_settings
from app.services.whatsapp_service import WhatsAppCloudClient, WhatsAppNotConfigured, normalize_whatsapp_recipient


def test_normalize_whatsapp_recipient_requires_country_code() -> None:
    assert normalize_whatsapp_recipient("+91 98765 43210") == "919876543210"
    assert normalize_whatsapp_recipient("98765 43210") == "919876543210"
    with pytest.raises(ValueError):
        normalize_whatsapp_recipient("98765")


def test_whatsapp_client_requires_outbound_credentials() -> None:
    configured = replace(get_settings(), whatsapp_access_token=None, whatsapp_phone_number_id=None)
    with pytest.raises(WhatsAppNotConfigured):
        WhatsAppCloudClient(configured)


def test_ticket_template_request_includes_document_header_and_reference() -> None:
    configured = replace(
        get_settings(),
        whatsapp_access_token="token",
        whatsapp_phone_number_id="phone-number-id",
        whatsapp_ticket_template_name="sportpass_ticket",
        whatsapp_ticket_template_language="en_US",
        whatsapp_ticket_template_variable_name="registration_ref",
    )
    client = WhatsAppCloudClient(configured)
    with patch.object(client, "_request", return_value={"messages": [{"id": "wamid.test"}]}) as request:
        result = client.send_ticket_template(
            recipient="9876543210",
            media_id="media.test",
            filename="ticket.pdf",
            reference="SPE-ABC123",
        )

    assert result["messages"][0]["id"] == "wamid.test"
    body = request.call_args.kwargs["json_body"]
    assert body["type"] == "template"
    assert body["to"] == "919876543210"
    assert body["template"]["name"] == "sportpass_ticket"
    assert body["template"]["components"][0]["parameters"][0]["document"] == {
        "id": "media.test",
        "filename": "ticket.pdf",
    }
    assert body["template"]["components"][1]["parameters"] == [{
        "type": "text",
        "text": "SPE-ABC123",
        "parameter_name": "registration_ref",
    }]


def test_template_rejects_parameter_names_longer_than_meta_limit() -> None:
    configured = replace(
        get_settings(),
        whatsapp_access_token="token",
        whatsapp_phone_number_id="phone-number-id",
    )
    client = WhatsAppCloudClient(configured)
    with pytest.raises(WhatsAppNotConfigured, match="at most 20 characters"):
        client.send_template(
            recipient="9876543210",
            template_name="sportpass_ticket",
            language="en_US",
            body_values=["SPE-ABC123"],
            body_parameter_names=["registration_reference"],
        )


def test_ticket_template_requires_approved_template_configuration() -> None:
    configured = replace(
        get_settings(),
        whatsapp_access_token="token",
        whatsapp_phone_number_id="phone-number-id",
        whatsapp_ticket_template_name=None,
    )
    client = WhatsAppCloudClient(configured)
    with pytest.raises(WhatsAppNotConfigured, match="WHATSAPP_TICKET_TEMPLATE_NAME"):
        client.send_ticket_template(
            recipient="9876543210",
            media_id="media.test",
            filename="ticket.pdf",
            reference="SPE-ABC123",
        )


def test_text_template_request_omits_components_when_template_has_no_variables() -> None:
    configured = replace(
        get_settings(),
        whatsapp_access_token="token",
        whatsapp_phone_number_id="phone-number-id",
    )
    client = WhatsAppCloudClient(configured)
    with patch.object(client, "_request", return_value={"messages": [{"id": "wamid.test"}]}) as request:
        client.send_template(
            recipient="9876543210",
            template_name="3p_direct_integration_test_template",
            language="en_US",
        )

    body = request.call_args.kwargs["json_body"]
    assert body["template"] == {
        "name": "3p_direct_integration_test_template",
        "language": {"code": "en_US"},
    }
