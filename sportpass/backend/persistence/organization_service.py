"""Organization creation and server-owned organizer membership workflows."""

from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from dataclasses import dataclass
from typing import Any, Protocol

from backend.domain.errors import IdempotencyConflict, OrganizationConflict, OrganizationUnavailable

from .keys import (
    organization_member_key,
    organization_profile_key,
    organization_slug_key,
    user_membership_key,
    user_profile_key,
)


class OrganizationDynamoClient(Protocol):
    def get_item(self, **kwargs: Any) -> dict[str, Any]: ...

    def query(self, **kwargs: Any) -> dict[str, Any]: ...

    def transact_write_items(self, **kwargs: Any) -> dict[str, Any]: ...


class CognitoAdminClient(Protocol):
    def admin_add_user_to_group(self, **kwargs: Any) -> dict[str, Any]: ...


@dataclass(frozen=True, slots=True)
class OrganizationResult:
    organization_id: str
    name: str
    slug: str
    reused_idempotent_result: bool = False


@dataclass(frozen=True, slots=True)
class MembershipResult:
    organization_id: str
    user_id: str
    role: str
    status: str
    reused_idempotent_result: bool = False


def list_user_organizations(
    client: OrganizationDynamoClient,
    *,
    identity_table_name: str,
    user_id: str,
) -> list[dict[str, str]]:
    """List only memberships under the authenticated user's partition."""

    user_key = user_profile_key(user_id)["PK"]
    response = client.query(
        TableName=identity_table_name,
        KeyConditionExpression="#pk = :pk AND begins_with(#sk, :prefix)",
        ExpressionAttributeNames={"#pk": "PK", "#sk": "SK"},
        ExpressionAttributeValues={":pk": {"S": user_key}, ":prefix": {"S": "MEMBER#"}},
        ConsistentRead=True,
        Limit=50,
    )
    items = response.get("Items") if isinstance(response, dict) else None
    if not isinstance(items, list):
        return []
    return [_membership_view(item) for item in items if isinstance(item, dict)]


def create_organization(
    client: OrganizationDynamoClient,
    *,
    core_table_name: str,
    actor_id: str,
    name: str,
    slug: str | None,
    idempotency_key: str,
    now_epoch: int | None = None,
) -> OrganizationResult:
    """Create an organization with a conditional slug reservation.

    The deterministic ID makes retries with the same idempotency key converge;
    the stored payload digest prevents that key from being reused differently.
    """

    now = int(time.time()) if now_epoch is None else now_epoch
    clean_name = _organization_name(name)
    clean_slug = _organization_slug(slug or clean_name, fallback_seed=idempotency_key)
    clean_key = _idempotency_key(idempotency_key)
    digest = _digest([actor_id, clean_name, clean_slug])
    organization_id = _deterministic_id(actor_id, clean_key)
    profile_key = organization_profile_key(organization_id)
    existing = _get(client, core_table_name, profile_key)
    if existing is not None:
        if _text(existing, "commandDigest") == digest:
            return OrganizationResult(
                organization_id=organization_id,
                name=_text(existing, "name"),
                slug=_text(existing, "slug"),
                reused_idempotent_result=True,
            )
        raise IdempotencyConflict("idempotency key was reused with a different request")

    slug_owner = _get(client, core_table_name, organization_slug_key(clean_slug))
    if slug_owner is not None:
        raise OrganizationConflict("organization slug is already in use")

    profile = {
        **_key(profile_key),
        "entityType": {"S": "ORGANIZATION"},
        "schemaVersion": {"N": "1"},
        "version": {"N": "1"},
        "organizationId": {"S": organization_id},
        "name": {"S": clean_name},
        "slug": {"S": clean_slug},
        "status": {"S": "active"},
        "createdBy": {"S": actor_id},
        "commandDigest": {"S": digest},
        "createdAtEpoch": {"N": str(now)},
        "updatedAtEpoch": {"N": str(now)},
    }
    slug_record = {
        **_key(organization_slug_key(clean_slug)),
        "entityType": {"S": "ORGANIZATION_SLUG"},
        "organizationId": {"S": organization_id},
        "createdAtEpoch": {"N": str(now)},
    }
    client.transact_write_items(
        TransactItems=[
            {
                "Put": {
                    "TableName": core_table_name,
                    "Item": profile,
                    "ConditionExpression": "attribute_not_exists(PK)",
                }
            },
            {
                "Put": {
                    "TableName": core_table_name,
                    "Item": slug_record,
                    "ConditionExpression": "attribute_not_exists(PK)",
                }
            },
        ],
        ClientRequestToken=_client_request_token(actor_id, clean_key, "organization"),
    )
    return OrganizationResult(organization_id, clean_name, clean_slug)


def add_organizer_membership(
    identity_client: OrganizationDynamoClient,
    core_client: OrganizationDynamoClient,
    cognito_client: CognitoAdminClient,
    *,
    identity_table_name: str,
    core_table_name: str,
    user_pool_id: str,
    organization_id: str,
    user_id: str,
    actor_id: str,
    idempotency_key: str,
    now_epoch: int | None = None,
    additional_core_actions: list[dict[str, Any]] | None = None,
) -> MembershipResult:
    """Grant organizer access only after organization and target identity checks.

    Cognito group assignment is deliberately outside the DynamoDB transaction.
    The group alone never grants resource access: the active membership records
    below remain the authoritative tenant boundary.
    """

    now = int(time.time()) if now_epoch is None else now_epoch
    organization_id = _identifier(organization_id, "organization_id")
    user_id = _identifier(user_id, "user_id")
    clean_key = _idempotency_key(idempotency_key)
    digest = _digest([organization_id, user_id, "organizer"])
    organization = _get(core_client, core_table_name, organization_profile_key(organization_id))
    allowed_statuses = {"active"}
    if additional_core_actions:
        allowed_statuses.add("pending")
    if organization is None or _text(organization, "status") not in allowed_statuses:
        raise OrganizationUnavailable("organization is not available")
    profile = _get(identity_client, identity_table_name, user_profile_key(user_id))
    if profile is None:
        raise OrganizationUnavailable("user profile is not available")
    email = _text(profile, "email")
    existing = _get(identity_client, identity_table_name, user_membership_key(user_id, organization_id))
    if existing is not None:
        if _text(existing, "commandDigest") == digest and _text(existing, "status") == "active":
            return MembershipResult(organization_id, user_id, "organizer", "active", True)
        raise OrganizationConflict("organization membership already exists")

    # This provider call is idempotent for an already-assigned group. If the
    # following transaction fails, the group cannot authorize anything alone;
    # the command can be retried or reconciled safely.
    cognito_client.admin_add_user_to_group(
        UserPoolId=user_pool_id,
        Username=email,
        GroupName="organizer",
    )
    identity_item = {
        **_key(user_membership_key(user_id, organization_id)),
        "entityType": {"S": "ORGANIZATION_MEMBERSHIP"},
        "schemaVersion": {"N": "1"},
        "version": {"N": "1"},
        "userId": {"S": user_id},
        "organizationId": {"S": organization_id},
        "role": {"S": "organizer"},
        "status": {"S": "active"},
        "commandDigest": {"S": digest},
        "grantedBy": {"S": actor_id},
        "createdAtEpoch": {"N": str(now)},
        "updatedAtEpoch": {"N": str(now)},
    }
    reverse_item = {
        **_key(organization_member_key(organization_id, user_id)),
        "entityType": {"S": "ORGANIZATION_MEMBER"},
        "schemaVersion": {"N": "1"},
        "version": {"N": "1"},
        "userId": {"S": user_id},
        "organizationId": {"S": organization_id},
        "role": {"S": "organizer"},
        "status": {"S": "active"},
        "createdAtEpoch": {"N": str(now)},
        "updatedAtEpoch": {"N": str(now)},
    }
    actions = [
            {
                "Put": {
                    "TableName": identity_table_name,
                    "Item": identity_item,
                    "ConditionExpression": "attribute_not_exists(PK)",
                }
            },
            {
                "Put": {
                    "TableName": core_table_name,
                    "Item": reverse_item,
                    "ConditionExpression": "attribute_not_exists(PK)",
                }
            },
        ]
    if additional_core_actions:
        actions.extend(additional_core_actions)
    core_client.transact_write_items(
        TransactItems=actions,
        ClientRequestToken=_client_request_token(actor_id, clean_key, "membership"),
    )
    return MembershipResult(organization_id, user_id, "organizer", "active")


def _get(client: OrganizationDynamoClient, table_name: str, key: dict[str, str]) -> dict[str, Any] | None:
    response = client.get_item(
        TableName=table_name,
        Key=_key(key),
        ConsistentRead=True,
    )
    item = response.get("Item") if isinstance(response, dict) else None
    return item if isinstance(item, dict) else None


def _key(key: dict[str, str]) -> dict[str, dict[str, str]]:
    return {name: {"S": value} for name, value in key.items()}


def _membership_view(item: dict[str, Any]) -> dict[str, str]:
    return {
        "organizationId": _text(item, "organizationId"),
        "role": _text(item, "role"),
        "status": _text(item, "status"),
    }


def _text(item: dict[str, Any], name: str) -> str:
    value = item.get(name)
    if not isinstance(value, dict) or not isinstance(value.get("S"), str) or not value["S"]:
        raise OrganizationUnavailable(f"record is missing {name}")
    return value["S"]


def _organization_name(value: str) -> str:
    if not isinstance(value, str):
        raise OrganizationUnavailable("organization name is invalid")
    clean = " ".join(value.split())
    if not 2 <= len(clean) <= 160:
        raise OrganizationUnavailable("organization name is invalid")
    return clean


def _organization_slug(value: str, *, fallback_seed: str) -> str:
    if not isinstance(value, str):
        raise OrganizationUnavailable("organization slug is invalid")
    slug = re.sub(r"[^a-z0-9]+", "-", value.strip().lower()).strip("-")
    if not slug:
        slug = f"org-{hashlib.sha256(fallback_seed.encode('utf-8')).hexdigest()[:10]}"
    if not 2 <= len(slug) <= 64 or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", slug):
        raise OrganizationUnavailable("organization slug is invalid")
    return slug


def _identifier(value: str, field: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,160}", value) or value.strip() != value:
        raise OrganizationUnavailable(f"{field} is invalid")
    return value


def _idempotency_key(value: str) -> str:
    if not isinstance(value, str) or not 8 <= len(value) <= 200 or value.strip() != value:
        raise OrganizationUnavailable("idempotency key is invalid")
    return value


def _digest(values: list[str]) -> str:
    return hashlib.sha256(json.dumps(values, separators=(",", ":")).encode("utf-8")).hexdigest()


def _deterministic_id(actor_id: str, idempotency_key: str) -> str:
    return hashlib.sha256(f"{actor_id}\x00{idempotency_key}".encode("utf-8")).hexdigest()[:32]


def _client_request_token(actor_id: str, idempotency_key: str, operation: str) -> str:
    return hashlib.sha256(f"{operation}\x00{actor_id}\x00{idempotency_key}".encode("utf-8")).hexdigest()[:36]
