"""Privacy-request and guest-erasure compatibility endpoints.

The V2 stack keeps privacy requests in CoreTable so the participant and admin
surfaces can use the same durable request history.  Guest erasure deliberately
fails closed until a guest confirmation-token projection exists; accepting an
unverified token here would expose or delete another participant's data.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from typing import Any

from backend.api.auth import require_authenticated, require_privileged_admin
from backend.domain.errors import RegistrationUnavailable
from backend.persistence.guest_registration_service import get_guest_records
from backend.persistence.keys import registration_meta_key
from backend.reference_ids import display_registration_reference


REQUEST_TYPES = {"erasure", "access", "correction", "withdrawal", "grievance"}
REQUEST_STATUSES = {"submitted", "under_review", "resolved", "rejected"}


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    request_id = _request_id(event, context)
    try:
        route = _route(event)
        import boto3

        client = boto3.client("dynamodb")
        table = _required_environment("CORE_TABLE_NAME")

        if route == "GET /privacy/requests/me":
            auth = require_authenticated(event)
            return _response(200, _list_requests(client, table, user_id=auth.subject), request_id)

        if route == "POST /privacy/requests":
            auth = require_authenticated(event)
            body = _json_body(event)
            request_type = _bounded(body.get("request_type"), "request_type", 3, 32)
            if request_type not in REQUEST_TYPES:
                raise ValueError("request_type is not supported")
            email = _optional_bounded(body.get("email"), "email", 3, 320)
            reference = _optional_bounded(body.get("registration_reference"), "registration_reference", 1, 160)
            details = _optional_bounded(body.get("details"), "details", 0, 4000)
            created = _create_request(
                client,
                table,
                user_id=auth.subject,
                email=email or _claim_email(auth.claims),
                request_type=request_type,
                registration_reference=reference,
                details=details,
                verification_method="authenticated",
            )
            return _response(201, {"requestId": created["requestId"], "message": "Your privacy request was submitted for review."}, request_id)

        if route == "POST /privacy/guest/preview":
            body = _guest_privacy_body(_json_body(event))
            lookup, registration, order = get_guest_records(
                client,
                core_table_name=table,
                registration_id=body["registration_reference"],
                confirmation_token=body["confirmation_token"],
            )
            _verify_guest_email(client, table, lookup, body["email"])
            payment_status = _optional_text(order, "paymentStatus") or "unknown"
            return _response(200, {
                "registrationReference": display_registration_reference(_text(lookup, "registrationId"), _optional_text(lookup, "registrationReference")),
                "status": _optional_text(registration, "status") or "unknown",
                "paymentStatus": payment_status,
                "ticketAccessWillBeRevoked": True,
                "paymentRecordWillBeRetained": payment_status != "free",
                "warning": "This removes guest participant details and revokes future ticket access. Payment records are retained where required and are not automatically cancelled or refunded.",
            }, request_id)

        if route == "POST /privacy/guest/erase":
            body = _guest_privacy_body(_json_body(event))
            if body.get("confirmation") != "DELETE" or body.get("acknowledge") is not True:
                raise ValueError("type DELETE and acknowledge the erasure impact")
            lookup, registration, _order = get_guest_records(
                client,
                core_table_name=table,
                registration_id=body["registration_reference"],
                confirmation_token=body["confirmation_token"],
            )
            _verify_guest_email(client, table, lookup, body["email"])
            org_id = _text(lookup, "orgId")
            registration_id = _text(lookup, "registrationId")
            now = int(time.time())
            client.transact_write_items(
                TransactItems=[
                    {
                        "Update": {
                            "TableName": table,
                            "Key": _typed_key({"PK": f"UNIQUE#REGISTRATION#{registration_id}", "SK": "OWNER"}),
                            "UpdateExpression": "SET erasedAtEpoch = :now REMOVE confirmationTokenHash, confirmationTokenExpiresAtEpoch, claimCodeHash, claimCodeExpiresAtEpoch",
                            "ConditionExpression": "ownerType = :guest AND confirmationTokenHash = :tokenHash",
                            "ExpressionAttributeValues": {
                                ":now": {"N": str(now)},
                                ":guest": {"S": "guest"},
                                ":tokenHash": {"S": lookup["confirmationTokenHash"]["S"]},
                            },
                        }
                    },
                    {
                        "Update": {
                            "TableName": table,
                            "Key": _typed_key(registration_meta_key(org_id, registration_id)),
                            "UpdateExpression": "SET guestDataErasedAtEpoch = :now",
                            "ConditionExpression": "ownerType = :guest AND participantId = :guestOwner",
                            "ExpressionAttributeValues": {":now": {"N": str(now)}, ":guest": {"S": "guest"}, ":guestOwner": {"S": lookup["participantId"]["S"]}},
                        },
                    },
                    {
                        "Update": {
                            "TableName": table,
                            "Key": _typed_key({"PK": f"ORG#{org_id}#REG#{registration_id}", "SK": "PERSON#PRIMARY"}),
                            "UpdateExpression": "SET erasedAtEpoch = :now REMOVE fullName, email, phone, dateOfBirth, responsesJson, selectionsJson",
                            "ConditionExpression": "attribute_exists(PK)",
                            "ExpressionAttributeValues": {":now": {"N": str(now)}},
                        }
                    },
                ]
            )
            return _response(200, {"message": "Guest registration data was erased. Payment records, where required, were retained."}, request_id)

        if route == "GET /privacy/admin/requests":
            require_privileged_admin(event)
            return _response(200, _list_requests(client, table), request_id)

        if route == "PATCH /privacy/admin/requests/{requestId}":
            auth = require_privileged_admin(event)
            request_id_value = _path_value(event, "requestId")
            body = _json_body(event)
            status = _bounded(body.get("status"), "status", 3, 32)
            if status not in REQUEST_STATUSES:
                raise ValueError("privacy request status is invalid")
            note = _bounded(body.get("resolution_note"), "resolution_note", 1, 2000)
            now = int(time.time())
            values = {":status": {"S": status}, ":note": {"S": note}, ":actor": {"S": auth.subject}, ":now": {"N": str(now)}}
            resolved = "resolvedAtEpoch = :now, " if status in {"resolved", "rejected"} else ""
            client.update_item(
                TableName=table,
                Key=_typed_key({"PK": f"PRIVACY#REQUEST#{request_id_value}", "SK": "META"}),
                UpdateExpression=f"SET #status = :status, resolutionNote = :note, reviewedBy = :actor, updatedAtEpoch = :now, {resolved} entityType = if_not_exists(entityType, :entityType)",
                ConditionExpression="attribute_exists(PK)",
                ExpressionAttributeNames={"#status": "status"},
                ExpressionAttributeValues={**values, ":entityType": {"S": "PRIVACY_REQUEST"}},
            )
            return _response(200, _get_request(client, table, request_id_value), request_id)

        return _response(404, {"code": "not_found", "message": "Route not found"}, request_id)
    except PermissionError as error:
        if str(error) in {"authentication required", "authenticated subject is invalid"}:
            return _response(401, {"code": "authentication_required", "message": "Authentication required"}, request_id)
        return _response(403, {"code": "access_denied", "message": str(error)}, request_id)
    except RegistrationUnavailable:
        return _response(409, {"code": "registration_unavailable", "message": "Guest registration is not available"}, request_id)
    except ValueError as error:
        return _response(422, {"code": "invalid_request", "message": str(error)}, request_id)
    except Exception as error:  # pragma: no cover - provider/runtime boundary
        print(json.dumps({"event": "privacy_unexpected_error", "requestId": request_id, "errorType": type(error).__name__}))
        return _response(500, {"code": "internal_error", "message": "Unable to process privacy request"}, request_id)


def _create_request(client: Any, table: str, *, user_id: str, email: str | None, request_type: str, registration_reference: str | None, details: str | None, verification_method: str) -> dict[str, Any]:
    request_id = uuid.uuid4().hex
    now = int(time.time())
    item = {
        **_typed_key({"PK": f"PRIVACY#REQUEST#{request_id}", "SK": "META"}),
        "entityType": {"S": "PRIVACY_REQUEST"},
        "requestId": {"S": request_id},
        "userId": {"S": user_id},
        "email": {"S": email or ""},
        "requestType": {"S": request_type},
        "status": {"S": "submitted"},
        "verificationMethod": {"S": verification_method},
        "registrationReference": {"S": registration_reference or ""},
        "details": {"S": details or ""},
        "requestedAtEpoch": {"N": str(now)},
        "updatedAtEpoch": {"N": str(now)},
        "G1PK": {"S": "PRIVACY#REQUESTS"},
        "G1SK": {"S": f"{now:013d}#{request_id}"},
        "G2PK": {"S": f"USER#{user_id}#PRIVACY"},
        "G2SK": {"S": f"{now:013d}#{request_id}"},
    }
    client.put_item(TableName=table, Item=item, ConditionExpression="attribute_not_exists(PK)")
    return _privacy_view(item)


def _list_requests(client: Any, table: str, user_id: str | None = None) -> list[dict[str, Any]]:
    if user_id:
        response = client.query(
            TableName=table,
            # CoreTable's EventIndex owns G2PK/G2SK.  OwnerIndex is the
            # organization-wide G1PK/G1SK index; querying it here would fail at
            # runtime even though both indexes project the same records.
            IndexName="EventIndex",
            KeyConditionExpression="#g2pk = :g2pk",
            ExpressionAttributeNames={"#g2pk": "G2PK"},
            ExpressionAttributeValues={":g2pk": {"S": f"USER#{user_id}#PRIVACY"}},
            ScanIndexForward=False,
            Limit=100,
        )
    else:
        response = client.query(
            TableName=table,
            IndexName="OwnerIndex",
            KeyConditionExpression="#g1pk = :g1pk",
            ExpressionAttributeNames={"#g1pk": "G1PK"},
            ExpressionAttributeValues={":g1pk": {"S": "PRIVACY#REQUESTS"}},
            ScanIndexForward=False,
            Limit=500,
        )
    return [_privacy_view(item) for item in response.get("Items", []) if isinstance(item, dict)]


def _get_request(client: Any, table: str, request_id: str) -> dict[str, Any]:
    response = client.get_item(TableName=table, Key=_typed_key({"PK": f"PRIVACY#REQUEST#{request_id}", "SK": "META"}), ConsistentRead=True)
    item = response.get("Item") if isinstance(response, dict) else None
    if not isinstance(item, dict):
        raise ValueError("privacy request is not available")
    return _privacy_view(item)


def _privacy_view(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": _text(item, "requestId"),
        "requestId": _text(item, "requestId"),
        "requestType": _optional_text(item, "requestType") or "unknown",
        "status": _optional_text(item, "status") or "submitted",
        "registrationReference": _optional_text(item, "registrationReference"),
        "verificationMethod": _optional_text(item, "verificationMethod"),
        "requestedAt": _iso(_number(item, "requestedAtEpoch", 0)),
        "resolvedAt": _iso(_number(item, "resolvedAtEpoch", 0)) if _number(item, "resolvedAtEpoch", 0) else None,
        "resolutionNote": _optional_text(item, "resolutionNote"),
    }


def _route(event: dict[str, Any]) -> str:
    route = event.get("routeKey")
    if isinstance(route, str) and route not in {"ANY /privacy/{proxy+}"}:
        return route
    request_context = event.get("requestContext")
    http = request_context.get("http") if isinstance(request_context, dict) else None
    method = http.get("method") if isinstance(http, dict) else event.get("httpMethod")
    path = http.get("path") if isinstance(http, dict) else event.get("path")
    if method == "GET" and path == "/privacy/requests/me": return "GET /privacy/requests/me"
    if method == "POST" and path == "/privacy/requests": return "POST /privacy/requests"
    if method == "POST" and path == "/privacy/guest/preview": return "POST /privacy/guest/preview"
    if method == "POST" and path == "/privacy/guest/erase": return "POST /privacy/guest/erase"
    if method == "GET" and path == "/privacy/admin/requests": return "GET /privacy/admin/requests"
    if method == "PATCH" and isinstance(path, str) and path.startswith("/privacy/admin/requests/"): return "PATCH /privacy/admin/requests/{requestId}"
    raise ValueError("request route is not supported")


def _json_body(event: dict[str, Any]) -> dict[str, Any]:
    raw = event.get("body")
    if not isinstance(raw, str) or not raw:
        raise ValueError("request body is required")
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as error:
        raise ValueError("request body must be valid JSON") from error
    if not isinstance(value, dict):
        raise ValueError("request body must be an object")
    return value


def _bounded(value: Any, name: str, minimum: int, maximum: int) -> str:
    if not isinstance(value, str) or not minimum <= len(value.strip()) <= maximum:
        raise ValueError(f"{name} is invalid")
    return value.strip()


def _optional_bounded(value: Any, name: str, minimum: int, maximum: int) -> str | None:
    if value is None or value == "": return None
    return _bounded(value, name, minimum, maximum)


def _claim_email(claims: dict[str, Any]) -> str | None:
    value = claims.get("email")
    return value.strip().lower() if isinstance(value, str) and value.strip() else None


def _path_value(event: dict[str, Any], name: str) -> str:
    parameters = event.get("pathParameters")
    value = parameters.get(name) if isinstance(parameters, dict) else None
    return _bounded(value, name, 1, 160)


def _guest_privacy_body(body: dict[str, Any]) -> dict[str, Any]:
    required = {"registration_reference", "confirmation_token", "email"}
    allowed = required | {"confirmation", "acknowledge"}
    if not required.issubset(body) or set(body) - allowed:
        raise ValueError("registration_reference, confirmation_token, and email are required")
    return {
        **body,
        "registration_reference": _bounded(body.get("registration_reference"), "registration_reference", 1, 160),
        "confirmation_token": _bounded(body.get("confirmation_token"), "confirmation_token", 40, 200),
        "email": _bounded(body.get("email"), "email", 3, 320).lower(),
    }


def _verify_guest_email(client: Any, table: str, lookup: dict[str, Any], email: str) -> None:
    org_id = _text(lookup, "orgId")
    registration_id = _text(lookup, "registrationId")
    response = client.get_item(
        TableName=table,
        Key=_typed_key({"PK": f"ORG#{org_id}#REG#{registration_id}", "SK": "PERSON#PRIMARY"}),
        ConsistentRead=True,
    )
    item = response.get("Item") if isinstance(response, dict) else None
    stored_email = _optional_text(item, "email") if isinstance(item, dict) else None
    if not stored_email or stored_email.lower() != email.lower():
        raise ValueError("guest registration credentials do not match")


def _required_environment(name: str) -> str:
    value = os.environ.get(name)
    if not value: raise RuntimeError(f"missing required environment setting: {name}")
    return value


def _typed_key(key: dict[str, str]) -> dict[str, dict[str, str]]:
    return {name: {"S": value} for name, value in key.items()}


def _text(item: dict[str, Any], name: str) -> str:
    value = _optional_text(item, name)
    if value is None: raise ValueError(f"record is missing {name}")
    return value


def _optional_text(item: dict[str, Any], name: str) -> str | None:
    value = item.get(name)
    return value.get("S") if isinstance(value, dict) and isinstance(value.get("S"), str) and value["S"] else None


def _number(item: dict[str, Any], name: str, default: int) -> int:
    value = item.get(name)
    try: return int(value["N"])
    except (KeyError, TypeError, ValueError): return default


def _iso(epoch: int) -> str | None:
    if not epoch: return None
    from datetime import datetime, timezone
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


def _response(status_code: int, body: Any, request_id: str) -> dict[str, Any]:
    return {"statusCode": status_code, "headers": {"content-type": "application/json", "cache-control": "private, no-store", "x-request-id": request_id}, "body": json.dumps(body, separators=(",", ":"))}


def _request_id(event: dict[str, Any], context: Any) -> str:
    request_context = event.get("requestContext")
    if isinstance(request_context, dict) and isinstance(request_context.get("requestId"), str): return request_context["requestId"]
    aws_request_id = getattr(context, "aws_request_id", None)
    return aws_request_id if isinstance(aws_request_id, str) else uuid.uuid4().hex
