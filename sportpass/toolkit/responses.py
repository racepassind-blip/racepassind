"""Small response helpers shared by HTTP Lambda adapters."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Mapping
from typing import Any

from .cache import CachePolicy


def stable_json(value: Mapping[str, Any]) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True, ensure_ascii=False)


def stable_etag(value: str | bytes) -> str:
    payload = value.encode("utf-8") if isinstance(value, str) else value
    digest = hashlib.sha256(payload).hexdigest()
    return f'"{digest}"'


def json_response(
    status_code: int,
    body: Mapping[str, Any],
    *,
    request_id: str | None = None,
    cache_policy: CachePolicy | None = None,
    if_none_match: str | None = None,
) -> dict[str, Any]:
    """Build a sanitized API Gateway-compatible JSON response.

    ETags are only emitted for shared public projections. A 304 response still
    represents a Lambda invocation; it reduces payload transfer, not origin
    invocation count.
    """

    policy = cache_policy or CachePolicy.private()
    encoded = stable_json(body)
    headers = {
        "content-type": "application/json",
        "x-content-type-options": "nosniff",
        "x-request-id": request_id or uuid.uuid4().hex,
        **policy.headers(),
    }

    if policy.is_shared and status_code == 200:
        etag = stable_etag(encoded)
        headers["etag"] = etag
        if if_none_match and _etag_matches(if_none_match, etag):
            return {"statusCode": 304, "headers": headers, "body": ""}

    return {"statusCode": status_code, "headers": headers, "body": encoded}


def _etag_matches(value: str, etag: str) -> bool:
    return any(candidate.strip().removeprefix("W/") == etag for candidate in value.split(","))
