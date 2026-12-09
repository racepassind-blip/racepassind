"""Runtime access to Payments service secrets stored in Secrets Manager."""

from __future__ import annotations

import json
import os
from functools import lru_cache
from typing import Any


class SecretManagerError(RuntimeError):
    """Raised when a required provider secret cannot be loaded safely."""


class SecretConfigurationError(SecretManagerError):
    """Configuration must be corrected before a new checkout attempt."""


@lru_cache(maxsize=16)
def _secret_document(secret_name: str) -> dict[str, str]:
    if not secret_name.strip():
        raise SecretConfigurationError("secret name is not configured")
    try:
        import boto3

        response = boto3.client("secretsmanager").get_secret_value(SecretId=secret_name)
    except Exception as error:  # pragma: no cover - AWS/runtime boundary
        response = getattr(error, "response", {})
        code = response.get("Error", {}).get("Code") if isinstance(response, dict) else None
        if code in {"ResourceNotFoundException", "AccessDeniedException", "DecryptionFailure", "InvalidParameterException", "InvalidRequestException"}:
            raise SecretConfigurationError("secret configuration is unavailable") from error
        raise SecretManagerError("secret could not be loaded") from error
    value = response.get("SecretString") if isinstance(response, dict) else None
    if not isinstance(value, str):
        raise SecretConfigurationError("secret must contain a JSON document")
    try:
        decoded: Any = json.loads(value)
    except json.JSONDecodeError as error:
        raise SecretConfigurationError("secret must contain a JSON document") from error
    if not isinstance(decoded, dict) or any(not isinstance(key, str) or not isinstance(item, str) for key, item in decoded.items()):
        raise SecretConfigurationError("secret must contain string key-value pairs")
    return decoded


def cashfree_environment() -> dict[str, str]:
    """Merge non-secret provider settings with credentials loaded at runtime."""

    values = dict(os.environ)
    secret_name = os.environ.get("CASHFREE_SECRET_NAME", "").strip()
    if secret_name:
        values.update(_secret_document(secret_name))
    return values
