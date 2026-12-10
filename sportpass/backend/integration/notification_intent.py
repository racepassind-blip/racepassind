"""Build Core-owned notification job intents without calling a provider."""

from __future__ import annotations

import json
import os
from urllib.parse import quote
from typing import Any

from backend.reference_ids import display_registration_reference

CONFIRMATION_EMAIL_TEMPLATES = frozenset({"registration.confirmed", "payment.receipt"})
EMAIL_STATUS_QUEUED = "QUEUED"
EMAIL_STATUS_SENT = "SENT"
EMAIL_STATUS_FAILED = "FAILED"
EMAIL_STATUS_NEEDS_REVIEW = "NEEDS_REVIEW"
EMAIL_STATUS_SUPPRESSED = "SUPPRESSED"
CONFIRMATION_EMAIL_STATUSES = frozenset({
    EMAIL_STATUS_QUEUED,
    EMAIL_STATUS_SENT,
    EMAIL_STATUS_FAILED,
    EMAIL_STATUS_NEEDS_REVIEW,
    EMAIL_STATUS_SUPPRESSED,
})


def is_confirmation_email(*, channel: str, template_id: str) -> bool:
    return channel == "email" and template_id in CONFIRMATION_EMAIL_TEMPLATES


def build_registration_email_status_update(
    *,
    org_id: str,
    registration_id: str,
    intent_id: str,
    status: str,
    now_epoch: int,
    expected_intent_id: str | None = None,
) -> dict[str, Any]:
    """Return a guarded update for the registration's public email status."""

    if status not in CONFIRMATION_EMAIL_STATUSES:
        raise ValueError("registration email status is unsupported")
    condition = "attribute_exists(PK)"
    values: dict[str, dict[str, str]] = {
        ":status": {"S": status},
        ":intentId": {"S": intent_id},
        ":now": {"N": str(now_epoch)},
    }
    if expected_intent_id is not None:
        condition += " AND (attribute_not_exists(emailStatusIntentId) OR emailStatusIntentId = :expectedIntentId)"
        values[":expectedIntentId"] = {"S": expected_intent_id}
    return {
        "Update": {
            "TableName": "__CORE_TABLE_NAME__",
            "Key": {"PK": {"S": f"ORG#{org_id}#REG#{registration_id}"}, "SK": {"S": "META"}},
            "UpdateExpression": "SET emailStatus = :status, emailStatusIntentId = :intentId, emailStatusUpdatedAtEpoch = :now",
            "ConditionExpression": condition,
            "ExpressionAttributeValues": values,
        }
    }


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

    notification_variables = dict(variables)
    notification_variables["registration_reference"] = display_registration_reference(registration_id, variables.get("registration_reference"))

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
        "registrationReference": {"S": notification_variables["registration_reference"]},
        "orderId": {"S": order_id},
        "notificationTemplateId": {"S": template_id},
        "notificationTemplateVersion": {"N": "1"},
        "notificationChannel": {"S": channel},
        "notificationLocale": {"S": "en-in"},
        "notificationPurpose": {"S": "transactional"},
        "notificationRecipientRef": {"S": recipient_ref},
        "notificationEmail": {"S": email},
        "notificationVariablesJson": {"S": json.dumps(notification_variables, sort_keys=True, separators=(",", ":"))},
        "notificationExpiresAtEpoch": {"N": str(now_epoch + 31_536_000)},
        "notificationDedupeKey": {"S": dedupe_key},
        "status": {"S": "pending"},
        "attempts": {"N": "0"},
        "availableAtEpoch": {"N": str(now_epoch)},
        "createdAtEpoch": {"N": str(now_epoch)},
        "G2PK": {"S": f"ORG#{org_id}#EVENT#{event_id}#JOBS"},
        "G2SK": {"S": f"{now_epoch:013d}#{outbox_id}"},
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


def build_paid_verification_notification_intent(
    *,
    organization_id: str,
    recipient_ref: str,
    email: str,
    template_id: str,
    variables: dict[str, str],
    dedupe_key: str,
    now_epoch: int,
) -> dict[str, Any]:
    """Return a Core outbox Put request for paid-verification decisions."""

    outbox_id = f"paid-verification-{dedupe_key}"
    item: dict[str, Any] = {
        "PK": {"S": f"ORG#{organization_id}#OUTBOX#{outbox_id}"},
        "SK": {"S": "META"},
        "entityType": {"S": "JOB_INTENT"},
        "schemaVersion": {"N": "1"},
        "jobType": {"S": "SEND_NOTIFICATION"},
        "aggregateType": {"S": "PAID_VERIFICATION"},
        "aggregateId": {"S": organization_id},
        "outboxId": {"S": outbox_id},
        "orgId": {"S": organization_id},
        "eventId": {"S": organization_id},
        "registrationId": {"S": organization_id},
        "orderId": {"S": organization_id},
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
    url = f"{_public_site_origin()}/ticket/{registration_id}"
    if access_token:
        return f"{url}#access_token={quote(access_token, safe='')}"
    return url


def organizer_setup_url() -> str:
    return f"{_public_site_origin()}/organizer?tab=organization#paid-verification"


def _public_site_origin() -> str:
    site_origin = os.getenv("SPORTPASS_PUBLIC_SITE_URL")
    if not site_origin:
        stage = os.getenv("SPORTPASS_STAGE", "prod").strip().lower()
        site_origin = (
            "https://sportpassindia.com"
            if stage in {"prod", "production"}
            else f"https://{stage}.sportpassindia.com"
        )
    return site_origin.rstrip("/")


def format_paise(amount_paise: int) -> str:
    return f"₹{amount_paise // 100}.{amount_paise % 100:02d}"


def _india_e164(phone: str) -> str:
    if phone.startswith("+"):
        return phone
    if len(phone) == 10 and phone.isdigit():
        return f"+91{phone}"
    return phone
