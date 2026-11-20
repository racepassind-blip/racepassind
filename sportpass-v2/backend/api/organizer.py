"""Organizer-scoped event roster read endpoint."""

from __future__ import annotations

import json
import os
import uuid
from typing import Any

from backend.api.auth import require_authenticated, require_organization_membership
from backend.domain.errors import DomainError, RegistrationUnavailable
from backend.persistence.registration_roster_service import list_event_registrations


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    request_id = _request_id(event, context)
    try:
        auth = require_authenticated(event)
        organization_id = _path_value(event, "organizationId")
        event_id = _path_value(event, "eventId")
        limit = _limit(event)
        cursor = _query_value(event, "cursor")
        import boto3

        dynamodb = boto3.client("dynamodb")
        require_organization_membership(
            dynamodb,
            identity_table_name=_required_environment("IDENTITY_TABLE_NAME"),
            auth=auth,
            organization_id=organization_id,
        )
        result = list_event_registrations(
            dynamodb,
            core_table_name=_required_environment("CORE_TABLE_NAME"),
            organization_id=organization_id,
            event_id=event_id,
            limit=limit,
            cursor=cursor,
        )
        return _response(200, result, request_id)
    except (ValueError, DomainError, PermissionError) as error:
        return _domain_error(error, request_id)
    except Exception as error:  # pragma: no cover - AWS/runtime boundary
        print(json.dumps({"event": "organizer_roster_unexpected_error", "requestId": request_id, "errorType": type(error).__name__}))
        return _response(500, {"code": "internal_error", "message": "Unable to load event registrations"}, request_id)


def _limit(event: dict[str, Any]) -> int:
    value = _query_value(event, "limit") or "50"
    try:
        parsed = int(value)
    except ValueError as error:
        raise ValueError("limit must be an integer") from error
    if not 1 <= parsed <= 100:
        raise ValueError("limit must be between 1 and 100")
    return parsed


def _query_value(event: dict[str, Any], name: str) -> str | None:
    query = event.get("queryStringParameters")
    if not isinstance(query, dict):
        return None
    value = query.get(name)
    return value if isinstance(value, str) and value else None


def _path_value(event: dict[str, Any], name: str) -> str:
    parameters = event.get("pathParameters")
    if not isinstance(parameters, dict):
        raise ValueError("request path is required")
    return _bounded_text(parameters.get(name), name, 1, 160)


def _bounded_text(value: Any, name: str, minimum: int, maximum: int) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    value = value.strip()
    if not minimum <= len(value) <= maximum:
        raise ValueError(f"{name} has an invalid length")
    return value


def _required_environment(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"missing required environment setting: {name}")
    return value


def _domain_error(error: Exception, request_id: str) -> dict[str, Any]:
    if isinstance(error, PermissionError):
        return _response(401, {"code": "authentication_required", "message": "Authentication required"}, request_id)
    if isinstance(error, RegistrationUnavailable):
        return _response(409, {"code": "roster_unavailable", "message": str(error)}, request_id)
    return _response(422, {"code": "invalid_request", "message": str(error)}, request_id)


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
    aws_request_id = getattr(context, "aws_request_id", None)
    return aws_request_id if isinstance(aws_request_id, str) else uuid.uuid4().hex
