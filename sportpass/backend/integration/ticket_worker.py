"""Issue private PDF tickets with embedded QR credentials after confirmation."""

from __future__ import annotations

import json
import os
import time
import traceback
from typing import Any

# The production bundle uses Serverless v4's built-in Python requirements zip
# mode. The helper is absent in local tests, where dependencies are installed normally.
try:
    import unzip_requirements  # type: ignore[import-not-found,unused-ignore]
except ModuleNotFoundError:
    pass

from backend.integration.notification_intent import (
    EMAIL_STATUS_QUEUED,
    build_notification_intent,
    build_registration_email_status_update,
    format_paise,
    is_confirmation_email,
    ticket_url,
)
from backend.persistence.keys import event_meta_key, issued_ticket_key, order_meta_key, organization_profile_key, registration_meta_key, ticket_meta_key, ticket_lookup_key
from backend.persistence.event_deletion import cancel_job_if_pending, event_deletion_blocks_work
from backend.persistence.public_ticket_access import new_ticket_access_token, ticket_access_expires_at, ticket_access_token_hash
from backend.reference_ids import display_registration_reference
from backend.ticket_pdf import render_ticket_pdf, signed_ticket_token
from backend.secrets import ticket_signing_secret


TICKET_RETENTION_DAYS = 90
SECONDS_PER_DAY = 24 * 60 * 60


def handler(event: dict[str, Any], context: Any) -> dict[str, list[dict[str, str]]]:
    import boto3

    dynamodb = boto3.client("dynamodb")
    s3 = boto3.client("s3")
    failures: list[dict[str, str]] = []
    for record in event.get("Records", []):
        message_id = record.get("messageId", "unknown")
        try:
            _process_record(dynamodb, s3, record)
        except Exception as error:  # pragma: no cover - AWS/runtime boundary
            print(json.dumps({
                "event": "ticket_issue_retry",
                "messageId": message_id,
                "error": {
                    "type": type(error).__name__,
                    "code": _provider_error_code(error),
                    "operation": getattr(error, "operation_name", None),
                    "message": str(error),
                    "response": _sanitize_log_value(getattr(error, "response", None)),
                    "traceback": traceback.format_exc(),
                },
            }, default=str))
            failures.append({"itemIdentifier": message_id})
    return {"batchItemFailures": failures}


def _process_record(dynamodb: Any, s3: Any, record: dict[str, Any]) -> None:
    body = record.get("body")
    if not isinstance(body, str):
        raise ValueError("ticket message body is missing")
    payload = json.loads(body)
    if not isinstance(payload, dict) or set(payload) != {"outbox_id", "org_id", "event_id", "registration_id", "order_id"}:
        raise ValueError("ticket message is invalid")
    table_name = _required_environment("CORE_TABLE_NAME")
    org_id = _identifier(payload["org_id"], "org_id")
    event_id = _identifier(payload["event_id"], "event_id")
    registration_id = _identifier(payload["registration_id"], "registration_id")
    order_id = _identifier(payload["order_id"], "order_id")
    registration = _get(dynamodb, table_name, registration_meta_key(org_id, registration_id))
    order = _get(dynamodb, table_name, order_meta_key(org_id, order_id))
    participant = _get(dynamodb, table_name, registration_meta_key(org_id, registration_id) | {"SK": "PERSON#PRIMARY"})
    event_meta = _get(dynamodb, table_name, event_meta_key(org_id, event_id))
    if event_deletion_blocks_work(dynamodb, table_name, event_id):
        cancel_job_if_pending(dynamodb, table_name, {"PK": {"S": f"ORG#{org_id}#OUTBOX#{payload['outbox_id']}"}, "SK": {"S": "META"}})
        return
    ticket_meta = _get(dynamodb, table_name, ticket_meta_key(org_id, event_id, _text(registration, "ticketId"))) if registration else None
    if registration is None or order is None or participant is None or event_meta is None or ticket_meta is None:
        raise RuntimeError("ticket source records are not available")
    if _text(registration, "status") == "cancelled":
        _mark_job(dynamodb, table_name, org_id, payload["outbox_id"], "cancelled")
        return
    if _text(registration, "status") != "confirmed" or _text(order, "status") != "confirmed":
        raise RuntimeError("ticket source records are not confirmed")

    participant_rows = _participant_rows(dynamodb, table_name, org_id, registration_id, registration)
    organization = _get(dynamodb, table_name, organization_profile_key(org_id))
    compatibility = _json_object(event_meta, "compatibilityJson")
    location = compatibility.get("location") if isinstance(compatibility.get("location"), dict) else {}
    ticket_id_source = _text(registration, "ticketId")
    category_name = _category_name(compatibility, ticket_id_source)
    selections = _json_object(participant, "selectionsJson")
    extras = _selected_extras(compatibility, selections)

    ticket_id = f"ticket-{registration_id}"
    existing = _get(dynamodb, table_name, issued_ticket_key(org_id, registration_id))
    if existing is not None and _text(existing, "status") == "ready":
        return
    version = 1 if existing is None else _number(existing, "version") + 1
    token = signed_ticket_token(
        ticket_id=ticket_id,
        registration_id=registration_id,
        version=version,
        secret=ticket_signing_secret(),
    )
    ticket_access_token = new_ticket_access_token()
    issued_at_epoch = int(time.time())
    ticket_access_expires_at_epoch = ticket_access_expires_at(issued_at_epoch)
    event_end_epoch = _number(event_meta, "endsAtEpoch")
    retention_until_epoch = event_end_epoch + TICKET_RETENTION_DAYS * SECONDS_PER_DAY
    object_key = f"tickets/{org_id}/{event_id}/expires-{retention_until_epoch}/{registration_id}/ticket-v{version}.pdf"
    pdf = render_ticket_pdf(
        event_name=_text(event_meta, "name"),
        event_start=str(_number(event_meta, "startsAtEpoch")),
        event_end=str(_number(event_meta, "endsAtEpoch")) if _number_optional(event_meta, "endsAtEpoch") else None,
        ticket_name=_text(ticket_meta, "name"),
        participant_name=_text(participant, "fullName"),
        order_id=order_id,
        ticket_id=ticket_id,
        qr_token=token,
        event_location=_optional_json_text(location, "name"),
        event_address=_location_address(location),
        event_description=_optional_json_text(compatibility, "description"),
        organizer_name=_optional_text(organization, "name") if organization else None,
        organizer_website=_optional_text(organization, "website") if organization else None,
        organizer_city=_optional_text(organization, "city") if organization else None,
        organizer_state=_optional_text(organization, "state") if organization else None,
        registration_reference=_optional_text(registration, "registrationReference") or display_registration_reference(registration_id),
        category_name=category_name,
        participant_email=_optional_text(participant, "email"),
        participant_phone=_optional_text(participant, "phone"),
        participant_names=[_text(row, "fullName") for row in participant_rows],
        participant_total_paise=_number(order, "participantPayablePaise"),
        currency=_text(order, "currency"),
        payment_status=_text(order, "paymentStatus"),
        registration_status=_text(registration, "status"),
        quantity=_number_optional(registration, "participantCount") or 1,
        extras=extras,
        event_rules=_string_list(compatibility.get("rules")),
    )
    s3.put_object(
        Bucket=_required_environment("TICKETS_BUCKET"),
        Key=object_key,
        Body=pdf,
        ContentType="application/pdf",
        ContentDisposition=f'attachment; filename="sportpass-{_optional_text(registration, "registrationReference") or display_registration_reference(registration_id)}.pdf"',
        ServerSideEncryption="AES256",
    )
    ticket_item = {
        **_key(issued_ticket_key(org_id, registration_id)),
        "entityType": {"S": "ISSUED_TICKET"},
        "schemaVersion": {"N": "1"},
        "ticketId": {"S": ticket_id},
        "registrationId": {"S": registration_id},
        "orgId": {"S": org_id},
        "eventId": {"S": event_id},
        "orderId": {"S": order_id},
        "participantId": {"S": _text(registration, "participantId")},
        "status": {"S": "ready"},
        "version": {"N": str(version)},
        "objectKey": {"S": object_key},
        "retentionUntilEpoch": {"N": str(retention_until_epoch)},
        "ticketAccessTokenHash": {"S": ticket_access_token_hash(ticket_access_token)},
        "ticketAccessTokenExpiresAtEpoch": {"N": str(ticket_access_expires_at_epoch)},
        "issuedAtEpoch": {"N": str(issued_at_epoch)},
        "G1PK": {"S": f"USER#{_text(registration, 'participantId')}"},
        "G1SK": {"S": f"TICKET#{ticket_id}"},
    }
    ticket_lookup_item = {
        **_key(ticket_lookup_key(ticket_id)),
        "entityType": {"S": "TICKET_LOOKUP"},
        "schemaVersion": {"N": "1"},
        "ticketId": {"S": ticket_id},
        "registrationId": {"S": registration_id},
        "orgId": {"S": org_id},
        "eventId": {"S": event_id},
        "createdAtEpoch": {"N": str(int(time.time()))},
    }
    notification_template = "registration.confirmed" if _text(order, "paymentStatus") == "free" else "payment.receipt"
    variables = {
        "event_name": _text(event_meta, "name"),
        "participant_name": _text(participant, "fullName"),
        "order_id": order_id,
        "registration_reference": _optional_text(registration, "registrationReference") or display_registration_reference(registration_id),
        "ticket_url": ticket_url(registration_id, ticket_access_token),
    }
    if notification_template == "payment.receipt":
        variables["amount_display"] = format_paise(_number(order, "participantPayablePaise"))
    notification_put = build_notification_intent(
        org_id=org_id,
        event_id=event_id,
        registration_id=registration_id,
        order_id=order_id,
        outbox_id=f"notification-ticket-{registration_id}",
        recipient_ref=_text(registration, "participantId"),
        email=_text(participant, "email"),
        phone=_optional_text(participant, "phone"),
        template_id=notification_template,
        variables=variables,
        dedupe_key=f"{notification_template}-{registration_id}",
        now_epoch=int(time.time()),
        attachment_bucket=_required_environment("TICKETS_BUCKET"),
        attachment_key=object_key,
        attachment_filename=f"sportpass-{variables['registration_reference']}.pdf",
        attachment_content_type="application/pdf",
    )
    _put_ticket_and_notification(
        dynamodb,
        table_name,
        org_id=org_id,
        registration_id=registration_id,
        outbox_id=payload["outbox_id"],
        ticket_item=ticket_item,
        ticket_lookup_item=ticket_lookup_item,
        notification_put=notification_put,
    )


def _put_ticket_and_notification(
    client: Any,
    table_name: str,
    *,
    org_id: str,
    registration_id: str,
    outbox_id: str,
    ticket_item: dict[str, Any],
    ticket_lookup_item: dict[str, Any],
    notification_put: dict[str, Any],
) -> None:
    notification_item = notification_put["Put"]["Item"]
    notification_channel = _optional_text(notification_item, "notificationChannel")
    notification_template = _optional_text(notification_item, "notificationTemplateId")
    registration_email_status_update = None
    if notification_channel and notification_template and is_confirmation_email(channel=notification_channel, template_id=notification_template):
        registration_email_status_update = build_registration_email_status_update(
            org_id=org_id,
            registration_id=registration_id,
            intent_id=_text(notification_item, "outboxId"),
            status=EMAIL_STATUS_QUEUED,
            now_epoch=_number(notification_item, "createdAtEpoch"),
        )
        registration_email_status_update["Update"]["TableName"] = table_name
    actions: list[dict[str, Any]] = [
        {"Put": {"TableName": table_name, "Item": ticket_item, "ConditionExpression": "attribute_not_exists(PK)"}},
        {"Put": {"TableName": table_name, "Item": ticket_lookup_item, "ConditionExpression": "attribute_not_exists(PK)"}},
        notification_put | {"Put": {**notification_put["Put"], "TableName": table_name}},
    ]
    if registration_email_status_update is not None:
        actions.append(registration_email_status_update)
    actions.append(
        {
            "Update": {
                "TableName": table_name,
                "Key": _key({"PK": f"ORG#{org_id}#OUTBOX#{outbox_id}", "SK": "META"}),
                "UpdateExpression": "SET #status = :completed, completedAtEpoch = :now",
                "ConditionExpression": "#status = :dispatched",
                "ExpressionAttributeNames": {"#status": "status"},
                "ExpressionAttributeValues": {":completed": {"S": "completed"}, ":dispatched": {"S": "dispatched"}, ":now": {"N": str(int(time.time()))}},
            }
        }
    )
    client.transact_write_items(
        TransactItems=actions,
    )


def _mark_job(client: Any, table_name: str, org_id: str, outbox_id: str, status: str) -> None:
    client.update_item(
        TableName=table_name,
        Key=_key({"PK": f"ORG#{org_id}#OUTBOX#{outbox_id}", "SK": "META"}),
        UpdateExpression="SET #status = :status, completedAtEpoch = :now",
        ConditionExpression="#status = :dispatched",
        ExpressionAttributeNames={"#status": "status"},
        ExpressionAttributeValues={":status": {"S": status}, ":dispatched": {"S": "dispatched"}, ":now": {"N": str(int(time.time()))}},
    )


def _get(client: Any, table_name: str, key: dict[str, str]) -> dict[str, Any] | None:
    response = client.get_item(TableName=table_name, Key=_key(key), ConsistentRead=True)
    item = response.get("Item") if isinstance(response, dict) else None
    return item if isinstance(item, dict) else None


def _key(key: dict[str, str]) -> dict[str, dict[str, str]]:
    return {name: {"S": value} for name, value in key.items()}


def _text(item: dict[str, Any] | None, name: str) -> str:
    value = _optional_text(item, name)
    if value is None:
        raise RuntimeError(f"ticket source is missing {name}")
    return value


def _optional_text(item: dict[str, Any] | None, name: str) -> str | None:
    value = item.get(name) if isinstance(item, dict) else None
    return value.get("S") if isinstance(value, dict) and isinstance(value.get("S"), str) and value["S"] else None


def _number(item: dict[str, Any], name: str) -> int:
    value = item.get(name)
    try:
        return int(value["N"])
    except (KeyError, TypeError, ValueError) as error:
        raise RuntimeError(f"ticket source has invalid {name}") from error


def _number_optional(item: dict[str, Any] | None, name: str) -> int | None:
    value = item.get(name) if isinstance(item, dict) else None
    if not isinstance(value, dict) or not isinstance(value.get("N"), str):
        return None
    try:
        return int(value["N"])
    except ValueError:
        return None


def _participant_rows(client: Any, table_name: str, org_id: str, registration_id: str, registration: dict[str, Any]) -> list[dict[str, Any]]:
    participant_count = min(max(_number_optional(registration, "participantCount") or 1, 1), 10)
    rows: list[dict[str, Any]] = []
    registration_key = registration_meta_key(org_id, registration_id)
    for index in range(participant_count):
        suffix = "PRIMARY" if index == 0 else str(index + 1)
        participant = _get(client, table_name, registration_key | {"SK": f"PERSON#{suffix}"})
        if participant is not None:
            rows.append(participant)
    return rows


def _json_object(item: dict[str, Any] | None, name: str) -> dict[str, Any]:
    raw = _optional_text(item, name)
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def _optional_json_text(value: Any, name: str) -> str | None:
    result = value.get(name) if isinstance(value, dict) else None
    return result if isinstance(result, str) and result.strip() else None


def _location_address(location: dict[str, Any]) -> str | None:
    parts = [location.get(name) for name in ("address", "city", "state", "country")]
    clean = [str(part).strip() for part in parts if isinstance(part, str) and part.strip()]
    return ", ".join(clean) or None


def _category_name(compatibility: dict[str, Any], ticket_id: str) -> str | None:
    categories = compatibility.get("categories")
    if not isinstance(categories, list):
        return None
    for category in categories:
        if not isinstance(category, dict):
            continue
        tickets = category.get("tickets") if isinstance(category.get("tickets"), list) else []
        if any(isinstance(ticket, dict) and ticket.get("id") == ticket_id for ticket in tickets):
            return category.get("name") if isinstance(category.get("name"), str) else None
    return None


def _selected_extras(compatibility: dict[str, Any], selections: dict[str, Any]) -> list[tuple[str, str]]:
    config = compatibility.get("addonConfig") if isinstance(compatibility.get("addonConfig"), dict) else {}
    addons = config.get("addons") if isinstance(config.get("addons"), list) else []
    result: list[tuple[str, str]] = []
    for addon in addons:
        if not isinstance(addon, dict) or not isinstance(addon.get("id"), str):
            continue
        selection = selections.get(addon["id"])
        if not isinstance(selection, dict):
            continue
        if "qty" in selection and isinstance(selection.get("qty"), int) and selection["qty"] > 0:
            result.append((str(addon.get("name") or addon["id"]), f"Quantity: {selection['qty']}"))
        elif isinstance(selection.get("selected"), str) and selection["selected"]:
            result.append((str(addon.get("name") or addon["id"]), selection["selected"]))
    return result


def _string_list(value: Any) -> list[str]:
    return [item.strip() for item in value if isinstance(item, str) and item.strip()] if isinstance(value, list) else []


def _provider_error_code(error: BaseException) -> str | None:
    response = getattr(error, "response", None)
    if not isinstance(response, dict):
        return None
    details = response.get("Error")
    if not isinstance(details, dict):
        return None
    code = details.get("Code")
    return code if isinstance(code, str) and code else None


_SENSITIVE_LOG_KEYS = {"authorization", "password", "secret", "token"}


def _sanitize_log_value(value: Any, key: str | None = None) -> Any:
    if key is not None and key.replace("_", "").replace("-", "").lower() in _SENSITIVE_LOG_KEYS:
        return "[REDACTED]"
    if isinstance(value, dict):
        return {str(name): _sanitize_log_value(item, str(name)) for name, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize_log_value(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return repr(value)


def _identifier(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 160 or value.strip() != value:
        raise ValueError(f"{name} is invalid")
    return value


def _required_environment(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"missing required environment setting: {name}")
    return value
