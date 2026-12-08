from __future__ import annotations

import base64
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.api import organization as organization_api
from backend.api import merchandise as merchandise_api
from backend.api.organization import handler


def _multipart_image(*, content_type: str = "image/png", payload: bytes = b"\x89PNG\r\n\x1a\n") -> dict[str, object]:
    boundary = "organization-logo-boundary"
    body = (
        f"--{boundary}\r\n"
        "Content-Disposition: form-data; name=\"file\"; filename=\"logo.png\"\r\n"
        f"Content-Type: {content_type}\r\n\r\n"
    ).encode() + payload + f"\r\n--{boundary}--\r\n".encode()
    return {
        "headers": {"content-type": f"multipart/form-data; boundary={boundary}"},
        "body": base64.b64encode(body).decode(),
        "isBase64Encoded": True,
    }


def _multipart_document(*, document_type: str = "PAN_CARD", content_type: str = "image/jpeg", payload: bytes = b"\xff\xd8\xff") -> dict[str, object]:
    boundary = "verification-document-boundary"
    body = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="document_type"\r\n\r\n'
        f"{document_type}\r\n"
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="file"; filename="PAN.jpg"\r\n'
        f"Content-Type: {content_type}\r\n\r\n"
    ).encode() + payload + f"\r\n--{boundary}--\r\n".encode()
    return {
        "headers": {"content-type": f"multipart/form-data; boundary={boundary}"},
        "body": base64.b64encode(body).decode(),
        "isBase64Encoded": True,
    }


class _Dynamo:
    def __init__(self, profile: dict[str, dict[str, str]], *, fail_update: bool = False) -> None:
        self.profile = profile
        self.fail_update = fail_update
        self.updates: list[dict[str, object]] = []

    def get_item(self, **_kwargs: object) -> dict[str, object]:
        return {"Item": self.profile}

    def update_item(self, **kwargs: object) -> dict[str, object]:
        self.updates.append(kwargs)
        if self.fail_update:
            raise RuntimeError("profile update failed")
        values = kwargs["ExpressionAttributeValues"]
        assert isinstance(values, dict)
        self.profile = {
            **self.profile,
            "logoKey": values[":logoKey"],
            "logoContentType": values[":contentType"],
            "logoSizeBytes": values[":sizeBytes"],
        }
        self.profile.pop("logoUrl", None)
        return {"Attributes": self.profile}


class _S3:
    def __init__(self) -> None:
        self.puts: list[dict[str, object]] = []
        self.deletes: list[dict[str, object]] = []

    def put_object(self, **kwargs: object) -> None:
        self.puts.append(kwargs)

    def delete_object(self, **kwargs: object) -> None:
        self.deletes.append(kwargs)

    def generate_presigned_url(self, operation: str, *, Params: dict[str, str], ExpiresIn: int) -> str:
        assert operation == "get_object"
        return f"https://media.test/{Params['Key']}?expires={ExpiresIn}"


def test_organization_routes_require_verified_authentication():
    response = handler(
        {"routeKey": "GET /organizations", "requestContext": {"requestId": "request-1"}},
        object(),
    )

    assert response["statusCode"] == 401
    assert json.loads(response["body"])["code"] == "authentication_required"


def test_logo_route_is_normalized_and_requires_verified_authentication():
    assert organization_api._route({
        "httpMethod": "POST",
        "path": "/organizer/organizations/org-1/logo",
    }) == "POST /organizer/organizations/{organizationId}/logo"

    response = handler(
        {
            "routeKey": "POST /organizer/organizations/{organizationId}/logo",
            "pathParameters": {"organizationId": "org-1"},
            "requestContext": {"requestId": "request-logo-1"},
        },
        object(),
    )

    assert response["statusCode"] == 401


def test_logo_upload_persists_durable_key_and_returns_signed_url(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CORE_TABLE_NAME", "core-test")
    monkeypatch.setenv("IDENTITY_TABLE_NAME", "identity-test")
    monkeypatch.setenv("ORGANIZATION_MEDIA_BUCKET", "sportpass-dev-organization-media")
    dynamodb = _Dynamo({
        "PK": {"S": "ORG#org-1"},
        "SK": {"S": "PROFILE"},
        "logoKey": {"S": "organizations/org-1/logo/old.png"},
    })
    s3 = _S3()
    monkeypatch.setattr(organization_api, "resolve_authenticated", lambda _event: SimpleNamespace(subject="user-1"))
    monkeypatch.setattr(organization_api, "require_organization_membership", lambda *_args, **_kwargs: None)
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=lambda name, **_kwargs: dynamodb if name == "dynamodb" else s3))

    response = handler(
        {
            "routeKey": "POST /organizer/organizations/{organizationId}/logo",
            "pathParameters": {"organizationId": "org-1"},
            "requestContext": {"requestId": "request-logo-2"},
            **_multipart_image(),
        },
        object(),
    )

    assert response["statusCode"] == 201
    body = json.loads(response["body"])
    assert body["organizationId"] == "org-1"
    assert body["logoUrl"].startswith("https://media.test/organizations/org-1/logo/")
    assert body["contentType"] == "image/png"
    assert body["sizeBytes"] == 8
    assert s3.puts[0]["Bucket"] == "sportpass-dev-organization-media"
    assert s3.puts[0]["Key"].startswith("organizations/org-1/logo/")
    assert dynamodb.updates[0]["ConditionExpression"] == "attribute_exists(PK) AND (attribute_not_exists(logoKey) OR logoKey = :previousKey)"
    assert s3.deletes == [{"Bucket": "sportpass-dev-organization-media", "Key": "organizations/org-1/logo/old.png"}]


def test_logo_upload_rejects_mismatched_content_signature():
    with pytest.raises(ValueError, match="does not match"):
        organization_api._logo_upload(_multipart_image(payload=b"not-a-png"))


def test_document_upload_reads_text_fields_and_file_parts():
    document, content, content_type = organization_api._document_upload(_multipart_document())

    assert document["documentType"] == "PAN_CARD"
    assert document["filename"] == "PAN.jpg"
    assert content == b"\xff\xd8\xff"
    assert content_type == "image/jpeg"


@pytest.mark.parametrize(
    ("content_type", "payload", "message"),
    [
        ("application/pdf", b"%PDF-", "Only JPEG"),
        ("image/png", b"", "empty"),
        ("image/png", b"\x89PNG\r\n\x1a\n" + b"x" * (5 * 1024 * 1024), "5 MB"),
    ],
)
def test_logo_upload_rejects_invalid_type_empty_and_oversized_files(
    content_type: str,
    payload: bytes,
    message: str,
):
    with pytest.raises(ValueError, match=message):
        organization_api._logo_upload(_multipart_image(content_type=content_type, payload=payload))


def test_logo_upload_rejects_cross_organization_membership_before_s3(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CORE_TABLE_NAME", "core-test")
    monkeypatch.setenv("IDENTITY_TABLE_NAME", "identity-test")
    monkeypatch.setenv("ORGANIZATION_MEDIA_BUCKET", "sportpass-dev-organization-media")
    dynamodb = _Dynamo({"PK": {"S": "ORG#org-1"}, "SK": {"S": "PROFILE"}})
    s3 = _S3()
    monkeypatch.setattr(organization_api, "resolve_authenticated", lambda _event: SimpleNamespace(subject="user-1"))
    monkeypatch.setattr(
        organization_api,
        "require_organization_membership",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(PermissionError("organization membership is required")),
    )
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=lambda name, **_kwargs: dynamodb if name == "dynamodb" else s3))

    response = handler(
        {
            "routeKey": "POST /organizer/organizations/{organizationId}/logo",
            "pathParameters": {"organizationId": "org-1"},
            "requestContext": {"requestId": "request-logo-4"},
            **_multipart_image(),
        },
        object(),
    )

    assert response["statusCode"] == 403
    assert s3.puts == []


def test_merchandise_organization_view_resolves_logo_key(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ORGANIZATION_MEDIA_BUCKET", "sportpass-dev-organization-media")
    s3 = _S3()

    view = merchandise_api._organizer_organization_view(
        {
            "organizationId": {"S": "org-1"},
            "name": {"S": "Asha Runners"},
            "logoKey": {"S": "organizations/org-1/logo/logo.png"},
        },
        s3_client=s3,
    )

    assert view["logoUrl"] == "https://media.test/organizations/org-1/logo/logo.png?expires=900"


def test_logo_upload_cleans_new_object_when_profile_update_fails(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CORE_TABLE_NAME", "core-test")
    monkeypatch.setenv("IDENTITY_TABLE_NAME", "identity-test")
    monkeypatch.setenv("ORGANIZATION_MEDIA_BUCKET", "sportpass-dev-organization-media")
    dynamodb = _Dynamo({"PK": {"S": "ORG#org-1"}, "SK": {"S": "PROFILE"}}, fail_update=True)
    s3 = _S3()
    monkeypatch.setattr(organization_api, "resolve_authenticated", lambda _event: SimpleNamespace(subject="user-1"))
    monkeypatch.setattr(organization_api, "require_organization_membership", lambda *_args, **_kwargs: None)
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=lambda name, **_kwargs: dynamodb if name == "dynamodb" else s3))

    response = handler(
        {
            "routeKey": "POST /organizer/organizations/{organizationId}/logo",
            "pathParameters": {"organizationId": "org-1"},
            "requestContext": {"requestId": "request-logo-3"},
            **_multipart_image(),
        },
        object(),
    )

    assert response["statusCode"] == 500
    assert len(s3.puts) == 1
    assert s3.deletes == [{"Bucket": "sportpass-dev-organization-media", "Key": s3.puts[0]["Key"]}]


def test_profile_view_resolves_logo_key_to_a_fresh_signed_url(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ORGANIZATION_MEDIA_BUCKET", "sportpass-dev-organization-media")
    s3 = _S3()
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=lambda _name, **_kwargs: s3))

    view = organization_api._organization_view({
        "organizationId": {"S": "org-1"},
        "name": {"S": "Asha Runners"},
        "logoKey": {"S": "organizations/org-1/logo/logo.png"},
    })

    assert view["logoUrl"] == "https://media.test/organizations/org-1/logo/logo.png?expires=900"


def test_logo_s3_client_uses_regional_virtual_hosted_endpoints(monkeypatch: pytest.MonkeyPatch):
    captured: dict[str, object] = {}

    def client(name: str, **kwargs: object) -> _S3:
        captured["name"] = name
        captured.update(kwargs)
        return _S3()

    monkeypatch.setenv("AWS_REGION", "ap-south-1")
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=client))

    organization_api._organization_media_s3_client()

    assert captured["name"] == "s3"
    assert captured["region_name"] == "ap-south-1"
    config = captured["config"]
    assert getattr(config, "signature_version") == "s3v4"
    assert getattr(config, "s3")["addressing_style"] == "virtual"


def test_serverless_registers_private_organization_logo_media_contract():
    serverless = (Path(__file__).parents[1] / "serverless.yml").read_text()
    assert "method: POST\n          path: /organizer/organizations/{organizationId}/logo" in serverless
    assert "ORGANIZATION_MEDIA_BUCKET:\n      Ref: OrganizationMediaBucket" in serverless
    assert "OrganizationMediaBucket:" in serverless
    organization_role = serverless.split("    OrganizationApiRole:", 1)[1].split("    EventApiRole:", 1)[0]
    assert "PolicyName: organization-profile-media" in organization_role
    assert "- s3:PutObject" in organization_role
    assert "- s3:GetObject" in organization_role
    assert "- s3:DeleteObject" in organization_role


def test_organization_payload_cannot_smuggle_role_or_tenant_fields():
    event = {
        "routeKey": "POST /admin/organizations",
        "requestContext": {
            "requestId": "request-1",
            "authorizer": {"jwt": {"claims": {"sub": "admin-1", "groups": ["admin"], "amr": ["mfa"]}}},
        },
        "headers": {"idempotency-key": "org-command-1"},
        "body": json.dumps({"name": "Asha Runners", "role": "admin"}),
    }

    response = handler(event, object())

    assert response["statusCode"] == 422
    assert json.loads(response["body"])["code"] == "invalid_request"
