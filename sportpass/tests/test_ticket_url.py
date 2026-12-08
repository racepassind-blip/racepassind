from __future__ import annotations

from backend.integration.notification_intent import ticket_url


def test_ticket_url_uses_dev_site_for_dev_stage(monkeypatch):
    monkeypatch.delenv("SPORTPASS_PUBLIC_SITE_URL", raising=False)
    monkeypatch.setenv("SPORTPASS_STAGE", "dev")

    assert ticket_url("registration-1", "access token") == (
        "https://dev.sportpassindia.com/ticket/registration-1#access_token=access%20token"
    )


def test_ticket_url_keeps_production_site_for_production_stage(monkeypatch):
    monkeypatch.delenv("SPORTPASS_PUBLIC_SITE_URL", raising=False)
    monkeypatch.setenv("SPORTPASS_STAGE", "prod")

    assert ticket_url("registration-1") == "https://sportpassindia.com/ticket/registration-1"


def test_ticket_url_allows_an_explicit_site_origin(monkeypatch):
    monkeypatch.setenv("SPORTPASS_PUBLIC_SITE_URL", "https://dev.sportpassindia.com/")
    monkeypatch.setenv("SPORTPASS_STAGE", "prod")

    assert ticket_url("registration-1") == "https://dev.sportpassindia.com/ticket/registration-1"
