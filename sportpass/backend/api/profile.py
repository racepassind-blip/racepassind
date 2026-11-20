"""Authenticated current-user profile endpoint."""

from __future__ import annotations

import json
import os
import uuid
from typing import Any

from backend.api.auth import require_authenticated
from backend.persistence.profile_service import sync_profile


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    request_id = _request_id(event, context)
    try:
        auth = require_authenticated(event)
        import boto3

        profile = sync_profile(
            boto3.client("dynamodb"),
            identity_table_name=_required_environment("IDENTITY_TABLE_NAME"),
            auth=auth,
        )
        return _response(
            200,
            {
                "userId": profile.user_id,
                "email": profile.email,
                "emailVerified": profile.email_verified,
                "displayName": profile.display_name,
                "locale": profile.locale,
                "roles": list(profile.roles),
            },
            request_id,
        )
    except PermissionError:
        return _response(401, {"code": "authentication_required", "message": "Authentication required"}, request_id)
    except Exception as error:  # pragma: no cover - AWS/runtime boundary
        print(json.dumps({"event": "profile_unexpected_error", "requestId": request_id, "errorType": type(error).__name__}))
        return _response(500, {"code": "internal_error", "message": "Unable to load profile"}, request_id)


def _required_environment(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"missing required environment setting: {name}")
    return value


def _response(status_code: int, body: dict[str, Any], request_id: str) -> dict[str, Any]:
    return {
        "statusCode": status_code,
        "headers": {
            "content-type": "application/json",
            "cache-control": "private, no-store",
            "x-content-type-options": "nosniff",
            "x-request-id": request_id,
        },
        "body": json.dumps(body, separators=(",", ":")),
    }


def _request_id(event: dict[str, Any], context: Any) -> str:
    request_context = event.get("requestContext")
    if isinstance(request_context, dict) and isinstance(request_context.get("requestId"), str):
        return request_context["requestId"]
    request_id = getattr(context, "aws_request_id", None)
    return request_id if isinstance(request_id, str) else uuid.uuid4().hex
