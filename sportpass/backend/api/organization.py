"""Organization and organizer-membership HTTP adapters."""

from __future__ import annotations

import base64
import json
import os
import uuid
from typing import Any

from backend.api.auth import require_authenticated, require_privileged_admin
from backend.domain.errors import DomainError, IdempotencyConflict, OrganizationConflict, OrganizationUnavailable
from backend.persistence.organization_service import (
    add_organizer_membership,
    create_organization,
    list_user_organizations,
)


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    request_id = _request_id(event, context)
    try:
        route = _route(event)

        if route == "GET /organizations":
            auth = require_authenticated(event)
            import boto3

            organizations = list_user_organizations(
                boto3.client("dynamodb"),
                identity_table_name=_required_environment("IDENTITY_TABLE_NAME"),
                user_id=auth.subject,
            )
            return _response(200, {"organizations": organizations}, request_id)

        if route == "POST /admin/organizations":
            auth = require_privileged_admin(event)
            body = _organization_payload(_json_body(event))
            import boto3

            result = create_organization(
                boto3.client("dynamodb"),
                core_table_name=_required_environment("CORE_TABLE_NAME"),
                actor_id=auth.subject,
                name=body["name"],
                slug=body["slug"],
                idempotency_key=_header(event, "idempotency-key"),
            )
            return _response(
                200 if result.reused_idempotent_result else 201,
                {
                    "organizationId": result.organization_id,
                    "name": result.name,
                    "slug": result.slug,
                    "status": "active",
                },
                request_id,
            )

        if route == "POST /admin/organizations/{organizationId}/memberships":
            auth = require_privileged_admin(event)
            body = _membership_payload(_json_body(event))
            import boto3

            dynamodb = boto3.client("dynamodb")
            result = add_organizer_membership(
                dynamodb,
                dynamodb,
                boto3.client("cognito-idp"),
                identity_table_name=_required_environment("IDENTITY_TABLE_NAME"),
                core_table_name=_required_environment("CORE_TABLE_NAME"),
                user_pool_id=_required_environment("COGNITO_USER_POOL_ID"),
                organization_id=_path_value(event, "organizationId"),
                user_id=body["userId"],
                actor_id=auth.subject,
                idempotency_key=_header(event, "idempotency-key"),
            )
            return _response(
                200 if result.reused_idempotent_result else 201,
                {
                    "organizationId": result.organization_id,
                    "userId": result.user_id,
                    "role": result.role,
                    "status": result.status,
                },
                request_id,
            )

        return _response(404, {"code": "not_found", "message": "Route not found"}, request_id)
    except (ValueError, DomainError, PermissionError) as error:
        return _domain_error(error, request_id)
    except Exception as error:  # pragma: no cover - provider/runtime boundary
        if type(error).__name__ == "TransactionCanceledException":
            return _response(409, {"code": "organization_changed", "message": "Organization state changed; retry the command"}, request_id)
        print(json.dumps({
            "event": "organization_unexpected_error",
            "requestId": request_id,
            "errorType": type(error).__name__,
        }))
        return _response(500, {"code": "internal_error", "message": "Unable to process organization request"}, request_id)


def _route(event: dict[str, Any]) -> str:
    route = event.get("routeKey")
    if isinstance(route, str):
        return route
    request_context = event.get("requestContext")
    http = request_context.get("http") if isinstance(request_context, dict) else None
    method = http.get("method") if isinstance(http, dict) else event.get("httpMethod")
    path = http.get("path") if isinstance(http, dict) else event.get("path")
    if not isinstance(method, str) or not isinstance(path, str):
        raise ValueError("request route is required")
    if method == "GET" and path == "/organizations":
        return "GET /organizations"
    if method == "POST" and path == "/admin/organizations":
        return "POST /admin/organizations"
    if method == "POST" and path.startswith("/admin/organizations/") and path.endswith("/memberships"):
        return "POST /admin/organizations/{organizationId}/memberships"
    raise ValueError("request route is not supported")


def _organization_payload(body: dict[str, Any]) -> dict[str, str | None]:
    if set(body) - {"name", "slug"} or "name" not in body:
        raise ValueError("body must contain name and may contain slug")
    name = _bounded_text(body.get("name"), "name", 2, 160)
    slug = body.get("slug")
    if slug is not None:
        slug = _bounded_text(slug, "slug", 2, 64)
    return {"name": name, "slug": slug}


def _membership_payload(body: dict[str, Any]) -> dict[str, str]:
    if set(body) != {"userId"}:
        raise ValueError("body must contain only userId")
    return {"userId": _bounded_text(body.get("userId"), "userId", 1, 160)}


def _json_body(event: dict[str, Any]) -> dict[str, Any]:
    raw_body = event.get("body")
    if not isinstance(raw_body, str) or not raw_body:
        raise ValueError("request body is required")
    if event.get("isBase64Encoded") is True:
        try:
            raw_body = base64.b64decode(raw_body, validate=True).decode("utf-8")
        except (ValueError, UnicodeDecodeError) as error:
            raise ValueError("request body is not valid UTF-8") from error
    try:
        body = json.loads(raw_body)
    except json.JSONDecodeError as error:
        raise ValueError("request body must be valid JSON") from error
    if not isinstance(body, dict):
        raise ValueError("request body must be an object")
    return body


def _path_value(event: dict[str, Any], name: str) -> str:
    parameters = event.get("pathParameters")
    if not isinstance(parameters, dict):
        raise ValueError("request path is required")
    return _bounded_text(parameters.get(name), name, 1, 160)


def _header(event: dict[str, Any], name: str) -> str:
    headers = event.get("headers")
    if not isinstance(headers, dict):
        raise ValueError(f"{name} header is required")
    for key, value in headers.items():
        if isinstance(key, str) and key.lower() == name.lower():
            return _bounded_text(value, name, 8, 200)
    raise ValueError(f"{name} header is required")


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
    if isinstance(error, IdempotencyConflict):
        return _response(409, {"code": "idempotency_conflict", "message": str(error)}, request_id)
    if isinstance(error, OrganizationConflict):
        return _response(409, {"code": "organization_conflict", "message": str(error)}, request_id)
    if isinstance(error, OrganizationUnavailable):
        return _response(409, {"code": "organization_unavailable", "message": str(error)}, request_id)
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
