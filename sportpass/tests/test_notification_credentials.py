from __future__ import annotations

import json

import pytest

from backend.api import admin
from backend.integration import notification_credentials as credentials


class _Secrets:
    def __init__(self, documents: dict[str, dict[str, str] | None]) -> None:
        self.documents = documents
        self.puts: list[tuple[str, dict[str, str]]] = []

    def get_secret_value(self, *, SecretId: str):
        document = self.documents.get(SecretId)
        if document is None:
            error = RuntimeError("missing")
            error.response = {"Error": {"Code": "ResourceNotFoundException"}}
            raise error
        return {"SecretString": json.dumps(document)}

    def put_secret_value(self, *, SecretId: str, SecretString: str):
        document = json.loads(SecretString)
        self.documents[SecretId] = document
        self.puts.append((SecretId, document))

    def create_secret(self, **kwargs):
        name = kwargs["Name"]
        if name in self.documents and self.documents[name] is not None:
            error = RuntimeError("exists")
            error.response = {"Error": {"Code": "ResourceExistsException"}}
            raise error
        self.documents[name] = json.loads(kwargs["SecretString"])

    def tag_resource(self, **kwargs):
        return None


def _documents() -> dict[str, dict[str, str]]:
    return {"config": {}, "resend": {}, "whatsapp": {}}


def test_provider_credentials_are_merged_and_never_returned(monkeypatch):
    client = _Secrets(_documents())
    monkeypatch.setattr(credentials, "_client", lambda: client)
    monkeypatch.setenv("NOTIFICATION_CONFIG_SECRET_NAME", "config")
    monkeypatch.setenv("NOTIFICATION_RESEND_SECRET_NAME", "resend")
    monkeypatch.setenv("NOTIFICATION_WHATSAPP_SECRET_NAME", "whatsapp")

    result = credentials.update_credentials(
        {
            "from_email": "notifications@example.com",
            "reply_to_email": "support@example.com",
            "sender_name": "SportPass India",
            "resend_api_key": "re_1234567890",
            "resend_from_email": "SportPass <resend@example.com>",
            "whatsapp_access_token": "x" * 24,
            "whatsapp_phone_number_id": "123456789",
            "whatsapp_graph_version": "v20.0",
        },
        "admin@example.com",
    )

    assert result["config"]["configured"] is True
    assert result["resend"]["configured"] is True
    assert result["whatsapp"]["configured"] is True
    assert "notifications@example.com" not in json.dumps(result)
    assert "re_1234567890" not in json.dumps(result)
    assert "resend@example.com" not in json.dumps(result)
    assert "x" * 24 not in json.dumps(result)
    assert client.documents["config"]["NOTIFICATION_FROM_EMAIL"] == "notifications@example.com"
    assert client.documents["resend"]["RESEND_API_KEY"] == "re_1234567890"
    assert client.documents["resend"]["RESEND_FROM_EMAIL"] == "SportPass <resend@example.com>"
    assert client.documents["whatsapp"]["WHATSAPP_ACCESS_TOKEN"] == "x" * 24


def test_provider_credentials_provision_missing_secrets_on_first_save(monkeypatch):
    client = _Secrets({"config": {}, "resend": None, "whatsapp": {}})
    monkeypatch.setattr(credentials, "_client", lambda: client)
    monkeypatch.setenv("NOTIFICATION_CONFIG_SECRET_NAME", "config")
    monkeypatch.setenv("NOTIFICATION_RESEND_SECRET_NAME", "resend")
    monkeypatch.setenv("NOTIFICATION_WHATSAPP_SECRET_NAME", "whatsapp")

    assert credentials.credential_status()["resend"]["provisioned"] is False
    result = credentials.update_credentials(
        {"resend_api_key": "re_1234567890", "resend_from_email": "resend@example.com"},
        "admin",
    )

    assert result["resend"]["configured"] is True
    assert set(client.documents) == {"config", "resend", "whatsapp"}


def test_provider_credentials_can_clear_optional_fields(monkeypatch):
    client = _Secrets(
        {
            "config": {"NOTIFICATION_FROM_EMAIL": "notifications@example.com", "NOTIFICATION_REPLY_TO_EMAIL": "support@example.com"},
            "resend": {"RESEND_API_KEY": "re_1234567890", "RESEND_FROM_EMAIL": "resend@example.com"},
            "whatsapp": {"WHATSAPP_ACCESS_TOKEN": "x" * 24, "WHATSAPP_PHONE_NUMBER_ID": "123456789", "WHATSAPP_GRAPH_VERSION": "v20.0"},
        }
    )
    monkeypatch.setattr(credentials, "_client", lambda: client)
    monkeypatch.setenv("NOTIFICATION_CONFIG_SECRET_NAME", "config")
    monkeypatch.setenv("NOTIFICATION_RESEND_SECRET_NAME", "resend")
    monkeypatch.setenv("NOTIFICATION_WHATSAPP_SECRET_NAME", "whatsapp")

    result = credentials.update_credentials(
        {"clear_reply_to_email": True, "clear_resend_api_key": True, "clear_resend_from_email": True},
        "admin",
    )

    assert result["config"]["configured"] is True
    assert result["config"]["fields"]["NOTIFICATION_REPLY_TO_EMAIL"] is False
    assert result["resend"]["configured"] is False
    assert "NOTIFICATION_REPLY_TO_EMAIL" not in client.documents["config"]
    assert "RESEND_API_KEY" not in client.documents["resend"]
    assert "RESEND_FROM_EMAIL" not in client.documents["resend"]


def test_resend_requires_both_api_key_and_from_address(monkeypatch):
    client = _Secrets({"config": {}, "resend": {"RESEND_API_KEY": "re_1234567890"}, "whatsapp": {}})
    monkeypatch.setattr(credentials, "_client", lambda: client)
    monkeypatch.setenv("NOTIFICATION_CONFIG_SECRET_NAME", "config")
    monkeypatch.setenv("NOTIFICATION_RESEND_SECRET_NAME", "resend")
    monkeypatch.setenv("NOTIFICATION_WHATSAPP_SECRET_NAME", "whatsapp")

    assert credentials.credential_status()["resend"]["configured"] is False


def test_enabling_delivery_requires_only_the_selected_ready_channels(monkeypatch):
    monkeypatch.setattr(
        admin,
        "credential_status",
        lambda: {
            "config": {"configured": False},
            "resend": {"configured": True},
            "whatsapp": {"configured": True},
        },
    )

    admin._require_communication_credentials("resend", None, True)
    with pytest.raises(ValueError, match="SES sender configuration"):
        admin._require_communication_credentials("ses", None, False)
