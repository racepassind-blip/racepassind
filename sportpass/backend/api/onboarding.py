"""Public organizer application compatibility endpoints.

The V1 signup screen is intentionally retained in the V2 frontend.  This
adapter keeps that screen's multipart submission and application-status flow
while storing the application in the V2 canonical tables.  The application
password is only a verifier for the pre-account status lookup; Cognito remains
the source of truth for the eventual authenticated organizer session.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
import uuid
from email import policy
from email.parser import BytesParser
from typing import Any

from backend.persistence.keys import organization_profile_key, user_profile_key


_ORGANIZATION_TYPES = {
    "RUNNING_CLUB",
    "CYCLING_CLUB",
    "TREK_ORGANIZER",
    "BADMINTON_ACADEMY",
    "SPORTS_ACADEMY",
    "OTHER",
}
_DISCOVERY_SOURCES = {"REFERRAL", "SOCIAL_MEDIA", "SEARCH", "EVENT", "OTHER"}
# Keep the accepted values aligned with the public signup form.  The legacy
# spelling/value is retained so an existing application can still be edited.
_ID_PROOF_TYPES = {
    "AADHAAR",
    "PAN",
    "PASSPORT",
    "DRIVING_LICENSE",
    "DRIVING_LICENCE",
    "VOTER_ID",
    "GST",
    "REGISTRATION_CERTIFICATE",
    "ASSOCIATION_ID",
    "OTHER",
}
_ID_PROOF_MIME = {"application/pdf", "image/png", "image/jpeg", "image/webp"}
_PASSWORD_ITERATIONS = 310_000
_PASSWORD_MIN_LENGTH = 8


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    request_id = _request_id(event, context)
    try:
        route = _route(event)
        import boto3

        dynamodb = boto3.client("dynamodb")
        cognito = boto3.client("cognito-idp")
        if route == "POST /auth/organizer-signup":
            return _response(201, _submit_application(dynamodb, cognito, boto3.client("s3"), event), request_id)
        if route == "POST /auth/organizer-application/status":
            return _response(200, _application_status(dynamodb, cognito, _json_body(event)), request_id)
        if route == "POST /auth/organizer-application/recover":
            return _response(200, _recover_application(cognito, _json_body(event)), request_id)
        return _response(404, {"code": "not_found", "message": "Route not found"}, request_id)
    except _InvalidRequest as error:
        return _response(422, {"code": "invalid_request", "message": str(error)}, request_id)
    except _Conflict as error:
        return _response(409, {"code": "application_conflict", "message": str(error)}, request_id)
    except _Unauthorized as error:
        return _response(401, {"code": "invalid_credentials", "message": str(error)}, request_id)
    except Exception as error:  # pragma: no cover - AWS/runtime boundary
        error_code = _aws_error_code(error)
        if error_code == "InvalidPasswordException":
            return _response(422, {"code": "invalid_request", "message": "Password must be at least 8 characters with upper, lower, number, and symbol"}, request_id)
        if error_code == "UsernameExistsException":
            return _response(409, {"code": "application_conflict", "message": "This email already has an account. Sign in, or use application recovery to resend its verification code."}, request_id)
        if error_code in {"LimitExceededException", "TooManyRequestsException"}:
            return _response(429, {"code": "rate_limited", "message": "Too many signup attempts. Please wait a moment and try again."}, request_id)
        print(json.dumps({"event": "onboarding_unexpected_error", "requestId": request_id, "errorType": type(error).__name__, "errorCode": error_code, "errorMessage": _aws_error_message(error)}))
        return _response(500, {"code": "internal_error", "message": "Unable to process organizer application"}, request_id)


class _InvalidRequest(ValueError):
    pass


class _Conflict(ValueError):
    pass


class _Unauthorized(ValueError):
    pass


def _submit_application(dynamodb: Any, cognito: Any, s3: Any, event: dict[str, Any]) -> dict[str, Any]:
    form, proof, proof_type, filename = _multipart_form(event)
    email = _email(form.get("email"))
    password = _password(form.get("password"))
    organization_id = _application_id(email)
    core_table = _required_environment("CORE_TABLE_NAME")
    identity_table = _required_environment("IDENTITY_TABLE_NAME")
    existing = _get(dynamodb, core_table, organization_profile_key(organization_id))
    existing_compatibility = _compatibility(existing or {})
    existing_status = existing_compatibility.get("applicationStatus")
    if existing is not None and existing_status != "changes_requested":
        if existing_status == "pending":
            raise _Conflict("An organizer application for this email is already pending")
        if existing_status == "approved":
            raise _Conflict("This email already has an approved organizer application")
        raise _Conflict("This organizer application cannot be resubmitted")

    organization_type = _choice(form.get("organization_type"), "organization_type", _ORGANIZATION_TYPES)
    id_proof_type = _choice(form.get("id_proof_type"), "id_proof_type", _ID_PROOF_TYPES)
    discovery_source = _choice(form.get("discovery_source"), "discovery_source", _DISCOVERY_SOURCES)
    organization_name = _bounded(form.get("organization_name"), "organization_name", 2, 160)
    applicant_name = _bounded(form.get("name"), "name", 2, 120)
    phone = _bounded(form.get("phone"), "phone", 7, 32)
    address = _bounded(form.get("address"), "address", 5, 1000)
    city = _bounded(form.get("city"), "city", 2, 120)
    state = _bounded(form.get("state"), "state", 2, 120)
    pincode = form.get("pincode", "").strip()
    if not re.fullmatch(r"[1-9][0-9]{5}", pincode):
        raise _InvalidRequest("pincode is invalid")
    event_history = _bounded(form.get("event_history"), "event_history", 10, 2000)
    if form.get("privacy_policy_accepted", "").lower() != "true":
        raise _InvalidRequest("privacy_policy_accepted must be true")
    if not proof or len(proof) > 2_000_000:
        raise _InvalidRequest("id proof is empty or too large")
    _validate_proof(proof, proof_type)

    user_id = existing_compatibility.get("applicationUserId")
    created_cognito_user = False
    needs_confirmation = True
    if isinstance(user_id, str) and user_id:
        current_confirmation = _cognito_needs_confirmation(cognito, email)
        if current_confirmation is None:
            # A previous failed submission may have been rolled back from
            # Cognito while its compatibility record remained. Recreate the
            # account so the applicant receives a fresh verification code.
            user_id = None
        else:
            needs_confirmation = current_confirmation
    if not user_id:
        try:
            result = cognito.sign_up(
                ClientId=_required_environment("COGNITO_USER_POOL_CLIENT_ID"),
                Username=email,
                Password=password,
                UserAttributes=[{"Name": "email", "Value": email}, {"Name": "name", "Value": applicant_name}],
            )
            user_id = result.get("UserSub")
            needs_confirmation = not bool(result.get("UserConfirmed"))
        except Exception as error:
            if _aws_error_code(error) == "UsernameExistsException":
                user = cognito.admin_get_user(UserPoolId=_required_environment("COGNITO_USER_POOL_ID"), Username=email)
                attributes = user.get("UserAttributes", []) if isinstance(user, dict) else []
                email_verified = any(isinstance(attr, dict) and attr.get("Name") == "email_verified" and str(attr.get("Value", "")).lower() == "true" for attr in attributes)
                if user.get("UserStatus") != "CONFIRMED" or not email_verified:
                    raise _Conflict("An account already exists for this email but is not verified. Use ‘Already applied? Check status’ and choose ‘Resend or recover verification’.") from error
                raise _Conflict("This email already has a verified SportPass account. Sign in to continue.") from error
            raise
        if not isinstance(user_id, str) or not user_id:
            raise RuntimeError("Cognito did not return a user id")
        created_cognito_user = True

    now = int(time.time())
    verification_bucket = _required_environment("VERIFICATION_BUCKET")
    object_key = f"organizer-applications/{organization_id}/id-proof"
    proof_uploaded = False
    try:
        s3.put_object(
            Bucket=verification_bucket,
            Key=object_key,
            Body=proof,
            ContentType=proof_type,
            ServerSideEncryption="AES256",
        )
        proof_uploaded = True
        verifier = _password_verifier(password)
        compatibility = {
            **existing_compatibility,
            "applicationStatus": "pending",
            "applicationUserId": user_id,
            "applicationEmail": email,
            "applicationPasswordVerifier": verifier,
            "applicationMessage": "Organizer application submitted for review.",
            "organizationType": organization_type,
            "responsiblePerson": applicant_name,
            "address": address,
            "pincode": pincode,
            "eventHistory": event_history,
            "discoverySource": discovery_source,
            "paymentPreference": (form.get("payment_preference") or "").strip() or None,
            "idProofType": id_proof_type,
            "idProofFilename": filename,
            "hasIdProof": True,
            "privacyPolicyAccepted": True,
            "privacyPolicyVersion": "v1",
            "paymentDetails": {
                key: value
                for key, value in {
                    "upiId": (form.get("upi_id") or "").strip(),
                    "payeeName": (form.get("payee_name") or "").strip(),
                    "legalName": (form.get("legal_name") or "").strip(),
                    "panNumber": (form.get("pan_number") or "").strip(),
                }.items()
                if value
            },
            "applicationRejectionReason": None,
            "updatedAtEpoch": now,
        }
        document = {"id": hashlib.sha256(object_key.encode()).hexdigest()[:24], "documentType": id_proof_type, "filename": filename, "sizeBytes": len(proof), "objectKey": object_key}
        item = {
            **_typed_key(organization_profile_key(organization_id)),
            "entityType": {"S": "ORGANIZATION"},
            "schemaVersion": {"N": "1"},
            "version": {"N": "1"},
            "organizationId": {"S": organization_id},
            "name": {"S": organization_name},
            "slug": {"S": f"application-{organization_id}"},
            "status": {"S": "pending"},
            "email": {"S": email},
            "phone": {"S": phone},
            "responsiblePerson": {"S": applicant_name},
            "organizationType": {"S": organization_type},
            "city": {"S": city},
            "state": {"S": state},
            "verificationDocuments": {"S": json.dumps([document], separators=(",", ":"))},
            "compatibilityJson": {"S": json.dumps(compatibility, separators=(",", ":"), default=str)},
            "createdBy": {"S": user_id},
            "createdAtEpoch": {"N": str(_number(existing or {}, "createdAtEpoch", now))},
            "updatedAtEpoch": {"N": str(now)},
        }
        identity_item = {
            **_typed_key(user_profile_key(user_id)),
            "entityType": {"S": "USER_PROFILE"},
            "schemaVersion": {"N": "1"},
            "userId": {"S": user_id},
            "email": {"S": email},
            "emailVerified": {"BOOL": False},
            "displayName": {"S": applicant_name},
            "locale": {"S": "en-IN"},
            "createdAtEpoch": {"N": str(now)},
            "updatedAtEpoch": {"N": str(now)},
        }
        if existing is None:
            dynamodb.transact_write_items(
                TransactItems=[
                    {"Put": {"TableName": core_table, "Item": item, "ConditionExpression": "attribute_not_exists(PK)"}},
                    {"Put": {"TableName": identity_table, "Item": identity_item, "ConditionExpression": "attribute_not_exists(PK)"}},
                ],
                ClientRequestToken=hashlib.sha256(f"organizer-application:{email}".encode()).hexdigest()[:36],
            )
        elif created_cognito_user:
            dynamodb.transact_write_items(
                TransactItems=[
                    {"Update": {"TableName": core_table, "Key": _typed_key(organization_profile_key(organization_id)), "UpdateExpression": "SET #name = :name, phone = :phone, responsiblePerson = :responsiblePerson, organizationType = :organizationType, city = :city, #state = :state, verificationDocuments = :documents, compatibilityJson = :compatibility, #status = :pending, updatedAtEpoch = :now", "ExpressionAttributeNames": {"#name": "name", "#state": "state", "#status": "status"}, "ExpressionAttributeValues": {":name": {"S": organization_name}, ":phone": {"S": phone}, ":responsiblePerson": {"S": applicant_name}, ":organizationType": {"S": organization_type}, ":city": {"S": city}, ":state": {"S": state}, ":documents": {"S": json.dumps([document], separators=(",", ":"))}, ":compatibility": {"S": json.dumps(compatibility, separators=(",", ":"), default=str)}, ":pending": {"S": "pending"}, ":now": {"N": str(now)}}, "ConditionExpression": "attribute_exists(PK)"}},
                    {"Put": {"TableName": identity_table, "Item": identity_item, "ConditionExpression": "attribute_not_exists(PK)"}},
                ],
                ClientRequestToken=hashlib.sha256(f"organizer-application:{email}:recreated".encode()).hexdigest()[:36],
            )
        else:
            dynamodb.update_item(
                TableName=core_table,
                Key=_typed_key(organization_profile_key(organization_id)),
                UpdateExpression="SET #name = :name, phone = :phone, responsiblePerson = :responsiblePerson, organizationType = :organizationType, city = :city, #state = :state, verificationDocuments = :documents, compatibilityJson = :compatibility, #status = :pending, updatedAtEpoch = :now",
                ExpressionAttributeNames={"#name": "name", "#state": "state", "#status": "status"},
                ExpressionAttributeValues={":name": {"S": organization_name}, ":phone": {"S": phone}, ":responsiblePerson": {"S": applicant_name}, ":organizationType": {"S": organization_type}, ":city": {"S": city}, ":state": {"S": state}, ":documents": {"S": json.dumps([document], separators=(",", ":"))}, ":compatibility": {"S": json.dumps(compatibility, separators=(",", ":"), default=str)}, ":pending": {"S": "pending"}, ":now": {"N": str(now)}},
                ConditionExpression="attribute_exists(PK)",
            )
    except Exception:
        if created_cognito_user:
            _rollback_created_user(cognito, s3, email, verification_bucket, object_key, proof_uploaded, organization_id)
        elif proof_uploaded:
            # Existing-account resubmissions do not own the Cognito account;
            # always remove only the new proof object if persistence failed.
            try:
                s3.delete_object(Bucket=verification_bucket, Key=object_key)
            except Exception:
                pass
        raise
    return {"applicationId": organization_id, "status": "pending", "needsConfirmation": needs_confirmation}


def _application_status(dynamodb: Any, cognito: Any, body: dict[str, Any]) -> dict[str, Any]:
    email = _email(body.get("email"))
    # Keep status lookup compatible with applications created before the
    # Cognito-aligned signup password policy was enforced.
    password = _status_password(body.get("password"))
    item = _get(dynamodb, _required_environment("CORE_TABLE_NAME"), organization_profile_key(_application_id(email)))
    if not item:
        raise _Unauthorized("Invalid email or password")
    compatibility = _compatibility(item)
    verifier = compatibility.get("applicationPasswordVerifier")
    if not isinstance(verifier, str) or not _verify_password(password, verifier):
        raise _Unauthorized("Invalid email or password")
    confirmation_state = _cognito_needs_confirmation(cognito, email)
    return {
        "id": _text(item, "organizationId"),
        "status": compatibility.get("applicationStatus", "pending"),
        "organizationName": _optional_text(item, "name") or "Organization",
        "applicantName": _optional_text(item, "responsiblePerson") or "Organizer",
        "phone": _optional_text(item, "phone"),
        "organizationType": _optional_text(item, "organizationType"),
        "address": compatibility.get("address"),
        "city": _optional_text(item, "city"),
        "state": _optional_text(item, "state"),
        "pincode": compatibility.get("pincode"),
        "eventHistory": compatibility.get("eventHistory"),
        "discoverySource": compatibility.get("discoverySource"),
        "paymentPreference": compatibility.get("paymentPreference"),
        "idProofType": compatibility.get("idProofType"),
        "rejectionReason": compatibility.get("applicationRejectionReason"),
        "createdAt": _iso(_number(item, "createdAtEpoch", 0)),
        "paymentDetails": compatibility.get("paymentDetails") if isinstance(compatibility.get("paymentDetails"), dict) else {},
        "emailVerified": confirmation_state is False,
        "accountRecoverable": confirmation_state is None,
    }


def _recover_application(cognito: Any, body: dict[str, Any]) -> dict[str, Any]:
    """Resend confirmation for an existing, unconfirmed Cognito account."""
    email = _email(body.get("email"))
    try:
        user = cognito.admin_get_user(
            UserPoolId=_required_environment("COGNITO_USER_POOL_ID"),
            Username=email,
        )
    except Exception as error:
        if _aws_error_code(error) in {"UserNotFoundException", "ResourceNotFoundException"}:
            raise _Conflict("No unverified account was found for that email. Submit the application again to create one.") from error
        raise
    attrs = user.get("UserAttributes", []) if isinstance(user, dict) else []
    verified = any(isinstance(attr, dict) and attr.get("Name") == "email_verified" and str(attr.get("Value", "")).lower() == "true" for attr in attrs)
    if user.get("UserStatus") == "CONFIRMED" and verified:
        return {"status": "already_verified"}
    return {"status": "code_required"}


def _multipart_form(event: dict[str, Any]) -> tuple[dict[str, str], bytes, str, str]:
    raw = event.get("body")
    if not isinstance(raw, str) or not raw:
        raise _InvalidRequest("request body is required")
    try:
        payload = base64.b64decode(raw, validate=True) if event.get("isBase64Encoded") is True else raw.encode("utf-8")
    except (ValueError, UnicodeEncodeError) as error:
        raise _InvalidRequest("request body is invalid") from error
    if len(payload) > 5_000_000:
        raise _InvalidRequest("request body is too large")
    content_type = _header(event, "content-type")
    if not content_type.lower().startswith("multipart/"):
        raise _InvalidRequest("multipart form data is required")
    message = BytesParser(policy=policy.default).parsebytes(b"MIME-Version: 1.0\r\nContent-Type: " + content_type.encode() + b"\r\n\r\n" + payload)
    fields: dict[str, str] = {}
    proof = b""
    proof_type = ""
    filename = "id-proof"
    for part in message.iter_parts():
        if part.get_content_disposition() != "form-data":
            continue
        name = part.get_param("name", header="Content-Disposition")
        if not isinstance(name, str):
            continue
        value = part.get_payload(decode=True) or b""
        if name == "id_proof":
            proof = value
            proof_type = (part.get_content_type() or "").lower()
            filename = part.get_filename() or filename
        else:
            fields[name] = value.decode("utf-8", errors="replace").strip()
    if proof_type not in _ID_PROOF_MIME:
        raise _InvalidRequest("id proof file type is not supported")
    if len(filename) > 240:
        raise _InvalidRequest("id proof filename is invalid")
    return fields, proof, proof_type, filename


def _validate_proof(data: bytes, content_type: str) -> None:
    signatures = {"application/pdf": data.startswith(b"%PDF-"), "image/png": data.startswith(b"\x89PNG\r\n\x1a\n"), "image/jpeg": data.startswith(b"\xff\xd8\xff"), "image/webp": data.startswith(b"RIFF") and data[8:12] == b"WEBP"}
    if not signatures.get(content_type, False):
        raise _InvalidRequest("the uploaded ID proof is invalid")


def _password_verifier(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _PASSWORD_ITERATIONS)
    return f"pbkdf2_sha256${_PASSWORD_ITERATIONS}${salt.hex()}${digest.hex()}"


def _verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, iterations, salt, expected = encoded.split("$", 3)
        if algorithm != "pbkdf2_sha256":
            return False
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(iterations))
        return hmac.compare_digest(actual.hex(), expected)
    except (TypeError, ValueError):
        return False


def _application_id(email: str) -> str:
    return "application-" + hashlib.sha256(email.encode()).hexdigest()[:32]


def _compatibility(item: dict[str, Any]) -> dict[str, Any]:
    raw = item.get("compatibilityJson")
    raw = raw.get("S") if isinstance(raw, dict) else None
    if not isinstance(raw, str):
        return {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def _json_body(event: dict[str, Any]) -> dict[str, Any]:
    raw = event.get("body")
    if not isinstance(raw, str):
        raise _InvalidRequest("request body is required")
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as error:
        raise _InvalidRequest("request body must be valid JSON") from error
    if not isinstance(value, dict):
        raise _InvalidRequest("request body must be an object")
    return value


def _get(client: Any, table: str, key: dict[str, str]) -> dict[str, Any] | None:
    response = client.get_item(TableName=table, Key=_typed_key(key), ConsistentRead=True)
    item = response.get("Item") if isinstance(response, dict) else None
    return item if isinstance(item, dict) else None


def _typed_key(key: dict[str, str]) -> dict[str, dict[str, str]]:
    return {name: {"S": value} for name, value in key.items()}


def _required_environment(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"missing required environment setting: {name}")
    return value


def _aws_error_code(error: Exception) -> str:
    response = getattr(error, "response", None)
    if isinstance(response, dict):
        details = response.get("Error")
        if isinstance(details, dict) and isinstance(details.get("Code"), str):
            return details["Code"]
    return type(error).__name__


def _aws_error_message(error: Exception) -> str:
    response = getattr(error, "response", None)
    if isinstance(response, dict):
        details = response.get("Error")
        if isinstance(details, dict) and isinstance(details.get("Message"), str):
            return details["Message"][:500]
    return str(error)[:500]


def _cognito_needs_confirmation(cognito: Any, email: str) -> bool | None:
    """Return whether the Cognito account still needs email confirmation.

    ``None`` means the Cognito account no longer exists. That distinction lets
    a corrected application recreate a user after a compensating rollback.
    """

    try:
        result = cognito.admin_get_user(
            UserPoolId=_required_environment("COGNITO_USER_POOL_ID"),
            Username=email,
        )
    except Exception as error:
        if _aws_error_code(error) in {"UserNotFoundException", "ResourceNotFoundException"}:
            return None
        raise
    attributes = result.get("UserAttributes", []) if isinstance(result, dict) else []
    email_verified = next(
        (
            str(attribute.get("Value", "")).lower() == "true"
            for attribute in attributes
            if isinstance(attribute, dict) and attribute.get("Name") == "email_verified"
        ),
        False,
    )
    return result.get("UserStatus") != "CONFIRMED" or not email_verified


def _rollback_created_user(cognito: Any, s3: Any, email: str, verification_bucket: str, object_key: str, proof_uploaded: bool, organization_id: str) -> None:
    if proof_uploaded:
        try:
            s3.delete_object(Bucket=verification_bucket, Key=object_key)
        except Exception as error:  # pragma: no cover - provider cleanup boundary
            print(json.dumps({"event": "organizer_signup_rollback_storage_failed", "organizationId": organization_id, "errorType": type(error).__name__, "errorCode": _aws_error_code(error), "errorMessage": _aws_error_message(error)}))
    try:
        cognito.admin_delete_user(UserPoolId=_required_environment("COGNITO_USER_POOL_ID"), Username=email)
    except Exception as error:  # pragma: no cover - provider cleanup boundary
        print(json.dumps({"event": "organizer_signup_rollback_cognito_failed", "organizationId": organization_id, "errorType": type(error).__name__, "errorCode": _aws_error_code(error), "errorMessage": _aws_error_message(error)}))


def _email(value: Any) -> str:
    if not isinstance(value, str):
        raise _InvalidRequest("email is invalid")
    value = value.strip().lower()
    if len(value) > 320 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value):
        raise _InvalidRequest("email is invalid")
    return value


def _password(value: Any) -> str:
    if (
        not isinstance(value, str)
        or not _PASSWORD_MIN_LENGTH <= len(value) <= 256
        or not re.search(r"[a-z]", value)
        or not re.search(r"[A-Z]", value)
        or not re.search(r"[0-9]", value)
        or not re.search(r"[^A-Za-z0-9]", value)
    ):
        raise _InvalidRequest("password must be at least 8 characters with upper, lower, number, and symbol")
    return value


def _status_password(value: Any) -> str:
    if not isinstance(value, str) or not 8 <= len(value) <= 256:
        raise _InvalidRequest("password is invalid")
    return value


def _choice(value: Any, name: str, allowed: set[str]) -> str:
    if not isinstance(value, str) or value.strip().upper() not in allowed:
        raise _InvalidRequest(f"{name} is invalid")
    return value.strip().upper()


def _bounded(value: Any, name: str, minimum: int, maximum: int) -> str:
    if not isinstance(value, str) or not minimum <= len(value.strip()) <= maximum:
        raise _InvalidRequest(f"{name} is invalid")
    return value.strip()


def _text(item: dict[str, Any], name: str) -> str:
    value = _optional_text(item, name)
    if not value:
        raise _InvalidRequest(f"record is missing {name}")
    return value


def _optional_text(item: dict[str, Any], name: str) -> str | None:
    value = item.get(name)
    return value.get("S") if isinstance(value, dict) and isinstance(value.get("S"), str) and value["S"] else None


def _number(item: dict[str, Any], name: str, default: int) -> int:
    value = item.get(name)
    try:
        return int(value["N"])
    except (KeyError, TypeError, ValueError):
        return default


def _iso(epoch: int) -> str | None:
    from datetime import datetime, timezone

    return datetime.fromtimestamp(epoch, timezone.utc).isoformat() if epoch else None


def _header(event: dict[str, Any], name: str) -> str:
    headers = event.get("headers")
    if not isinstance(headers, dict):
        return ""
    for key, value in headers.items():
        if isinstance(key, str) and key.lower() == name.lower() and isinstance(value, str):
            return value
    return ""


def _route(event: dict[str, Any]) -> str:
    route = event.get("routeKey")
    if isinstance(route, str):
        return route
    request_context = event.get("requestContext")
    http = request_context.get("http") if isinstance(request_context, dict) else None
    method = http.get("method") if isinstance(http, dict) else event.get("httpMethod")
    path = http.get("path") if isinstance(http, dict) else event.get("path")
    if isinstance(method, str) and isinstance(path, str):
        return f"{method.upper()} {path}"
    return ""


def _response(status_code: int, body: dict[str, Any], request_id: str) -> dict[str, Any]:
    return {"statusCode": status_code, "headers": {"content-type": "application/json", "cache-control": "private, no-store", "x-content-type-options": "nosniff", "x-request-id": request_id}, "body": json.dumps(body, separators=(",", ":"), default=str)}


def _request_id(event: dict[str, Any], context: Any) -> str:
    request_context = event.get("requestContext")
    if isinstance(request_context, dict) and isinstance(request_context.get("requestId"), str):
        return request_context["requestId"]
    aws_request_id = getattr(context, "aws_request_id", None)
    return aws_request_id if isinstance(aws_request_id, str) else uuid.uuid4().hex
