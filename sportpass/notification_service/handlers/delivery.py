"""Deliver queued jobs through the selected provider with bounded recovery."""

from __future__ import annotations

import json
import os
import time
from dataclasses import replace
from typing import Any

if __package__ and __package__.startswith("notification_service"):
    from notification_service.notification_domain.errors import NotificationCommandError, ProviderDeliveryError
    from notification_service.notification_domain.templates import EmailAttachment, render_email, render_whatsapp
    from notification_service.notification_persistence.store import JobClaim, NotificationStore
    from notification_service.notification_providers.email import build_email_provider
    from notification_service.notification_providers.whatsapp import MetaWhatsAppProvider
    from notification_service.secrets import whatsapp_environment
else:
    from notification_domain.errors import NotificationCommandError, ProviderDeliveryError
    from notification_domain.templates import EmailAttachment, render_email, render_whatsapp
    from notification_persistence.store import JobClaim, NotificationStore
    from notification_providers.email import build_email_provider
    from notification_providers.whatsapp import MetaWhatsAppProvider
    from secrets import whatsapp_environment


def handler(event: dict[str, Any], context: Any) -> dict[str, list[dict[str, str]]]:
    import boto3

    dynamodb = boto3.client("dynamodb")
    s3 = boto3.client("s3")
    store = NotificationStore(dynamodb, _required_environment("NOTIFICATIONS_TABLE_NAME"))
    failures: list[dict[str, str]] = []
    for record in event.get("Records", []):
        message_id = record.get("messageId", "unknown")
        try:
            _process_record(store, record, s3)
        except Exception as error:  # pragma: no cover - AWS/runtime boundary
            print(json.dumps({"event": "notification_delivery_retry", "messageId": message_id, "errorType": type(error).__name__}))
            failures.append({"itemIdentifier": message_id})
    return {"batchItemFailures": failures}


def _process_record(store: NotificationStore, record: dict[str, Any], s3: Any) -> None:
    body = record.get("body")
    if not isinstance(body, str):
        raise ValueError("delivery message body is missing")
    payload = json.loads(body)
    if not isinstance(payload, dict) or set(payload) != {"job_id"} or not isinstance(payload["job_id"], str):
        raise ValueError("delivery message is invalid")
    now = int(time.time())
    claim = store.claim(payload["job_id"], now_epoch=now)
    if claim is None:
        return
    if store.is_cancelled(claim.job_id):
        store.mark_suppressed(claim, now_epoch=now, reason="cancelled_before_delivery")
        return
    if claim.expires_at_epoch <= now:
        store.mark_failure(claim, now_epoch=now, reason="notification_expired", retryable=False, ambiguous=False)
        return
    if store.is_suppressed(
        product_id=claim.product_id,
        tenant_id=claim.tenant_id,
        recipient_hash=claim.recipient_hash,
        now_epoch=now,
    ):
        store.mark_suppressed(claim, now_epoch=now, reason="recipient_suppressed")
        return
    try:
        provider_message_id = _send(claim, s3)
    except NotificationCommandError as error:
        store.mark_failure(claim, now_epoch=now, reason=str(error), retryable=False, ambiguous=False)
        return
    except ProviderDeliveryError as error:
        store.mark_failure(
            claim,
            now_epoch=now,
            reason=str(error),
            retryable=error.retryable,
            ambiguous=error.ambiguous,
        )
        return
    store.mark_sent(claim, now_epoch=now, provider_message_id=provider_message_id)


def _send(claim: JobClaim, s3: Any) -> str:
    if claim.channel == "email":
        if claim.email is None:
            raise ProviderDeliveryError("email destination is missing", retryable=False)
        message = render_email(claim.template_id, claim.template_version, claim.locale, claim.variables)
        message = replace(message, attachments=_load_attachments(claim, s3))
        providers = [claim.email_provider_primary]
        if claim.email_provider_secondary and claim.email_provider_secondary not in providers:
            providers.append(claim.email_provider_secondary)
        last_error: ProviderDeliveryError | None = None
        for provider_name in providers:
            try:
                return build_email_provider(provider_name).send(
                    destination=claim.email,
                    message=message,
                    idempotency_key=_provider_idempotency_key(claim.job_id, provider_name or "default"),
                )
            except ProviderDeliveryError as error:
                if error.ambiguous:
                    raise
                last_error = error
        if last_error is not None:
            raise last_error
        raise ProviderDeliveryError("email provider is not configured", retryable=False)
    if claim.phone is None:
        raise ProviderDeliveryError("WhatsApp destination is missing", retryable=False)
    template_name = claim.whatsapp_template_name
    language = claim.whatsapp_template_language
    if not template_name or not language:
        environment = whatsapp_environment()
        if not template_name:
            template_key = "WHATSAPP_TEST_TEMPLATE_NAME" if claim.template_id == "admin.provider_test" else "WHATSAPP_TICKET_TEMPLATE_NAME"
            template_name = environment.get(template_key) or None
        if not language:
            language = environment.get("WHATSAPP_TICKET_TEMPLATE_LANGUAGE") or None
    message = render_whatsapp(
        claim.template_id,
        claim.template_version,
        claim.locale,
        claim.variables,
        template_name=template_name,
        language_code=language,
    )
    return MetaWhatsAppProvider().send(
        destination=claim.phone,
        message=message,
        idempotency_key=_provider_idempotency_key(claim.job_id, "meta-whatsapp"),
    )


def _load_attachments(claim: JobClaim, s3: Any) -> tuple[EmailAttachment, ...]:
    values = (claim.attachment_bucket, claim.attachment_key, claim.attachment_filename, claim.attachment_content_type)
    if all(value is None for value in values):
        return ()
    if any(value is None for value in values):
        raise NotificationCommandError("email attachment reference is incomplete")
    expected_bucket = os.environ.get("TICKETS_BUCKET", "").strip()
    if not expected_bucket or claim.attachment_bucket != expected_bucket:
        raise NotificationCommandError("email attachment bucket is not allowed")
    key = claim.attachment_key
    if not key.startswith("tickets/") or ".." in key or "\\" in key:
        raise NotificationCommandError("email attachment key is not allowed")
    if claim.attachment_content_type != "application/pdf":
        raise NotificationCommandError("email attachment content type is not allowed")
    response = s3.get_object(Bucket=claim.attachment_bucket, Key=key)
    body = response.get("Body") if isinstance(response, dict) else None
    if body is None or not callable(getattr(body, "read", None)):
        raise ProviderDeliveryError("email attachment could not be read", retryable=False)
    content = body.read(8 * 1024 * 1024 + 1)
    if not isinstance(content, bytes) or len(content) > 8 * 1024 * 1024:
        raise ProviderDeliveryError("email attachment is too large", retryable=False)
    if not content.startswith(b"%PDF-"):
        raise ProviderDeliveryError("email attachment is not a PDF", retryable=False)
    return (
        EmailAttachment(
            filename=claim.attachment_filename,
            content_type=claim.attachment_content_type,
            content=content,
        ),
    )


def _provider_idempotency_key(job_id: str, provider_name: str) -> str:
    """Keep the provider key stable across worker retries for one channel job."""

    return f"{job_id}:{provider_name}"


def _required_environment(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"missing required environment setting: {name}")
    return value
