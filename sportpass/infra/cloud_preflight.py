"""Validate the cloud-only dev deployment without reading secret values."""

from __future__ import annotations

import argparse
import os
import re
from collections.abc import Mapping, Sequence
from urllib.parse import urlparse


SECRET_NAME_PATTERN = re.compile(r"^[A-Za-z0-9/_+=.@-]{1,512}$")
EMAIL_PATTERN = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
SUPPORTED_SERVICES = frozenset({"core", "payments", "notifications"})


def validate_cloud_environment(
    environment: Mapping[str, str],
    *,
    stage: str,
    services: Sequence[str],
) -> list[str]:
    """Return safe-to-display errors for a GitHub Actions deployment."""

    errors: list[str] = []
    selected_services = set(services)
    if stage != "dev":
        errors.append("cloud deployment is limited to the dev stage")
    unknown_services = sorted(selected_services - SUPPORTED_SERVICES)
    if unknown_services:
        errors.append(f"unsupported service(s): {', '.join(unknown_services)}")

    forbidden_secret_values = {
        "TICKET_SIGNING_SECRET": "TICKET_SIGNING_SECRET_NAME",
        "CASHFREE_CLIENT_ID": "CASHFREE_SECRET_NAME",
        "CASHFREE_CLIENT_SECRET": "CASHFREE_SECRET_NAME",
        "WHATSAPP_ACCESS_TOKEN": "NOTIFICATION_WHATSAPP_SECRET_NAME",
        "RESEND_API_KEY": "NOTIFICATION_RESEND_SECRET_NAME",
    }
    for raw_name, name_setting in forbidden_secret_values.items():
        if environment.get(raw_name, "").strip():
            errors.append(f"{raw_name} must not be set; use {name_setting}")

    if "core" in selected_services:
        _require(environment, "SPORTPASS_ALLOWED_ORIGIN", errors)
        _validate_origin(environment.get("SPORTPASS_ALLOWED_ORIGIN", ""), errors)
        _require_email(environment, "SPORTPASS_BUDGET_ALERT_EMAIL", errors)
        _require_secret_name(environment, "TICKET_SIGNING_SECRET_NAME", errors)
        _require(environment, "PAYMENT_MERCHANT_ACCOUNT_ID", errors)
        _require_url(environment, "PAYMENT_RETURN_URL", errors)
        payment_environment = environment.get("CASHFREE_ENVIRONMENT", "sandbox").strip().lower()
        if payment_environment not in {"sandbox", "production"}:
            errors.append("CASHFREE_ENVIRONMENT must be sandbox or production")

    if "payments" in selected_services:
        if environment.get("PAYMENT_PROVIDER", "cashfree").strip().lower() != "cashfree":
            errors.append("PAYMENT_PROVIDER must be cashfree")
        if environment.get("CASHFREE_ENVIRONMENT", "sandbox").strip().lower() not in {"sandbox", "production"}:
            errors.append("CASHFREE_ENVIRONMENT must be sandbox or production")
        _require_secret_name(environment, "CASHFREE_SECRET_NAME", errors)

    if "notifications" in selected_services:
        # Sender/provider credentials are provisioned by the Notifications
        # stack and configured through the V2 admin UI. Legacy environment
        # values remain supported as non-secret fallbacks, but are optional.
        from_email = environment.get("NOTIFICATION_FROM_EMAIL", "").strip()
        if from_email:
            _validate_email(from_email, "NOTIFICATION_FROM_EMAIL", errors)
        email_provider = environment.get("NOTIFICATION_EMAIL_PROVIDER", "ses").strip().lower()
        if email_provider not in {"ses", "resend"}:
            errors.append("NOTIFICATION_EMAIL_PROVIDER must be ses or resend")
        for name in ("NOTIFICATION_CONFIG_SECRET_NAME", "NOTIFICATION_RESEND_SECRET_NAME", "NOTIFICATION_WHATSAPP_SECRET_NAME"):
            value = environment.get(name, "").strip()
            if value:
                _validate_secret_name(value, name, errors)
        reply_to = environment.get("NOTIFICATION_REPLY_TO_EMAIL", "").strip()
        if reply_to:
            _validate_email(reply_to, "NOTIFICATION_REPLY_TO_EMAIL", errors)
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description="Check the cloud-only SportPass dev environment")
    parser.add_argument("--stage", required=True, choices=("dev", "staging", "prod"))
    parser.add_argument(
        "--services",
        default="notifications,payments,core",
        help="comma-separated services: notifications,payments,core",
    )
    args = parser.parse_args()
    services = tuple(item.strip() for item in args.services.split(",") if item.strip())
    errors = validate_cloud_environment(os.environ, stage=args.stage, services=services)
    if errors:
        print(f"Cloud deployment preflight failed for {args.stage}:")
        for error in errors:
            print(f"- {error}")
        return 1
    print(f"Cloud deployment preflight passed for {args.stage}: {', '.join(services)}")
    return 0


def _require(environment: Mapping[str, str], name: str, errors: list[str]) -> None:
    if not environment.get(name, "").strip():
        errors.append(f"{name} is required")


def _require_secret_name(environment: Mapping[str, str], name: str, errors: list[str]) -> None:
    value = environment.get(name, "").strip()
    if not value:
        errors.append(f"{name} is required")
        return
    _validate_secret_name(value, name, errors)


def _validate_secret_name(value: str, name: str, errors: list[str]) -> None:
    if not SECRET_NAME_PATTERN.fullmatch(value) or value.lower() in {"replace-me", "generate-a-long-random-secret"}:
        errors.append(f"{name} must be a real Secrets Manager name")


def _require_email(environment: Mapping[str, str], name: str, errors: list[str]) -> None:
    value = environment.get(name, "").strip()
    if not value:
        errors.append(f"{name} is required")
    else:
        _validate_email(value, name, errors)


def _validate_email(value: str, name: str, errors: list[str]) -> None:
    if not EMAIL_PATTERN.fullmatch(value) or value.lower().endswith("@example.com"):
        errors.append(f"{name} must be a real email address")


def _validate_origin(value: str, errors: list[str]) -> None:
    if not value:
        return
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        errors.append("SPORTPASS_ALLOWED_ORIGIN must be a single http(s) origin")
    elif parsed.scheme != "https" or parsed.hostname in {"localhost", "127.0.0.1"}:
        errors.append("SPORTPASS_ALLOWED_ORIGIN must be a non-local HTTPS origin for cloud dev")


def _require_url(environment: Mapping[str, str], name: str, errors: list[str]) -> None:
    value = environment.get(name, "").strip()
    if not value:
        errors.append(f"{name} is required")
        return
    parsed = urlparse(value)
    if (
        parsed.scheme != "https"
        or not parsed.netloc
        or parsed.hostname in {"localhost", "127.0.0.1"}
        or parsed.query
        or parsed.fragment
    ):
        errors.append(f"{name} must be a non-local HTTPS URL")


if __name__ == "__main__":
    raise SystemExit(main())
