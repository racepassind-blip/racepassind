"""Authenticated participant cancellation endpoint."""

from __future__ import annotations

import base64
import json
import os
import uuid
from typing import Any

from backend.api.auth import require_authenticated
from backend.domain.errors import CancellationUnavailable, DomainError, IdempotencyConflict
from backend.persistence.cancellation_service import (
    canonical_cancellation_digest,
    cancel_registration,
)


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    request_id = _request_id(event, context)
    try:
        caller_id = require_authenticated(event).subject
        event_id = _path_value(event, "eventId")
        registration_id = _path_value(event, "registrationId")
        reason = _reason(_json_body(event))
        idempotency_key = _header(event, "idempotency-key")
        payload_digest = canonical_cancellation_digest(
            event_id=event_id,
            registration_id=registration_id,
            reason=reason,
        )
        import boto3

        result = cancel_registration(
            boto3.client("dynamodb"),
            core_table_name=_required_environment("CORE_TABLE_NAME"),
            event_id=event_id,
            registration_id=registration_id,
            caller_id=caller_id,
            idempotency_key=idempotency_key,
            payload_digest=payload_digest,
            reason=reason,
        )
        return _response(
            200 if result.reused_idempotent_result else 202,
            {
                "registrationId": result.registration_id,
                "orderId": result.order_id,
                "status": "cancelled",
                "refundId": result.refund_id,
                "refundAmountPaise": result.refund_amount_paise,
                "refundStatus": result.refund_status,
            },
            request_id,
        )
    except (ValueError, DomainError, PermissionError) as error:
        return _domain_error(error, request_id)
    except Exception as error:  # pragma: no cover - AWS/runtime boundary
        if type(error).__name__ == "TransactionCanceledException":
            return _response(
                409,
                {
                    "code": "registration_changed",
                    "message": "Registration changed; retry with the same idempotency key",
                },
                request_id,
            )
        print(json.dumps({
            "event": "cancellation_unexpected_error",
            "requestId": request_id,
            "errorType": type(error).__name__,
        }))
        return _response(500, {"code": "internal_error", "message": "Unable to cancel registration"}, request_id)


def _reason(body: dict[str, Any]) -> str:
    if set(body) != {"reason"}:
        raise ValueError("body must contain only reason")
    reason = body.get("reason")
    if not isinstance(reason, str):
        raise ValueError("reason must be a string")
    reason = reason.strip()
    if not 1 <= len(reason) <= 500:
        raise ValueError("reason must contain 1 to 500 characters")
    return reason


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
            return _bounded_text(value, name, 16, 128)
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
    if isinstance(error, CancellationUnavailable):
        return _response(409, {"code": "cancellation_unavailable", "message": str(error)}, request_id)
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
    request_id = getattr(context, "aws_request_id", None)
    return request_id if isinstance(request_id, str) else uuid.uuid4().hex
