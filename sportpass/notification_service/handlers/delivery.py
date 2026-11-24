"""Deliver queued jobs through the selected provider with bounded recovery."""

from __future__ import annotations

import json
import os
import time
from typing import Any

if __package__ and __package__.startswith("notification_service"):
    from notification_service.notification_domain.errors import NotificationCommandError, ProviderDeliveryError
    from notification_service.notification_domain.templates import render_email, render_whatsapp
    from notification_service.notification_persistence.store import JobClaim, NotificationStore
    from notification_service.notification_providers.email import build_email_provider
    from notification_service.notification_providers.whatsapp import MetaWhatsAppProvider
    from notification_service.secrets import whatsapp_environment
else:
    from notification_domain.errors import NotificationCommandError, ProviderDeliveryError
    from notification_domain.templates import render_email, render_whatsapp
    from notification_persistence.store import JobClaim, NotificationStore
    from notification_providers.email import build_email_provider
    from notification_providers.whatsapp import MetaWhatsAppProvider
    from secrets import whatsapp_environment


def handler(event: dict[str, Any], context: Any) -> dict[str, list[dict[str, str]]]:
    import boto3

    dynamodb = boto3.client("dynamodb")
    store = NotificationStore(dynamodb, _required_environment("NOTIFICATIONS_TABLE_NAME"))
    failures: list[dict[str, str]] = []
    for record in event.get("Records", []):
        message_id = record.get("messageId", "unknown")
        try:
            _process_record(store, record)
        except Exception as error:  # pragma: no cover - AWS/runtime boundary
            print(json.dumps({"event": "notification_delivery_retry", "messageId": message_id, "errorType": type(error).__name__}))
            failures.append({"itemIdentifier": message_id})
    return {"batchItemFailures": failures}


def _process_record(store: NotificationStore, record: dict[str, Any]) -> None:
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
        provider_message_id = _send(claim)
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


def _send(claim: JobClaim) -> str:
    if claim.channel == "email":
        if claim.email is None:
            raise ProviderDeliveryError("email destination is missing", retryable=False)
        message = render_email(claim.template_id, claim.template_version, claim.locale, claim.variables)
        providers = [claim.email_provider_primary]
        if claim.email_provider_secondary and claim.email_provider_secondary not in providers:
            providers.append(claim.email_provider_secondary)
        last_error: ProviderDeliveryError | None = None
        for provider_name in providers:
            try:
                return build_email_provider(provider_name).send(
                    destination=claim.email,
                    message=message,
                    idempotency_key=f"{claim.job_id}:{claim.attempt_number}:{provider_name or 'default'}",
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
    return MetaWhatsAppProvider().send(destination=claim.phone, message=message, idempotency_key=f"{claim.job_id}:{claim.attempt_number}")


def _required_environment(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"missing required environment setting: {name}")
    return value
