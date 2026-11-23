from __future__ import annotations

import pytest

from backend.domain.errors import OrganizationConflict
from backend.persistence.keys import (
    organization_profile_key,
    organization_slug_key,
    user_profile_key,
)
from backend.persistence.organization_service import (
    add_organizer_membership,
    create_organization,
    list_user_organizations,
)


class FakeDynamo:
    def __init__(self, items=None):
        self.items = items or {}
        self.gets = []
        self.queries = []
        self.transactions = []

    def get_item(self, **kwargs):
        self.gets.append(kwargs)
        key = tuple(sorted((name, value["S"]) for name, value in kwargs["Key"].items()))
        return {"Item": self.items[key]} if key in self.items else {}

    def query(self, **kwargs):
        self.queries.append(kwargs)
        return {"Items": list(self.items.values())}

    def transact_write_items(self, **kwargs):
        self.transactions.append(kwargs)
        for operation in kwargs["TransactItems"]:
            if "Update" in operation:
                continue
            put = operation["Put"]
            key = tuple(sorted((name, value["S"]) for name, value in put["Item"].items() if name in {"PK", "SK"}))
            self.items[key] = put["Item"]
        return {}


class FakeCognito:
    def __init__(self):
        self.calls = []

    def admin_add_user_to_group(self, **kwargs):
        self.calls.append(kwargs)
        return {}


def _stored_key(key):
    return tuple(sorted(key.items()))


def _low_level(item):
    return {name: {"S": value} for name, value in item.items()}


def test_create_organization_reserves_slug_and_reuses_deterministic_retry():
    client = FakeDynamo()

    first = create_organization(
        client,
        core_table_name="core",
        actor_id="admin-1",
        name="Asha Runners",
        slug="asha-runners",
        idempotency_key="org-command-1",
        now_epoch=100,
    )

    assert first.organization_id
    assert first.slug == "asha-runners"
    assert len(client.transactions) == 1
    assert client.transactions[0]["TransactItems"][1]["Put"]["Item"]["PK"] == {"S": "UNIQUE#ORG_SLUG#asha-runners"}

    retry = create_organization(
        client,
        core_table_name="core",
        actor_id="admin-1",
        name="Asha Runners",
        slug="asha-runners",
        idempotency_key="org-command-1",
        now_epoch=101,
    )

    assert retry.reused_idempotent_result is True
    assert len(client.transactions) == 1


def test_create_organization_rejects_existing_slug():
    client = FakeDynamo()
    client.items[_stored_key(organization_slug_key("asha-runners"))] = _low_level(
        {"PK": "UNIQUE#ORG_SLUG#asha-runners", "SK": "OWNER", "organizationId": "other-org"}
    )

    with pytest.raises(OrganizationConflict):
        create_organization(
            client,
            core_table_name="core",
            actor_id="admin-1",
            name="Asha Runners",
            slug="asha-runners",
            idempotency_key="org-command-2",
        )


def test_membership_requires_target_profile_and_provisions_cognito_group():
    client = FakeDynamo()
    org_id = "org-1"
    user_id = "user-1"
    client.items[_stored_key(organization_profile_key(org_id))] = _low_level(
        {"PK": "ORG#org-1", "SK": "PROFILE", "status": "active"}
    )
    client.items[_stored_key(user_profile_key(user_id))] = _low_level(
        {"PK": "USER#user-1", "SK": "PROFILE", "email": "asha@example.com"}
    )
    cognito = FakeCognito()

    result = add_organizer_membership(
        client,
        client,
        cognito,
        identity_table_name="identity",
        core_table_name="core",
        user_pool_id="pool-1",
        organization_id=org_id,
        user_id=user_id,
        actor_id="admin-1",
        idempotency_key="membership-command-1",
        now_epoch=100,
    )

    assert result.status == "active"
    assert cognito.calls == [{"UserPoolId": "pool-1", "Username": "asha@example.com", "GroupName": "organizer"}]
    assert len(client.transactions) == 1
    assert client.transactions[0]["TransactItems"][0]["Put"]["Item"]["PK"] == {"S": "USER#user-1"}
    assert client.transactions[0]["TransactItems"][1]["Put"]["Item"]["PK"] == {"S": "ORG#org-1"}


def test_membership_can_atomically_transition_pending_application():
    client = FakeDynamo()
    org_id = "org-1"
    user_id = "user-1"
    client.items[_stored_key(organization_profile_key(org_id))] = _low_level(
        {"PK": "ORG#org-1", "SK": "PROFILE", "status": "pending"}
    )
    client.items[_stored_key(user_profile_key(user_id))] = _low_level(
        {"PK": "USER#user-1", "SK": "PROFILE", "email": "asha@example.com"}
    )
    cognito = FakeCognito()
    transition = {"Update": {"TableName": "core", "Key": {"PK": {"S": "ORG#org-1"}, "SK": {"S": "PROFILE"}}}}
    add_organizer_membership(
        client,
        client,
        cognito,
        identity_table_name="identity",
        core_table_name="core",
        user_pool_id="pool-1",
        organization_id=org_id,
        user_id=user_id,
        actor_id="admin-1",
        idempotency_key="approve-application-1",
        additional_core_actions=[transition],
    )
    actions = client.transactions[0]["TransactItems"]
    assert len(actions) == 3
    assert actions[-1] == transition


def test_membership_retry_is_read_idempotent_without_repeating_provider_mutation():
    client = FakeDynamo()
    org_id = "org-1"
    user_id = "user-1"
    client.items[_stored_key(organization_profile_key(org_id))] = _low_level(
        {"PK": "ORG#org-1", "SK": "PROFILE", "status": "active"}
    )
    client.items[_stored_key(user_profile_key(user_id))] = _low_level(
        {"PK": "USER#user-1", "SK": "PROFILE", "email": "asha@example.com"}
    )
    cognito = FakeCognito()
    add_organizer_membership(
        client,
        client,
        cognito,
        identity_table_name="identity",
        core_table_name="core",
        user_pool_id="pool-1",
        organization_id=org_id,
        user_id=user_id,
        actor_id="admin-1",
        idempotency_key="membership-command-2",
    )

    retry = add_organizer_membership(
        client,
        client,
        cognito,
        identity_table_name="identity",
        core_table_name="core",
        user_pool_id="pool-1",
        organization_id=org_id,
        user_id=user_id,
        actor_id="admin-1",
        idempotency_key="membership-command-2",
    )

    assert retry.reused_idempotent_result is True
    assert len(cognito.calls) == 1
    assert len(client.transactions) == 1


def test_list_memberships_uses_authenticated_user_partition():
    client = FakeDynamo(
        {_stored_key({"PK": "USER#user-1", "SK": "MEMBER#org-1"}): _low_level({
            "PK": "USER#user-1",
            "SK": "MEMBER#org-1",
            "organizationId": "org-1",
            "role": "organizer",
            "status": "active",
        })}
    )

    result = list_user_organizations(client, identity_table_name="identity", user_id="user-1")

    assert result == [{"organizationId": "org-1", "role": "organizer", "status": "active"}]
    assert client.queries[0]["KeyConditionExpression"] == "#pk = :pk AND begins_with(#sk, :prefix)"
