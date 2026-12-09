"""Consume Payments results and apply registration effects atomically."""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any

from backend.integration.notification_intent import build_notification_intent, format_paise
from backend.integration.ticket_intent import build_ticket_intent
from backend.persistence.keys import (
    event_inventory_key,
    order_meta_key,
    organization_profile_key,
    payment_event_key,
    refund_meta_key,
    registration_meta_key,
    ticket_inventory_key,
)


class PaymentEventReview(Exception):
    """A signed payment result cannot be safely bound to the product order."""


def handler(event: dict[str, Any], context: Any) -> dict[str, list[dict[str, str]]]:
    import boto3

    client = boto3.client("dynamodb")
    failures: list[dict[str, str]] = []
    for record in event.get("Records", []):
        message_id = record.get("messageId", "unknown")
        try:
            _process_record(client, record)
            message = _message(record)
            print(json.dumps({
                "event": "payment_result_consumed",
                "messageId": message_id,
                "eventId": message.get("event_id"),
                "eventType": message.get("event_type"),
                "correlationId": message.get("product_order_id"),
                "paymentId": message.get("payment_id"),
            }))
        except PaymentEventReview as error:
            _record_review(client, record, str(error))
            print(json.dumps({"event": "payment_event_review", "messageId": message_id}))
        except (ValueError, KeyError) as error:
            _record_review(client, record, type(error).__name__)
            print(json.dumps({
                "event": "payment_event_rejected",
                "messageId": message_id,
                "errorType": type(error).__name__,
            }))
        except Exception as error:  # pragma: no cover - AWS/runtime boundary
            print(json.dumps({
                "event": "payment_event_retry",
                "messageId": message_id,
                "errorType": type(error).__name__,
                **_aws_error_details(error),
            }))
            failures.append({"itemIdentifier": message_id})
    return {"batchItemFailures": failures}


def _process_record(client: Any, record: dict[str, Any]) -> None:
    message = _message(record)
    tenant_id = _text(message, "tenant_id")
    event_id = _text(message, "event_id")
    table_name = _required_environment("CORE_TABLE_NAME")
    if _get(client, table_name, payment_event_key(tenant_id, event_id)) is not None:
        return
    product_id = _text(message, "product_id")
    if product_id == "sportpass-merchandise":
        _process_merchandise_record(client, table_name, message)
        return
    if product_id != "sportpass":
        raise PaymentEventReview("payment event product is not authorized")
    order_id = _text(message, "product_order_id")
    order = _get(client, table_name, order_meta_key(tenant_id, order_id))
    if order is None:
        raise RuntimeError("payment event order is not available yet")
    event_type = _text(message, "event_type")
    payment_id = _text(message, "payment_id")
    if _optional_text(order, "paymentId") not in (None, payment_id):
        raise PaymentEventReview("payment event does not match the order payment")

    if event_type == "PaymentSessionReady":
        _apply_session(client, table_name, message, order)
    elif event_type == "PaymentSessionFailed":
        _apply_session_failed(client, table_name, message, order)
    elif event_type == "PaymentFailed":
        _apply_payment_failed(client, table_name, message, order)
    elif event_type == "PaymentCaptured":
        _apply_capture(client, table_name, message, order)
    elif event_type == "PaymentCaptureNeedsReview":
        _apply_capture_review(client, table_name, message, order)
    elif event_type in {"RefundConfirmed", "RefundFailed", "RefundNeedsReview"}:
        _apply_refund(client, table_name, message, order)
    else:
        raise PaymentEventReview("payment event type is unsupported")


def _process_merchandise_record(client: Any, table_name: str, message: dict[str, Any]) -> None:
    order_key = {"PK": f"MERCH#ORDER#{_text(message, 'product_order_id')}", "SK": "META"}
    order = _get(client, table_name, order_key)
    if order is None:
        raise RuntimeError("merchandise payment event order is not available yet")
    payment_id = _text(message, "payment_id")
    if _optional_text(order, "paymentId") not in (None, payment_id):
        raise PaymentEventReview("payment event does not match the merchandise order payment")
    event_type = _text(message, "event_type")
    if event_type == "PaymentSessionReady":
        _apply_merchandise_session(client, table_name, message, order)
    elif event_type == "PaymentCaptured":
        _apply_merchandise_capture(client, table_name, message, order)
    elif event_type == "PaymentCaptureNeedsReview":
        _apply_merchandise_review(client, table_name, message, order)
    else:
        raise PaymentEventReview("merchandise payment event type is unsupported")


def _apply_merchandise_session(client: Any, table_name: str, message: dict[str, Any], order: dict[str, Any]) -> None:
    if _optional_text(order, "paymentStatus") == "captured":
        _record_receipt(client, table_name, {"body": json.dumps(message)}, "duplicate")
        return
    if _optional_text(order, "status") in {"cancelled", "rejected", "fulfilled"}:
        raise PaymentEventReview("merchandise checkout session arrived after order closure")
    extra = {
        "providerOrderId": _text(message, "provider_order_id"),
        "checkoutToken": _text(message, "checkout_token"),
        "paymentProviderEnvironment": _text(message, "provider_environment"),
    }
    checkout_url = _optional_text(message, "checkout_url")
    if checkout_url is not None:
        extra["checkoutUrl"] = checkout_url
    _transact(
        client,
        [
            _merchandise_update(table_name, order, message, status="awaiting_payment", payment_status="pending", extra=extra),
            _receipt_put(table_name, message, "processed"),
        ],
    )


def _apply_merchandise_capture(client: Any, table_name: str, message: dict[str, Any], order: dict[str, Any]) -> None:
    amount = _number(message, "amount_paise")
    snapshot = _merchandise_snapshot(order)
    if amount != snapshot.get("total_paise") or _text(message, "currency") != "INR":
        raise PaymentEventReview("captured merchandise amount does not match the order")
    if _optional_text(order, "paymentStatus") == "captured":
        _record_receipt(client, table_name, {"body": json.dumps(message)}, "duplicate")
        return
    if _optional_text(order, "status") not in {"awaiting_payment", "payment_pending"}:
        raise PaymentEventReview("merchandise order is not awaiting payment")
    _transact(
        client,
        [
            _merchandise_update(
                table_name,
                order,
                message,
                status="confirmed",
                payment_status="captured",
                extra={
                    "providerOrderId": _text(message, "provider_order_id"),
                    "providerPaymentId": _text(message, "provider_payment_id"),
                    "capturedPaise": amount,
                },
            ),
            _receipt_put(table_name, message, "processed"),
        ],
    )


def _apply_merchandise_review(client: Any, table_name: str, message: dict[str, Any], order: dict[str, Any]) -> None:
    if _optional_text(order, "paymentStatus") == "captured":
        _record_receipt(client, table_name, {"body": json.dumps(message)}, "duplicate")
        return
    if _optional_text(order, "status") in {"cancelled", "rejected", "fulfilled"}:
        raise PaymentEventReview("merchandise review arrived after order closure")
    _transact(
        client,
        [
            _merchandise_update(
                table_name,
                order,
                message,
                status="payment_review",
                payment_status="needs_review",
                extra={"providerPaymentId": _text(message, "provider_payment_id")},
            ),
            _receipt_put(table_name, message, "needs_review"),
        ],
    )


def _merchandise_update(
    table_name: str,
    order: dict[str, Any],
    message: dict[str, Any],
    *,
    status: str,
    payment_status: str,
    extra: dict[str, str | int],
) -> dict[str, Any]:
    names = {"#status": "status", "#paymentStatus": "paymentStatus"}
    values: dict[str, Any] = {
        ":status": {"S": status},
        ":paymentStatus": {"S": payment_status},
        ":paymentId": {"S": _text(message, "payment_id")},
        ":now": {"N": str(int(time.time()))},
        ":samePayment": {"S": _text(message, "payment_id")},
    }
    assignments = ["#status = :status", "#paymentStatus = :paymentStatus", "paymentId = :paymentId", "updatedAtEpoch = :now"]
    for key, value in extra.items():
        names[f"#{key}"] = key
        value_key = f":{key}"
        values[value_key] = {"N": str(value)} if key.endswith("Paise") else {"S": value}
        assignments.append(f"#{key} = {value_key}")
    condition = "attribute_not_exists(paymentId) OR paymentId = :samePayment"
    if status == "confirmed":
        condition += " AND #status IN (:awaiting, :pending)"
        values[":awaiting"] = {"S": "awaiting_payment"}
        values[":pending"] = {"S": "payment_pending"}
    return {
        "Update": {
            "TableName": table_name,
            "Key": order["PK"],
            "UpdateExpression": "SET " + ", ".join(assignments),
            "ConditionExpression": condition,
            "ExpressionAttributeNames": names,
            "ExpressionAttributeValues": values,
        }
    }


def _merchandise_snapshot(order: dict[str, Any]) -> dict[str, Any]:
    raw = order.get("snapshotJson")
    raw = raw.get("S") if isinstance(raw, dict) else None
    if not isinstance(raw, str):
        raise PaymentEventReview("merchandise order snapshot is missing")
    try:
        snapshot = json.loads(raw)
    except json.JSONDecodeError as error:
        raise PaymentEventReview("merchandise order snapshot is invalid") from error
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("total_paise"), int):
        raise PaymentEventReview("merchandise order total is invalid")
    return snapshot


def _apply_session(client: Any, table_name: str, message: dict[str, Any], order: dict[str, Any]) -> None:
    order_attempt = _optional_text(order, "paymentSessionAttemptId")
    message_attempt = _optional_text(message, "attempt_id")
    if (
        _optional_text(order, "paymentStatus") == "captured"
        or _optional_text(order, "checkoutToken")
        or _optional_text(order, "paymentSessionStatus") == "ready"
        or (order_attempt is not None and message_attempt is not None and order_attempt != message_attempt)
    ):
        _record_receipt(client, table_name, message, "duplicate")
        return
    if _optional_text(order, "status") != "awaiting_payment" or _optional_text(order, "paymentStatus") != "pending":
        raise PaymentEventReview("checkout session arrived after order closure")
    extra = {
        "providerOrderId": _text(message, "provider_order_id"),
        "checkoutToken": _text(message, "checkout_token"),
        "paymentSessionStatus": "ready",
    }
    checkout_url = _optional_text(message, "checkout_url")
    if checkout_url is not None:
        extra["checkoutUrl"] = checkout_url
    extra["paymentProviderEnvironment"] = _text(message, "provider_environment")
    occurred_at = message.get("occurred_at_epoch")
    if type(occurred_at) is int and occurred_at >= 0:
        extra["paymentSessionUpdatedAtEpoch"] = occurred_at
    _transact(
        client,
        [
            _update_order(
                table_name,
                order,
                message,
                status="awaiting_payment",
                payment_status="pending",
                extra=extra,
                remove=(
                    "paymentSessionFailureCode",
                    "paymentSessionFailedAtEpoch",
                ),
            ),
            _receipt_put(table_name, message, "processed"),
        ],
    )


def _apply_payment_failed(client: Any, table_name: str, message: dict[str, Any], order: dict[str, Any]) -> None:
    """Persist a provider-confirmed failed attempt without releasing the seat."""

    if _optional_text(order, "paymentStatus") == "captured":
        _record_receipt(client, table_name, message, "duplicate")
        return
    if _optional_text(order, "status") != "awaiting_payment":
        raise PaymentEventReview("payment failure arrived after order closure")
    existing_provider_order = _optional_text(order, "providerOrderId")
    if existing_provider_order is not None and existing_provider_order != _optional_text(message, "provider_order_id"):
        raise PaymentEventReview("payment failure does not match the provider order")
    extra: dict[str, str | int] = {
        "providerOrderId": _text(message, "provider_order_id"),
        "paymentAttemptStatus": "failed",
        "paymentAttemptFailureCode": _text(message, "failure_code"),
    }
    failure_at = message.get("failure_at_epoch")
    if type(failure_at) is int and failure_at >= 0:
        extra["paymentAttemptFailedAtEpoch"] = failure_at
    provider_payment_id = _optional_text(message, "provider_payment_id")
    if provider_payment_id is not None:
        extra["paymentAttemptProviderPaymentId"] = provider_payment_id
    _transact(
        client,
        [
            _update_order(
                table_name,
                order,
                message,
                status="awaiting_payment",
                payment_status="pending",
                extra=extra,
            ),
            _receipt_put(table_name, message, "processed"),
        ],
    )


def _apply_session_failed(client: Any, table_name: str, message: dict[str, Any], order: dict[str, Any]) -> None:
    attempt_id = _optional_text(order, "paymentSessionAttemptId")
    if (
        _optional_text(order, "paymentStatus") == "captured"
        or _optional_text(order, "checkoutToken")
        or _optional_text(order, "paymentSessionStatus") == "ready"
        or (attempt_id is not None and attempt_id != _optional_text(message, "attempt_id"))
    ):
        _record_receipt(client, table_name, message, "duplicate")
        return
    if _optional_text(order, "status") != "awaiting_payment" or _optional_text(order, "paymentStatus") != "pending":
        raise PaymentEventReview("checkout failure arrived after order closure")
    extra: dict[str, str | int] = {
        "paymentSessionStatus": "failed",
        "paymentSessionFailureCode": _text(message, "failure_code"),
    }
    failure_at = message.get("failure_at_epoch")
    if type(failure_at) is int and failure_at >= 0:
        extra["paymentSessionFailedAtEpoch"] = failure_at
    occurred_at = message.get("occurred_at_epoch")
    if type(occurred_at) is int and occurred_at >= 0:
        extra["paymentSessionUpdatedAtEpoch"] = occurred_at
    _transact(
        client,
        [
            _update_order(
                table_name,
                order,
                message,
                status="awaiting_payment",
                payment_status="pending",
                extra=extra,
            ),
            _receipt_put(table_name, message, "processed"),
        ],
    )


def _apply_capture(client: Any, table_name: str, message: dict[str, Any], order: dict[str, Any]) -> None:
    amount = _number(message, "amount_paise")
    if amount != _number(order, "participantPayablePaise") or _text(message, "currency") != _text(order, "currency"):
        raise PaymentEventReview("captured amount does not match the order")
    if _optional_text(order, "paymentStatus") == "captured":
        _record_receipt(client, table_name, message, "duplicate")
        return
    if _optional_text(order, "status") not in {"awaiting_payment", "payment_pending", "payment_review"}:
        raise PaymentEventReview("order is not awaiting payment")
    org_id = _text(order, "orgId")
    event_id = _text(order, "eventId")
    ticket_id = _text(order, "ticketId")
    registration_id = _text(order, "registrationId")
    registration_ids = _json_string_list(order, "registrationIdsJson") or [registration_id]
    if len(registration_ids) > 1:
        _apply_batch_capture(
            client,
            table_name=table_name,
            message=message,
            order=order,
            org_id=org_id,
            event_id=event_id,
            registration_ids=registration_ids,
            amount=amount,
        )
        return
    event_inventory = _get(client, table_name, event_inventory_key(org_id, event_id))
    ticket_inventory = _get(client, table_name, ticket_inventory_key(org_id, event_id, ticket_id))
    registration = _get(client, table_name, registration_meta_key(org_id, registration_id))
    if event_inventory is None or ticket_inventory is None or registration is None:
        raise RuntimeError("payment event product records are not available yet")
    ticket_put = build_ticket_intent(
        registration_reference=_optional_text(registration, "registrationReference"),
        org_id=org_id,
        event_id=event_id,
        registration_id=registration_id,
        order_id=_text(message, "product_order_id"),
        outbox_id=f"ticket-{registration_id}",
        now_epoch=int(time.time()),
    )
    # Ticket intents are built by a shared helper so local transaction tests
    # can use a symbolic table name. Bind that placeholder to the deployed
    # Core table before the capture transaction reaches DynamoDB.
    ticket_put["Put"]["TableName"] = table_name
    _transact(
        client,
        [
            _update_order(
                table_name,
                order,
                message,
                status="confirmed",
                payment_status="captured",
                extra={
                    "providerOrderId": _text(message, "provider_order_id"),
                    "providerPaymentId": _text(message, "provider_payment_id"),
                    "capturedPaise": amount,
                },
                remove=(
                    "paymentAttemptStatus",
                    "paymentAttemptFailureCode",
                    "paymentAttemptFailedAtEpoch",
                    "paymentAttemptProviderPaymentId",
                ),
            ),
            {
                "Update": {
                    "TableName": table_name,
                    "Key": registration_meta_key(org_id, registration_id),
                    "UpdateExpression": (
                        "SET #status = :confirmed, paymentStatus = :captured, "
                        "#version = #version + :one"
                    ),
                    "ConditionExpression": "#version = :version AND #status = :pending",
                    "ExpressionAttributeNames": {"#status": "status", "#version": "version"},
                    "ExpressionAttributeValues": {
                        ":confirmed": {"S": "confirmed"},
                        ":captured": {"S": "captured"},
                        ":version": {"N": str(_number(registration, "version"))},
                        ":pending": {"S": "pending_payment"},
                        ":one": {"N": "1"},
                    },
                }
            },
            _inventory_update(table_name, event_inventory_key(org_id, event_id), event_inventory),
            _inventory_update(table_name, ticket_inventory_key(org_id, event_id, ticket_id), ticket_inventory),
            ticket_put,
            _receipt_put(table_name, message, "processed"),
        ],
    )


def _apply_batch_capture(
    client: Any,
    *,
    table_name: str,
    message: dict[str, Any],
    order: dict[str, Any],
    org_id: str,
    event_id: str,
    registration_ids: list[str],
    amount: int,
) -> None:
    ticket_quantities = _json_string_int_map(order, "ticketQuantitiesJson")
    event_inventory = _get(client, table_name, event_inventory_key(org_id, event_id))
    if event_inventory is None:
        raise RuntimeError("payment event product records are not available yet")
    registrations: list[dict[str, Any]] = []
    ticket_inventories: dict[str, dict[str, Any]] = {}
    computed_ticket_quantities: dict[str, int] = {}
    for registration_id in registration_ids:
        registration = _get(client, table_name, registration_meta_key(org_id, registration_id))
        if registration is None:
            raise RuntimeError("payment event registration records are not available yet")
        registrations.append(registration)
        child_ticket_id = _text(registration, "ticketId")
        if child_ticket_id not in ticket_inventories:
            inventory = _get(client, table_name, ticket_inventory_key(org_id, event_id, child_ticket_id))
            if inventory is None:
                raise RuntimeError("payment event ticket inventory is not available yet")
            ticket_inventories[child_ticket_id] = inventory
        computed_ticket_quantities[child_ticket_id] = computed_ticket_quantities.get(child_ticket_id, 0) + 1
    if ticket_quantities and ticket_quantities != computed_ticket_quantities:
        raise PaymentEventReview("batch ticket quantities do not match registrations")
    ticket_quantities = computed_ticket_quantities
    participant_count = _number(order, "participantCount")
    actions: list[dict[str, Any]] = [
        _update_order(
            table_name,
            order,
            message,
            status="confirmed",
            payment_status="captured",
            extra={
                "providerOrderId": _text(message, "provider_order_id"),
                "providerPaymentId": _text(message, "provider_payment_id"),
                "capturedPaise": amount,
            },
            remove=(
                "paymentAttemptStatus",
                "paymentAttemptFailureCode",
                "paymentAttemptFailedAtEpoch",
                "paymentAttemptProviderPaymentId",
            ),
        ),
    ]
    for registration in registrations:
        actions.append({
            "Update": {
                "TableName": table_name,
                "Key": registration_meta_key(org_id, _text(registration, "registrationId")),
                "UpdateExpression": "SET #status = :confirmed, paymentStatus = :captured, #version = #version + :one",
                "ConditionExpression": "#version = :version AND #status = :pending",
                "ExpressionAttributeNames": {"#status": "status", "#version": "version"},
                "ExpressionAttributeValues": {
                    ":confirmed": {"S": "confirmed"},
                    ":captured": {"S": "captured"},
                    ":version": {"N": str(_number(registration, "version"))},
                    ":pending": {"S": "pending_payment"},
                    ":one": {"N": "1"},
                },
            }
        })
    actions.append(_inventory_update(table_name, event_inventory_key(org_id, event_id), event_inventory, quantity=participant_count))
    for child_ticket_id, inventory in ticket_inventories.items():
        quantity = ticket_quantities.get(child_ticket_id, 1)
        actions.append(_inventory_update(table_name, ticket_inventory_key(org_id, event_id, child_ticket_id), inventory, quantity=quantity))
    for registration in registrations:
        registration_id = _text(registration, "registrationId")
        ticket_put = build_ticket_intent(
            registration_reference=_optional_text(registration, "registrationReference"),
            org_id=org_id,
            event_id=event_id,
            registration_id=registration_id,
            order_id=_text(message, "product_order_id"),
            outbox_id=f"ticket-{registration_id}",
            now_epoch=int(time.time()),
        )
        ticket_put["Put"]["TableName"] = table_name
        actions.append(ticket_put)
    actions.append(_receipt_put(table_name, message, "processed"))
    _transact(client, actions)


def _apply_capture_review(client: Any, table_name: str, message: dict[str, Any], order: dict[str, Any]) -> None:
    if _optional_text(order, "paymentStatus") == "captured":
        _record_receipt(client, table_name, message, "duplicate")
        return
    if _optional_text(order, "status") == "cancelled":
        raise PaymentEventReview("payment review arrived after cancellation")
    _transact(
        client,
        [
            _update_order(
                table_name,
                order,
                message,
                status="payment_review",
                payment_status="needs_review",
                extra={"providerPaymentId": _text(message, "provider_payment_id")},
            ),
            _receipt_put(table_name, message, "needs_review"),
        ],
    )


def _apply_refund(client: Any, table_name: str, message: dict[str, Any], order: dict[str, Any]) -> None:
    event_type = _text(message, "event_type")
    status = {
        "RefundConfirmed": "confirmed",
        "RefundFailed": "failed",
        "RefundNeedsReview": "needs_review",
    }[event_type]
    refund_id = _text(message, "refund_id")
    amount = _number(message, "amount_paise")
    org_id = _text(order, "orgId")
    order_id = _text(message, "product_order_id")
    refund = _get(client, table_name, refund_meta_key(org_id, order_id, refund_id))
    if refund is None:
        raise PaymentEventReview("payment refund does not have a local reservation")
    expected_amount = _number(refund, "approvedAmountPaise" if "approvedAmountPaise" in refund else "amountPaise")
    if amount != expected_amount or _text(message, "currency") != _text(refund, "currency"):
        raise PaymentEventReview("refund amount does not match the local reservation")
    registration_id = _text(refund, "registrationId")
    registration = _get(client, table_name, registration_meta_key(org_id, registration_id))
    participant = _get(client, table_name, registration_meta_key(org_id, registration_id) | {"SK": "PERSON#PRIMARY"})
    if registration is None or participant is None:
        raise RuntimeError("refund notification participant is not available yet")
    current_refund_status = _optional_text(refund, "status")
    if current_refund_status in {"confirmed", "failed"}:
        if current_refund_status == status:
            _record_receipt(client, table_name, message, "duplicate")
            return
        raise PaymentEventReview("refund result would regress a terminal state")
    money_transition = "confirm" if status == "confirmed" else "release" if status == "failed" else None
    notification_template = "refund.confirmed" if status == "confirmed" else "refund.failed"
    notification_variables = {
        "registration_reference": _optional_text(registration, "registrationReference") or registration_id,
        "event_name": _text(order, "eventName"),
        "participant_name": _text(participant, "fullName"),
        "order_id": order_id,
        "refund_amount_display": format_paise(amount),
    }
    if notification_template == "refund.failed":
        notification_variables["refund_status"] = status
    notification_put = build_notification_intent(
        org_id=org_id,
        event_id=_text(order, "eventId"),
        registration_id=registration_id,
        order_id=order_id,
        outbox_id=f"refund-notification-{refund_id}-{status}",
        recipient_ref=_text(registration, "participantId"),
        email=_text(participant, "email"),
        phone=_optional_text(participant, "phone"),
        template_id=notification_template,
        variables=notification_variables,
        dedupe_key=f"refund-{refund_id}-{status}",
        now_epoch=int(time.time()),
    )
    organizer_notification_put = None
    organization = _get(client, table_name, organization_profile_key(org_id))
    organizer_email = _optional_text(organization or {}, "email")
    if organizer_email:
        organizer_status = "CONFIRMED" if status == "confirmed" else status.upper()
        organizer_notification_put = build_notification_intent(
            org_id=org_id,
            event_id=_text(order, "eventId"),
            registration_id=registration_id,
            order_id=order_id,
            outbox_id=f"refund-organizer-notification-{refund_id}-{status}",
            recipient_ref=org_id,
            email=organizer_email,
            phone=_optional_text(organization or {}, "phone"),
            template_id="organizer.refund.confirmed" if status == "confirmed" else "organizer.refund.failed",
            variables={
                "registration_reference": _optional_text(registration, "registrationReference") or registration_id,
                "event_name": _text(order, "eventName"),
                "organizer_name": _optional_text(organization or {}, "responsiblePerson")
                or _optional_text(organization or {}, "name")
                or "Organizer",
                "participant_name": _text(participant, "fullName"),
                "order_id": order_id,
                "refund_amount_display": format_paise(amount),
                **({"refund_status": organizer_status} if status != "confirmed" else {}),
            },
            dedupe_key=f"refund-organizer-{refund_id}-{status}",
            now_epoch=int(time.time()),
        )
    actions: list[dict[str, Any]] = [
        _update_order(
            table_name,
            order,
            message,
            status=_optional_text(order, "status") or "awaiting_payment",
            payment_status=_optional_text(order, "paymentStatus") or "pending",
            extra={
                "refundStatus": status,
                "refundId": refund_id,
                "refundAmountPaise": amount,
            },
            allow_captured=True,
            money_transition=money_transition,
        ),
        {
            "Update": {
                "TableName": table_name,
                "Key": refund_meta_key(org_id, order_id, refund_id),
                "UpdateExpression": (
                    "SET #status = :status, providerRefundId = :providerRefundId, "
                    "providerRefundStatus = :providerStatus, updatedAtEpoch = :now"
                ),
                "ConditionExpression": "#status IN (:requested, :pending, :approved, :needsReview)",
                "ExpressionAttributeNames": {"#status": "status"},
                "ExpressionAttributeValues": {
                    ":status": {"S": status},
                    ":providerRefundId": {"S": _optional_text(message, "provider_refund_id") or ""},
                    ":providerStatus": {"S": status.upper()},
                    ":now": {"N": str(int(time.time()))},
                    ":requested": {"S": "requested"},
                    ":pending": {"S": "pending"},
                    ":approved": {"S": "approved"},
                    ":needsReview": {"S": "needs_review"},
                },
            }
        },
        notification_put,
    ]
    if organizer_notification_put is not None:
        actions.append(organizer_notification_put)
    for action in actions:
        if "Put" in action and action["Put"]["TableName"] == "__CORE_TABLE_NAME__":
            action["Put"]["TableName"] = table_name
    _transact(
        client,
        actions + [_receipt_put(table_name, message, "processed")],
    )


def _update_order(
    table_name: str,
    order: dict[str, Any],
    message: dict[str, Any],
    *,
    status: str,
    payment_status: str,
    extra: dict[str, str | int],
    allow_captured: bool = False,
    money_transition: str | None = None,
    remove: tuple[str, ...] = (),
) -> dict[str, Any]:
    names = {"#status": "status", "#paymentStatus": "paymentStatus", "#version": "version"}
    values = {
        ":status": {"S": status},
        ":paymentStatus": {"S": payment_status},
        ":version": {"N": str(_number(order, "version"))},
        ":one": {"N": "1"},
        ":paymentId": {"S": _text(message, "payment_id")},
    }
    assignments = [
        "#status = :status",
        "#paymentStatus = :paymentStatus",
        "paymentId = :paymentId",
        "#version = #version + :one",
    ]
    for key, value in extra.items():
        names[f"#{key}"] = key
        value_key = f":{key}"
        values[value_key] = {"N": str(value)} if type(value) is int else {"S": value}
        assignments.append(f"#{key} = {value_key}")
    if money_transition in {"confirm", "release"}:
        names["#refundReserved"] = "refundReservedPaise"
        values[":refundAmount"] = {"N": str(_number(message, "amount_paise"))}
        assignments.append("#refundReserved = #refundReserved - :refundAmount")
        if money_transition == "confirm":
            names["#refunded"] = "refundedPaise"
            assignments.append("#refunded = #refunded + :refundAmount")
    condition = (
        "#version = :version"
        if allow_captured
        else "#version = :version AND #paymentStatus <> :captured"
    )
    if money_transition in {"confirm", "release"}:
        condition += " AND #refundReserved >= :refundAmount"
    update_expression = "SET " + ", ".join(assignments)
    if remove:
        update_expression += " REMOVE " + ", ".join(remove)
    return {
        "Update": {
            "TableName": table_name,
            "Key": {"PK": order["PK"], "SK": order["SK"]},
            "UpdateExpression": update_expression,
            "ConditionExpression": condition,
            "ExpressionAttributeNames": names,
            "ExpressionAttributeValues": (
                values if allow_captured else {**values, ":captured": {"S": "captured"}}
            ),
        }
    }


def _inventory_update(table_name: str, key: dict[str, str], item: dict[str, Any], quantity: int = 1) -> dict[str, Any]:
    return {
        "Update": {
            "TableName": table_name,
            "Key": key,
            "UpdateExpression": "SET #held = #held - :quantity, #confirmed = #confirmed + :quantity, #version = #version + :one",
            "ConditionExpression": "#version = :version AND #held >= :quantity",
            "ExpressionAttributeNames": {"#held": "held", "#confirmed": "confirmed", "#version": "version"},
            "ExpressionAttributeValues": {
                ":one": {"N": "1"},
                ":quantity": {"N": str(quantity)},
                ":version": {"N": str(_number(item, "version"))},
            },
        }
    }


def _json_string_list(item: dict[str, Any], name: str) -> list[str] | None:
    raw = _optional_text(item, name)
    if raw is None:
        return None
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as error:
        raise PaymentEventReview("batch order metadata is invalid") from error
    if not isinstance(value, list) or not all(isinstance(entry, str) and entry for entry in value):
        raise PaymentEventReview("batch order metadata is invalid")
    return value


def _json_string_int_map(item: dict[str, Any], name: str) -> dict[str, int]:
    raw = _optional_text(item, name)
    if raw is None:
        return {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as error:
        raise PaymentEventReview("batch order metadata is invalid") from error
    if not isinstance(value, dict) or any(not isinstance(key, str) or not isinstance(number, int) or number < 1 for key, number in value.items()):
        raise PaymentEventReview("batch order metadata is invalid")
    return value


def _receipt_put(table_name: str, message: dict[str, Any], status: str) -> dict[str, Any]:
    return {
        "Put": {
            "TableName": table_name,
            "Item": {
                **_attribute_key(payment_event_key(_text(message, "tenant_id"), _text(message, "event_id"))),
                "entityType": {"S": "PAYMENT_EVENT_RECEIPT"},
                "schemaVersion": {"N": "1"},
                "eventId": {"S": _text(message, "event_id")},
                "eventType": {"S": _text(message, "event_type")},
                "paymentId": {"S": _text(message, "payment_id")},
                "status": {"S": status},
                "createdAtEpoch": {"N": str(int(time.time()))},
            },
            "ConditionExpression": "attribute_not_exists(PK)",
        }
    }


def _record_receipt(client: Any, table_name: str, record: dict[str, Any], status: str) -> None:
    # Product handlers also call this after parsing the message so delayed
    # duplicate events can be acknowledged without rebuilding an SQS record.
    message = _message(record) if isinstance(record.get("body"), str) else record
    _transact(client, [_receipt_put(table_name, message, status)])


def _record_review(client: Any, record: dict[str, Any], reason: str) -> None:
    try:
        message = _message(record)
        _transact(client, [_receipt_put(_required_environment("CORE_TABLE_NAME"), message, "needs_review")])
    except Exception:
        pass


def _aws_error_details(error: Exception) -> dict[str, str]:
    """Return bounded AWS diagnostics without logging payment payloads."""

    response = getattr(error, "response", None)
    if not isinstance(response, dict):
        return {}
    error_info = response.get("Error")
    metadata = response.get("ResponseMetadata")
    if not isinstance(error_info, dict):
        error_info = {}
    if not isinstance(metadata, dict):
        metadata = {}
    details: dict[str, str] = {}
    code = _safe_log_value(error_info.get("Code"))
    message = _safe_log_message(error_info.get("Message"))
    operation = _safe_log_value(
        error_info.get("Operation")
        or response.get("Operation")
        or getattr(error, "operation_name", None)
    )
    request_id = _safe_log_value(metadata.get("RequestId"))
    if code:
        details["awsErrorCode"] = code
    if message:
        details["awsErrorMessage"] = message
    if operation:
        details["awsOperation"] = operation
    if request_id:
        details["awsRequestId"] = request_id
    return details


def _safe_log_value(value: Any) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    value = value[:128]
    return value if re.fullmatch(r"[A-Za-z0-9._:-]+", value) else None


def _safe_log_message(value: Any) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    value = re.sub(r"\s+", " ", value).strip()[:512]
    return value or None


def _transact(client: Any, actions: list[dict[str, Any]]) -> None:
    # Helpers use canonical string keys; the low-level SDK requires AttributeValues.
    for action in actions:
        operation = next(iter(action.values()))
        if "Key" in operation:
            operation["Key"] = {
                name: {"S": value} if isinstance(value, str) else value
                for name, value in operation["Key"].items()
            }
    client.transact_write_items(TransactItems=actions)


def _message(record: dict[str, Any]) -> dict[str, Any]:
    body = record.get("body")
    if not isinstance(body, str):
        raise ValueError("payment event body is invalid")
    message = json.loads(body)
    if not isinstance(message, dict):
        raise ValueError("payment event body must be an object")
    return message


def _get(client: Any, table_name: str, key: dict[str, str]) -> dict[str, Any] | None:
    return client.get_item(TableName=table_name, Key=_attribute_key(key), ConsistentRead=True).get("Item")


def _text(item: dict[str, Any], name: str) -> str:
    value = _optional_text(item, name)
    if value is None:
        raise PaymentEventReview(f"payment event is missing {name}")
    return value


def _optional_text(item: dict[str, Any], name: str) -> str | None:
    value = item.get(name)
    if isinstance(value, dict):
        value = value.get("S")
    return value if isinstance(value, str) and value else None


def _number(item: dict[str, Any], name: str) -> int:
    value = item.get(name)
    if isinstance(value, dict):
        value = value.get("N")
        try:
            return int(value)
        except (TypeError, ValueError) as error:
            raise PaymentEventReview(f"payment event has invalid {name}") from error
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise PaymentEventReview(f"payment event has invalid {name}")
    return value


def _attribute_key(key: dict[str, str]) -> dict[str, dict[str, str]]:
    return {name: {"S": value} for name, value in key.items()}


def _required_environment(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"missing required environment setting: {name}")
    return value
