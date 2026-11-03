from __future__ import annotations

from dataclasses import replace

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
