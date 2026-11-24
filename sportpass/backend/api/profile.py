"""Authenticated current-user profile endpoint."""

from __future__ import annotations

import json
import os
import time
import uuid
from typing import Any

from backend.api.auth import require_authenticated
from backend.persistence.keys import event_meta_key, order_meta_key, registration_meta_key, user_profile_key
from backend.persistence.profile_service import sync_profile


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    request_id = _request_id(event, context)
    try:
        import boto3

        cognito = boto3.client("cognito-idp")
        auth = require_authenticated(event, cognito_client=cognito)
        dynamodb = boto3.client("dynamodb")
        route = _route(event)
        if route == "GET /auth/deletion-preview":
            return _response(200, _deletion_preview(dynamodb, auth.subject), request_id)
        if route == "GET /auth/data-export":
            return _response(200, _data_export(dynamodb, auth.subject), request_id)
        if route == "DELETE /auth/me":
            body = _json_body(event)
            if body.get("confirmation") != "DELETE" or body.get("acknowledge") is not True:
                raise ValueError("explicit account deletion confirmation is required")
            result = _delete_account(dynamodb, cognito, auth.subject)
            return _response(200, result, request_id)

        profile = sync_profile(dynamodb, identity_table_name=_required_environment("IDENTITY_TABLE_NAME"), auth=auth)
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


def _route(event: dict[str, Any]) -> str:
    route = event.get("routeKey")
    if isinstance(route, str) and route not in {"ANY /auth/{proxy+}"}:
        return route
    request_context = event.get("requestContext")
    http = request_context.get("http") if isinstance(request_context, dict) else None
    method = http.get("method") if isinstance(http, dict) else event.get("httpMethod")
    path = http.get("path") if isinstance(http, dict) else event.get("path")
    if isinstance(method, str) and isinstance(path, str):
        return f"{method.upper()} {path}"
    return "GET /me"


def _deletion_preview(client: Any, user_id: str) -> dict[str, Any]:
    registrations = _owned_registrations(client, user_id)
    pending_payment_count = 0
    for registration in registrations:
        organization_id = _text(registration, "orgId")
        order_id = _optional_text(registration, "orderId")
        if not order_id:
            continue
        order = _get(client, _required_environment("CORE_TABLE_NAME"), order_meta_key(organization_id, order_id))
        if _optional_text(order or {}, "paymentStatus") in {"pending", "pending_payment", "needs_review", "processing"}:
            pending_payment_count += 1
    return {
        "registrationCount": len(registrations),
        "pendingPaymentCount": pending_payment_count,
        "ticketAccessWillBeRevoked": True,
        "paymentAndAuditRecordsMayBeRetained": True,
        "warning": "Required payment, refund, fraud, audit, and event-operation records may be retained in restricted or de-identified form.",
    }


def _data_export(client: Any, user_id: str) -> dict[str, Any]:
    identity_table = _required_environment("IDENTITY_TABLE_NAME")
    core_table = _required_environment("CORE_TABLE_NAME")
    profile = _get(client, identity_table, user_profile_key(user_id))
    registrations = []
    for registration in _owned_registrations(client, user_id):
        organization_id = _text(registration, "orgId")
        event_id = _text(registration, "eventId")
        registration_id = _text(registration, "registrationId")
        order_id = _optional_text(registration, "orderId")
        registrations.append({
            "registration": _plain(registration),
            "participant": _plain(_get(client, core_table, registration_meta_key(organization_id, registration_id) | {"SK": "PERSON#PRIMARY"}) or {}),
            "event": _plain(_get(client, core_table, event_meta_key(organization_id, event_id)) or {}),
            "order": _plain(_get(client, core_table, order_meta_key(organization_id, order_id)) or {}) if order_id else {},
        })
    privacy_requests = []
    response = client.query(
        TableName=core_table,
        IndexName="EventIndex",
        KeyConditionExpression="#g2pk = :g2pk",
        ExpressionAttributeNames={"#g2pk": "G2PK"},
        ExpressionAttributeValues={":g2pk": {"S": f"USER#{user_id}#PRIVACY"}},
        ScanIndexForward=False,
        Limit=100,
    )
    if isinstance(response, dict):
        privacy_requests = [_plain(item) for item in response.get("Items", []) if isinstance(item, dict)]
    return {
        "exportedAt": _iso(int(time.time())),
        "profile": _plain(profile or {}),
        "registrations": registrations,
        "privacyRequests": privacy_requests,
    }


def _delete_account(dynamodb: Any, cognito: Any, user_id: str) -> dict[str, Any]:
    core_table = _required_environment("CORE_TABLE_NAME")
    identity_table = _required_environment("IDENTITY_TABLE_NAME")
    registrations = _owned_registrations(dynamodb, user_id)
    now = int(time.time())
    for registration in registrations:
        organization_id = _text(registration, "orgId")
        registration_id = _text(registration, "registrationId")
        registration_key = registration_meta_key(organization_id, registration_id)
        participant_key = registration_key | {"SK": "PERSON#PRIMARY"}
        participant = _get(dynamodb, core_table, participant_key)
        if participant:
            names = {"#name": "fullName", "#email": "email", "#phone": "phone", "#dob": "dateOfBirth", "#updated": "updatedAtEpoch"}
            values = {":name": {"S": "Deleted participant"}, ":empty": {"S": ""}, ":now": {"N": str(now)}}
            dynamodb.update_item(
                TableName=core_table,
                Key=_typed_key(participant_key),
                UpdateExpression="SET #name = :name, #email = :empty, #phone = :empty, #dob = :empty, #updated = :now",
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
            )
        dynamodb.update_item(
            TableName=core_table,
            Key=_typed_key(registration_key),
            UpdateExpression="SET participantId = :deleted, deletedAtEpoch = :now REMOVE G1PK, G1SK",
            ExpressionAttributeValues={":deleted": {"S": "DELETED_USER"}, ":now": {"N": str(now)}},
        )
        lookup_key = {"PK": f"UNIQUE#REGISTRATION#{registration_id}", "SK": "OWNER"}
        lookup = _get(dynamodb, core_table, lookup_key)
        if lookup:
            dynamodb.update_item(
                TableName=core_table,
                Key=_typed_key(lookup_key),
                UpdateExpression="SET participantId = :deleted, deletedAtEpoch = :now",
                ExpressionAttributeValues={":deleted": {"S": "DELETED_USER"}, ":now": {"N": str(now)}},
            )
    dynamodb.delete_item(TableName=identity_table, Key=_typed_key(user_profile_key(user_id)))
    cognito.delete_user(UserPoolId=_required_environment("COGNITO_USER_POOL_ID"), Username=user_id)
    return {"status": "deleted", "deletedAt": _iso(now), "retainedRegistrationCount": len(registrations)}


def _owned_registrations(client: Any, user_id: str) -> list[dict[str, Any]]:
    response = client.query(
        TableName=_required_environment("CORE_TABLE_NAME"),
        IndexName="OwnerIndex",
        KeyConditionExpression="#g1pk = :g1pk AND begins_with(#g1sk, :prefix)",
        ExpressionAttributeNames={"#g1pk": "G1PK", "#g1sk": "G1SK"},
        ExpressionAttributeValues={":g1pk": {"S": f"USER#{user_id}"}, ":prefix": {"S": "REG#"}},
        ScanIndexForward=False,
        Limit=100,
    )
    return [item for item in response.get("Items", []) if isinstance(item, dict)] if isinstance(response, dict) else []


def _get(client: Any, table: str, key: dict[str, str]) -> dict[str, Any] | None:
    response = client.get_item(TableName=table, Key=_typed_key(key), ConsistentRead=True)
    item = response.get("Item") if isinstance(response, dict) else None
    return item if isinstance(item, dict) else None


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


def _typed_key(key: dict[str, str]) -> dict[str, dict[str, str]]:
    return {name: {"S": value} for name, value in key.items()}


def _text(item: dict[str, Any], name: str) -> str:
    value = _optional_text(item, name)
    if value is None:
        raise ValueError(f"record is missing {name}")
    return value


def _optional_text(item: dict[str, Any], name: str) -> str | None:
    value = item.get(name)
    return value.get("S") if isinstance(value, dict) and isinstance(value.get("S"), str) and value["S"] else None


def _plain(value: Any) -> Any:
    if isinstance(value, dict):
        if set(value) == {"S"}: return value["S"]
        if set(value) == {"N"}:
            try: return int(value["N"])
            except (TypeError, ValueError): return value["N"]
        if set(value) == {"BOOL"}: return value["BOOL"]
        if set(value) == {"NULL"}: return None
        if set(value) == {"SS"}: return list(value["SS"])
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, list): return [_plain(item) for item in value]
    return value


def _iso(epoch: int) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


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
