"""Publish Core notification intents to the shared Notifications queue."""

from __future__ import annotations

import hashlib
import json
import os
import time
from typing import Any

from backend.integration.notification_intent import (
    EMAIL_STATUS_SUPPRESSED,
    build_registration_email_status_update,
    is_confirmation_email,
)
from backend.persistence.event_deletion import cancel_job_if_pending, event_deletion_blocks_work


def handler(event: dict[str, Any], context: Any) -> dict[str, list[dict[str, str]]]:
    import boto3

    client = boto3.client("dynamodb")
    sqs = boto3.client("sqs")
    failures: list[dict[str, str]] = []
    for record in event.get("Records", []):
        record_id = record.get("eventID", "unknown")
        try:
            _process_record(client, sqs, record)
        except Exception as error:  # pragma: no cover - AWS/runtime boundary
            print(json.dumps({"event": "notification_command_publish_retry", "recordId": record_id, "errorType": type(error).__name__}))
            failures.append({"itemIdentifier": record_id})
    return {"batchItemFailures": failures}


def _process_record(client: Any, sqs: Any, record: dict[str, Any]) -> None:
    if record.get("eventName") != "INSERT":
        return
    image = record.get("dynamodb", {}).get("NewImage")
    if not isinstance(image, dict) or _text_optional(image, "entityType") != "JOB_INTENT":
        return
    if _text_optional(image, "jobType") != "SEND_NOTIFICATION" or _text_optional(image, "status") != "pending":
        return
    table_name = _required_environment("CORE_TABLE_NAME")
    if event_deletion_blocks_work(client, table_name, _text_optional(image, "eventId")):
        cancel_job_if_pending(client, table_name, image)
        return
    variables = json.loads(_text(image, "notificationVariablesJson"))
    if not isinstance(variables, dict) or not all(isinstance(key, str) and isinstance(value, str) for key, value in variables.items()):
        raise RuntimeError("notification intent variables are invalid")
    preferences = _communication_preferences(client, table_name)
    channel = _text(image, "notificationChannel")
    if channel == "email" and not preferences["email_enabled"]:
        _suppress_intent(client, table_name, image, "email_channel_disabled")
        return
    if channel == "whatsapp" and not preferences["whatsapp_enabled"]:
        _suppress_intent(client, table_name, image, "whatsapp_channel_disabled")
        return
    command = {
        "template_id": _text(image, "notificationTemplateId"),
        "template_version": _number(image, "notificationTemplateVersion"),
        "channel": channel,
        "locale": _text(image, "notificationLocale"),
        "purpose": _text(image, "notificationPurpose"),
        "recipient_ref": _text(image, "notificationRecipientRef"),
        "email": _text_optional(image, "notificationEmail"),
        "phone": _text_optional(image, "notificationPhone"),
        "variables": variables,
        "expires_at_epoch": _number(image, "notificationExpiresAtEpoch"),
        "dedupe_key": _text(image, "notificationDedupeKey"),
    }
    if command["channel"] == "email":
        command.update({key: value for key, value in preferences.items() if key.startswith("email_provider_") and value})
        attachment = _attachment(image)
        if attachment is not None:
            command["attachment"] = attachment
    payload_digest = _payload_digest(command)
    outbox_id = _text(image, "outboxId")
    envelope = {
        "schema_version": 1,
        "command_id": f"sportpass-notification-{outbox_id}",
        "product_id": "sportpass",
        "tenant_id": _text(image, "orgId"),
        "correlation_id": _text(image, "orderId"),
        "causation_id": outbox_id,
        "occurred_at_epoch": int(time.time()),
        "idempotency_key": f"notification-{outbox_id}",
        "payload_digest": payload_digest,
    }
    sqs.send_message(
        QueueUrl=_required_environment("NOTIFICATION_COMMAND_QUEUE_URL"),
        MessageBody=json.dumps(
            {"command_type": "SendNotification", "envelope": envelope, "command": command},
            separators=(",", ":"),
        ),
    )
    try:
        client.update_item(
            TableName=table_name,
            Key={"PK": image["PK"], "SK": image["SK"]},
            UpdateExpression="SET #status = :dispatched, dispatchedAtEpoch = :now, attempts = attempts + :one",
            ConditionExpression="#status = :pending",
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={
                ":dispatched": _s("dispatched"),
                ":pending": _s("pending"),
                ":now": _n(int(time.time())),
                ":one": _n(1),
            },
        )
    except Exception as error:
        if not _is_conditional_failure(error):
            raise


def _payload_digest(command: dict[str, Any]) -> str:
    canonical = {
        "template_id": command["template_id"],
        "template_version": command["template_version"],
        "channel": command["channel"],
        "locale": command["locale"],
        "purpose": command["purpose"],
        "recipient_ref": command["recipient_ref"],
        "email": command["email"],
        "phone": command["phone"],
        "variables": command["variables"],
        "expires_at_epoch": command["expires_at_epoch"],
        "dedupe_key": command["dedupe_key"],
    }
    for name in ("email_provider_primary", "email_provider_secondary", "whatsapp_template_name", "whatsapp_template_language"):
        if command.get(name) is not None:
            canonical[name] = command[name]
    if command.get("attachment") is not None:
        canonical["attachment"] = command["attachment"]
    return hashlib.sha256(json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _attachment(image: dict[str, Any]) -> dict[str, str] | None:
    fields = {
        "bucket": _text_optional(image, "notificationAttachmentBucket"),
        "key": _text_optional(image, "notificationAttachmentKey"),
        "filename": _text_optional(image, "notificationAttachmentFilename"),
        "content_type": _text_optional(image, "notificationAttachmentContentType"),
    }
    if all(value is None for value in fields.values()):
        return None
    if any(value is None for value in fields.values()):
        raise RuntimeError("notification attachment fields are incomplete")
    return {key: value for key, value in fields.items() if value is not None}


def _communication_preferences(client: Any, table_name: str) -> dict[str, Any]:
    get_item = getattr(client, "get_item", None)
    if not callable(get_item):
        return {"email_enabled": False, "whatsapp_enabled": False}
    response = get_item(
        TableName=table_name,
        Key={"PK": {"S": "ADMIN#SETTINGS"}, "SK": {"S": "COMMUNICATION"}},
        ConsistentRead=True,
    )
    item = response.get("Item") if isinstance(response, dict) else None
    if not isinstance(item, dict):
        return {"email_enabled": False, "whatsapp_enabled": False}
    values: dict[str, Any] = {
        "email_enabled": _bool_optional(item, "enabled", False),
        "whatsapp_enabled": _bool_optional(item, "whatsappEnabled", False),
    }
    for source, target in (("emailPrimary", "email_provider_primary"), ("emailSecondary", "email_provider_secondary")):
        value = _text_optional(item, source)
        if value is not None:
            values[target] = value
    return values


def _suppress_intent(client: Any, table_name: str, image: dict[str, Any], reason: str) -> None:
    now = int(time.time())
    try:
        client.update_item(
            TableName=table_name,
            Key={"PK": image["PK"], "SK": image["SK"]},
            UpdateExpression="SET #status = :suppressed, notificationSuppressionReason = :reason, notificationCompletedAtEpoch = :now",
            ConditionExpression="#status = :pending",
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={
                ":suppressed": _s("suppressed"),
                ":pending": _s("pending"),
                ":reason": _s(reason),
                ":now": _n(now),
            },
        )
    except Exception as error:
        if not _is_conditional_failure(error):
            raise
    registration_id = _text_optional(image, "registrationId")
    org_id = _text_optional(image, "orgId")
    template_id = _text_optional(image, "notificationTemplateId")
    channel = _text_optional(image, "notificationChannel")
    outbox_id = _text_optional(image, "outboxId")
    if registration_id and org_id and template_id and channel and outbox_id and is_confirmation_email(channel=channel, template_id=template_id):
        status_update = build_registration_email_status_update(
            org_id=org_id,
            registration_id=registration_id,
            intent_id=outbox_id,
            status=EMAIL_STATUS_SUPPRESSED,
            now_epoch=now,
            expected_intent_id=outbox_id,
        )
        status_update["Update"]["TableName"] = table_name
        try:
            client.update_item(**status_update["Update"])
        except Exception as error:
            if not _is_conditional_failure(error):
                raise


def _text(image: dict[str, Any], name: str) -> str:
    value = _text_optional(image, name)
    if value is None:
        raise RuntimeError(f"notification intent is missing {name}")
    return value


def _text_optional(image: dict[str, Any], name: str) -> str | None:
    value = image.get(name)
    return value.get("S") if isinstance(value, dict) and isinstance(value.get("S"), str) and value["S"] else None


def _number(image: dict[str, Any], name: str) -> int:
    value = image.get(name)
    try:
        return int(value["N"])
    except (KeyError, TypeError, ValueError) as error:
        raise RuntimeError(f"notification intent has invalid {name}") from error


def _s(value: str) -> dict[str, str]:
    return {"S": value}


def _n(value: int) -> dict[str, str]:
    return {"N": str(value)}


def _bool_optional(image: dict[str, Any], name: str, default: bool) -> bool:
    value = image.get(name)
    if isinstance(value, dict) and isinstance(value.get("BOOL"), bool):
        return value["BOOL"]
    return default


def _required_environment(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"missing required environment setting: {name}")
    return value


def _is_conditional_failure(error: Exception) -> bool:
    response = getattr(error, "response", None)
    return isinstance(response, dict) and response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"
