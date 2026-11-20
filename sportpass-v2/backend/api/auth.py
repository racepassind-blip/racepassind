"""Defense-in-depth authorization helpers for API Gateway JWT requests."""

from __future__ import annotations

from dataclasses import dataclass
import json
import re
from typing import Any, Iterable


ROLE_ALIASES = {
    "user": "participant",
    "participant": "participant",
    "organizer": "organizer",
    "admin": "admin",
}
ROLE_RANK = {"participant": 1, "organizer": 2, "admin": 3}


@dataclass(frozen=True, slots=True)
class AuthContext:
    subject: str
    roles: frozenset[str]
    claims: dict[str, Any]

    def has_role(self, role: str) -> bool:
        normalized = ROLE_ALIASES.get(role.strip().lower())
        return normalized in self.roles if normalized else False

    def has_at_least(self, role: str) -> bool:
        normalized = ROLE_ALIASES.get(role.strip().lower())
        required_rank = ROLE_RANK.get(normalized or "")
        return required_rank is not None and any(
            ROLE_RANK.get(candidate, 0) >= required_rank for candidate in self.roles
        )

    @property
    def mfa_satisfied(self) -> bool:
        return "mfa" in {
            value.strip().lower()
            for key in ("amr", "cognito:amr")
            for value in _claim_values(self.claims.get(key))
        }


def require_authenticated(event: dict[str, Any]) -> AuthContext:
    """Read claims already verified by API Gateway's native JWT authorizer."""

    request_context = event.get("requestContext")
    authorizer = request_context.get("authorizer") if isinstance(request_context, dict) else None
    jwt = authorizer.get("jwt") if isinstance(authorizer, dict) else None
    claims = jwt.get("claims") if isinstance(jwt, dict) else None
    if not isinstance(claims, dict):
        raise PermissionError("authentication required")
    subject = claims.get("sub")
    if not isinstance(subject, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,160}", subject.strip()):
        raise PermissionError("authenticated subject is invalid")
    return AuthContext(
        subject=subject.strip(),
        roles=frozenset(_roles(claims)),
        claims=dict(claims),
    )


def require_role(event: dict[str, Any], *roles: str) -> AuthContext:
    context = require_authenticated(event)
    normalized = {ROLE_ALIASES.get(role.strip().lower()) for role in roles}
    normalized.discard(None)
    if not context.roles.intersection(normalized):
        raise PermissionError("required role is missing")
    return context


def require_privileged_admin(event: dict[str, Any]) -> AuthContext:
    context = require_role(event, "admin")
    if not context.mfa_satisfied:
        raise PermissionError("privileged MFA is required")
    return context


def require_organization_membership(
    client: Any,
    *,
    identity_table_name: str,
    auth: AuthContext,
    organization_id: str,
    minimum_role: str = "organizer",
) -> dict[str, Any]:
    """Authorize an organization from server-owned membership state.

    JWT roles identify the class of actor; organization scope is always checked
    against IdentityTable and is never accepted from a browser claim alone.
    Admins may pass this check globally, while organizers need a membership
    record with a sufficient role.
    """

    if not isinstance(organization_id, str) or not re.fullmatch(
        r"[A-Za-z0-9._:-]{1,160}", organization_id.strip()
    ):
        raise PermissionError("organization scope is invalid")
    if auth.has_at_least("admin"):
        if not auth.mfa_satisfied:
            raise PermissionError("privileged MFA is required")
        return {"role": "admin", "subject": auth.subject}
    required_rank = ROLE_RANK.get(ROLE_ALIASES.get(minimum_role.strip().lower(), ""))
    if required_rank is None:
        raise PermissionError("organization role is invalid")
    response = client.get_item(
        TableName=identity_table_name,
        Key={
            "PK": {"S": f"USER#{auth.subject}"},
            "SK": {"S": f"MEMBER#{organization_id.strip()}"},
        },
        ConsistentRead=True,
    )
    item = response.get("Item") if isinstance(response, dict) else None
    if not isinstance(item, dict):
        raise PermissionError("organization membership is required")
    role = item.get("role", {}).get("S") if isinstance(item.get("role"), dict) else None
    normalized_role = ROLE_ALIASES.get(role.lower()) if isinstance(role, str) else None
    if ROLE_RANK.get(normalized_role or "", 0) < required_rank:
        raise PermissionError("organization membership is insufficient")
    return item


def _roles(claims: dict[str, Any]) -> set[str]:
    values: list[str] = []
    for key in ("cognito:groups", "groups", "roles"):
        values.extend(_claim_values(claims.get(key)))
    return {
        normalized
        for value in values
        if (normalized := ROLE_ALIASES.get(value.strip().lower())) is not None
    }


def _split_claim(raw: str) -> Iterable[str]:
    candidate = raw.strip()
    if not candidate:
        return ()
    if candidate.startswith("["):
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            return ()
        return tuple(value for value in parsed if isinstance(value, str)) if isinstance(parsed, list) else ()
    return tuple(value for value in candidate.replace(",", " ").split() if value)


def _claim_values(raw: Any) -> Iterable[str]:
    if isinstance(raw, list):
        return tuple(value for value in raw if isinstance(value, str))
    if isinstance(raw, str):
        return _split_claim(raw)
    return ()
