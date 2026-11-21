"""Compatibility endpoints whose providers are optional in the V2 stack."""

from __future__ import annotations

import json
import os
import re
import uuid
from typing import Any

from backend.api.auth import require_authenticated


_VISITOR_ID = re.compile(r"^[A-Za-z0-9_-]{16,128}$")


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    request_id = _request_id(event, context)
    route = _route(event)
    try:
        if route == "POST /telemetry/page-view":
            # Keep public navigation independent from analytics persistence.
            # This validates the same contract as V1 and intentionally returns
            # no content when the optional observability store is absent.
            body = _json_body(event)
            visitor_id = body.get("visitorId")
            path = body.get("path")
            if isinstance(visitor_id, str) and _VISITOR_ID.fullmatch(visitor_id) and isinstance(path, str) and 1 <= len(path) <= 240:
                return _empty(204, request_id)
            return _empty(204, request_id)
        if route == "GET /push/public-key":
            enabled = bool(os.environ.get("VAPID_PUBLIC_KEY") and os.environ.get("VAPID_PRIVATE_KEY"))
            return _response(200, {"enabled": enabled, "publicKey": os.environ.get("VAPID_PUBLIC_KEY") if enabled else None}, request_id)
        if route == "GET /push/subscriptions/status":
            require_authenticated(event)
            return _response(200, {"eligible": False, "enabled": False}, request_id)
        if route == "POST /push/subscriptions":
            require_authenticated(event)
            return _response(503, {"code": "provider_unavailable", "message": "Push notifications are not configured"}, request_id)
        return _response(404, {"code": "not_found", "message": "Route not found"}, request_id)
    except PermissionError:
        return _response(401, {"code": "authentication_required", "message": "Authentication required"}, request_id)
    except (ValueError, TypeError):
        return _response(422, {"code": "invalid_request", "message": "Request is invalid"}, request_id)


def _json_body(event: dict[str, Any]) -> dict[str, Any]:
    raw = event.get("body")
    if not isinstance(raw, str):
        raise ValueError("body is required")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("body must be an object")
    return value


def _route(event: dict[str, Any]) -> str:
    route = event.get("routeKey")
    if isinstance(route, str):
        return route
    request_context = event.get("requestContext")
    http = request_context.get("http") if isinstance(request_context, dict) else None
    method = http.get("method") if isinstance(http, dict) else event.get("httpMethod")
    path = http.get("path") if isinstance(http, dict) else event.get("path")
    return f"{method.upper()} {path}" if isinstance(method, str) and isinstance(path, str) else ""


def _response(status_code: int, body: dict[str, Any], request_id: str) -> dict[str, Any]:
    return {"statusCode": status_code, "headers": {"content-type": "application/json", "cache-control": "no-store", "x-request-id": request_id}, "body": json.dumps(body, separators=(",", ":"))}


def _empty(status_code: int, request_id: str) -> dict[str, Any]:
    return {"statusCode": status_code, "headers": {"cache-control": "no-store", "x-request-id": request_id}, "body": ""}


def _request_id(event: dict[str, Any], context: Any) -> str:
    request_context = event.get("requestContext")
    if isinstance(request_context, dict) and isinstance(request_context.get("requestId"), str):
        return request_context["requestId"]
    aws_request_id = getattr(context, "aws_request_id", None)
    return aws_request_id if isinstance(aws_request_id, str) else uuid.uuid4().hex
