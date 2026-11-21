from infra.cloud_preflight import validate_cloud_environment


def _valid_environment() -> dict[str, str]:
    return {
        "SPORTPASS_ALLOWED_ORIGIN": "https://dev.sportpassindia.com",
        "SPORTPASS_BUDGET_ALERT_EMAIL": "owner@sportpassindia.com",
        "TICKET_SIGNING_SECRET_NAME": "sportpass/dev/core/ticket-signing",
        "PAYMENT_PROVIDER": "cashfree",
        "CASHFREE_ENVIRONMENT": "sandbox",
        "CASHFREE_SECRET_NAME": "sportpass/dev/payments/cashfree",
        "PAYMENT_MERCHANT_ACCOUNT_ID": "cashfree-client",
        "PAYMENT_RETURN_URL": "https://dev.sportpassindia.com/checkout",
        "NOTIFICATION_FROM_EMAIL": "notification@sportpassindia.com",
        "WHATSAPP_SECRET_NAME": "sportpass/dev/notifications/whatsapp",
    }


def test_cloud_environment_passes_without_secret_values() -> None:
    assert validate_cloud_environment(_valid_environment(), stage="dev", services=("notifications", "payments", "core")) == []


def test_cloud_environment_rejects_raw_secret_values() -> None:
    environment = _valid_environment()
    environment["CASHFREE_CLIENT_SECRET"] = "must-not-be-in-github"
    assert validate_cloud_environment(environment, stage="dev", services=("payments",)) == [
        "CASHFREE_CLIENT_SECRET must not be set; use CASHFREE_SECRET_NAME"
    ]


def test_cloud_environment_is_dev_only() -> None:
    errors = validate_cloud_environment(_valid_environment(), stage="prod", services=("core",))
    assert errors == ["cloud deployment is limited to the dev stage"]


def test_cloud_environment_rejects_local_origin() -> None:
    environment = _valid_environment()
    environment["SPORTPASS_ALLOWED_ORIGIN"] = "http://localhost:5174"
    assert validate_cloud_environment(environment, stage="dev", services=("core",)) == [
        "SPORTPASS_ALLOWED_ORIGIN must be a non-local HTTPS origin for cloud dev"
    ]


def test_cloud_environment_requires_paid_checkout_configuration() -> None:
    environment = _valid_environment()
    del environment["PAYMENT_MERCHANT_ACCOUNT_ID"]
    del environment["PAYMENT_RETURN_URL"]
    errors = validate_cloud_environment(environment, stage="dev", services=("core",))
    assert errors == [
        "PAYMENT_MERCHANT_ACCOUNT_ID is required",
        "PAYMENT_RETURN_URL is required",
    ]
