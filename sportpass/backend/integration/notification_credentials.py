"""Admin-only bridge for notification provider credentials.

The browser never receives a credential value.  The admin API uses this module
to merge validated changes into Secrets Manager and returns only readiness
metadata to the UI.  Delivery Lambdas use the same secret names, but are the
only runtime components that need provider read access.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any


_EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
_GRAPH_VERSION_RE = re.compile(r"^v[0-9]+(?:\.[0-9]+)?$")
_PHONE_ID_RE = re.compile(r"^[0-9]{6,32}$")


def credential_status() -> dict[str, Any]:
    """Return secret readiness without returning secret values."""

    client = _client()
    config_name = _secret_name("NOTIFICATION_CONFIG_SECRET_NAME", "config")
    resend_name = _secret_name("NOTIFICATION_RESEND_SECRET_NAME", "resend")
    whatsapp_name = _secret_name("NOTIFICATION_WHATSAPP_SECRET_NAME", "whatsapp")
    config = _read_document(client, config_name)
    resend = _read_document(client, resend_name)
    whatsapp = _read_document(client, whatsapp_name)
    return {
        "config": _readiness(config_name, config, ("NOTIFICATION_FROM_EMAIL", "NOTIFICATION_REPLY_TO_EMAIL", "NOTIFICATION_SENDER_NAME"), required=("NOTIFICATION_FROM_EMAIL",)),
        "resend": _readiness(resend_name, resend, ("RESEND_API_KEY", "RESEND_FROM_EMAIL")),
        "whatsapp": _readiness(whatsapp_name, whatsapp, ("WHATSAPP_ACCESS_TOKEN", "WHATSAPP_PHONE_NUMBER_ID", "WHATSAPP_GRAPH_VERSION")),
    }


def update_credentials(body: dict[str, Any], actor: str) -> dict[str, Any]:
    """Validate and persist provider settings in Secrets Manager.

    Omitted fields retain their existing value.  Explicit ``clear_*`` flags
    remove a value.  The actor is recorded as a Secrets Manager tag only when
    the platform permits tagging; it is never stored alongside the secret
    value or returned to the browser.
    """

    allowed = {
        "from_email",
        "reply_to_email",
        "sender_name",
        "resend_api_key",
        "resend_from_email",
        "whatsapp_access_token",
        "whatsapp_phone_number_id",
        "whatsapp_graph_version",
        "clear_from_email",
        "clear_reply_to_email",
        "clear_sender_name",
        "clear_resend_api_key",
        "clear_resend_from_email",
        "clear_whatsapp_access_token",
        "clear_whatsapp_phone_number_id",
        "clear_whatsapp_graph_version",
    }
    if set(body) - allowed:
        raise ValueError("provider credentials contain unsupported fields")
    for field in allowed - {name for name in allowed if name.startswith("clear_")}:
        if field in body and body[field] is not None and not isinstance(body[field], str):
            raise ValueError(f"{field} must be a string")
    for field in (name for name in allowed if name.startswith("clear_")):
        if field in body and not isinstance(body[field], bool):
            raise ValueError(f"{field} must be boolean")

    client = _client()
    config_name = _secret_name("NOTIFICATION_CONFIG_SECRET_NAME", "config")
    resend_name = _secret_name("NOTIFICATION_RESEND_SECRET_NAME", "resend")
    whatsapp_name = _secret_name("NOTIFICATION_WHATSAPP_SECRET_NAME", "whatsapp")
    config_document = _read_document(client, config_name)
    resend_document = _read_document(client, resend_name)
    whatsapp_document = _read_document(client, whatsapp_name)
    config = config_document or {}
    resend = resend_document or {}
    whatsapp = whatsapp_document or {}

    _merge(config, body, "from_email", "NOTIFICATION_FROM_EMAIL", _email)
    _merge(config, body, "reply_to_email", "NOTIFICATION_REPLY_TO_EMAIL", _email, allow_empty=True)
    _merge(config, body, "sender_name", "NOTIFICATION_SENDER_NAME", lambda value: _bounded(value, 2, 120), allow_empty=True)
    _merge(resend, body, "resend_api_key", "RESEND_API_KEY", lambda value: _bounded(value, 12, 512))
    _merge(resend, body, "resend_from_email", "RESEND_FROM_EMAIL", _sender)
    _merge(whatsapp, body, "whatsapp_access_token", "WHATSAPP_ACCESS_TOKEN", lambda value: _bounded(value, 20, 4096))
    _merge(whatsapp, body, "whatsapp_phone_number_id", "WHATSAPP_PHONE_NUMBER_ID", lambda value: _match(value, _PHONE_ID_RE, "whatsapp_phone_number_id"))
    _merge(whatsapp, body, "whatsapp_graph_version", "WHATSAPP_GRAPH_VERSION", lambda value: _match(value, _GRAPH_VERSION_RE, "whatsapp_graph_version"))

    _put_document(client, config_name, config, actor, provision=config_document is None)
    _put_document(client, resend_name, resend, actor, provision=resend_document is None)
    _put_document(client, whatsapp_name, whatsapp, actor, provision=whatsapp_document is None)
    return credential_status()


def _merge(
    target: dict[str, str],
    body: dict[str, Any],
    body_name: str,
    secret_name: str,
    validator: Any,
    *,
    allow_empty: bool = False,
) -> None:
    clear_name = f"clear_{body_name}"
    if body.get(clear_name) is True:
        target.pop(secret_name, None)
        return
    if body_name not in body:
        return
    value = body[body_name]
    if not isinstance(value, str):
        raise ValueError(f"{body_name} must be a string")
    if not value and allow_empty:
        target.pop(secret_name, None)
        return
    target[secret_name] = validator(value)


def _email(value: str) -> str:
    value = _bounded(value, 3, 320).lower()
    if not _EMAIL_RE.fullmatch(value):
        raise ValueError("email address is invalid")
    return value


def _sender(value: str) -> str:
    """Validate a provider sender, preserving optional display-name syntax."""

    value = _bounded(value, 3, 320)
    if any(character in value for character in "\r\n"):
        raise ValueError("sender address is invalid")
    from email.utils import parseaddr

    _, address = parseaddr(value)
    if not address or not _EMAIL_RE.fullmatch(address):
        raise ValueError("sender address is invalid")
    return value


def _bounded(value: str, minimum: int, maximum: int) -> str:
    if value != value.strip() or not minimum <= len(value) <= maximum:
        raise ValueError("credential value has an invalid length")
    return value


def _match(value: str, pattern: re.Pattern[str], field: str) -> str:
    value = _bounded(value, 2, 64)
    if not pattern.fullmatch(value):
        raise ValueError(f"{field} is invalid")
    return value


def _readiness(name: str, document: dict[str, str] | None, fields: tuple[str, ...], *, required: tuple[str, ...] | None = None) -> dict[str, Any]:
    required_fields = required or fields
    return {
        "secret_name": name,
        "provisioned": document is not None,
        "configured": document is not None and all(bool(document.get(field)) for field in required_fields),
        "fields": {field: bool(document and document.get(field)) for field in fields},
    }


def _read_document(client: Any, name: str) -> dict[str, str] | None:
    try:
        response = client.get_secret_value(SecretId=name)
    except Exception as error:
        details = getattr(error, "response", None)
        code = details.get("Error", {}).get("Code") if isinstance(details, dict) else None
        if code in {"ResourceNotFoundException", "ResourceNotFound"}:
            return None
        raise RuntimeError("notification provider secret could not be read") from error
    value = response.get("SecretString") if isinstance(response, dict) else None
    if not isinstance(value, str):
        return {}
    try:
        decoded = json.loads(value)
    except json.JSONDecodeError as error:
        raise RuntimeError("notification provider secret is not valid JSON") from error
    if not isinstance(decoded, dict) or any(not isinstance(key, str) or not isinstance(item, str) for key, item in decoded.items()):
        raise RuntimeError("notification provider secret has an invalid shape")
    return decoded


def _put_document(client: Any, name: str, document: dict[str, str], actor: str, *, provision: bool) -> None:
    try:
        if provision:
            _ensure_secret(client, name, actor)
        client.put_secret_value(SecretId=name, SecretString=json.dumps(document, sort_keys=True, separators=(",", ":")))
        # Tags are metadata only.  Failure here must not make a successful
        # credential update look like a failed update.
        try:
            client.tag_resource(SecretId=name, Tags=[{"Key": "sportpass:last-configured-by", "Value": _safe_tag(actor)}])
        except Exception:
            pass
    except Exception as error:
        raise RuntimeError("notification provider secret could not be saved") from error


def _ensure_secret(client: Any, name: str, actor: str) -> None:
    try:
        client.create_secret(
            Name=name,
            Description="SportPass V2 notification provider configuration managed by the admin UI.",
            SecretString="{}",
            Tags=[{"Key": "sportpass:managed-by", "Value": "v2-admin-ui"}, {"Key": "sportpass:last-configured-by", "Value": _safe_tag(actor)}],
        )
    except Exception as error:
        details = getattr(error, "response", None)
        code = details.get("Error", {}).get("Code") if isinstance(details, dict) else None
        if code not in {"ResourceExistsException", "ResourceExists"}:
            raise RuntimeError("notification provider secret could not be provisioned") from error


def _safe_tag(value: str) -> str:
    return value[:128] if isinstance(value, str) and value else "admin"


def _client() -> Any:
    import boto3

    return boto3.client("secretsmanager")


def _secret_name(setting: str, suffix: str) -> str:
    value = os.environ.get(setting, "").strip()
    if value:
        return value
    stage = os.environ.get("SPORTPASS_STAGE", os.environ.get("NOTIFICATIONS_STAGE", "dev")).strip() or "dev"
    return f"sportpass/{stage}/notifications/{suffix}"
