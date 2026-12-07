"""Issue private PDF/QR tickets after a confirmed registration."""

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

from backend.integration.notification_intent import build_notification_intent, format_paise, ticket_url
from backend.persistence.keys import event_meta_key, issued_ticket_key, order_meta_key, registration_meta_key, ticket_meta_key, ticket_lookup_key
from backend.ticket_pdf import render_ticket_pdf, render_ticket_qr_png, signed_ticket_token
from backend.secrets import ticket_signing_secret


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
    ticket_meta = _get(dynamodb, table_name, ticket_meta_key(org_id, event_id, _text(registration, "ticketId"))) if registration else None
    if registration is None or order is None or participant is None or event_meta is None or ticket_meta is None:
        raise RuntimeError("ticket source records are not available")
    if _text(registration, "status") == "cancelled":
        _mark_job(dynamodb, table_name, org_id, payload["outbox_id"], "cancelled")
        return
    if _text(registration, "status") != "confirmed" or _text(order, "status") != "confirmed":
        raise RuntimeError("ticket source records are not confirmed")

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
    object_key = f"tickets/{org_id}/{registration_id}/ticket-v{version}.pdf"
    qr_object_key = f"tickets/{org_id}/{registration_id}/ticket-v{version}.png"
    qr_png = render_ticket_qr_png(token)
    pdf = render_ticket_pdf(
        event_name=_text(event_meta, "name"),
        event_start=str(_number(event_meta, "startsAtEpoch")),
        ticket_name=_text(ticket_meta, "name"),
        participant_name=_text(participant, "fullName"),
        order_id=order_id,
        ticket_id=ticket_id,
        qr_token=token,
    )
    s3.put_object(
        Bucket=_required_environment("TICKETS_BUCKET"),
        Key=object_key,
        Body=pdf,
        ContentType="application/pdf",
        ContentDisposition=f'attachment; filename="sportpass-{registration_id}.pdf"',
        ServerSideEncryption="AES256",
    )
    s3.put_object(
        Bucket=_required_environment("TICKETS_BUCKET"),
        Key=qr_object_key,
        Body=qr_png,
        ContentType="image/png",
        ContentDisposition=f'inline; filename="sportpass-{registration_id}-qr.png"',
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
        "qrObjectKey": {"S": qr_object_key},
        "qrTokenDigest": {"S": _sha256(token)},
        "issuedAtEpoch": {"N": str(int(time.time()))},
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
        "ticket_url": ticket_url(registration_id),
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
    client.transact_write_items(
        TransactItems=[
            {"Put": {"TableName": table_name, "Item": ticket_item, "ConditionExpression": "attribute_not_exists(PK)"}},
            {"Put": {"TableName": table_name, "Item": ticket_lookup_item, "ConditionExpression": "attribute_not_exists(PK)"}},
            notification_put | {"Put": {**notification_put["Put"], "TableName": table_name}},
            {
                "Update": {
                    "TableName": table_name,
                    "Key": _key({"PK": f"ORG#{org_id}#OUTBOX#{outbox_id}", "SK": "META"}),
                    "UpdateExpression": "SET #status = :completed, completedAtEpoch = :now",
                    "ConditionExpression": "#status = :dispatched",
                    "ExpressionAttributeNames": {"#status": "status"},
                    "ExpressionAttributeValues": {":completed": {"S": "completed"}, ":dispatched": {"S": "dispatched"}, ":now": {"N": str(int(time.time()))}},
                }
            },
        ]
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


def _sha256(value: str) -> str:
    import hashlib

    return hashlib.sha256(value.encode("utf-8")).hexdigest()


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
