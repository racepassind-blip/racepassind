"""Authenticated HTTP adapter for individual registration creation."""

from __future__ import annotations

import base64
import json
import os
import uuid
from datetime import date
from typing import Any

from backend.domain.errors import DomainError, IdempotencyConflict, RegistrationUnavailable
from backend.api.auth import require_authenticated
from backend.persistence.registration_service import (
    ParticipantSnapshot,
    canonical_payload_digest,
    create_registration,
)


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Create one account-owned registration and return its pending order."""

    request_id = _request_id(event, context)
    try:
        caller_id = require_authenticated(event).subject
        route = event.get("routeKey")
        if route == "GET /registrations/{registrationId}/ticket":
            from backend.persistence.ticket_service import get_ticket_access

            import boto3

            ticket = get_ticket_access(
                boto3.client("dynamodb"),
                boto3.client("s3"),
                core_table_name=_required_environment("CORE_TABLE_NAME"),
                ticket_bucket=_required_environment("TICKETS_BUCKET"),
                caller_id=caller_id,
                registration_id=_path_value(event, "registrationId"),
            )
            return _response(200, ticket, request_id)
        if route == "GET /registrations/{registrationId}":
            from backend.persistence.registration_status_service import get_registration_status

            import boto3

            status = get_registration_status(
                boto3.client("dynamodb"),
                core_table_name=_required_environment("CORE_TABLE_NAME"),
                caller_id=caller_id,
                registration_id=_path_value(event, "registrationId"),
            )
            return _response(200, status, request_id)
        event_id = _path_value(event, "eventId")
        body = _json_body(event)
        ticket_id, participant = _registration_payload(body)
        idempotency_key = _header(event, "idempotency-key")
        payload_digest = canonical_payload_digest(
            event_id=event_id,
            ticket_id=ticket_id,
            participant=participant,
        )

        # Keep the SDK client outside the domain code and avoid creating it
        # during module import, which keeps local tests dependency-free.
        import boto3

        result = create_registration(
            boto3.client("dynamodb"),
            core_table_name=_required_environment("CORE_TABLE_NAME"),
            event_id=event_id,
            ticket_id=ticket_id,
            caller_id=caller_id,
            idempotency_key=idempotency_key,
            payload_digest=payload_digest,
            participant=participant,
        )
        return _response(
            200 if result.reused_idempotent_result else 201,
            {
                "registrationId": result.registration_id,
                "orderId": result.order_id,
                "status": result.status,
                "paymentStatus": "free" if result.status == "confirmed" else "pending",
                "participantPayablePaise": result.participant_payable_paise,
                "currency": result.currency,
            },
            request_id,
        )
    except (ValueError, DomainError, PermissionError) as error:
        return _domain_error(error, request_id)
    except Exception as error:  # pragma: no cover - provider/runtime boundary
        if type(error).__name__ == "TransactionCanceledException":
            return _response(
                409,
                {"code": "registration_changed", "message": "Availability changed; retry with the same idempotency key"},
                request_id,
            )
        # Do not return provider details or PII. CloudWatch logging can be
        # connected to structured collection later; this line is sanitized.
        print(json.dumps({"event": "registration_unexpected_error", "requestId": request_id, "errorType": type(error).__name__}))
        return _response(500, {"code": "internal_error", "message": "Unable to create registration"}, request_id)


def _registration_payload(body: dict[str, Any]) -> tuple[str, ParticipantSnapshot]:
    if set(body) != {"ticketId", "participant"}:
        raise ValueError("body must contain only ticketId and participant")
    ticket_id = _bounded_text(body.get("ticketId"), "ticketId", 1, 160)
    participant_data = body.get("participant")
    if not isinstance(participant_data, dict):
        raise ValueError("participant must be an object")
    allowed = {"fullName", "email", "phone", "dateOfBirth", "consentVersion"}
    if set(participant_data) - allowed:
        raise ValueError("participant contains unsupported fields")

    email = _bounded_text(participant_data.get("email"), "email", 3, 320).lower()
    date_of_birth = participant_data.get("dateOfBirth")
    if date_of_birth is not None:
        date_of_birth = _bounded_text(date_of_birth, "dateOfBirth", 10, 10)
        try:
            parsed_date = date.fromisoformat(date_of_birth)
        except ValueError as error:
            raise ValueError("dateOfBirth must use YYYY-MM-DD") from error
        if parsed_date > date.today():
            raise ValueError("dateOfBirth cannot be in the future")

    phone = _bounded_text(participant_data.get("phone"), "phone", 10, 10)
    if not phone.isdigit():
        raise ValueError("phone must contain 10 digits")
    return ticket_id, ParticipantSnapshot(
        full_name=_bounded_text(participant_data.get("fullName"), "fullName", 1, 120),
        email=email,
        phone=phone,
        date_of_birth=date_of_birth,
        consent_version=_bounded_text(
            participant_data.get("consentVersion"), "consentVersion", 1, 80
        ),
    )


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
        parsed = json.loads(raw_body)
    except json.JSONDecodeError as error:
        raise ValueError("request body must be valid JSON") from error
    if not isinstance(parsed, dict):
        raise ValueError("request body must be an object")
    return parsed


def _path_value(event: dict[str, Any], name: str) -> str:
    path_parameters = event.get("pathParameters")
    if not isinstance(path_parameters, dict):
        raise ValueError("event path is required")
    return _bounded_text(path_parameters.get(name), name, 1, 160)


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
    if isinstance(error, RegistrationUnavailable):
        return _response(409, {"code": "registration_unavailable", "message": str(error)}, request_id)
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
