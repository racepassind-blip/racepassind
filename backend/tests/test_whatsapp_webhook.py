from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import replace

from fastapi.testclient import TestClient

from app.api.v1 import whatsapp
from app.config import get_settings
from main import app


def test_meta_signature_verification_accepts_only_the_raw_body_and_secret() -> None:
    body = b'{"object":"whatsapp_business_account"}'
    secret = "app-secret"
    signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()

    assert whatsapp.verify_meta_signature(body, signature, secret)
    assert not whatsapp.verify_meta_signature(body + b" ", signature, secret)
    assert not whatsapp.verify_meta_signature(body, signature, "wrong-secret")
    assert not whatsapp.verify_meta_signature(body, None, secret)


def test_meta_verification_challenge_returns_the_challenge(monkeypatch) -> None:
    configured = replace(get_settings(), whatsapp_webhook_verify_token="test-verify-token")
    monkeypatch.setattr(whatsapp, "get_settings", lambda: configured)

    with TestClient(app) as client:
        response = client.get(
            "/api/v1/whatsapp/webhook",
            params={
                "hub.mode": "subscribe",
                "hub.verify_token": "test-verify-token",
                "hub.challenge": "meta-challenge-123",
            },
        )

    assert response.status_code == 200
    assert response.text == "meta-challenge-123"


def test_meta_webhook_requires_signature_and_acknowledges_valid_payload(monkeypatch) -> None:
    secret = "app-secret"
    configured = replace(get_settings(), whatsapp_app_secret=secret)
    monkeypatch.setattr(whatsapp, "get_settings", lambda: configured)
    body = json.dumps({"object": "whatsapp_business_account", "entry": []}).encode()
    signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()

    with TestClient(app) as client:
        unauthorized = client.post("/api/v1/whatsapp/webhook", content=body)
        accepted = client.post(
            "/api/v1/whatsapp/webhook",
            content=body,
            headers={"X-Hub-Signature-256": signature},
        )

    assert unauthorized.status_code == 401
    assert accepted.status_code == 200
    assert accepted.json() == {"received": True}
