"""Organizer event setup and public published-event HTTP adapters."""

from __future__ import annotations

import base64
import binascii
import json
import os
import uuid
from typing import Any

from backend.api.auth import require_authenticated, require_organization_membership
from backend.domain.errors import DomainError, EventConflict, EventUnavailable, IdempotencyConflict
from backend.persistence.event_service import (
    EventDraft,
    create_event,
    get_public_event,
    list_public_events,
    list_organization_events,
    publish_event,
)


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    request_id = _request_id(event, context)
    try:
        route = _route(event)

        if route == "GET /events/{eventId}":
            import boto3

            view = get_public_event(
                boto3.client("dynamodb"),
                core_table_name=_required_environment("CORE_TABLE_NAME"),
                event_id=_path_value(event, "eventId"),
            )
            return _response(200, _public_view(view), request_id)

        if route == "GET /events":
            import boto3

            page = list_public_events(
                boto3.client("dynamodb"),
                core_table_name=_required_environment("CORE_TABLE_NAME"),
                limit=_query_limit(event),
                start_key=_decode_cursor(_query_value(event, "cursor")),
            )
            return _response(
                200,
                {
                    "events": [_public_view(view) for view in page.events],
                    "nextCursor": _encode_cursor(page.next_key),
                },
                request_id,
            )

        auth = require_authenticated(event)
        organization_id = _path_value(event, "organizationId")
        draft = _event_payload(_json_body(event)) if route == "POST /organizations/{organizationId}/events" else None
        import boto3

        dynamodb = boto3.client("dynamodb")
        identity_table_name = _required_environment("IDENTITY_TABLE_NAME")
        core_table_name = _required_environment("CORE_TABLE_NAME")
        require_organization_membership(
            dynamodb,
            identity_table_name=identity_table_name,
            auth=auth,
            organization_id=organization_id,
        )

        if route == "GET /organizations/{organizationId}/events":
            return _response(
                200,
                {"events": list_organization_events(dynamodb, core_table_name=core_table_name, organization_id=organization_id)},
                request_id,
            )

        if route == "POST /organizations/{organizationId}/events":
            if draft is None:
                raise ValueError("event draft is required")
            result = create_event(
                dynamodb,
                core_table_name=core_table_name,
                organization_id=organization_id,
                actor_id=auth.subject,
                draft=draft,
                sportpass_fee_paise=_environment_int("SPORTPASS_DEFAULT_FEE_PAISE", 0),
                fee_bearer=_required_environment("SPORTPASS_DEFAULT_FEE_BEARER"),
                pricing_policy_id=_required_environment("SPORTPASS_PRICING_POLICY_ID"),
                pricing_policy_version=_environment_int("SPORTPASS_PRICING_POLICY_VERSION", 1),
                idempotency_key=_header(event, "idempotency-key"),
            )
            return _response(
                200 if result.reused_idempotent_result else 201,
                _event_result(result),
                request_id,
            )

        if route == "POST /organizations/{organizationId}/events/{eventId}/publish":
            result = publish_event(
                dynamodb,
                core_table_name=core_table_name,
                organization_id=organization_id,
                event_id=_path_value(event, "eventId"),
            )
            return _response(200 if result.reused_idempotent_result else 202, _event_result(result), request_id)

        return _response(404, {"code": "not_found", "message": "Route not found"}, request_id)
    except (ValueError, DomainError, PermissionError) as error:
        return _domain_error(error, request_id)
    except Exception as error:  # pragma: no cover - provider/runtime boundary
        if type(error).__name__ == "TransactionCanceledException":
            return _response(409, {"code": "event_changed", "message": "Event changed; retry the command"}, request_id)
        print(json.dumps({"event": "event_unexpected_error", "requestId": request_id, "errorType": type(error).__name__}))
        return _response(500, {"code": "internal_error", "message": "Unable to process event request"}, request_id)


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
    if method == "GET" and path == "/events":
        return "GET /events"
    if method == "GET" and path == "/events/" + str(_path_value(event, "eventId")):
        return "GET /events/{eventId}"
    if method == "GET" and path.endswith("/events") and path.startswith("/organizations/"):
        return "GET /organizations/{organizationId}/events"
    if method == "POST" and path.endswith("/events") and path.startswith("/organizations/"):
        return "POST /organizations/{organizationId}/events"
    if method == "POST" and path.startswith("/organizations/") and path.endswith("/publish"):
        return "POST /organizations/{organizationId}/events/{eventId}/publish"
    raise ValueError("request route is not supported")


def _event_payload(body: dict[str, Any]) -> EventDraft:
    allowed = {
        "name", "sport", "startsAtEpoch", "endsAtEpoch", "registrationStartEpoch",
        "registrationEndEpoch", "capacity", "ticketName", "ticketPricePaise",
        "currency", "holdDurationSeconds", "refundPolicyType", "refundCutoffAtEpoch",
        "refundPercentage",
    }
    required = {
        "name", "sport", "startsAtEpoch", "endsAtEpoch", "registrationStartEpoch",
        "registrationEndEpoch", "capacity", "ticketName", "ticketPricePaise",
    }
    if set(body) - allowed or not required.issubset(body):
        raise ValueError("event body contains unsupported or missing fields")
    refund_type = body.get("refundPolicyType")
    if refund_type is not None:
        refund_type = _bounded_text(refund_type, "refundPolicyType", 1, 64)
    return EventDraft(
        name=_bounded_text(body.get("name"), "name", 2, 160),
        sport=_bounded_text(body.get("sport"), "sport", 1, 40).lower(),
        starts_at_epoch=_integer(body.get("startsAtEpoch"), "startsAtEpoch", 1),
        ends_at_epoch=_integer(body.get("endsAtEpoch"), "endsAtEpoch", 1),
        registration_start_epoch=_integer(body.get("registrationStartEpoch"), "registrationStartEpoch", 1),
        registration_end_epoch=_integer(body.get("registrationEndEpoch"), "registrationEndEpoch", 1),
        capacity=_integer(body.get("capacity"), "capacity", 1),
        ticket_name=_bounded_text(body.get("ticketName"), "ticketName", 2, 120),
        ticket_price_paise=_integer(body.get("ticketPricePaise"), "ticketPricePaise", 0),
        currency=_bounded_text(body.get("currency", "INR"), "currency", 3, 3).upper(),
        hold_duration_seconds=_integer(body.get("holdDurationSeconds", 900), "holdDurationSeconds", 1),
        refund_policy_type=refund_type,
        refund_cutoff_at_epoch=_optional_integer(body.get("refundCutoffAtEpoch"), "refundCutoffAtEpoch"),
        refund_percentage=_optional_integer(body.get("refundPercentage"), "refundPercentage"),
    )


def _event_result(result: Any) -> dict[str, Any]:
    return {
        "eventId": result.event_id,
        "ticketId": result.ticket_id,
        "organizationId": result.organization_id,
        "name": result.name,
        "status": result.status,
        "version": result.version,
    }


def _public_view(view: Any) -> dict[str, Any]:
    return {
        "eventId": view.event_id,
        "organizationId": view.organization_id,
        "name": view.name,
        "sport": view.sport,
        "startsAtEpoch": view.starts_at_epoch,
        "endsAtEpoch": view.ends_at_epoch,
        "registrationStartEpoch": view.registration_start_epoch,
        "registrationEndEpoch": view.registration_end_epoch,
        "registrationOpen": view.registration_open,
        "capacity": view.capacity,
        "ticket": {
            "ticketId": view.ticket_id,
            "name": view.ticket_name,
            "pricePaise": view.ticket_price_paise,
        },
        "pricing": {
            "sportpassFeePaise": view.sportpass_fee_paise,
            "feeBearer": view.fee_bearer,
            "participantPayablePaise": view.participant_payable_paise,
            "currency": view.currency,
        },
        "status": view.status,
        "version": view.version,
    }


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


def _query_value(event: dict[str, Any], name: str) -> str | None:
    query = event.get("queryStringParameters")
    if not isinstance(query, dict):
        return None
    value = query.get(name)
    return value if isinstance(value, str) and value else None


def _query_limit(event: dict[str, Any]) -> int:
    raw = _query_value(event, "limit")
    if raw is None:
        return 24
    try:
        value = int(raw)
    except ValueError as error:
        raise ValueError("limit must be an integer") from error
    if not 1 <= value <= 48:
        raise ValueError("limit must be between 1 and 48")
    return value


def _encode_cursor(key: dict[str, str] | None) -> str | None:
    if key is None:
        return None
    expected = {"PK", "SK", "G2PK", "G2SK"}
    if set(key) != expected or key.get("G2PK") != "PUBLIC#EVENTS" or key.get("SK") != "META":
        return None
    payload = {"version": 1, "scope": "public-events", "key": key}
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(value: str | None) -> dict[str, str] | None:
    if value is None:
        return None
    if len(value) > 2048:
        raise ValueError("cursor is invalid")
    try:
        padded = value + "=" * (-len(value) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError, binascii.Error) as error:
        raise ValueError("cursor is invalid") from error
    key = payload.get("key") if isinstance(payload, dict) else None
    if not isinstance(payload, dict) or payload.get("version") != 1 or payload.get("scope") != "public-events" or not isinstance(key, dict):
        raise ValueError("cursor is invalid")
    expected = {"PK", "SK", "G2PK", "G2SK"}
    if set(key) != expected or key.get("G2PK") != "PUBLIC#EVENTS" or key.get("SK") != "META":
        raise ValueError("cursor is invalid")
    if not all(isinstance(item, str) and item for item in key.values()):
        raise ValueError("cursor is invalid")
    return key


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


def _integer(value: Any, name: str, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return value


def _optional_integer(value: Any, name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer")
    return value


def _environment_int(name: str, default: int) -> int:
    value = os.environ.get(name)
    if value is None:
        return default
    try:
        parsed = int(value)
    except ValueError as error:
        raise RuntimeError(f"{name} must be an integer") from error
    return parsed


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
    if isinstance(error, EventConflict):
        return _response(409, {"code": "event_conflict", "message": str(error)}, request_id)
    if isinstance(error, EventUnavailable):
        return _response(409, {"code": "event_unavailable", "message": str(error)}, request_id)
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
