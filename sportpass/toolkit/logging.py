"""Structured logging helpers with conservative redaction."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping
from typing import Any


_SENSITIVE_KEY = re.compile(
    r"(?:authorization|cookie|password|passwd|secret|token|signature|signed.?url|client.?secret|access.?key|private.?key)",
    re.IGNORECASE,
)
_SENSITIVE_VALUE = re.compile(r"(?:Bearer\s+|sig=|X-Amz-Signature=|token=)[^\s&,]+", re.IGNORECASE)


def redact(value: Any, *, key: str | None = None) -> Any:
    if key and _SENSITIVE_KEY.search(key):
        return "[REDACTED]"
    if isinstance(value, Mapping):
        return {str(item_key): redact(item_value, key=str(item_key)) for item_key, item_value in value.items()}
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, tuple):
        return [redact(item) for item in value]
    if isinstance(value, str):
        return _SENSITIVE_VALUE.sub("[REDACTED]", value)
    return value


def log_event(logger: logging.Logger, event_name: str, **fields: Any) -> None:
    payload = {"event": event_name, **redact(fields)}
    logger.info(json.dumps(payload, separators=(",", ":"), sort_keys=True, default=str))
