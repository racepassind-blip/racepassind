import json
import sys
from types import SimpleNamespace

from backend.api.organizer import _authenticated, _domain_error, _safe_error_metadata


def test_organizer_authentication_resolves_omitted_cognito_groups(monkeypatch):
    class CognitoGroups:
        def admin_list_groups_for_user(self, **kwargs):
            assert kwargs == {"UserPoolId": "pool-1", "Username": "admin@example.test"}
            return {"Groups": [{"GroupName": "admin"}]}

    monkeypatch.setenv("COGNITO_USER_POOL_ID", "pool-1")
    monkeypatch.setitem(
        sys.modules,
        "boto3",
        SimpleNamespace(client=lambda service: CognitoGroups() if service == "cognito-idp" else object()),
    )

    auth = _authenticated({
        "requestContext": {
            "authorizer": {
                "jwt": {"claims": {"sub": "admin-1", "email": "admin@example.test"}}
            }
        }
    })

    assert auth.has_role("admin")


def test_organizer_authorization_failures_do_not_masquerade_as_authentication_failures():
    response = _domain_error(PermissionError("organization membership is required"), "request-1")

    assert response["statusCode"] == 403
    assert json.loads(response["body"]) == {
        "code": "access_denied",
        "message": "organization membership is required",
    }


def test_error_metadata_includes_provider_reason_and_operation():
    class ProviderError(Exception):
        operation_name = "Query"
        response = {
            "Error": {
                "Code": "AccessDeniedException",
                "Message": "not authorized to perform: dynamodb:Query",
            }
        }

    assert _safe_error_metadata(ProviderError()) == {
        "errorType": "ProviderError",
        "errorCode": "AccessDeniedException",
        "reason": "not authorized to perform: dynamodb:Query",
        "operation": "Query",
    }
