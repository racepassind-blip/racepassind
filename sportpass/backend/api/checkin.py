"""Organizer/admin event-day check-in endpoint."""

from __future__ import annotations

import base64
import json
import os
import uuid
from typing import Any

from backend.api.auth import require_authenticated, require_organization_membership
from backend.domain.errors import DomainError, RegistrationUnavailable
from backend.persistence.checkin_service import check_in_registration
from backend.secrets import ticket_signing_secret


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    request_id = _request_id(event, context)
    try:
        auth = require_authenticated(event)
        organization_id = _path_value(event, "organizationId")
        event_id = _path_value(event, "eventId")
        payload = _checkin_payload(_json_body(event))
        import boto3

        dynamodb = boto3.client("dynamodb")
        require_organization_membership(
            dynamodb,
            identity_table_name=_required_environment("IDENTITY_TABLE_NAME"),
            auth=auth,
            organization_id=organization_id,
        )
        result = check_in_registration(
            dynamodb,
            core_table_name=_required_environment("CORE_TABLE_NAME"),
            organization_id=organization_id,
            event_id=event_id,
            actor_id=auth.subject,
            registration_id=payload.get("registrationId"),
            qr_token=payload.get("qrToken"),
            ticket_signing_secret=ticket_signing_secret(),
            checkpoint_id=payload["checkpointId"],
            device_id=payload.get("deviceId"),
        )
        return _response(
            200,
            {
                "registrationId": result.registration_id,
                "ticketId": result.ticket_id,
                "checkpointId": result.checkpoint_id,
                "status": result.status,
                "checkedInAtEpoch": result.checked_in_at_epoch,
                "duplicate": result.duplicate,
            },
            request_id,
        )
    except (ValueError, DomainError, PermissionError) as error:
        return _domain_error(error, request_id)
    except Exception as error:  # pragma: no cover - AWS/runtime boundary
        if type(error).__name__ == "TransactionCanceledException":
            return _response(409, {"code": "checkin_changed", "message": "Registration or event changed; retry the check-in"}, request_id)
        print(json.dumps({"event": "checkin_unexpected_error", "requestId": request_id, "errorType": type(error).__name__}))
        return _response(500, {"code": "internal_error", "message": "Unable to process check-in"}, request_id)


def _checkin_payload(body: dict[str, Any]) -> dict[str, Any]:
    allowed = {"qrToken", "registrationId", "checkpointId", "deviceId"}
    if set(body) - allowed:
        raise ValueError("check-in body contains unsupported fields")
    has_qr = isinstance(body.get("qrToken"), str) and bool(body["qrToken"].strip())
    has_registration = isinstance(body.get("registrationId"), str) and bool(body["registrationId"].strip())
    if has_qr == has_registration:
        raise ValueError("provide exactly one of qrToken or registrationId")
    payload: dict[str, Any] = {
        "checkpointId": _bounded_text(body.get("checkpointId", "START"), "checkpointId", 1, 80),
    }
    if has_qr:
        payload["qrToken"] = _bounded_text(body["qrToken"], "qrToken", 32, 2048)
    else:
        payload["registrationId"] = _bounded_text(body["registrationId"], "registrationId", 1, 160)
    if body.get("deviceId") is not None:
        payload["deviceId"] = _bounded_text(body["deviceId"], "deviceId", 1, 160)
    return payload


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
        return _response(409, {"code": "checkin_unavailable", "message": str(error)}, request_id)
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
