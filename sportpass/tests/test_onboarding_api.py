from __future__ import annotations

import base64
import hashlib
import json
import sys
from types import SimpleNamespace

from backend.api.onboarding import handler


class _Dynamo:
    def __init__(self) -> None:
        self.items: dict[tuple[str, str], dict] = {}

    def get_item(self, *, TableName, Key, **kwargs):
        key = (Key["PK"]["S"], Key["SK"]["S"])
        return {"Item": self.items[key]} if key in self.items else {}

    def transact_write_items(self, *, TransactItems, **kwargs):
        for action in TransactItems:
            put = action["Put"]
            item = put["Item"]
            self.items[(item["PK"]["S"], item["SK"]["S"])] = item

    def update_item(self, *, Key, ExpressionAttributeValues, **kwargs):
        key = (Key["PK"]["S"], Key["SK"]["S"])
        item = self.items[key]
        for alias, value in ExpressionAttributeValues.items():
            # This test only uses the update path to assert the route remains
            # idempotent; the real DynamoDB expression engine is covered by
            # deployment verification.
            del alias, value
        return {"Attributes": item}


class _Cognito:
    def __init__(self):
        self.deleted = []
        self.confirmed = False

    def sign_up(self, **kwargs):
        return {"UserSub": "user-sub-1", "UserConfirmed": False}

    def admin_get_user(self, **kwargs):
        return {
            "UserStatus": "CONFIRMED" if self.confirmed else "UNCONFIRMED",
            "UserAttributes": [{"Name": "email_verified", "Value": "true" if self.confirmed else "false"}],
        }

    def admin_delete_user(self, **kwargs):
        self.deleted.append(kwargs)

    def resend_confirmation_code(self, **kwargs):
        return {"CodeDeliveryDetails": {"Destination": "a***@example.com"}}


class _InvalidPasswordCognito:
    def sign_up(self, **kwargs):
        error = RuntimeError("password policy rejected")
        error.response = {"Error": {"Code": "InvalidPasswordException"}}
        raise error


class _S3:
    def __init__(self):
        self.uploads = []
        self.deletes = []

    def put_object(self, **kwargs):
        self.uploads.append(kwargs)

    def delete_object(self, **kwargs):
        self.deletes.append(kwargs)


class _FailingDynamo(_Dynamo):
    def transact_write_items(self, *, TransactItems, **kwargs):
        raise RuntimeError("storage write failed")


def _multipart(**overrides: str) -> str:
    boundary = "----sportpass-test"
    fields = {
        "organization_name": "Mumbai Runners",
        "name": "Asha Rao",
        "email": "asha@example.com",
        "phone": "+919876543210",
        "password": "Strong-password-1!",
        "privacy_policy_accepted": "true",
        "organization_type": "RUNNING_CLUB",
        "address": "12 Marine Drive",
        "city": "Mumbai",
        "state": "Maharashtra",
        "pincode": "400001",
        "event_history": "We have organized community runs for more than three years.",
        "discovery_source": "SEARCH",
        "payment_preference": "",
        # This is the exact value sent by the public signup form.
        "id_proof_type": "DRIVING_LICENCE",
        "upi_id": "",
        "payee_name": "",
        "legal_name": "",
        "pan_number": "",
    }
    fields.update(overrides)
    body = bytearray()
    for name, value in fields.items():
        body.extend(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n".encode())
    body.extend(f"--{boundary}\r\nContent-Disposition: form-data; name=\"id_proof\"; filename=\"proof.pdf\"\r\nContent-Type: application/pdf\r\n\r\n%PDF-1.7 proof\r\n".encode())
    body.extend(f"--{boundary}--\r\n".encode())
    return base64.b64encode(bytes(body)).decode()


def test_organizer_application_submission_and_status_round_trip(monkeypatch):
    dynamo = _Dynamo()
    cognito = _Cognito()
    s3 = _S3()
    monkeypatch.setenv("CORE_TABLE_NAME", "core")
    monkeypatch.setenv("IDENTITY_TABLE_NAME", "identity")
    monkeypatch.setenv("VERIFICATION_BUCKET", "verification")
    monkeypatch.setenv("COGNITO_USER_POOL_CLIENT_ID", "client")
    monkeypatch.setenv("COGNITO_USER_POOL_ID", "pool")
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=lambda name: {"dynamodb": dynamo, "cognito-idp": cognito, "s3": s3}[name]))

    response = handler(
        {
            "routeKey": "POST /auth/organizer-signup",
            "isBase64Encoded": True,
            "headers": {"content-type": "multipart/form-data; boundary=----sportpass-test"},
            "body": _multipart(),
        },
        None,
    )

    assert response["statusCode"] == 201
    assert json.loads(response["body"])["status"] == "pending"
    assert len(s3.uploads) == 1

    status_response = handler(
        {"routeKey": "POST /auth/organizer-application/status", "body": json.dumps({"email": "asha@example.com", "password": "Strong-password-1!"})},
        None,
    )

    assert status_response["statusCode"] == 200
    status = json.loads(status_response["body"])
    assert status["organizationName"] == "Mumbai Runners"
    assert status["status"] == "pending"
    assert status["idProofType"] == "DRIVING_LICENCE"
    assert status["emailVerified"] is False

    cognito.confirmed = True
    verified_status_response = handler(
        {"routeKey": "POST /auth/organizer-application/status", "body": json.dumps({"email": "asha@example.com", "password": "Strong-password-1!"})},
        None,
    )
    assert json.loads(verified_status_response["body"])["emailVerified"] is True


def test_changes_requested_resubmission_uses_current_cognito_confirmation_state(monkeypatch):
    dynamo = _Dynamo()
    cognito = _Cognito()
    s3 = _S3()
    monkeypatch.setenv("CORE_TABLE_NAME", "core")
    monkeypatch.setenv("IDENTITY_TABLE_NAME", "identity")
    monkeypatch.setenv("VERIFICATION_BUCKET", "verification")
    monkeypatch.setenv("COGNITO_USER_POOL_CLIENT_ID", "client")
    monkeypatch.setenv("COGNITO_USER_POOL_ID", "pool")
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=lambda name: {"dynamodb": dynamo, "cognito-idp": cognito, "s3": s3}[name]))

    first_response = handler(
        {
            "routeKey": "POST /auth/organizer-signup",
            "isBase64Encoded": True,
            "headers": {"content-type": "multipart/form-data; boundary=----sportpass-test"},
            "body": _multipart(),
        },
        None,
    )
    assert json.loads(first_response["body"])["needsConfirmation"] is True

    application_key = ("ORG#application-" + hashlib.sha256(b"asha@example.com").hexdigest()[:32], "PROFILE")
    stored = dynamo.items[application_key]
    compatibility = json.loads(stored["compatibilityJson"]["S"])
    compatibility["applicationStatus"] = "changes_requested"
    stored["compatibilityJson"] = {"S": json.dumps(compatibility)}
    cognito.confirmed = True

    resubmission = handler(
        {
            "routeKey": "POST /auth/organizer-signup",
            "isBase64Encoded": True,
            "headers": {"content-type": "multipart/form-data; boundary=----sportpass-test"},
            "body": _multipart(),
        },
        None,
    )

    assert resubmission["statusCode"] == 201
    assert json.loads(resubmission["body"])["needsConfirmation"] is False


def test_resubmission_storage_failure_keeps_existing_account_and_removes_new_proof(monkeypatch):
    class SeedableDynamo(_Dynamo):
        fail_updates = False

        def update_item(self, **kwargs):
            if self.fail_updates:
                raise RuntimeError("resubmission storage failed")
            return super().update_item(**kwargs)

    dynamo = SeedableDynamo()
    cognito = _Cognito()
    s3 = _S3()
    monkeypatch.setenv("CORE_TABLE_NAME", "core")
    monkeypatch.setenv("IDENTITY_TABLE_NAME", "identity")
    monkeypatch.setenv("VERIFICATION_BUCKET", "verification")
    monkeypatch.setenv("COGNITO_USER_POOL_CLIENT_ID", "client")
    monkeypatch.setenv("COGNITO_USER_POOL_ID", "pool")
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=lambda name: {"dynamodb": dynamo, "cognito-idp": cognito, "s3": s3}[name]))

    # Seed a corrected application, then fail its update write.
    first = handler({"routeKey": "POST /auth/organizer-signup", "isBase64Encoded": True, "headers": {"content-type": "multipart/form-data; boundary=----sportpass-test"}, "body": _multipart()}, None)
    assert first["statusCode"] == 201
    key = ("ORG#application-" + hashlib.sha256(b"asha@example.com").hexdigest()[:32], "PROFILE")
    compatibility = json.loads(dynamo.items[key]["compatibilityJson"]["S"])
    compatibility["applicationStatus"] = "changes_requested"
    dynamo.items[key]["compatibilityJson"] = {"S": json.dumps(compatibility)}
    dynamo.fail_updates = True
    cognito.confirmed = True
    cognito.admin_get_user = lambda **kwargs: {"UserStatus": "CONFIRMED", "UserAttributes": [{"Name": "email_verified", "Value": "true"}]}
    failed = handler({"routeKey": "POST /auth/organizer-signup", "isBase64Encoded": True, "headers": {"content-type": "multipart/form-data; boundary=----sportpass-test"}, "body": _multipart()}, None)
    assert failed["statusCode"] == 500
    assert cognito.deleted == []
    assert len(s3.deletes) == 1


def test_recover_endpoint_distinguishes_missing_and_unverified_accounts(monkeypatch):
    cognito = _Cognito()
    monkeypatch.setenv("COGNITO_USER_POOL_ID", "pool")
    monkeypatch.setenv("COGNITO_USER_POOL_CLIENT_ID", "client")
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=lambda name: {"dynamodb": _Dynamo(), "cognito-idp": cognito, "s3": _S3()}[name]))
    response = handler({"routeKey": "POST /auth/organizer-application/recover", "body": json.dumps({"email": "asha@example.com"})}, None)
    assert response["statusCode"] == 200
    assert json.loads(response["body"]) == {"status": "code_required"}

    class MissingCognito(_Cognito):
        def admin_get_user(self, **kwargs):
            error = RuntimeError("missing")
            error.response = {"Error": {"Code": "UserNotFoundException"}}
            raise error
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=lambda name: {"dynamodb": _Dynamo(), "cognito-idp": MissingCognito(), "s3": _S3()}[name]))
    missing = handler({"routeKey": "POST /auth/organizer-application/recover", "body": json.dumps({"email": "asha@example.com"})}, None)
    assert missing["statusCode"] == 409


def test_application_password_verifier_does_not_store_plaintext():
    from backend.api.onboarding import _password_verifier, _verify_password

    encoded = _password_verifier("Strong-password-1!")
    assert "Strong-password-1!" not in encoded
    assert _verify_password("Strong-password-1!", encoded)
    assert not _verify_password("Wrong-password-1!", encoded)


def test_eight_character_password_is_accepted():
    from backend.api.onboarding import _password

    assert _password("Aa1!abcd") == "Aa1!abcd"


def test_cognito_password_policy_errors_are_not_returned_as_internal_errors(monkeypatch):
    dynamo = _Dynamo()
    s3 = _S3()
    monkeypatch.setenv("CORE_TABLE_NAME", "core")
    monkeypatch.setenv("IDENTITY_TABLE_NAME", "identity")
    monkeypatch.setenv("VERIFICATION_BUCKET", "verification")
    monkeypatch.setenv("COGNITO_USER_POOL_CLIENT_ID", "client")
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=lambda name: {"dynamodb": dynamo, "cognito-idp": _InvalidPasswordCognito(), "s3": s3}[name]))

    response = handler(
        {
            "routeKey": "POST /auth/organizer-signup",
            "isBase64Encoded": True,
            "headers": {"content-type": "multipart/form-data; boundary=----sportpass-test"},
            "body": _multipart(),
        },
        None,
    )

    assert response["statusCode"] == 422
    assert json.loads(response["body"])["code"] == "invalid_request"


def test_invalid_pincode_is_rejected_before_cognito_signup(monkeypatch):
    dynamo = _Dynamo()
    cognito = _Cognito()
    s3 = _S3()
    monkeypatch.setenv("CORE_TABLE_NAME", "core")
    monkeypatch.setenv("IDENTITY_TABLE_NAME", "identity")
    monkeypatch.setenv("VERIFICATION_BUCKET", "verification")
    monkeypatch.setenv("COGNITO_USER_POOL_CLIENT_ID", "client")
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=lambda name: {"dynamodb": dynamo, "cognito-idp": cognito, "s3": s3}[name]))

    response = handler(
        {
            "routeKey": "POST /auth/organizer-signup",
            "isBase64Encoded": True,
            "headers": {"content-type": "multipart/form-data; boundary=----sportpass-test"},
            "body": _multipart(pincode="57000"),
        },
        None,
    )

    assert response["statusCode"] == 422
    assert cognito.deleted == []
    assert s3.uploads == []


def test_failed_storage_write_rolls_back_cognito_user_and_proof(monkeypatch):
    dynamo = _FailingDynamo()
    cognito = _Cognito()
    s3 = _S3()
    monkeypatch.setenv("CORE_TABLE_NAME", "core")
    monkeypatch.setenv("IDENTITY_TABLE_NAME", "identity")
    monkeypatch.setenv("VERIFICATION_BUCKET", "verification")
    monkeypatch.setenv("COGNITO_USER_POOL_CLIENT_ID", "client")
    monkeypatch.setenv("COGNITO_USER_POOL_ID", "pool")
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=lambda name: {"dynamodb": dynamo, "cognito-idp": cognito, "s3": s3}[name]))

    response = handler(
        {
            "routeKey": "POST /auth/organizer-signup",
            "isBase64Encoded": True,
            "headers": {"content-type": "multipart/form-data; boundary=----sportpass-test"},
            "body": _multipart(),
        },
        None,
    )

    assert response["statusCode"] == 500
    assert cognito.deleted == [{"UserPoolId": "pool", "Username": "asha@example.com"}]
    assert len(s3.uploads) == 1
    assert len(s3.deletes) == 1
