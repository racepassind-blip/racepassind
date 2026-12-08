"""Organization and organizer-membership HTTP adapters."""

from __future__ import annotations

import base64
import json
import os
import uuid
from datetime import datetime, timezone
from email import policy
from email.parser import BytesParser
from typing import Any

from backend.api.auth import require_authenticated, require_organization_membership, require_privileged_admin, resolve_authenticated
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

        if route in {
            "GET /organizer/organizations/{organizationId}",
            "PUT /organizer/organizations/{organizationId}",
            "POST /organizer/organizations/{organizationId}/logo",
            "GET /organizer/organizations/{organizationId}/paid-verification",
            "GET /organizer/organizations/{organizationId}/paid-verification/documents",
            "POST /organizer/organizations/{organizationId}/paid-verification",
            "POST /organizer/organizations/{organizationId}/paid-verification/documents",
            "POST /organizer/organizations/{organizationId}/payment-methods/request",
        }:
            auth = resolve_authenticated(event)
            import boto3

            dynamodb = boto3.client("dynamodb")
            organization_id = _path_value(event, "organizationId")
            require_organization_membership(
                dynamodb,
                identity_table_name=_required_environment("IDENTITY_TABLE_NAME"),
                auth=auth,
                organization_id=organization_id,
            )
            profile = _get_organizer_profile(dynamodb, organization_id)
            if route == "GET /organizer/organizations/{organizationId}/paid-verification":
                return _response(200, _paid_verification_view(profile, organization_id), request_id)
            if route == "GET /organizer/organizations/{organizationId}/paid-verification/documents":
                return _response(200, _document_views(_organization_media_s3_client(), _verification_documents(profile)), request_id)
            if route == "POST /organizer/organizations/{organizationId}/paid-verification/documents":
                document, content, content_type = _document_upload(event)
                document["objectKey"] = f"verification/{organization_id}/{document['id']}"
                s3 = _organization_media_s3_client()
                s3.put_object(
                    Bucket=_required_environment("VERIFICATION_BUCKET"),
                    Key=document["objectKey"],
                    Body=content,
                    ContentType=content_type,
                    ServerSideEncryption="AES256",
                )
                documents = _verification_documents(profile)
                replaced = [item for item in documents if item.get("documentType") == document["documentType"]]
                documents = [item for item in documents if item.get("documentType") != document["documentType"]]
                documents.append(document)
                try:
                    profile = _update_verification_fields(dynamodb, organization_id, {"verificationDocuments": json.dumps(documents, separators=(",", ":"))})
                except Exception:
                    try:
                        s3.delete_object(Bucket=_required_environment("VERIFICATION_BUCKET"), Key=document["objectKey"])
                    except Exception as cleanup_error:  # pragma: no cover - provider cleanup boundary
                        print(json.dumps({"event": "verification_document_cleanup_failed", "organizationId": organization_id, "errorType": type(cleanup_error).__name__}))
                    raise
                for previous in replaced:
                    previous_key = previous.get("objectKey")
                    if isinstance(previous_key, str) and previous_key and previous_key != document["objectKey"]:
                        try:
                            s3.delete_object(Bucket=_required_environment("VERIFICATION_BUCKET"), Key=previous_key)
                        except Exception as cleanup_error:  # pragma: no cover - provider cleanup boundary
                            print(json.dumps({"event": "verification_document_replacement_cleanup_failed", "organizationId": organization_id, "errorType": type(cleanup_error).__name__}))
                return _response(201, _document_views(s3, [document])[0], request_id)
            if route == "POST /organizer/organizations/{organizationId}/logo":
                content_type, extension, content = _logo_upload(event)
                s3 = _organization_media_s3_client()
                bucket = _required_environment("ORGANIZATION_MEDIA_BUCKET")
                object_key = f"organizations/{organization_id}/logo/{uuid.uuid4().hex}.{extension}"
                previous_key = _text(profile, "logoKey")
                s3.put_object(
                    Bucket=bucket,
                    Key=object_key,
                    Body=content,
                    ContentType=content_type,
                    ServerSideEncryption="AES256",
                )
                try:
                    profile = _update_organization_logo(
                        dynamodb,
                        organization_id,
                        object_key=object_key,
                        content_type=content_type,
                        size_bytes=len(content),
                        previous_key=previous_key,
                    )
                except Exception:
                    try:
                        s3.delete_object(Bucket=bucket, Key=object_key)
                    except Exception as cleanup_error:  # pragma: no cover - provider cleanup boundary
                        print(json.dumps({"event": "organization_logo_cleanup_failed", "organizationId": organization_id, "errorType": type(cleanup_error).__name__}))
                    raise
                if previous_key and previous_key != object_key:
                    try:
                        s3.delete_object(Bucket=bucket, Key=previous_key)
                    except Exception as cleanup_error:  # pragma: no cover - provider cleanup boundary
                        print(json.dumps({"event": "organization_logo_replacement_cleanup_failed", "organizationId": organization_id, "errorType": type(cleanup_error).__name__}))
                return _response(
                    201,
                    {
                        "organizationId": organization_id,
                        "logoUrl": _logo_url(s3, object_key),
                        "contentType": content_type,
                        "sizeBytes": len(content),
                    },
                    request_id,
                )
            if route == "POST /organizer/organizations/{organizationId}/payment-methods/request":
                body = _json_body(event)
                profile = _request_payment_methods(dynamodb, organization_id, profile, body)
                return _response(200, _paid_verification_view(profile, organization_id), request_id)
            if route == "POST /organizer/organizations/{organizationId}/paid-verification":
                profile = _submit_paid_verification(dynamodb, organization_id, profile, _json_body(event))
                return _response(200, _paid_verification_view(profile, organization_id), request_id)
            if route.startswith("PUT"):
                profile = _update_organizer_profile(dynamodb, organization_id, _json_body(event))
            else:
                profile = _get_organizer_profile(dynamodb, organization_id)
            return _response(200, _organization_view(profile), request_id)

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
    if method == "GET" and path.startswith("/organizer/organizations/"):
        if path.endswith("/paid-verification"):
            return "GET /organizer/organizations/{organizationId}/paid-verification"
        if path.endswith("/paid-verification/documents"):
            return "GET /organizer/organizations/{organizationId}/paid-verification/documents"
        return "GET /organizer/organizations/{organizationId}"
    if method == "PUT" and path.startswith("/organizer/organizations/"):
        return "PUT /organizer/organizations/{organizationId}"
    if method == "POST" and isinstance(path, str) and path.startswith("/organizer/organizations/"):
        if path.endswith("/logo"):
            return "POST /organizer/organizations/{organizationId}/logo"
        if path.endswith("/paid-verification/documents"):
            return "POST /organizer/organizations/{organizationId}/paid-verification/documents"
        if path.endswith("/paid-verification"):
            return "POST /organizer/organizations/{organizationId}/paid-verification"
        if path.endswith("/payment-methods/request"):
            return "POST /organizer/organizations/{organizationId}/payment-methods/request"
    raise ValueError("request route is not supported")


def _get_organizer_profile(client: Any, organization_id: str) -> dict[str, Any]:
    response = client.get_item(
        TableName=_required_environment("CORE_TABLE_NAME"),
        Key={"PK": {"S": f"ORG#{organization_id}"}, "SK": {"S": "PROFILE"}},
        ConsistentRead=True,
    )
    profile = response.get("Item") if isinstance(response, dict) else None
    if not isinstance(profile, dict):
        raise OrganizationUnavailable("organization is not available")
    return profile


def _update_organizer_profile(client: Any, organization_id: str, body: dict[str, Any]) -> dict[str, Any]:
    allowed = {"name", "organization_type", "city", "state", "description", "website"}
    if set(body) - allowed:
        raise ValueError("body contains unsupported organization fields")
    name = _bounded_text(body.get("name"), "name", 2, 160)
    organization_type = _optional_bounded_text(body.get("organization_type"), "organization_type", 0, 80)
    city = _bounded_text(body.get("city"), "city", 1, 120)
    state = _bounded_text(body.get("state"), "state", 1, 120)
    description = _optional_bounded_text(body.get("description"), "description", 0, 2000)
    website = _optional_bounded_text(body.get("website"), "website", 0, 500)
    now = str(int(__import__("time").time()))
    client.update_item(
        TableName=_required_environment("CORE_TABLE_NAME"),
        Key={"PK": {"S": f"ORG#{organization_id}"}, "SK": {"S": "PROFILE"}},
        UpdateExpression="SET #name = :name, organizationType = :organizationType, city = :city, #state = :state, description = :description, website = :website, updatedAtEpoch = :now",
        ExpressionAttributeNames={"#name": "name", "#state": "state"},
        ExpressionAttributeValues={
            ":name": {"S": name},
            ":organizationType": {"S": organization_type or ""},
            ":city": {"S": city},
            ":state": {"S": state},
            ":description": {"S": description or ""},
            ":website": {"S": website or ""},
            ":now": {"N": now},
        },
        ConditionExpression="attribute_exists(PK)",
        ReturnValues="ALL_NEW",
    )
    return _get_organizer_profile(client, organization_id)


def _organization_view(item: dict[str, Any]) -> dict[str, Any]:
    def text(name: str) -> str | None:
        value = item.get(name)
        return value.get("S") if isinstance(value, dict) and isinstance(value.get("S"), str) and value["S"] else None

    return {
        "id": text("organizationId") or text("organization_id"),
        "name": text("name") or "Organization",
        "organizationType": text("organizationType"),
        "city": text("city"),
        "state": text("state"),
        "description": text("description"),
        "website": text("website"),
        "logoUrl": _logo_url_for_profile(item),
        "status": text("status") or "active",
        "onboardingStatus": "completed" if text("organizationType") and text("city") and text("state") else "pending",
        "allowDirectUpi": _bool(item, "allowDirectUpi"),
        "allowCashfree": _bool(item, "allowCashfree"),
        "paidVerificationStatus": text("paidVerificationStatus") or "NOT_SUBMITTED",
    }


def _paid_verification_view(profile: dict[str, Any], organization_id: str) -> dict[str, Any]:
    return {
        "organizationId": organization_id,
        "organizationName": _text(profile, "name") or "Organization",
        "organizationType": _text(profile, "organizationType"),
        "city": _text(profile, "city"),
        "state": _text(profile, "state"),
        "paidVerificationStatus": _text(profile, "paidVerificationStatus") or "NOT_SUBMITTED",
        "panNumber": _text(profile, "panNumber"),
        "nameAsPerPan": _text(profile, "nameAsPerPan"),
        "gstRegistered": _bool(profile, "gstRegistered"),
        "gstNumber": _text(profile, "gstNumber"),
        "billingName": _text(profile, "billingName") or _text(profile, "name"),
        "billingAddress": _text(profile, "billingAddress"),
        "billingCity": _text(profile, "city"),
        "billingState": _text(profile, "billingState") or _text(profile, "state"),
        "billingPincode": _text(profile, "billingPincode"),
        "submittedAt": _iso_epoch(profile, "submittedAtEpoch"),
        "reviewedAt": _iso_epoch(profile, "reviewedAtEpoch"),
        "rejectionReason": _text(profile, "rejectionReason"),
        "suspensionReason": _text(profile, "suspensionReason"),
        "requestedPaymentMethods": _json_list(profile, "requestedPaymentMethods"),
        "upiId": _text(profile, "upiId"),
        "payeeName": _text(profile, "payeeName"),
        "directUpiDestinationStatus": _text(profile, "directUpiDestinationStatus"),
        "allowDirectUpi": _bool(profile, "allowDirectUpi"),
        "allowCashfree": _bool(profile, "allowCashfree"),
    }


def _verification_documents(profile: dict[str, Any]) -> list[dict[str, str]]:
    raw = profile.get("verificationDocuments")
    if not isinstance(raw, dict) or not isinstance(raw.get("S"), str) or not raw["S"]:
        return []
    try:
        decoded = json.loads(raw["S"])
    except json.JSONDecodeError:
        return []
    return [item for item in decoded if isinstance(item, dict)] if isinstance(decoded, list) else []


def _submit_paid_verification(client: Any, organization_id: str, profile: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    allowed = {"pan_number", "name_as_per_pan", "gst_registered", "gst_number", "billing_name", "billing_address", "billing_city", "billing_state", "billing_pincode", "accept_terms", "terms_accepted_at", "requested_payment_methods", "upi_id", "payee_name"}
    if set(body) - allowed:
        raise ValueError("body contains unsupported verification fields")
    pan = _bounded_text(body.get("pan_number"), "pan_number", 10, 10).upper()
    if not __import__("re").fullmatch(r"[A-Z]{5}[0-9]{4}[A-Z]", pan):
        raise ValueError("pan_number is invalid")
    if body.get("accept_terms") is not True:
        raise ValueError("accept_terms must be true")
    gst_registered = body.get("gst_registered") is True
    gst_number = _optional_bounded_text(body.get("gst_number"), "gst_number", 0, 32)
    if gst_registered and (not gst_number or len(gst_number) != 15):
        raise ValueError("gst_number is required when GST is enabled")
    methods = _payment_methods(body.get("requested_payment_methods"))
    upi_id = _optional_bounded_text(body.get("upi_id"), "upi_id", 0, 320)
    payee_name = _optional_bounded_text(body.get("payee_name"), "payee_name", 0, 160)
    if "DIRECT_UPI" in methods and (not upi_id or not payee_name):
        raise ValueError("upi_id and payee_name are required for Direct UPI")
    now = int(__import__("time").time())
    fields = {
        "paidVerificationStatus": "UNDER_REVIEW",
        "panNumber": pan,
        "nameAsPerPan": _bounded_text(body.get("name_as_per_pan"), "name_as_per_pan", 2, 160),
        "gstRegistered": gst_registered,
        "gstNumber": gst_number or "",
        "billingName": _bounded_text(body.get("billing_name"), "billing_name", 2, 160),
        "billingAddress": _bounded_text(body.get("billing_address"), "billing_address", 5, 500),
        "billingCity": _bounded_text(body.get("billing_city"), "billing_city", 2, 120),
        "billingState": _bounded_text(body.get("billing_state"), "billing_state", 2, 120),
        "billingPincode": _bounded_text(body.get("billing_pincode"), "billing_pincode", 6, 6),
        "requestedPaymentMethods": json.dumps(methods),
        "upiId": upi_id or "",
        "payeeName": payee_name or "",
        "directUpiDestinationStatus": "UNDER_REVIEW" if "DIRECT_UPI" in methods else "",
        "submittedAtEpoch": now,
        "rejectionReason": "",
        "suspensionReason": "",
    }
    return _update_verification_fields(client, organization_id, fields)


def _request_payment_methods(client: Any, organization_id: str, profile: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    if set(body) - {"requested_payment_methods", "upi_id", "payee_name"}:
        raise ValueError("body contains unsupported payment method fields")
    methods = _payment_methods(body.get("requested_payment_methods"))
    current = set(_json_list(profile, "requestedPaymentMethods"))
    requested = sorted(current.union(methods))
    upi_id = _optional_bounded_text(body.get("upi_id"), "upi_id", 0, 320)
    payee_name = _optional_bounded_text(body.get("payee_name"), "payee_name", 0, 160)
    if "DIRECT_UPI" in methods and (not upi_id or not payee_name):
        raise ValueError("upi_id and payee_name are required for Direct UPI")
    fields = {"paidVerificationStatus": "UNDER_REVIEW", "requestedPaymentMethods": json.dumps(requested)}
    if upi_id is not None: fields.update({"upiId": upi_id, "payeeName": payee_name or "", "directUpiDestinationStatus": "UNDER_REVIEW"})
    return _update_verification_fields(client, organization_id, fields)


def _document_upload(event: dict[str, Any]) -> tuple[dict[str, Any], bytes, str]:
    raw = event.get("body")
    if not isinstance(raw, str) or not raw:
        raise ValueError("document body is required")
    try:
        data = base64.b64decode(raw, validate=True) if event.get("isBase64Encoded") is True else raw.encode("utf-8")
    except (ValueError, UnicodeEncodeError) as error:
        raise ValueError("document body is invalid") from error
    if len(data) > 10_000_000:
        raise ValueError("document is too large")
    content_type = _header_value(event, "content-type")
    document_type = None
    filename = None
    size = len(data)
    file_data = data
    file_content_type = "application/octet-stream"
    if content_type and content_type.lower().startswith("multipart/"):
        message = BytesParser(policy=policy.default).parsebytes(b"MIME-Version: 1.0\r\nContent-Type: " + content_type.encode() + b"\r\n\r\n" + data)
        for part in message.iter_parts():
            if part.get_content_disposition() != "form-data":
                continue
            field = part.get_param("name", header="Content-Disposition")
            if field == "document_type":
                value = part.get_payload(decode=True)
                if not isinstance(value, bytes):
                    raise ValueError("document_type is invalid")
                try:
                    document_type = value.decode("utf-8").strip()
                except UnicodeDecodeError as error:
                    raise ValueError("document_type is invalid") from error
            if field == "file":
                filename = part.get_filename()
                file_data = part.get_payload(decode=True) or b""
                file_content_type = part.get_content_type() or "application/octet-stream"
                size = len(file_data)
    if not document_type or document_type not in {"PAN_CARD", "GST_CERTIFICATE", "ADDRESS_PROOF", "OTHER"}:
        raise ValueError("document_type is invalid")
    if not filename:
        raise ValueError("file is required")
    if file_content_type not in {"application/pdf", "image/jpeg", "image/png", "image/webp"}:
        raise ValueError("file type is not supported")
    if not file_data or size > 10_000_000:
        raise ValueError("file is empty or too large")
    return (
        {"id": uuid.uuid4().hex, "documentType": document_type, "filename": _bounded_text(filename, "filename", 1, 240), "sizeBytes": size},
        file_data,
        file_content_type,
    )


def _logo_upload(event: dict[str, Any]) -> tuple[str, str, bytes]:
    headers = event.get("headers") if isinstance(event.get("headers"), dict) else {}
    content_type = next(
        (
            str(value)
            for key, value in headers.items()
            if isinstance(key, str) and key.lower() == "content-type" and value
        ),
        "",
    )
    if not content_type.lower().startswith("multipart/form-data"):
        raise ValueError("multipart logo upload is required")
    raw = event.get("body")
    if not isinstance(raw, str) or not raw:
        raise ValueError("logo upload is empty")
    try:
        payload = base64.b64decode(raw, validate=True) if event.get("isBase64Encoded") is True else raw.encode("utf-8")
        message = BytesParser(policy=policy.default).parsebytes(
            (f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n").encode("utf-8") + payload
        )
    except (ValueError, TypeError, UnicodeEncodeError) as error:
        raise ValueError("logo upload is invalid") from error
    extensions = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}
    for part in message.iter_attachments():
        part_type = part.get_content_type()
        body = part.get_payload(decode=True)
        if not part.get_filename() or not isinstance(body, bytes):
            continue
        if part_type not in extensions:
            raise ValueError("Only JPEG, PNG, and WebP logos are supported")
        if not body:
            raise ValueError("Logo file is empty")
        if len(body) > 5 * 1024 * 1024:
            raise ValueError("Logo must be 5 MB or smaller")
        valid_signature = (
            (part_type == "image/jpeg" and body.startswith(b"\xff\xd8\xff"))
            or (part_type == "image/png" and body.startswith(b"\x89PNG\r\n\x1a\n"))
            or (part_type == "image/webp" and body.startswith(b"RIFF") and body[8:12] == b"WEBP")
        )
        if not valid_signature:
            raise ValueError("Logo content does not match its declared type")
        return part_type, extensions[part_type], body
    raise ValueError("A logo image is required")


def _logo_url(s3: Any, object_key: str) -> str:
    return s3.generate_presigned_url(
        "get_object",
        Params={"Bucket": _required_environment("ORGANIZATION_MEDIA_BUCKET"), "Key": object_key},
        ExpiresIn=_environment_int("ORGANIZATION_MEDIA_SIGNED_URL_TTL_SECONDS", 900),
    )


def _logo_url_for_profile(profile: dict[str, Any]) -> str | None:
    object_key = _text(profile, "logoKey")
    if object_key:
        if not os.environ.get("ORGANIZATION_MEDIA_BUCKET"):
            return _text(profile, "logoUrl")
        return _logo_url(_organization_media_s3_client(), object_key)
    return _text(profile, "logoUrl")


def _organization_media_s3_client() -> Any:
    import boto3
    from botocore.config import Config

    region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION")
    return boto3.client(
        "s3",
        region_name=region,
        config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}),
    )


def _update_organization_logo(
    client: Any,
    organization_id: str,
    *,
    object_key: str,
    content_type: str,
    size_bytes: int,
    previous_key: str | None,
) -> dict[str, Any]:
    response = client.update_item(
        TableName=_required_environment("CORE_TABLE_NAME"),
        Key={"PK": {"S": f"ORG#{organization_id}"}, "SK": {"S": "PROFILE"}},
        UpdateExpression="SET logoKey = :logoKey, logoContentType = :contentType, logoSizeBytes = :sizeBytes, logoUpdatedAtEpoch = :now REMOVE logoUrl",
        ExpressionAttributeValues={
            ":logoKey": {"S": object_key},
            ":contentType": {"S": content_type},
            ":sizeBytes": {"N": str(size_bytes)},
            ":now": {"N": str(int(__import__("time").time()))},
            ":previousKey": {"S": previous_key or ""},
        },
        ConditionExpression="attribute_exists(PK) AND (attribute_not_exists(logoKey) OR logoKey = :previousKey)",
        ReturnValues="ALL_NEW",
    )
    updated = response.get("Attributes") if isinstance(response, dict) else None
    return updated if isinstance(updated, dict) else _get_organizer_profile(client, organization_id)


def _document_views(s3: Any, documents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result = []
    for document in documents:
        view = {key: value for key, value in document.items() if key != "objectKey"}
        object_key = document.get("objectKey")
        view["readUrl"] = ""
        if isinstance(object_key, str) and object_key:
            view["readUrl"] = s3.generate_presigned_url(
                "get_object",
                Params={"Bucket": _required_environment("VERIFICATION_BUCKET"), "Key": object_key},
                ExpiresIn=300,
            )
        result.append(view)
    return result


def _update_verification_fields(client: Any, organization_id: str, fields: dict[str, Any]) -> dict[str, Any]:
    names: dict[str, str] = {}
    values: dict[str, dict[str, Any]] = {}
    assignments = []
    for index, (name, value) in enumerate(fields.items()):
        alias = f"#v{index}"; token = f":v{index}"; names[alias] = name; values[token] = _ddb_value(value); assignments.append(f"{alias} = {token}")
    response = client.update_item(TableName=_required_environment("CORE_TABLE_NAME"), Key={"PK": {"S": f"ORG#{organization_id}"}, "SK": {"S": "PROFILE"}}, UpdateExpression="SET " + ", ".join(assignments), ExpressionAttributeNames=names, ExpressionAttributeValues=values, ConditionExpression="attribute_exists(PK)", ReturnValues="ALL_NEW")
    updated = response.get("Attributes") if isinstance(response, dict) else None
    return updated if isinstance(updated, dict) else _get_organizer_profile(client, organization_id)


def _payment_methods(value: Any) -> list[str]:
    if not isinstance(value, list) or not value or any(item not in {"DIRECT_UPI", "CASHFREE"} for item in value):
        raise ValueError("requested_payment_methods is invalid")
    return sorted(set(value))


def _json_list(item: dict[str, Any], name: str) -> list[str]:
    value = item.get(name)
    raw = value.get("S") if isinstance(value, dict) else None
    try: decoded = json.loads(raw) if isinstance(raw, str) and raw else []
    except json.JSONDecodeError: return []
    return [entry for entry in decoded if isinstance(entry, str)] if isinstance(decoded, list) else []


def _iso_epoch(item: dict[str, Any], name: str) -> str | None:
    value = item.get(name)
    try: epoch = int(value["N"]) if isinstance(value, dict) else 0
    except (KeyError, TypeError, ValueError): epoch = 0
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat() if epoch else None


def _bool(item: dict[str, Any], name: str) -> bool:
    value = item.get(name)
    return bool(value.get("BOOL")) if isinstance(value, dict) and "BOOL" in value else False


def _ddb_value(value: Any) -> dict[str, Any]:
    if isinstance(value, bool): return {"BOOL": value}
    if isinstance(value, int): return {"N": str(value)}
    return {"S": str(value)}


def _text(item: dict[str, Any], name: str) -> str | None:
    value = item.get(name)
    return value.get("S") if isinstance(value, dict) and isinstance(value.get("S"), str) and value["S"] else None


def _optional_bounded_text(value: Any, name: str, minimum: int, maximum: int) -> str | None:
    if value is None:
        return None
    return _bounded_text(value, name, minimum, maximum)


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


def _header_value(event: dict[str, Any], name: str) -> str | None:
    headers = event.get("headers")
    if not isinstance(headers, dict):
        return None
    for key, value in headers.items():
        if isinstance(key, str) and key.lower() == name.lower() and isinstance(value, str):
            return value
    return None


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


def _environment_int(name: str, default: int) -> int:
    value = os.environ.get(name)
    if value is None:
        return default
    try:
        parsed = int(value)
    except ValueError as error:
        raise RuntimeError(f"{name} must be an integer") from error
    if parsed <= 0:
        raise RuntimeError(f"{name} must be greater than zero")
    return parsed


def _domain_error(error: Exception, request_id: str) -> dict[str, Any]:
    if isinstance(error, PermissionError):
        if str(error) in {"authentication required", "authenticated subject is invalid"}:
            return _response(401, {"code": "authentication_required", "message": "Authentication required"}, request_id)
        return _response(403, {"code": "access_denied", "message": str(error)}, request_id)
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
