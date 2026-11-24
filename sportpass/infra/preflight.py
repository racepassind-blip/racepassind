"""Validate deployment inputs without printing secret values."""

from __future__ import annotations

import argparse
import os
import re
from collections.abc import Mapping, Sequence
from urllib.parse import urlparse


SUPPORTED_SERVICES = frozenset({"core", "payments", "notifications"})
PLACEHOLDER_MARKERS = ("replace-me", "replace-after-deploy", "generate-a-long-random-secret")
EMAIL_PATTERN = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


def validate_environment(
    environment: Mapping[str, str],
    *,
    stage: str,
    services: Sequence[str],
) -> list[str]:
    """Return safe-to-display deployment configuration errors."""

    errors: list[str] = []
    selected_services = set(services)
    unknown_services = sorted(selected_services - SUPPORTED_SERVICES)
    if unknown_services:
        errors.append(f"unsupported service(s): {', '.join(unknown_services)}")
    if stage not in {"dev", "staging", "prod"}:
        errors.append("stage must be one of: dev, staging, prod")

    if "core" in selected_services:
        _require(environment, "SPORTPASS_ALLOWED_ORIGIN", errors)
        _validate_origin(environment.get("SPORTPASS_ALLOWED_ORIGIN", ""), stage, errors)
        _require_email(environment, "SPORTPASS_BUDGET_ALERT_EMAIL", errors)
        _validate_positive_number(environment, "SPORTPASS_MONTHLY_BUDGET_USD", errors, default="10")
        _validate_secret(environment, "TICKET_SIGNING_SECRET", errors)

    if "payments" in selected_services:
        provider = environment.get("PAYMENT_PROVIDER", "cashfree").strip().lower()
        if provider != "cashfree":
            errors.append("PAYMENT_PROVIDER must be cashfree")
        payment_environment = environment.get("CASHFREE_ENVIRONMENT", "sandbox").strip().lower()
        if payment_environment not in {"sandbox", "production"}:
            errors.append("CASHFREE_ENVIRONMENT must be sandbox or production")
        _require_real_value(environment, "CASHFREE_CLIENT_ID", errors)
        _require_real_value(environment, "CASHFREE_CLIENT_SECRET", errors)

    if "notifications" in selected_services:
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
    parser = argparse.ArgumentParser(description="Check SportPass deployment environment")
    parser.add_argument("--stage", required=True, choices=("dev", "staging", "prod"))
    parser.add_argument(
        "--services",
        default="core,payments,notifications",
        help="comma-separated services: core,payments,notifications",
    )
    args = parser.parse_args()
    services = tuple(item.strip() for item in args.services.split(",") if item.strip())
    errors = validate_environment(os.environ, stage=args.stage, services=services)
    if errors:
        print(f"Deployment preflight failed for {args.stage}:")
        for error in errors:
            print(f"- {error}")
        return 1
    print(f"Deployment preflight passed for {args.stage}: {', '.join(services)}")
    return 0


def _require(environment: Mapping[str, str], name: str, errors: list[str]) -> None:
    if not environment.get(name, "").strip():
        errors.append(f"{name} is required")


def _require_real_value(environment: Mapping[str, str], name: str, errors: list[str]) -> None:
    value = environment.get(name, "").strip()
    if not value:
        errors.append(f"{name} is required")
    elif any(marker in value.lower() for marker in PLACEHOLDER_MARKERS):
        errors.append(f"{name} still contains a placeholder")


def _require_email(environment: Mapping[str, str], name: str, errors: list[str]) -> None:
    value = environment.get(name, "").strip()
    if not value:
        errors.append(f"{name} is required")
    else:
        _validate_email(value, name, errors)


def _validate_email(value: str, name: str, errors: list[str]) -> None:
    if not EMAIL_PATTERN.fullmatch(value) or value.lower().endswith("@example.com"):
        errors.append(f"{name} must be a real email address")


def _validate_origin(value: str, stage: str, errors: list[str]) -> None:
    if not value:
        return
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.query or parsed.fragment:
        errors.append("SPORTPASS_ALLOWED_ORIGIN must be a single http(s) origin")
        return
    local_origin = parsed.hostname in {"localhost", "127.0.0.1"}
    if stage in {"staging", "prod"} and (parsed.scheme != "https" or local_origin):
        errors.append("SPORTPASS_ALLOWED_ORIGIN must use HTTPS outside dev")


def _validate_positive_number(
    environment: Mapping[str, str],
    name: str,
    errors: list[str],
    *,
    default: str,
) -> None:
    value = environment.get(name, default).strip()
    try:
        amount = float(value)
    except ValueError:
        errors.append(f"{name} must be a positive number")
        return
    if amount <= 0:
        errors.append(f"{name} must be a positive number")


def _validate_secret(environment: Mapping[str, str], name: str, errors: list[str]) -> None:
    value = environment.get(name, "").strip()
    if not value:
        errors.append(f"{name} is required")
    elif len(value) < 32:
        errors.append(f"{name} must contain at least 32 characters")
    elif any(marker in value.lower() for marker in PLACEHOLDER_MARKERS):
        errors.append(f"{name} still contains a placeholder")


def _validate_secret_name(value: str, name: str, errors: list[str]) -> None:
    if not re.fullmatch(r"^[A-Za-z0-9/_+=.@-]{1,512}$", value) or value.lower() in {"replace-me", "generate-a-long-random-secret"}:
        errors.append(f"{name} must be a real Secrets Manager name")


if __name__ == "__main__":
    raise SystemExit(main())
