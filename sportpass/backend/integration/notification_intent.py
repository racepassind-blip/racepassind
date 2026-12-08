"""Build Core-owned notification job intents without calling a provider."""

from __future__ import annotations

import json
from urllib.parse import quote
from typing import Any


def build_notification_intent(
    *,
    org_id: str,
    event_id: str,
    registration_id: str,
    order_id: str,
    outbox_id: str,
    recipient_ref: str,
    email: str,
    phone: str | None,
    template_id: str,
    variables: dict[str, str],
    dedupe_key: str,
    now_epoch: int,
    channel: str = "email",
    attachment_bucket: str | None = None,
    attachment_key: str | None = None,
    attachment_filename: str | None = None,
    attachment_content_type: str | None = None,
) -> dict[str, Any]:
    """Return a Core outbox Put request for a versioned email command."""

    if channel not in {"email", "whatsapp"}:
        raise ValueError("notification channel is unsupported")
    attachment_values = (attachment_bucket, attachment_key, attachment_filename, attachment_content_type)
    if any(value is not None for value in attachment_values) and not all(value is not None for value in attachment_values):
        raise ValueError("notification attachment fields must be provided together")
    if channel != "email" and any(value is not None for value in attachment_values):
        raise ValueError("notification attachments require the email channel")

    item: dict[str, Any] = {
        "PK": {"S": f"ORG#{org_id}#OUTBOX#{outbox_id}"},
        "SK": {"S": "META"},
        "entityType": {"S": "JOB_INTENT"},
        "schemaVersion": {"N": "1"},
        "jobType": {"S": "SEND_NOTIFICATION"},
        "aggregateType": {"S": "REGISTRATION"},
        "aggregateId": {"S": registration_id},
        "outboxId": {"S": outbox_id},
        "orgId": {"S": org_id},
        "eventId": {"S": event_id},
        "registrationId": {"S": registration_id},
        "orderId": {"S": order_id},
        "notificationTemplateId": {"S": template_id},
        "notificationTemplateVersion": {"N": "1"},
        "notificationChannel": {"S": channel},
        "notificationLocale": {"S": "en-in"},
        "notificationPurpose": {"S": "transactional"},
        "notificationRecipientRef": {"S": recipient_ref},
        "notificationEmail": {"S": email},
        "notificationVariablesJson": {"S": json.dumps(variables, sort_keys=True, separators=(",", ":"))},
        "notificationExpiresAtEpoch": {"N": str(now_epoch + 31_536_000)},
        "notificationDedupeKey": {"S": dedupe_key},
        "status": {"S": "pending"},
        "attempts": {"N": "0"},
        "availableAtEpoch": {"N": str(now_epoch)},
        "createdAtEpoch": {"N": str(now_epoch)},
    }
    if phone is not None:
        item["notificationPhone"] = {"S": _india_e164(phone)}
    if all(value is not None for value in attachment_values):
        item.update(
            {
                "notificationAttachmentBucket": {"S": attachment_bucket},
                "notificationAttachmentKey": {"S": attachment_key},
                "notificationAttachmentFilename": {"S": attachment_filename},
                "notificationAttachmentContentType": {"S": attachment_content_type},
            }
        )
    return {"Put": {"TableName": "__CORE_TABLE_NAME__", "Item": item, "ConditionExpression": "attribute_not_exists(PK)"}}


def build_application_notification_intent(
    *,
    application_id: str,
    recipient_ref: str,
    email: str,
    template_id: str,
    variables: dict[str, str],
    dedupe_key: str,
    now_epoch: int,
) -> dict[str, Any]:
    """Return a Core outbox Put request for an organizer application email."""

    item: dict[str, Any] = {
        "PK": {"S": f"ORG#{application_id}#OUTBOX#application-{dedupe_key}"},
        "SK": {"S": "META"},
        "entityType": {"S": "JOB_INTENT"},
        "schemaVersion": {"N": "1"},
        "jobType": {"S": "SEND_NOTIFICATION"},
        "aggregateType": {"S": "ORGANIZER_APPLICATION"},
        "aggregateId": {"S": application_id},
        "outboxId": {"S": f"application-{dedupe_key}"},
        "orgId": {"S": application_id},
        "eventId": {"S": application_id},
        "registrationId": {"S": application_id},
        "orderId": {"S": application_id},
        "notificationTemplateId": {"S": template_id},
        "notificationTemplateVersion": {"N": "1"},
        "notificationChannel": {"S": "email"},
        "notificationLocale": {"S": "en-in"},
        "notificationPurpose": {"S": "transactional"},
        "notificationRecipientRef": {"S": recipient_ref},
        "notificationEmail": {"S": email},
        "notificationVariablesJson": {"S": json.dumps(variables, sort_keys=True, separators=(",", ":"))},
        "notificationExpiresAtEpoch": {"N": str(now_epoch + 31_536_000)},
        "notificationDedupeKey": {"S": dedupe_key},
        "status": {"S": "pending"},
        "attempts": {"N": "0"},
        "availableAtEpoch": {"N": str(now_epoch)},
        "createdAtEpoch": {"N": str(now_epoch)},
    }
    return {"Put": {"TableName": "__CORE_TABLE_NAME__", "Item": item, "ConditionExpression": "attribute_not_exists(PK)"}}


def ticket_url(registration_id: str, access_token: str | None = None) -> str:
    url = f"https://sportpassindia.com/ticket/{registration_id}"
    if access_token:
        return f"{url}#access_token={quote(access_token, safe='')}"
    return url


def format_paise(amount_paise: int) -> str:
    return f"₹{amount_paise // 100}.{amount_paise % 100:02d}"


def _india_e164(phone: str) -> str:
    if phone.startswith("+"):
        return phone
    if len(phone) == 10 and phone.isdigit():
        return f"+91{phone}"
    return phone
