from __future__ import annotations

from backend.api.auth import require_authenticated
from backend.persistence.profile_service import sync_profile


class FakeIdentityClient:
    def __init__(self):
        self.calls = []

    def update_item(self, **kwargs):
        self.calls.append(kwargs)
        values = kwargs["ExpressionAttributeValues"]
        return {
            "Attributes": {
                "email": values[":email"],
                "emailVerified": values[":emailVerified"],
                "displayName": values[":displayName"],
                "locale": values[":locale"],
            }
        }


def test_profile_sync_uses_verified_claims_and_never_accepts_client_roles():
    auth = require_authenticated(
        {
            "requestContext": {
                "authorizer": {
                    "jwt": {
                        "claims": {
                            "sub": "user-1",
                            "email": "ASHA@example.com",
                            "email_verified": "true",
                            "name": "Asha Rao",
                            "cognito:groups": ["participant"],
                        }
                    }
                }
            }
        }
    )
    client = FakeIdentityClient()

    profile = sync_profile(client, identity_table_name="identity", auth=auth, now_epoch=1_700_000_000)

    assert profile.user_id == "user-1"
    assert profile.email == "asha@example.com"
    assert profile.roles == ("participant",)
    assert client.calls[0]["Key"] == {"PK": {"S": "USER#user-1"}, "SK": {"S": "PROFILE"}}
    assert client.calls[0]["ExpressionAttributeValues"][":email"] == {"S": "asha@example.com"}


def test_profile_sync_falls_back_to_email_name_when_cognito_name_is_missing():
    auth = require_authenticated(
        {
            "requestContext": {
                "authorizer": {
                    "jwt": {
                        "claims": {
                            "sub": "user-2",
                            "email": "SportPassInd@gmail.com",
                            "email_verified": "true",
                        }
                    }
                }
            }
        }
    )
    client = FakeIdentityClient()

    profile = sync_profile(client, identity_table_name="identity", auth=auth, now_epoch=1_700_000_000)

    assert profile.display_name == "sportpassind"
    assert client.calls[0]["ExpressionAttributeValues"][":displayName"] == {"S": "sportpassind"}
    assert "displayName = :displayName" in client.calls[0]["UpdateExpression"]
