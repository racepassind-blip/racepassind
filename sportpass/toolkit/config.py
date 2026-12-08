"""Fail-closed environment parsing for Lambda configuration."""

from __future__ import annotations

import os
from collections.abc import Mapping


class ConfigurationError(ValueError):
    """Raised when required deployment configuration is missing or invalid."""


def required_text(name: str, environ: Mapping[str, str] | None = None) -> str:
    source = os.environ if environ is None else environ
    value = source.get(name, "").strip()
    if not value:
        raise ConfigurationError(f"{name} is required")
    return value


def optional_int(
    name: str,
    *,
    default: int,
    minimum: int = 0,
    maximum: int | None = None,
    environ: Mapping[str, str] | None = None,
) -> int:
    source = os.environ if environ is None else environ
    raw = source.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw)
    except ValueError as error:
        raise ConfigurationError(f"{name} must be an integer") from error
    if value < minimum or (maximum is not None and value > maximum):
        bounds = f"at least {minimum}" if maximum is None else f"between {minimum} and {maximum}"
        raise ConfigurationError(f"{name} must be {bounds}")
    return value
