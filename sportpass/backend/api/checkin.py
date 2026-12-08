"""Organizer/admin event-day check-in endpoint."""

from __future__ import annotations

import base64
import json
import os
import uuid
from typing import Any

from backend.api.auth import require_organization_membership, resolve_authenticated
from backend.domain.errors import DomainError, RegistrationUnavailable
from backend.persistence.checkin_service import check_in_registration
from backend.persistence.keys import event_checkpoint_key, event_lookup_key, event_meta_key, registration_lookup_key, registration_meta_key, ticket_lookup_key
from backend.reference_ids import display_registration_reference
from backend.secrets import ticket_signing_secret


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    request_id = _request_id(event, context)
    try:
        auth = resolve_authenticated(event)
        route = _route(event)
        if route == "POST /organizer/checkins/scan":
            return _compat_scan(event, auth, request_id)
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


def _compat_scan(event: dict[str, Any], auth: Any, request_id: str) -> dict[str, Any]:
    body = _compat_scan_payload(_json_body(event))
    import boto3

    dynamodb = boto3.client("dynamodb")
    core_table_name = _required_environment("CORE_TABLE_NAME")
    event_id = _bounded_text(body.get("eventId"), "eventId", 1, 160)
    lookup = _get(dynamodb, core_table_name, event_lookup_key(event_id))
    organization_id = _optional_text(lookup, "organizationId")
    if not organization_id:
        raise RegistrationUnavailable("event is not available")
    require_organization_membership(
        dynamodb,
        identity_table_name=_required_environment("IDENTITY_TABLE_NAME"),
        auth=auth,
        organization_id=organization_id,
    )
    result = check_in_registration(
        dynamodb,
        core_table_name=core_table_name,
        organization_id=organization_id,
        event_id=event_id,
        actor_id=auth.subject,
        registration_id=body.get("registrationId"),
        qr_token=body.get("qrToken"),
        ticket_signing_secret=ticket_signing_secret(),
        checkpoint_id=body["checkpointId"],
        device_id=body.get("deviceId"),
    )
    event_item = _get(dynamodb, core_table_name, event_meta_key(organization_id, event_id)) or {}
    registration_lookup = _get(dynamodb, core_table_name, registration_lookup_key(result.registration_id)) or {}
    registration = _get(dynamodb, core_table_name, registration_meta_key(organization_id, result.registration_id)) or {}
    participant = _get(dynamodb, core_table_name, registration_meta_key(organization_id, result.registration_id) | {"SK": "PERSON#PRIMARY"}) or {}
    ticket = _get(dynamodb, core_table_name, ticket_lookup_key(result.ticket_id)) or {}
    checkpoint = _get(dynamodb, core_table_name, event_checkpoint_key(organization_id, event_id, result.checkpoint_id)) or {}
    checked_at = _iso_timestamp(result.checked_in_at_epoch)
    participant_name = _optional_text(participant, "fullName") or "Participant"
    checkpoint_name = _optional_text(checkpoint, "name") or ("Check-In" if result.checkpoint_id == "checkpoint-start" else result.checkpoint_id)
    checkpoint_position = _number(checkpoint, "position", 1)
    already_scanned = result.duplicate
    return _response(200, {
        "registrationReference": _optional_text(registration_lookup, "registrationReference") or display_registration_reference(result.registration_id),
        "event": {"id": event_id, "name": _optional_text(event_item, "name") or event_id, "location": "India"},
        "participantName": participant_name,
        "participantNames": [participant_name],
        "participantCount": _number(registration, "participantCount", 1),
        "ticketName": _optional_text(ticket, "name") or result.ticket_id,
        "checkpoint": {"id": result.checkpoint_id, "name": checkpoint_name, "position": checkpoint_position},
        "status": "checked_in",
        "alreadyCheckedIn": already_scanned,
        "alreadyScanned": already_scanned,
        "checkedInAt": checked_at,
        "scannedAt": checked_at,
        "message": "Already checked in at this checkpoint." if already_scanned else "Check-in recorded.",
        "addOnSelections": [],
    }, request_id)


def _route(event: dict[str, Any]) -> str:
    route = event.get("routeKey")
    if isinstance(route, str):
        return route
    request_context = event.get("requestContext")
    http = request_context.get("http") if isinstance(request_context, dict) else None
    method = http.get("method") if isinstance(http, dict) else event.get("httpMethod")
    path = http.get("path") if isinstance(http, dict) else event.get("path")
    if method == "POST" and path == "/organizer/checkins/scan":
        return "POST /organizer/checkins/scan"
    return f"{method} {path}"


def _compat_scan_payload(body: dict[str, Any]) -> dict[str, Any]:
    allowed = {"event_id", "credential", "registration_reference", "checkpoint_id", "device_id"}
    if set(body) - allowed:
        raise ValueError("check-in body contains unsupported fields")
    event_id = _bounded_text(body.get("event_id"), "event_id", 1, 160)
    checkpoint_id = _bounded_text(body.get("checkpoint_id", "checkpoint-start"), "checkpoint_id", 1, 160)
    credential = body.get("credential")
    registration_reference = body.get("registration_reference")
    has_credential = isinstance(credential, str) and bool(credential.strip())
    has_registration = isinstance(registration_reference, str) and bool(registration_reference.strip())
    if has_credential == has_registration:
        raise ValueError("provide exactly one credential or registration_reference")
    result: dict[str, Any] = {"eventId": event_id, "checkpointId": checkpoint_id}
    if has_credential:
        result["qrToken"] = _bounded_text(credential, "credential", 32, 4096)
    else:
        result["registrationId"] = _bounded_text(registration_reference, "registration_reference", 1, 160)
    if body.get("device_id") is not None:
        result["deviceId"] = _bounded_text(body["device_id"], "device_id", 1, 160)
    return result


def _get(client: Any, table: str, key: dict[str, str]) -> dict[str, Any] | None:
    response = client.get_item(TableName=table, Key={name: {"S": value} for name, value in key.items()}, ConsistentRead=True)
    item = response.get("Item") if isinstance(response, dict) else None
    return item if isinstance(item, dict) else None


def _optional_text(item: dict[str, Any] | None, name: str) -> str | None:
    value = item.get(name) if isinstance(item, dict) else None
    return value.get("S") if isinstance(value, dict) and isinstance(value.get("S"), str) and value["S"] else None


def _number(item: dict[str, Any], name: str, default: int) -> int:
    try:
        return int(item[name]["N"])
    except (KeyError, TypeError, ValueError):
        return default


def _iso_timestamp(epoch: int) -> str:
    from datetime import datetime, timezone

    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat()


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
        if str(error) in {"authentication required", "authenticated subject is invalid"}:
            return _response(401, {"code": "authentication_required", "message": "Authentication required"}, request_id)
        return _response(403, {"code": "access_denied", "message": str(error)}, request_id)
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
