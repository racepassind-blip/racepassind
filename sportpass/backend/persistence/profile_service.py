"""IdentityTable profile synchronization from verified Cognito claims."""

from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Any, Protocol

from backend.api.auth import AuthContext

from .keys import user_profile_key


class IdentityClient(Protocol):
    def update_item(self, **kwargs: Any) -> dict[str, Any]: ...


@dataclass(frozen=True, slots=True)
class UserProfile:
    user_id: str
    email: str | None
    email_verified: bool
    display_name: str
    locale: str
    roles: tuple[str, ...]


def sync_profile(
    client: IdentityClient,
    *,
    identity_table_name: str,
    auth: AuthContext,
    now_epoch: int | None = None,
) -> UserProfile:
    """Create/update only server-owned profile metadata from verified claims."""

    now = int(time.time()) if now_epoch is None else now_epoch
    email_claim = auth.claims.get("email")
    email = email_claim.strip().lower() if isinstance(email_claim, str) and email_claim.strip() else None
    name_claim = auth.claims.get("name")
    display_name = (
        name_claim.strip()
        if isinstance(name_claim, str) and name_claim.strip()
        else email.split("@", 1)[0]
        if email and "@" in email
        else "SportPass user"
    )
    locale_claim = auth.claims.get("locale")
    locale = locale_claim.strip() if isinstance(locale_claim, str) and locale_claim.strip() else "en-IN"
    verified_claim = auth.claims.get("email_verified")
    email_verified = verified_claim is True or verified_claim == "true"
    response = client.update_item(
        TableName=identity_table_name,
        Key={name: {"S": value} for name, value in user_profile_key(auth.subject).items()},
        UpdateExpression=(
            "SET #entityType = :entityType, #schemaVersion = :schemaVersion, "
            "#userId = :userId, #email = :email, emailVerified = :emailVerified, "
            "displayName = :displayName, "
            "locale = if_not_exists(locale, :locale), "
            "createdAtEpoch = if_not_exists(createdAtEpoch, :now), "
            "updatedAtEpoch = :now, lastSeenAtEpoch = :now"
        ),
        ExpressionAttributeNames={
            "#entityType": "entityType",
            "#schemaVersion": "schemaVersion",
            "#userId": "userId",
            "#email": "email",
        },
        ExpressionAttributeValues={
            ":entityType": {"S": "USER_PROFILE"},
            ":schemaVersion": {"N": "1"},
            ":userId": {"S": auth.subject},
            ":email": {"S": email or ""},
            ":emailVerified": {"BOOL": email_verified},
            ":displayName": {"S": display_name[:120]},
            ":locale": {"S": locale[:32]},
            ":now": {"N": str(now)},
        },
        ReturnValues="ALL_NEW",
    )
    item = response.get("Attributes") if isinstance(response, dict) else None
    return UserProfile(
        user_id=auth.subject,
        email=_optional_text(item, "email") if isinstance(item, dict) else email,
        email_verified=_optional_bool(item, "emailVerified") if isinstance(item, dict) else email_verified,
        display_name=_required_text(item, "displayName") if isinstance(item, dict) else display_name[:120],
        locale=_required_text(item, "locale") if isinstance(item, dict) else locale[:32],
        roles=tuple(sorted(auth.roles)),
    )


def _required_text(item: dict[str, Any], name: str) -> str:
    value = item.get(name)
    if not isinstance(value, dict) or not isinstance(value.get("S"), str) or not value["S"]:
        raise ValueError(f"profile is missing {name}")
    return value["S"]


def _optional_text(item: dict[str, Any], name: str) -> str | None:
    value = item.get(name)
    if value is None:
        return None
    return _required_text(item, name)


def _optional_bool(item: dict[str, Any], name: str) -> bool:
    value = item.get(name)
    if not isinstance(value, dict) or not isinstance(value.get("BOOL"), bool):
        raise ValueError(f"profile is missing {name}")
    return value["BOOL"]
