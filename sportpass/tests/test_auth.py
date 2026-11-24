from __future__ import annotations

import pytest

from backend.api.auth import (
    require_authenticated,
    require_organization_membership,
    require_privileged_admin,
    require_role,
)


def _event(claims):
    return {"requestContext": {"authorizer": {"jwt": {"claims": claims}}}}


def test_auth_context_reads_verified_subject_and_cognito_groups() -> None:
    context = require_authenticated(
        _event({"sub": "user-1", "cognito:groups": '["organizer"]'})
    )

    assert context.subject == "user-1"
    assert context.has_role("organizer")
    assert context.has_at_least("participant")


class CognitoGroupsClient:
    def __init__(self, groups):
        self.groups = groups
        self.requests = []

    def admin_list_groups_for_user(self, **kwargs):
        self.requests.append(kwargs)
        return {"Groups": [{"GroupName": group} for group in self.groups]}


def test_auth_context_resolves_groups_when_gateway_omits_role_claims(monkeypatch) -> None:
    monkeypatch.setenv("COGNITO_USER_POOL_ID", "ap-south-1_example")
    cognito = CognitoGroupsClient(["admin"])

    context = require_authenticated(
        _event({"sub": "user-1", "email": "admin@example.test"}),
        cognito_client=cognito,
    )

    assert context.has_role("admin")
    assert cognito.requests == [{
        "UserPoolId": "ap-south-1_example",
        "Username": "admin@example.test",
    }]


def test_privileged_admin_uses_server_group_lookup_and_still_requires_mfa(monkeypatch) -> None:
    monkeypatch.setenv("COGNITO_USER_POOL_ID", "ap-south-1_example")
    cognito = CognitoGroupsClient(["admin"])
    event = _event({"sub": "admin-1", "email": "admin@example.test", "amr": ["pwd", "mfa"]})

    auth = require_privileged_admin(event, cognito_client=cognito)

    assert auth.has_role("admin")
    assert auth.mfa_satisfied


def test_auth_context_requires_gateway_verified_claims() -> None:
    with pytest.raises(PermissionError):
        require_authenticated({})


def test_role_requirement_rejects_participant_for_organizer_action() -> None:
    with pytest.raises(PermissionError):
        require_role(_event({"sub": "user-1", "cognito:groups": ["participant"]}), "organizer")


def test_admin_operations_require_mfa_claim(monkeypatch) -> None:
    monkeypatch.setenv("ADMIN_MFA_ENABLED", "true")

    with pytest.raises(PermissionError, match="MFA"):
        require_privileged_admin(_event({"sub": "admin-1", "groups": ["admin"]}))

    auth = require_privileged_admin(
        _event({"sub": "admin-1", "groups": ["admin"], "amr": ["pwd", "mfa"]})
    )
    assert auth.mfa_satisfied


def test_dev_admin_mfa_opt_out_is_explicit(monkeypatch) -> None:
    monkeypatch.setenv("ADMIN_MFA_ENABLED", "false")

    auth = require_privileged_admin(_event({"sub": "admin-1", "groups": ["admin"]}))

    assert auth.has_role("admin")
    assert not auth.mfa_satisfied


class IdentityClient:
    def __init__(self, item):
        self.item = item
        self.requests = []

    def get_item(self, **kwargs):
        self.requests.append(kwargs)
        return {"Item": self.item} if self.item is not None else {}


def test_organization_membership_is_checked_in_identity_table() -> None:
    client = IdentityClient({"role": {"S": "organizer"}})
    auth = require_authenticated(_event({"sub": "user-1", "groups": ["organizer"]}))

    result = require_organization_membership(
        client,
        identity_table_name="identity",
        auth=auth,
        organization_id="org-1",
    )

    assert result["role"] == {"S": "organizer"}
    assert client.requests[0]["Key"] == {
        "PK": {"S": "USER#user-1"},
        "SK": {"S": "MEMBER#org-1"},
    }


def test_organization_membership_rejects_missing_member() -> None:
    client = IdentityClient(None)
    auth = require_authenticated(_event({"sub": "user-1", "groups": ["organizer"]}))

    with pytest.raises(PermissionError):
        require_organization_membership(
            client,
            identity_table_name="identity",
            auth=auth,
            organization_id="org-1",
        )
