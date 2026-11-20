from __future__ import annotations

from infra.preflight import validate_environment


def _valid_environment() -> dict[str, str]:
    return {
        "SPORTPASS_ALLOWED_ORIGIN": "http://localhost:5173",
        "SPORTPASS_BUDGET_ALERT_EMAIL": "owner@domain.test",
        "SPORTPASS_MONTHLY_BUDGET_USD": "10",
        "TICKET_SIGNING_SECRET": "a" * 32,
        "CASHFREE_CLIENT_ID": "cashfree-client",
        "CASHFREE_CLIENT_SECRET": "cashfree-secret",
        "NOTIFICATION_FROM_EMAIL": "sender@domain.test",
    }


def test_valid_dev_environment_passes() -> None:
    assert validate_environment(_valid_environment(), stage="dev", services=("core", "payments", "notifications")) == []


def test_production_requires_https_origin() -> None:
    environment = _valid_environment()
    errors = validate_environment(environment, stage="prod", services=("core",))
    assert "SPORTPASS_ALLOWED_ORIGIN must use HTTPS outside dev" in errors


def test_missing_secret_is_reported_without_echoing_value() -> None:
    environment = _valid_environment()
    environment["TICKET_SIGNING_SECRET"] = "short"
    errors = validate_environment(environment, stage="dev", services=("core",))
    assert errors == ["TICKET_SIGNING_SECRET must contain at least 32 characters"]


def test_payment_placeholders_are_rejected() -> None:
    environment = _valid_environment()
    environment["CASHFREE_CLIENT_SECRET"] = "replace-me"
    errors = validate_environment(environment, stage="dev", services=("payments",))
    assert errors == ["CASHFREE_CLIENT_SECRET still contains a placeholder"]
