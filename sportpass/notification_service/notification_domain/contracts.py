"""Versioned commands accepted by the shared Notifications deployment."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
from typing import Any, Literal

from .errors import NotificationCommandError


Channel = Literal["email", "whatsapp"]
Purpose = Literal["transactional"]
EMAIL_PROVIDERS = {"ses", "resend"}
_SEND_OPTIONAL_FIELDS = {
    "attachment",
    "email_provider_primary",
    "email_provider_secondary",
    "whatsapp_template_name",
    "whatsapp_template_language",
}


@dataclass(frozen=True, slots=True)
class NotificationEnvelope:
    schema_version: int
    command_id: str
    product_id: str
    tenant_id: str
    correlation_id: str
    causation_id: str
    occurred_at_epoch: int
    idempotency_key: str
    payload_digest: str

    @classmethod
    def from_dict(cls, raw: Any) -> "NotificationEnvelope":
        if not isinstance(raw, dict):
            raise NotificationCommandError("envelope must be an object")
        _exact_keys(
            raw,
            {
                "schema_version",
                "command_id",
                "product_id",
                "tenant_id",
                "correlation_id",
                "causation_id",
                "occurred_at_epoch",
                "idempotency_key",
                "payload_digest",
            },
            "envelope",
        )
        schema_version = _positive_int(raw.get("schema_version"), "schema_version")
        if schema_version != 1:
            raise NotificationCommandError("unsupported envelope schema version")
        return cls(
            schema_version=schema_version,
            command_id=_identifier(raw.get("command_id"), "command_id"),
            product_id=_identifier(raw.get("product_id"), "product_id"),
            tenant_id=_identifier(raw.get("tenant_id"), "tenant_id"),
            correlation_id=_identifier(raw.get("correlation_id"), "correlation_id"),
            causation_id=_identifier(raw.get("causation_id"), "causation_id"),
            occurred_at_epoch=_positive_int(raw.get("occurred_at_epoch"), "occurred_at_epoch"),
            idempotency_key=_bounded_text(raw.get("idempotency_key"), "idempotency_key", 8, 256),
            payload_digest=_hex_digest(raw.get("payload_digest"), "payload_digest"),
        )


@dataclass(frozen=True, slots=True)
class NotificationAttachment:
    bucket: str
    key: str
    filename: str
    content_type: str

    @classmethod
    def from_dict(cls, raw: Any) -> "NotificationAttachment":
        if not isinstance(raw, dict) or set(raw) != {"bucket", "key", "filename", "content_type"}:
            raise NotificationCommandError("notification attachment is invalid")
        bucket = _bounded_text(raw.get("bucket"), "attachment.bucket", 3, 63).lower()
        if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket):
            raise NotificationCommandError("notification attachment bucket is invalid")
        key = _bounded_text(raw.get("key"), "attachment.key", 8, 1024)
        if not key.startswith("tickets/") or ".." in key or "\\" in key:
            raise NotificationCommandError("notification attachment key is invalid")
        filename = _bounded_text(raw.get("filename"), "attachment.filename", 5, 120)
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{4,119}", filename) or not filename.lower().endswith(".pdf"):
            raise NotificationCommandError("notification attachment filename is invalid")
        content_type = _bounded_text(raw.get("content_type"), "attachment.content_type", 3, 80).lower()
        if content_type != "application/pdf":
            raise NotificationCommandError("notification attachment content type is invalid")
        return cls(bucket=bucket, key=key, filename=filename, content_type=content_type)

    def as_dict(self) -> dict[str, str]:
        return {
            "bucket": self.bucket,
            "key": self.key,
            "filename": self.filename,
            "content_type": self.content_type,
        }


@dataclass(frozen=True, slots=True)
class SendNotificationCommand:
    envelope: NotificationEnvelope
    template_id: str
    template_version: int
    channel: Channel
    locale: str
    purpose: Purpose
    recipient_ref: str
    email: str | None
    phone: str | None
    variables: dict[str, str]
    expires_at_epoch: int
    dedupe_key: str
    attachment: NotificationAttachment | None = None
    email_provider_primary: str | None = None
    email_provider_secondary: str | None = None
    whatsapp_template_name: str | None = None
    whatsapp_template_language: str | None = None

    @classmethod
    def from_dict(cls, raw: Any, envelope: NotificationEnvelope) -> "SendNotificationCommand":
        if not isinstance(raw, dict):
            raise NotificationCommandError("command must be an object")
        required = {
                "template_id",
                "template_version",
                "channel",
                "locale",
                "purpose",
                "recipient_ref",
                "email",
                "phone",
                "variables",
                "expires_at_epoch",
                "dedupe_key",
        }
        if not required.issubset(raw) or set(raw) - required - _SEND_OPTIONAL_FIELDS:
            raise NotificationCommandError("SendNotification contains unsupported or missing fields")
        channel = raw.get("channel")
        if channel not in {"email", "whatsapp"}:
            raise NotificationCommandError("notification channel is unsupported")
        purpose = raw.get("purpose")
        if purpose != "transactional":
            raise NotificationCommandError("notification purpose is unsupported")
        email = _optional_email(raw.get("email"))
        phone = _optional_phone(raw.get("phone"))
        if channel == "email" and email is None:
            raise NotificationCommandError("email channel requires an email address")
        if channel == "whatsapp" and phone is None:
            raise NotificationCommandError("WhatsApp channel requires an E.164 phone number")
        attachment = NotificationAttachment.from_dict(raw["attachment"]) if raw.get("attachment") is not None else None
        if channel != "email" and attachment is not None:
            raise NotificationCommandError("notification attachments require the email channel")
        primary = _optional_provider(raw.get("email_provider_primary"), "email_provider_primary")
        secondary = _optional_provider(raw.get("email_provider_secondary"), "email_provider_secondary")
        if primary is not None and secondary == primary:
            raise NotificationCommandError("email providers must be different")
        if channel != "email" and (primary is not None or secondary is not None):
            raise NotificationCommandError("email provider selection requires the email channel")
        whatsapp_template_name = _optional_template_name(raw.get("whatsapp_template_name"))
        whatsapp_template_language = _optional_template_language(raw.get("whatsapp_template_language"))
        if channel != "whatsapp" and (whatsapp_template_name is not None or whatsapp_template_language is not None):
            raise NotificationCommandError("WhatsApp template selection requires the WhatsApp channel")
        if whatsapp_template_language is not None and whatsapp_template_name is None:
            raise NotificationCommandError("WhatsApp template language requires a template name")
        variables = _variables(raw.get("variables"))
        return cls(
            envelope=envelope,
            template_id=_bounded_text(raw.get("template_id"), "template_id", 3, 96),
            template_version=_positive_int(raw.get("template_version"), "template_version"),
            channel=channel,
            locale=_locale(raw.get("locale")),
            purpose=purpose,
            recipient_ref=_identifier(raw.get("recipient_ref"), "recipient_ref"),
            email=email,
            phone=phone,
            variables=variables,
            expires_at_epoch=_positive_int(raw.get("expires_at_epoch"), "expires_at_epoch"),
            dedupe_key=_bounded_text(raw.get("dedupe_key"), "dedupe_key", 8, 256),
            attachment=attachment,
            email_provider_primary=primary,
            email_provider_secondary=secondary,
            whatsapp_template_name=whatsapp_template_name,
            whatsapp_template_language=whatsapp_template_language,
        )

    @property
    def job_id(self) -> str:
        # Keep channel jobs independent when an admin selects both email and
        # WhatsApp for the same notification purpose.
        raw = f"{self.envelope.product_id}|{self.envelope.tenant_id}|{self.channel}|{self.dedupe_key}"
        return "notif-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()

    @property
    def recipient_hash(self) -> str:
        value = self.email if self.channel == "email" else self.phone
        if value is None:
            raise NotificationCommandError("notification recipient is missing")
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    @property
    def payload_digest(self) -> str:
        canonical = {
            "template_id": self.template_id,
            "template_version": self.template_version,
            "channel": self.channel,
            "locale": self.locale,
            "purpose": self.purpose,
            "recipient_ref": self.recipient_ref,
            "email": self.email,
            "phone": self.phone,
            "variables": self.variables,
            "expires_at_epoch": self.expires_at_epoch,
            "dedupe_key": self.dedupe_key,
        }
        if self.attachment is not None:
            canonical["attachment"] = self.attachment.as_dict()
        optional = {
            "email_provider_primary": self.email_provider_primary,
            "email_provider_secondary": self.email_provider_secondary,
            "whatsapp_template_name": self.whatsapp_template_name,
            "whatsapp_template_language": self.whatsapp_template_language,
        }
        canonical.update({key: value for key, value in optional.items() if value is not None})
        return hashlib.sha256(json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class SuppressRecipientCommand:
    envelope: NotificationEnvelope
    recipient_ref: str
    email: str | None
    phone: str | None
    reason: str
    expires_at_epoch: int | None

    @classmethod
    def from_dict(cls, raw: Any, envelope: NotificationEnvelope) -> "SuppressRecipientCommand":
        if not isinstance(raw, dict):
            raise NotificationCommandError("command must be an object")
        _exact_keys(raw, {"recipient_ref", "email", "phone", "reason", "expires_at_epoch"}, "SuppressRecipient")
        email = _optional_email(raw.get("email"))
        phone = _optional_phone(raw.get("phone"))
        if email is None and phone is None:
            raise NotificationCommandError("suppression requires an email or phone")
        expires = raw.get("expires_at_epoch")
        if expires is not None:
            expires = _positive_int(expires, "expires_at_epoch")
        return cls(
            envelope=envelope,
            recipient_ref=_identifier(raw.get("recipient_ref"), "recipient_ref"),
            email=email,
            phone=phone,
            reason=_bounded_text(raw.get("reason"), "reason", 2, 160),
            expires_at_epoch=expires,
        )

    @property
    def payload_digest(self) -> str:
        canonical = {
            "recipient_ref": self.recipient_ref,
            "email": self.email,
            "phone": self.phone,
            "reason": self.reason,
            "expires_at_epoch": self.expires_at_epoch,
        }
        return hashlib.sha256(json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class CancelNotificationCommand:
    envelope: NotificationEnvelope
    job_id: str
    reason: str

    @classmethod
    def from_dict(cls, raw: Any, envelope: NotificationEnvelope) -> "CancelNotificationCommand":
        if not isinstance(raw, dict):
            raise NotificationCommandError("command must be an object")
        _exact_keys(raw, {"job_id", "reason"}, "CancelNotification")
        job_id = _bounded_text(raw.get("job_id"), "job_id", 16, 128)
        if not re.fullmatch(r"notif-[a-f0-9]{64}", job_id):
            raise NotificationCommandError("job_id is invalid")
        return cls(
            envelope=envelope,
            job_id=job_id,
            reason=_bounded_text(raw.get("reason"), "reason", 2, 160),
        )

    @property
    def payload_digest(self) -> str:
        canonical = {"job_id": self.job_id, "reason": self.reason}
        return hashlib.sha256(json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def parse_command(body: Any) -> SendNotificationCommand | SuppressRecipientCommand | CancelNotificationCommand:
    if not isinstance(body, dict):
        raise NotificationCommandError("message must be an object")
    _exact_keys(body, {"command_type", "envelope", "command"}, "message")
    envelope = NotificationEnvelope.from_dict(body.get("envelope"))
    command_type = body.get("command_type")
    raw_command = body.get("command")
    if command_type == "SendNotification":
        command = SendNotificationCommand.from_dict(raw_command, envelope)
        if envelope.payload_digest != command.payload_digest:
            raise NotificationCommandError("payload digest does not match command")
        return command
    if command_type == "SuppressRecipient":
        command = SuppressRecipientCommand.from_dict(raw_command, envelope)
        if envelope.payload_digest != command.payload_digest:
            raise NotificationCommandError("payload digest does not match command")
        return command
    if command_type == "CancelNotification":
        command = CancelNotificationCommand.from_dict(raw_command, envelope)
        if envelope.payload_digest != command.payload_digest:
            raise NotificationCommandError("payload digest does not match command")
        return command
    raise NotificationCommandError("notification command is unsupported")


def _exact_keys(raw: dict[str, Any], allowed: set[str], label: str) -> None:
    if set(raw) != allowed:
        raise NotificationCommandError(f"{label} contains unsupported or missing fields")


def _identifier(value: Any, name: str) -> str:
    text = _bounded_text(value, name, 1, 160)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,159}", text):
        raise NotificationCommandError(f"{name} contains unsupported characters")
    return text


def _bounded_text(value: Any, name: str, minimum: int, maximum: int) -> str:
    if not isinstance(value, str) or not minimum <= len(value) <= maximum or value.strip() != value:
        raise NotificationCommandError(f"{name} must be a trimmed string of length {minimum} to {maximum}")
    return value


def _positive_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise NotificationCommandError(f"{name} must be a positive integer")
    return value


def _hex_digest(value: Any, name: str) -> str:
    text = _bounded_text(value, name, 64, 64)
    if not re.fullmatch(r"[a-f0-9]{64}", text):
        raise NotificationCommandError(f"{name} must be a SHA-256 digest")
    return text


def _optional_email(value: Any) -> str | None:
    if value is None:
        return None
    text = _bounded_text(value, "email", 3, 320).lower()
    if "@" not in text or any(character.isspace() for character in text):
        raise NotificationCommandError("email is invalid")
    return text


def _optional_phone(value: Any) -> str | None:
    if value is None:
        return None
    text = _bounded_text(value, "phone", 9, 16)
    if not re.fullmatch(r"\+[1-9][0-9]{7,14}", text):
        raise NotificationCommandError("phone must be an E.164 number")
    return text


def _optional_provider(value: Any, name: str) -> str | None:
    if value is None:
        return None
    text = _bounded_text(value, name, 3, 16).lower()
    if text not in EMAIL_PROVIDERS:
        raise NotificationCommandError(f"{name} is unsupported")
    return text


def _optional_template_name(value: Any) -> str | None:
    if value is None:
        return None
    text = _bounded_text(value, "whatsapp_template_name", 1, 128)
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,127}", text):
        raise NotificationCommandError("WhatsApp template name is invalid")
    return text


def _optional_template_language(value: Any) -> str | None:
    if value is None:
        return None
    text = _bounded_text(value, "whatsapp_template_language", 2, 16)
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{1,15}", text):
        raise NotificationCommandError("WhatsApp template language is invalid")
    return text


def _variables(value: Any) -> dict[str, str]:
    if not isinstance(value, dict) or len(value) > 24:
        raise NotificationCommandError("variables must be a bounded object")
    result: dict[str, str] = {}
    for key, item in value.items():
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,31}", key):
            raise NotificationCommandError("notification variable name is invalid")
        result[key] = _bounded_text(item, f"variables.{key}", 0, 2_000)
    return result


def _locale(value: Any) -> str:
    text = _bounded_text(value, "locale", 2, 16).lower()
    if text not in {"en-in", "hi-in"}:
        raise NotificationCommandError("locale is unsupported")
    return text
