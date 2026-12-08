"""Organizer-scoped event roster read endpoint."""

from __future__ import annotations

import csv
import base64
import hashlib
import io
import json
import os
import time
import uuid
from datetime import date
from datetime import datetime, timezone
from typing import Any

from backend.api.auth import require_organization_membership, resolve_authenticated
from backend.domain.errors import DomainError, RegistrationUnavailable
from backend.domain.pricing import OrderPricingInput, calculate_order_pricing
from backend.persistence.event_service import list_organization_events
from backend.integration.notification_intent import (
    EMAIL_STATUS_QUEUED,
    build_notification_intent,
    build_registration_email_status_update,
    format_paise,
    is_confirmation_email,
    ticket_url,
)
from backend.integration.ticket_intent import build_ticket_intent
from backend.persistence.keys import (
    event_inventory_key,
    event_lookup_key,
    event_meta_key,
    order_meta_key,
    refund_meta_key,
    registration_lookup_key,
    registration_meta_key,
    issued_ticket_key,
    ticket_inventory_key,
    ticket_meta_key,
)
from backend.persistence.organization_service import list_user_organizations
from backend.persistence.registration_roster_service import list_event_registrations
from backend.persistence.registration_service import (
    ParticipantSnapshot,
    create_registration,
)
from backend.persistence.public_ticket_access import new_ticket_access_token, ticket_access_expires_at, ticket_access_token_hash
from backend.reference_ids import display_registration_reference
from backend.persistence.waitlist_service import (
    cancel_waitlist_entry,
    get_waitlist_entry_record,
    list_waitlist,
    promote_waitlist_entry,
    resend_waitlist_entry,
)
from backend.persistence.organizer_registration_service import (
    cancel_registration_as_organizer,
    decide_registration,
    transfer_registration,
)


def _authenticated(event: dict[str, Any]):
    return resolve_authenticated(event)


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    request_id = _request_id(event, context)
    try:
        route = _route(event)
        auth = _authenticated(event)
        import boto3

        dynamodb = boto3.client("dynamodb")
        core_table_name = _required_environment("CORE_TABLE_NAME")
        if route == "POST /organizer/events/{eventId}/registrations/manual":
            result = _create_manual_registration(
                dynamodb,
                event,
                auth=auth,
                core_table_name=core_table_name,
                request_id=request_id,
            )
            return result
        if route == "GET /organizer/registrations":
            event_id = _query_value(event, "event_id")
            if event_id is not None:
                event_id = _bounded_text(event_id, "event_id", 1, 160)
            limit = _limit(event)
            cursor = _query_value(event, "cursor")
            all_items: list[dict[str, Any]] = []
            next_cursor = None
            if event_id is not None:
                lookup = _get(dynamodb, core_table_name, event_lookup_key(event_id))
                organization_id = _optional_text(lookup, "organizationId") if lookup else None
                if not organization_id:
                    raise RegistrationUnavailable("event is not available")
                require_organization_membership(
                    dynamodb,
                    identity_table_name=_required_environment("IDENTITY_TABLE_NAME"),
                    auth=auth,
                    organization_id=organization_id,
                )
                roster = list_event_registrations(
                    dynamodb,
                    core_table_name=core_table_name,
                    organization_id=organization_id,
                    event_id=event_id,
                    limit=limit,
                    cursor=cursor,
                )
                all_items.extend(_compat_roster_items(dynamodb, core_table_name, organization_id, event_id, roster["registrations"]))
                next_cursor = roster.get("nextCursor")
            else:
                organizations = list_user_organizations(
                    dynamodb,
                    identity_table_name=_required_environment("IDENTITY_TABLE_NAME"),
                    user_id=auth.subject,
                )
                for organization in organizations:
                    organization_id = organization.get("organizationId")
                    if organization.get("status") != "active" or not isinstance(organization_id, str):
                        continue
                    for event_item in list_organization_events(dynamodb, core_table_name=core_table_name, organization_id=organization_id):
                        scoped_event_id = event_item.get("eventId")
                        if not isinstance(scoped_event_id, str):
                            continue
                        roster = list_event_registrations(dynamodb, core_table_name=core_table_name, organization_id=organization_id, event_id=scoped_event_id, limit=100, cursor=None)
                        all_items.extend(_compat_roster_items(dynamodb, core_table_name, organization_id, scoped_event_id, roster["registrations"]))
                        if len(all_items) >= 500:
                            break
                    if len(all_items) >= 500:
                        break
                all_items = all_items[:limit]
            items = all_items
            status_filter = _query_value(event, "status") or "all"
            payment_filter = _query_value(event, "payment_status") or "all"
            check_in_filter = _query_value(event, "check_in_status") or "all"
            search = (_query_value(event, "q") or "").lower()
            if status_filter == "pending":
                items = [item for item in items if item["status"] in {"pending_approval", "awaiting_payment", "pending_verification", "AWAITING_SPORTPASS_CREDITS"}]
            elif status_filter != "all":
                items = [item for item in items if item["status"] == status_filter]
            if payment_filter != "all":
                items = [item for item in items if item["paymentStatus"] == payment_filter]
            if check_in_filter != "all":
                items = [item for item in items if item["checkInStatus"] == check_in_filter]
            if search:
                items = [item for item in items if search in " ".join(str(value or "") for value in (item["id"], item["registrationReference"], item["participant"]["name"], item["participant"]["email"], item["participant"]["phone"])).lower()]
            for name, key in (("category_id", "category"), ("ticket_id", "ticket")):
                value = _query_value(event, name)
                if value:
                    items = [item for item in items if item[key].get("id") == value]
            for name, field in (("participant", "name"), ("email", "email"), ("phone", "phone"), ("registration_reference", "registrationReference")):
                value = (_query_value(event, name) or "").lower()
                if value:
                    if field == "registrationReference":
                        items = [item for item in items if any(value in str(item.get(key) or "").lower() for key in (field, "id"))]
                    else:
                        items = [item for item in items if value in str(item["participant"].get(field) or "").lower()]
            return _response(200, {
                "items": items,
                "nextCursor": next_cursor,
                "hasMore": bool(next_cursor),
                "visibility": {
                    "plan": None,
                    "upgradePlan": None,
                    "planLimit": None,
                    "effectiveLimit": None,
                    "totalConfirmedQuantity": sum(1 for row in items if row["status"] in {"confirmed", "checked_in"}),
                    "visibleConfirmedQuantity": sum(1 for row in items if row["status"] in {"confirmed", "checked_in"}),
                    "lockedConfirmedQuantity": 0,
                    "lockedConfirmedRecords": 0,
                    "visibleConfirmedRecords": sum(1 for row in items if row["status"] in {"confirmed", "checked_in"}),
                    "visibleCheckedInQuantity": sum(1 for row in items if row["checkInStatus"] == "checked_in"),
                    "visibleCheckedInRecords": sum(1 for row in items if row["checkInStatus"] == "checked_in"),
                    "visibleApprovedAmountPaise": sum(row["amountPaise"] for row in items if row["paymentStatus"] in {"free", "captured"}),
                    "graceActive": False,
                    "graceEndsAt": None,
                    "lockedSummary": None,
                    "isLocked": False,
                },
            }, request_id)

        if route == "GET /organizer/registrations/{registrationId}/refund":
            registration_id = _path_value(event, "registrationId")
            lookup = _get(dynamodb, core_table_name, registration_lookup_key(registration_id))
            organization_id = _optional_text(lookup, "orgId") if lookup else None
            order_id = _optional_text(lookup, "orderId") if lookup else None
            if not organization_id or not order_id:
                raise RegistrationUnavailable("registration is not available")
            require_organization_membership(
                dynamodb,
                identity_table_name=_required_environment("IDENTITY_TABLE_NAME"),
                auth=auth,
                organization_id=organization_id,
            )
            order = _get(dynamodb, core_table_name, order_meta_key(organization_id, order_id))
            refund_id = _optional_text(order, "refundId") if order else None
            refund = _get(dynamodb, core_table_name, refund_meta_key(organization_id, order_id, refund_id)) if refund_id else None
            return _response(200, {"refund": _registration_refund_view(refund) if refund else None}, request_id)

        if route in {
            "GET /organizer/payments/overview",
            "GET /organizer/payments",
            "GET /organizer/payments/export",
            "GET /organizer/refunds",
        }:
            auth = _authenticated(event)
            rows = _finance_rows(
                dynamodb,
                core_table_name=_required_environment("CORE_TABLE_NAME"),
                identity_table_name=_required_environment("IDENTITY_TABLE_NAME"),
                user_id=auth.subject,
                environment=_query_value(event, "environment") or "production",
            )
            if route == "GET /organizer/payments/overview":
                event_id = _query_value(event, "event_id")
                return _response(200, _finance_overview(rows, event_id), request_id)
            if route == "GET /organizer/refunds":
                manual_rows = _manual_refund_rows(
                    dynamodb,
                    core_table_name=_required_environment("CORE_TABLE_NAME"),
                    identity_table_name=_required_environment("IDENTITY_TABLE_NAME"),
                    user_id=auth.subject,
                )
                existing_refund_ids = {row.get("refund_id") for row in rows if row.get("refund_id")}
                manual_rows = [row for row in manual_rows if row.get("refund_id") not in existing_refund_ids]
                return _response(200, _refund_response([*rows, *manual_rows], event), request_id)
            filtered = _filter_payment_rows(rows, event)
            if route == "GET /organizer/payments/export":
                return _csv_response(_payment_csv(filtered), "event-payments.csv")
            return _response(200, _payment_response(filtered, event), request_id)

        if route == "POST /organizer/refunds":
            return _create_manual_refund(dynamodb, event, auth, core_table_name, request_id)

        if route in {
            "POST /organizer/events/{eventId}/registrations/{registrationId}/resend-email",
            "POST /organizer/events/{eventId}/registrations/{registrationId}/send-payment-link",
            "POST /whatsapp/registrations/{registrationId}/ticket",
            "POST /whatsapp/registrations/{registrationId}/test-template",
        }:
            result = _notification_action(
                dynamodb,
                event,
                route=route,
                auth=auth,
                core_table_name=core_table_name,
                identity_table_name=_required_environment("IDENTITY_TABLE_NAME"),
            )
            return _response(202, result, request_id)

        if route in {
            "POST /organizer/events/{eventId}/registrations/{registrationId}/approve",
            "POST /organizer/events/{eventId}/registrations/{registrationId}/reject",
            "POST /organizer/events/{eventId}/registrations/{registrationId}/cancel",
            "POST /organizer/events/{eventId}/registrations/{registrationId}/transfer-category",
        }:
            registration_id = _path_value(event, "registrationId")
            event_id = _path_value(event, "eventId")
            lookup = _get(dynamodb, core_table_name, registration_lookup_key(registration_id))
            organization_id = _optional_text(lookup, "orgId") if lookup else None
            if not organization_id or _optional_text(lookup, "eventId") != event_id:
                raise RegistrationUnavailable("registration is not available")
            require_organization_membership(
                dynamodb,
                identity_table_name=_required_environment("IDENTITY_TABLE_NAME"),
                auth=auth,
                organization_id=organization_id,
            )
            body = _json_body(event)
            route_action = route.rsplit("/", 1)[-1]
            if route_action in {"approve", "reject"}:
                allowed = set() if route_action == "approve" else {"reason"}
                if set(body) - allowed:
                    raise ValueError("body contains unsupported fields")
                reason = body.get("reason")
                if reason is not None:
                    reason = _bounded_text(reason, "reason", 3, 1000)
                result = decide_registration(
                    dynamodb,
                    core_table_name=core_table_name,
                    event_id=event_id,
                    registration_id=registration_id,
                    decision=route_action,
                    reason=reason,
                    actor_id=auth.subject,
                )
                return _response(200, result, request_id)
            if route_action == "cancel":
                if set(body) != {"reason"}:
                    raise ValueError("body must contain reason")
                reason = _bounded_text(body.get("reason"), "reason", 3, 1000)
                registration = _get(dynamodb, core_table_name, registration_meta_key(organization_id, registration_id))
                if _optional_text(registration, "status") == "pending_payment":
                    result = cancel_registration_as_organizer(
                        dynamodb,
                        core_table_name=core_table_name,
                        event_id=event_id,
                        registration_id=registration_id,
                        actor_id=auth.subject,
                        reason=reason,
                    )
                    return _response(200, {"registrationId": result.registration_id, "status": "cancelled", "refund": _refund_result(result)}, request_id)
                if _optional_text(registration, "status") == "confirmed":
                    result = cancel_registration_as_organizer(
                        dynamodb,
                        core_table_name=core_table_name,
                        event_id=event_id,
                        registration_id=registration_id,
                        actor_id=auth.subject,
                        reason=reason,
                    )
                    return _response(200, {"registrationId": result.registration_id, "status": "cancelled", "refund": _refund_result(result)}, request_id)
                raise RegistrationUnavailable("registration cannot be cancelled in its current state")
            if set(body) - {"target_ticket_id", "reason"} or not isinstance(body.get("target_ticket_id"), str):
                raise ValueError("body must contain target_ticket_id and optional reason")
            result = transfer_registration(
                dynamodb,
                core_table_name=core_table_name,
                event_id=event_id,
                registration_id=registration_id,
                target_ticket_id=_bounded_text(body.get("target_ticket_id"), "target_ticket_id", 1, 160),
                actor_id=auth.subject,
                reason=_optional_bounded_text(body.get("reason"), "reason", 0, 1000),
            )
            return _response(200, result, request_id)

        if route in {
            "POST /organizer/registrations/{registrationId}/refund-request",
            "POST /organizer/refunds/{refundId}/review",
            "POST /organizer/refunds/{refundId}/mark-sent",
        }:
            rows = _finance_rows(
                dynamodb,
                core_table_name=core_table_name,
                identity_table_name=_required_environment("IDENTITY_TABLE_NAME"),
                user_id=auth.subject,
                environment="production",
            )
            if route == "POST /organizer/registrations/{registrationId}/refund-request":
                registration_id = _path_value(event, "registrationId")
                body = _json_body(event)
                reason = _bounded_text(body.get("refund_reason"), "refund_reason", 1, 160)
                comments = _optional_bounded_text(body.get("participant_comments"), "participant_comments", 0, 1000)
                row = next((item for item in rows if item.get("registration_id") == registration_id), None)
                if row is None:
                    raise RegistrationUnavailable("registration is not available")
                lookup = _get(dynamodb, core_table_name, registration_lookup_key(registration_id))
                event_id = _optional_text(lookup, "eventId") if lookup else None
                if not event_id:
                    raise RegistrationUnavailable("registration is not available")
                result = cancel_registration_as_organizer(
                    dynamodb,
                    core_table_name=core_table_name,
                    event_id=event_id,
                    registration_id=registration_id,
                    actor_id=auth.subject,
                    reason=reason if not comments else f"{reason}: {comments}",
                )
                refreshed = _finance_rows(dynamodb, core_table_name=core_table_name, identity_table_name=_required_environment("IDENTITY_TABLE_NAME"), user_id=auth.subject, environment="production")
                refreshed_row = next((item for item in refreshed if item.get("registration_id") == registration_id), None)
                return _response(201, _refund_response([refreshed_row or row], event)["refunds"][0], request_id)

            refund_id = _path_value(event, "refundId")
            row = next((item for item in rows if item.get("refund_id") == refund_id or f"refund-{item.get('registration_id')}" == refund_id), None)
            if row is None:
                raise RegistrationUnavailable("refund is not available")
            registration_id = row.get("registration_id")
            lookup = _get(dynamodb, core_table_name, registration_lookup_key(registration_id)) if isinstance(registration_id, str) else None
            org_id = _optional_text(lookup, "orgId") if lookup else None
            order_id = _optional_text(lookup, "orderId") if lookup else None
            if not org_id or not order_id:
                raise RegistrationUnavailable("refund is not available")
            body = _json_body(event)
            refund_key = refund_meta_key(org_id, order_id, refund_id)
            now = int(time.time())
            if route.endswith("/review"):
                decision = body.get("decision")
                if decision not in {"approve", "reject"}:
                    raise ValueError("decision must be approve or reject")
                comments = _optional_bounded_text(body.get("organizer_comments"), "organizer_comments", 0, 1000)
                approved_amount = row.get("refund_amount_paise", 0)
                if decision == "approve":
                    approved_amount = body.get("approved_amount_paise", approved_amount)
                    if isinstance(approved_amount, bool) or not isinstance(approved_amount, int) or approved_amount < 0 or approved_amount > row.get("amount_paise", 0):
                        raise ValueError("approved_amount_paise is invalid")
                next_status = "approved" if decision == "approve" else "rejected"
                notification = _refund_review_notification(
                    dynamodb,
                    core_table_name,
                    row=row,
                    lookup=lookup,
                    org_id=org_id,
                    order_id=order_id,
                    refund_id=refund_id,
                    status=next_status,
                    amount_paise=approved_amount,
                    comments=comments,
                    table_name=core_table_name,
                    now=now,
                )
                _update_refund_state(
                    dynamodb,
                    core_table_name,
                    refund_key,
                    order_meta_key(org_id, order_id),
                    next_status=next_status,
                    amount_paise=approved_amount,
                    requested_amount_paise=row.get("refund_amount_paise", 0),
                    comments=comments,
                    now=now,
                    actor_id=auth.subject,
                    notification_action=notification,
                )
            else:
                utr = _bounded_text(body.get("refund_utr"), "refund_utr", 3, 160)
                if row.get("payment_ids"):
                    raise ValueError("Cashfree refunds require admin-recorded Dashboard evidence")
                comments = _optional_bounded_text(body.get("organizer_comments"), "organizer_comments", 0, 1000)
                _update_refund_state(
                    dynamodb,
                    core_table_name,
                    refund_key,
                    order_meta_key(org_id, order_id),
                    next_status="confirmed",
                    amount_paise=row.get("refund_amount_paise", 0),
                    requested_amount_paise=row.get("refund_amount_paise", 0),
                    comments=comments,
                    utr=utr,
                    now=now,
                    actor_id=auth.subject,
                )
            refreshed = _finance_rows(dynamodb, core_table_name=core_table_name, identity_table_name=_required_environment("IDENTITY_TABLE_NAME"), user_id=auth.subject, environment="production")
            refreshed_row = next((item for item in refreshed if item.get("registration_id") == registration_id), row)
            return _response(200, _refund_response([refreshed_row], event)["refunds"][0], request_id)

        if route == "GET /organizer/events/{eventId}/waitlist":
            event_id = _path_value(event, "eventId")
            lookup = _get(dynamodb, core_table_name, event_lookup_key(event_id))
            organization_id = _optional_text(lookup, "organizationId") if lookup else None
            if not organization_id:
                raise RegistrationUnavailable("event is not available")
            require_organization_membership(
                dynamodb,
                identity_table_name=_required_environment("IDENTITY_TABLE_NAME"),
                auth=auth,
                organization_id=organization_id,
            )
            entries = list_waitlist(dynamodb, table=core_table_name, event_id=event_id)
            event_item = _get(dynamodb, core_table_name, event_meta_key(organization_id, event_id)) or {}
            ticket_id = _optional_text(event_item, "ticketId")
            ticket = _get(dynamodb, core_table_name, ticket_meta_key(organization_id, event_id, ticket_id)) if ticket_id else None
            ticket_name = _optional_text(ticket, "name") if ticket else None
            ticket_price = _number(ticket, "unitPricePaise", 0) if ticket else None
            for entry in entries:
                entry["ticketName"] = ticket_name or entry.get("ticketId")
                entry["ticketPricePaise"] = ticket_price
            return _response(200, {"items": entries}, request_id)

        if route == "POST /organizer/waitlist/{entryId}/{action}":
            entry_id = _path_value(event, "entryId")
            action = _path_value(event, "action")
            if action not in {"promote", "resend", "cancel"}:
                raise ValueError("waitlist action is not supported")
            record = get_waitlist_entry_record(dynamodb, table=core_table_name, entry_id=entry_id)
            organization_id = _optional_text(record, "organizationId")
            if not organization_id:
                raise RegistrationUnavailable("waiting list entry is not available")
            require_organization_membership(
                dynamodb,
                identity_table_name=_required_environment("IDENTITY_TABLE_NAME"),
                auth=auth,
                organization_id=organization_id,
            )
            body = _json_body(event)
            if set(body) - {"waive_payment"}:
                raise ValueError("body contains unsupported fields")
            waive_payment = body.get("waive_payment", False)
            if not isinstance(waive_payment, bool):
                raise ValueError("waive_payment must be a boolean")
            if action == "promote":
                result = promote_waitlist_entry(dynamodb, table=core_table_name, entry_id=entry_id, waive_payment=waive_payment)
            elif action == "resend":
                result = resend_waitlist_entry(dynamodb, table=core_table_name, entry_id=entry_id, waive_payment=waive_payment)
            else:
                result = cancel_waitlist_entry(dynamodb, table=core_table_name, entry_id=entry_id)
            return _response(200, result, request_id)

        if route in {"GET /organizer/events/{eventId}/pickup-summary", "GET /organizer/events/{eventId}/registrations.csv"}:
            event_id = _path_value(event, "eventId")
            lookup = _get(dynamodb, core_table_name, event_lookup_key(event_id))
            organization_id = _optional_text(lookup, "organizationId") if lookup else None
            if not organization_id:
                raise RegistrationUnavailable("event is not available")
            require_organization_membership(
                dynamodb,
                identity_table_name=_required_environment("IDENTITY_TABLE_NAME"),
                auth=auth,
                organization_id=organization_id,
            )
            registrations = list_event_registrations(
                dynamodb,
                core_table_name=core_table_name,
                organization_id=organization_id,
                event_id=event_id,
                limit=100,
                cursor=None,
            )
            items = _compat_roster_items(dynamodb, core_table_name, organization_id, event_id, registrations.get("registrations", []))
            if route.endswith("pickup-summary"):
                event_item = _get(dynamodb, core_table_name, event_meta_key(organization_id, event_id)) or {}
                compatibility = _event_compatibility(event_item)
                pickup = compatibility.get("pickupPoints") if isinstance(compatibility.get("pickupPoints"), dict) else {}
                points = pickup.get("points") if isinstance(pickup.get("points"), list) else []
                counts = {point.get("id"): 0 for point in points if isinstance(point, dict) and isinstance(point.get("id"), str)}
                unassigned = 0
                for item in items:
                    participants = item.get("participants") if isinstance(item.get("participants"), list) else []
                    for member in participants:
                        responses = member.get("participant", {}).get("responses") if isinstance(member, dict) else None
                        pickup_id = responses.get("pickup_point_id") if isinstance(responses, dict) else None
                        if isinstance(pickup_id, str) and pickup_id in counts:
                            counts[pickup_id] += 1
                        else:
                            unassigned += 1
                return _response(200, {"enabled": bool(pickup.get("enabled", False)), "required": bool(pickup.get("required", False)), "points": [{"id": point_id, "name": next((point.get("name") for point in points if isinstance(point, dict) and point.get("id") == point_id), point_id), "count": count} for point_id, count in counts.items()], "unassignedParticipants": unassigned}, request_id)
            return _csv_response(_registrations_csv(items), "registrations.csv")

        organization_id = _path_value(event, "organizationId")
        event_id = _path_value(event, "eventId")
        limit = _limit(event)
        cursor = _query_value(event, "cursor")
        require_organization_membership(
            dynamodb,
            identity_table_name=_required_environment("IDENTITY_TABLE_NAME"),
            auth=auth,
            organization_id=organization_id,
        )
        result = list_event_registrations(
            dynamodb,
            core_table_name=_required_environment("CORE_TABLE_NAME"),
            organization_id=organization_id,
            event_id=event_id,
            limit=limit,
            cursor=cursor,
        )
        return _response(200, result, request_id)
    except (ValueError, DomainError, PermissionError) as error:
        return _domain_error(error, request_id)
    except Exception as error:  # pragma: no cover - AWS/runtime boundary
        log_context = {
            "event": "organizer_roster_unexpected_error",
            "requestId": request_id,
            "route": _safe_route(event),
            "stage": os.environ.get("SPORTPASS_STAGE", "unknown"),
            **_safe_error_metadata(error),
        }
        print(json.dumps(log_context, sort_keys=True))
        response_body: dict[str, Any] = {
            "code": "internal_error",
            "message": "Unable to load event registrations",
        }
        if os.environ.get("SPORTPASS_STAGE", "").lower() != "prod":
            for key in ("errorCode", "reason", "operation"):
                if isinstance(log_context.get(key), str):
                    response_body[key] = log_context[key]
        return _response(500, response_body, request_id)


def _limit(event: dict[str, Any]) -> int:
    value = _query_value(event, "limit") or "50"
    try:
        parsed = int(value)
    except ValueError as error:
        raise ValueError("limit must be an integer") from error
    if not 1 <= parsed <= 100:
        raise ValueError("limit must be between 1 and 100")
    return parsed


def _route(event: dict[str, Any]) -> str:
    route = event.get("routeKey")
    if isinstance(route, str):
        return route
    request_context = event.get("requestContext")
    http = request_context.get("http") if isinstance(request_context, dict) else None
    method = http.get("method") if isinstance(http, dict) else event.get("httpMethod")
    path = http.get("path") if isinstance(http, dict) else event.get("path")
    if method == "GET" and isinstance(path, str):
        if path == "/organizer/registrations":
            return "GET /organizer/registrations"
        if path in {
            "/organizer/payments/overview",
            "/organizer/payments",
            "/organizer/payments/export",
            "/organizer/refunds",
        }:
            return f"GET {path}"
        if path.startswith("/organizer/events/") and path.endswith("/waitlist"):
            return "GET /organizer/events/{eventId}/waitlist"
        if path.startswith("/organizer/events/") and path.endswith("/pickup-summary"):
            return "GET /organizer/events/{eventId}/pickup-summary"
        if path.startswith("/organizer/events/") and path.endswith("/registrations.csv"):
            return "GET /organizer/events/{eventId}/registrations.csv"
        if path.startswith("/organizer/registrations/") and path.endswith("/refund"):
            return "GET /organizer/registrations/{registrationId}/refund"
    if method == "POST" and isinstance(path, str) and path.startswith("/organizer/waitlist/"):
        return "POST /organizer/waitlist/{entryId}/{action}"
    if method == "POST" and isinstance(path, str):
        if path.startswith("/organizer/events/") and path.endswith("/registrations/manual"):
            return "POST /organizer/events/{eventId}/registrations/manual"
        if path.startswith("/organizer/events/") and "/registrations/" in path and path.endswith(("/approve", "/reject", "/cancel", "/transfer-category")):
            return f"POST /organizer/events/{{eventId}}/registrations/{{registrationId}}/{path.rsplit('/', 1)[-1]}"
        if path.startswith("/organizer/events/") and path.endswith("/resend-email"):
            return "POST /organizer/events/{eventId}/registrations/{registrationId}/resend-email"
        if path.startswith("/organizer/events/") and path.endswith("/send-payment-link"):
            return "POST /organizer/events/{eventId}/registrations/{registrationId}/send-payment-link"
        if path.startswith("/whatsapp/registrations/") and path.endswith("/ticket"):
            return "POST /whatsapp/registrations/{registrationId}/ticket"
        if path.startswith("/whatsapp/registrations/") and path.endswith("/test-template"):
            return "POST /whatsapp/registrations/{registrationId}/test-template"
        if path.startswith("/organizer/registrations/") and path.endswith("/refund-request"):
            return "POST /organizer/registrations/{registrationId}/refund-request"
        if path.startswith("/organizer/refunds/") and path.endswith("/review"):
            return "POST /organizer/refunds/{refundId}/review"
        if path.startswith("/organizer/refunds/") and path.endswith("/mark-sent"):
            return "POST /organizer/refunds/{refundId}/mark-sent"
        if path == "/organizer/refunds":
            return "POST /organizer/refunds"
    return f"{method} {path}"


def _create_manual_registration(
    client: Any,
    event: dict[str, Any],
    *,
    auth: Any,
    core_table_name: str,
    request_id: str,
) -> dict[str, Any]:
    """Create the V1 offline-registration record on canonical V2 data.

    Manual entry is an organizer action, so it may be used after the public
    registration window closes, but it still requires a published event and an
    active ticket. Paid cash/UPI receipts are recorded as an explicit manual
    capture and never sent to Cashfree.
    """

    event_id = _path_value(event, "eventId")
    body = _json_body(event)
    allowed = {
        "event_id",
        "ticket_id",
        "email",
        "phone",
        "participants",
        "selections",
        "payment_received",
        "received_amount_paise",
    }
    if set(body) != allowed:
        raise ValueError("manual registration body contains unsupported or missing fields")
    if body.get("event_id") != event_id:
        raise ValueError("event_id does not match the request path")
    participants = body.get("participants")
    if not isinstance(participants, list) or not 1 <= len(participants) <= 10:
        raise ValueError("participants must contain between 1 and 10 entries")
    participant_rows: list[dict[str, Any]] = []
    for participant_row in participants:
        if not isinstance(participant_row, dict) or not isinstance(participant_row.get("responses"), dict):
            raise ValueError("participants must contain a responses object")
        participant_rows.append(participant_row["responses"])
    responses = participant_rows[0]
    email_value = body.get("email") or responses.get("email")
    phone_value = body.get("phone") or responses.get("phone")
    email = _optional_bounded_text(email_value, "email", 3, 320)
    phone = _optional_bounded_text(phone_value, "phone", 3, 32)
    if email is not None:
        email = email.lower()
        if "@" not in email or any(character.isspace() for character in email):
            raise ValueError("email must be a valid address")
    if email is None and phone is None:
        raise ValueError("email or phone is required")
    if email is None:
        # The canonical snapshot requires an email for all participant-owned
        # records. Keep phone-only desk entries valid without ever presenting
        # this non-deliverable placeholder to a notification provider.
        digest = hashlib.sha256(f"{event_id}\x00{phone}".encode("utf-8")).hexdigest()[:24]
        email = f"manual-{digest}@sportpass.invalid"
    participant_snapshots: list[ParticipantSnapshot] = []
    for participant_index, member_responses in enumerate(participant_rows):
        member_name = _bounded_text(member_responses.get("full_name"), "full_name", 1, 120)
        member_email = email if participant_index == 0 else _optional_bounded_text(member_responses.get("email"), "email", 3, 320)
        member_phone = phone if participant_index == 0 else _optional_bounded_text(member_responses.get("phone"), "phone", 3, 32)
        if member_email is None:
            digest = hashlib.sha256(f"{event_id}\x00{member_phone or participant_index}".encode("utf-8")).hexdigest()[:24]
            member_email = f"manual-{digest}@sportpass.invalid"
        member_date_of_birth = member_responses.get("date_of_birth")
        if member_date_of_birth is not None:
            member_date_of_birth = _bounded_text(member_date_of_birth, "date_of_birth", 10, 10)
            try:
                parsed_date = date.fromisoformat(member_date_of_birth)
            except ValueError as error:
                raise ValueError("date_of_birth must use YYYY-MM-DD") from error
            if parsed_date > date.today():
                raise ValueError("date_of_birth cannot be in the future")
        participant_snapshots.append(ParticipantSnapshot(
            full_name=member_name,
            email=member_email,
            phone=member_phone,
            date_of_birth=member_date_of_birth,
            consent_version="manual-organizer-v1",
            responses_json=json.dumps(member_responses, ensure_ascii=False, separators=(",", ":")),
            selections_json=json.dumps(body.get("selections") if participant_index == 0 and isinstance(body.get("selections"), dict) else {}, ensure_ascii=False, separators=(",", ":")),
        ))

    lookup = _get(client, core_table_name, event_lookup_key(event_id))
    organization_id = _optional_text(lookup, "organizationId") if lookup else None
    if not organization_id:
        raise RegistrationUnavailable("event is not available")
    require_organization_membership(
        client,
        identity_table_name=_required_environment("IDENTITY_TABLE_NAME"),
        auth=auth,
        organization_id=organization_id,
    )
    event_item = _get(client, core_table_name, event_meta_key(organization_id, event_id))
    if _optional_text(event_item, "status") != "published":
        raise RegistrationUnavailable("event is not published")
    ticket_id = _bounded_text(body.get("ticket_id"), "ticket_id", 1, 160)
    addon_total = _manual_addon_total(event_item or {}, body.get("selections"))
    payment_received = body.get("payment_received")
    if not isinstance(payment_received, bool):
        raise ValueError("payment_received must be a boolean")
    ticket = _get(client, core_table_name, ticket_meta_key(organization_id, event_id, ticket_id))
    if ticket is None:
        raise RegistrationUnavailable("ticket is not available")
    expected_total = calculate_order_pricing(OrderPricingInput(
        ticket_subtotal_paise=_number(ticket, "unitPricePaise", 0),
        addons_subtotal_paise=addon_total,
        sportpass_fee_paise=_number(event_item or {}, "sportpassFeePaise", 0),
        fee_bearer=(_optional_text(event_item, "feeBearer") or "participant").lower(),
        currency=_optional_text(ticket, "currency") or "INR",
        policy_id=_optional_text(event_item, "pricingPolicyId") or "default-v1",
        policy_version=_number(event_item or {}, "pricingPolicyVersion", 1),
    )).participant_payable_paise
    if payment_received:
        received_amount = body.get("received_amount_paise")
        if isinstance(received_amount, bool) or not isinstance(received_amount, int) or received_amount != expected_total:
            raise ValueError("received_amount_paise must equal the registration total")
    participant = participant_snapshots[0]
    idempotency_key = _header(event, "idempotency-key")
    payload_digest = hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()
    result = create_registration(
        client,
        core_table_name=core_table_name,
        event_id=event_id,
        ticket_id=ticket_id,
        caller_id=auth.subject,
        idempotency_key=idempotency_key,
        payload_digest=payload_digest,
        participant=participant,
        participants=tuple(participant_snapshots),
        addons_subtotal_paise=addon_total,
        allow_closed_registration=True,
    )
    lookup = _get(client, core_table_name, registration_lookup_key(result.registration_id))
    organization_id = _optional_text(lookup, "orgId") if lookup else organization_id
    _annotate_manual_registration(
        client,
        core_table_name=core_table_name,
        organization_id=organization_id,
        registration_id=result.registration_id,
        order_id=result.order_id,
        responses=responses,
        selections=body.get("selections") if isinstance(body.get("selections"), dict) else {},
        payment_received=payment_received,
        received_amount_paise=body.get("received_amount_paise"),
    )
    if payment_received and result.participant_payable_paise > 0:
        received_amount = body.get("received_amount_paise")
        if isinstance(received_amount, bool) or not isinstance(received_amount, int) or received_amount != result.participant_payable_paise:
            raise ValueError("received_amount_paise must equal the registration total")
        _confirm_manual_payment(
            client,
            core_table_name=core_table_name,
            organization_id=organization_id,
            registration_id=result.registration_id,
            order_id=result.order_id,
            actor_id=auth.subject,
            amount_paise=received_amount,
        )
        status = "confirmed"
        payment_status = "captured"
    else:
        status = result.status
        payment_status = "free" if result.status == "confirmed" else "pending"
    return _response(
        200 if result.reused_idempotent_result else 201,
        {
            "registrationId": result.registration_id,
            "registrationReference": result.registration_reference,
            "orderId": result.order_id,
            "status": status,
            "paymentStatus": payment_status,
            "participantPayablePaise": result.participant_payable_paise,
            "currency": result.currency,
            "source": "manual",
        },
        request_id,
    )


def _manual_addon_total(event_item: dict[str, Any], selections: Any) -> int:
    if not isinstance(selections, dict):
        raise ValueError("selections must be an object")
    compatibility = _event_compatibility(event_item)
    addon_config = compatibility.get("addonConfig") if isinstance(compatibility.get("addonConfig"), dict) else {}
    addons = addon_config.get("addons") if isinstance(addon_config.get("addons"), list) else []
    known_ids = {addon.get("id") for addon in addons if isinstance(addon, dict) and isinstance(addon.get("id"), str)}
    if set(selections) - known_ids:
        raise ValueError("selections contains an unknown add-on")
    total = 0
    for addon in addons:
        if not isinstance(addon, dict) or addon.get("active", True) is False:
            continue
        addon_id = addon.get("id")
        selection = selections.get(addon_id) if isinstance(addon_id, str) else None
        price = addon.get("price_paise", 0)
        if isinstance(price, bool) or not isinstance(price, int) or price < 0:
            raise ValueError("add-on price is invalid")
        if addon.get("type") == "quantity":
            quantity = 0 if selection is None else selection.get("qty") if isinstance(selection, dict) else None
            if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 0:
                raise ValueError("add-on quantity is invalid")
            maximum = addon.get("max_qty")
            if isinstance(maximum, int) and quantity > maximum:
                raise ValueError("add-on quantity exceeds the configured maximum")
            if addon.get("required") and quantity < 1:
                raise ValueError("required add-on is missing")
            total += price * quantity
        else:
            selected = selection.get("selected") if isinstance(selection, dict) else None
            options = addon.get("options") if isinstance(addon.get("options"), list) else []
            if selected is not None and (not isinstance(selected, str) or selected not in options):
                raise ValueError("add-on option is invalid")
            if addon.get("required") and not selected:
                raise ValueError("required add-on is missing")
            total += price if selected else 0
    return total


def _annotate_manual_registration(
    client: Any,
    *,
    core_table_name: str,
    organization_id: str,
    registration_id: str,
    order_id: str,
    responses: dict[str, Any],
    selections: dict[str, Any],
    payment_received: bool,
    received_amount_paise: Any,
) -> None:
    responses_json = json.dumps(responses, ensure_ascii=False, separators=(",", ":"))
    selections_json = json.dumps(selections, ensure_ascii=False, separators=(",", ":"))
    if len(responses_json) > 32_000 or len(selections_json) > 16_000:
        raise ValueError("manual participant data is too large")
    amount_value = {"NULL": True} if received_amount_paise is None else {"N": str(received_amount_paise)}
    common_values = {
        ":true": {"BOOL": True},
        ":manual": {"S": "manual"},
        ":received": {"BOOL": payment_received},
        ":amount": amount_value,
        ":responses": {"S": responses_json},
        ":selections": {"S": selections_json},
    }
    client.transact_write_items(
        TransactItems=[
            {"Update": {
                "TableName": core_table_name,
                "Key": _typed_key(registration_meta_key(organization_id, registration_id)),
                "UpdateExpression": "SET manualEntry = :true, #source = :manual, manualPaymentReceived = :received, manualReceivedAmountPaise = :amount, responsesJson = :responses, selectionsJson = :selections",
                "ExpressionAttributeNames": {"#source": "source"},
                "ExpressionAttributeValues": common_values,
            }},
            {"Update": {
                "TableName": core_table_name,
                "Key": _typed_key(order_meta_key(organization_id, order_id)),
                "UpdateExpression": "SET manualEntry = :true, paymentMethod = :manual, manualPaymentReceived = :received, manualReceivedAmountPaise = :amount, selectionsJson = :selections",
                "ExpressionAttributeValues": common_values,
            }},
            {"Update": {
                "TableName": core_table_name,
                "Key": _typed_key(registration_meta_key(organization_id, registration_id) | {"SK": "PERSON#PRIMARY"}),
                "UpdateExpression": "SET responsesJson = :responses, selectionsJson = :selections",
                "ExpressionAttributeValues": {
                    ":responses": {"S": responses_json},
                    ":selections": {"S": selections_json},
                },
            }},
        ]
    )


def _confirm_manual_payment(
    client: Any,
    *,
    core_table_name: str,
    organization_id: str,
    registration_id: str,
    order_id: str,
    actor_id: str,
    amount_paise: int,
) -> None:
    registration = _get(client, core_table_name, registration_meta_key(organization_id, registration_id))
    order = _get(client, core_table_name, order_meta_key(organization_id, order_id))
    if registration is None or order is None:
        raise RegistrationUnavailable("manual registration is not available")
    if _optional_text(registration, "status") != "pending_payment" or _optional_text(order, "status") != "awaiting_payment":
        if _optional_text(order, "paymentStatus") == "captured":
            return
        raise RegistrationUnavailable("manual registration is not awaiting payment")
    if _number(order, "participantPayablePaise", 0) != amount_paise:
        raise ValueError("manual payment amount does not match the order")
    event_id = _optional_text(registration, "eventId")
    ticket_id = _optional_text(registration, "ticketId")
    if not event_id or not ticket_id:
        raise RegistrationUnavailable("manual registration is incomplete")
    event_inventory = _get(client, core_table_name, event_inventory_key(organization_id, event_id))
    ticket_inventory = _get(client, core_table_name, ticket_inventory_key(organization_id, event_id, ticket_id))
    if event_inventory is None or ticket_inventory is None:
        raise RegistrationUnavailable("manual registration inventory is unavailable")
    participant_count = _number(registration, "participantCount", 1)
    now = int(time.time())
    payment_id = f"manual-{registration_id}"
    actions = [
        {"Update": {"TableName": core_table_name, "Key": _typed_key(event_inventory_key(organization_id, event_id)), "UpdateExpression": "SET #held = #held - :participants, #confirmed = #confirmed + :participants, #version = #version + :one", "ConditionExpression": "#version = :version AND #held >= :participants", "ExpressionAttributeNames": {"#held": "held", "#confirmed": "confirmed", "#version": "version"}, "ExpressionAttributeValues": {":participants": {"N": str(participant_count)}, ":version": {"N": str(_number(event_inventory, "version"))}, ":one": {"N": "1"}}}},
        {"Update": {"TableName": core_table_name, "Key": _typed_key(ticket_inventory_key(organization_id, event_id, ticket_id)), "UpdateExpression": "SET #held = #held - :one, #confirmed = #confirmed + :one, #version = #version + :one", "ConditionExpression": "#version = :version AND #held >= :one", "ExpressionAttributeNames": {"#held": "held", "#confirmed": "confirmed", "#version": "version"}, "ExpressionAttributeValues": {":version": {"N": str(_number(ticket_inventory, "version"))}, ":one": {"N": "1"}}}},
        {"Update": {"TableName": core_table_name, "Key": _typed_key(registration_meta_key(organization_id, registration_id)), "UpdateExpression": "SET #status = :confirmed, paymentStatus = :captured, manualPaymentActor = :actor, manualPaymentAtEpoch = :now, #version = #version + :one", "ConditionExpression": "#version = :version AND #status = :pending", "ExpressionAttributeNames": {"#status": "status", "#version": "version"}, "ExpressionAttributeValues": {":confirmed": {"S": "confirmed"}, ":captured": {"S": "captured"}, ":actor": {"S": actor_id}, ":now": {"N": str(now)}, ":version": {"N": str(_number(registration, "version"))}, ":pending": {"S": "pending_payment"}, ":one": {"N": "1"}}}},
        {"Update": {"TableName": core_table_name, "Key": _typed_key(order_meta_key(organization_id, order_id)), "UpdateExpression": "SET #status = :confirmed, paymentStatus = :captured, capturedPaise = :amount, paymentId = :paymentId, manualPaymentActor = :actor, manualPaymentAtEpoch = :now, #version = #version + :one", "ConditionExpression": "#version = :version AND #status = :awaiting", "ExpressionAttributeNames": {"#status": "status", "#version": "version"}, "ExpressionAttributeValues": {":confirmed": {"S": "confirmed"}, ":captured": {"S": "captured"}, ":amount": {"N": str(amount_paise)}, ":paymentId": {"S": payment_id}, ":actor": {"S": actor_id}, ":now": {"N": str(now)}, ":version": {"N": str(_number(order, "version"))}, ":awaiting": {"S": "awaiting_payment"}, ":one": {"N": "1"}}}},
        build_ticket_intent(org_id=organization_id, event_id=event_id, registration_id=registration_id, registration_reference=_optional_text(registration, "registrationReference"), order_id=order_id, outbox_id=f"manual-ticket-{registration_id}", now_epoch=now),
    ]
    client.transact_write_items(TransactItems=actions)


def _notification_action(
    client: Any,
    event: dict[str, Any],
    *,
    route: str,
    auth: Any,
    core_table_name: str,
    identity_table_name: str,
) -> dict[str, Any]:
    """Authorize a registration and enqueue one transactional notification.

    The shared Notifications service owns provider delivery. This adapter only
    writes a durable intent, so a Lambda timeout cannot report success after a
    provider call that was never persisted.
    """

    registration_id = _path_value(event, "registrationId")
    lookup = _get(client, core_table_name, registration_lookup_key(registration_id))
    if lookup is None:
        raise RegistrationUnavailable("registration is not available")
    event_id = _optional_text(lookup, "eventId")
    organization_id = _optional_text(lookup, "orgId")
    if not event_id or not organization_id:
        raise RegistrationUnavailable("registration is not available")
    requested_event_id = _path_value(event, "eventId") if "{eventId}" in route else event_id
    if requested_event_id != event_id:
        raise RegistrationUnavailable("registration is not available")
    require_organization_membership(
        client,
        identity_table_name=identity_table_name,
        auth=auth,
        organization_id=organization_id,
    )
    registration = _get(client, core_table_name, registration_meta_key(organization_id, registration_id))
    order_id = _optional_text(lookup, "orderId")
    if not registration or not order_id:
        raise RegistrationUnavailable("registration is not available")
    order = _get(client, core_table_name, order_meta_key(organization_id, order_id))
    participant = _get(client, core_table_name, registration_meta_key(organization_id, registration_id) | {"SK": "PERSON#PRIMARY"})
    if not order or not participant:
        raise RegistrationUnavailable("registration is not available")
    status = _optional_text(registration, "status") or "pending_payment"
    email = _optional_text(participant, "email") or ""
    phone = _optional_text(participant, "phone")
    name = _optional_text(participant, "fullName") or "Participant"
    event_name = _optional_text(order, "eventName") or event_id
    now = int(time.time())
    attachment_bucket: str | None = None
    attachment_key: str | None = None
    attachment_filename: str | None = None
    attachment_content_type: str | None = None
    ticket_access_update: dict[str, Any] | None = None

    if route.endswith("resend-email"):
        if status not in {"confirmed", "checked_in"}:
            raise RegistrationUnavailable("only confirmed registrations can receive a confirmation email")
        ticket = _get(client, core_table_name, issued_ticket_key(organization_id, registration_id))
        if not ticket or _optional_text(ticket, "status") != "ready" or not _optional_text(ticket, "objectKey"):
            raise RegistrationUnavailable("the PDF ticket is not ready yet")
        ticket_access_token = new_ticket_access_token()
        ticket_access_update = {
            "Update": {
                "TableName": core_table_name,
                "Key": _typed_key(issued_ticket_key(organization_id, registration_id)),
                "UpdateExpression": "SET ticketAccessTokenHash = :hash, ticketAccessTokenExpiresAtEpoch = :expires",
                "ConditionExpression": "#status = :ready AND objectKey = :objectKey",
                "ExpressionAttributeNames": {"#status": "status"},
                "ExpressionAttributeValues": {
                    ":hash": {"S": ticket_access_token_hash(ticket_access_token)},
                    ":expires": {"N": str(ticket_access_expires_at(now))},
                    ":ready": {"S": "ready"},
                    ":objectKey": {"S": _optional_text(ticket, "objectKey") or ""},
                },
            }
        }
        template_id = "registration.confirmed"
        variables = {
            "event_name": event_name,
            "participant_name": name,
            "order_id": order_id,
            "ticket_url": ticket_url(registration_id, ticket_access_token),
        }
        attachment_bucket = _required_environment("TICKETS_BUCKET")
        attachment_key = _optional_text(ticket, "objectKey")
        attachment_filename = f"sportpass-{_optional_text(registration, 'registrationReference') or registration_id}.pdf"
        attachment_content_type = "application/pdf"
        channel = "email"
        response = {"result": "queued", "emailStatus": EMAIL_STATUS_QUEUED, "message": "Confirmation email queued for delivery."}
    elif route.endswith("send-payment-link"):
        body = _json_body(event)
        if set(body) - {"send_email"}:
            raise ValueError("body contains unsupported fields")
        send_email = body.get("send_email", False)
        if not isinstance(send_email, bool):
            raise ValueError("send_email must be a boolean")
        if status not in {"pending_payment", "awaiting_payment"}:
            raise RegistrationUnavailable("this registration is not awaiting payment")
        token = _optional_text(order, "checkoutToken")
        if not token:
            raise RegistrationUnavailable("payment link is not ready yet")
        payment_url = f"https://sportpassindia.com/checkout/{event_id}?confirmation_token={token}"
        amount = _number(order, "participantPayablePaise", 0)
        message = f"Complete your SportPass registration for {event_name}: {payment_url} Amount due: {format_paise(amount)}"
        if not send_email:
            return {"emailStatus": "NOT_REQUESTED", "paymentUrl": payment_url, "paymentMessage": message, "message": "Payment message prepared."}
        if not email:
            return {"emailStatus": "DISABLED", "paymentUrl": payment_url, "paymentMessage": message, "message": "Participant email is not available."}
        template_id = "registration.confirmed"
        variables = {"event_name": event_name, "participant_name": name, "order_id": order_id, "ticket_url": payment_url}
        channel = "email"
        response = {"emailStatus": "QUEUED", "paymentUrl": payment_url, "paymentMessage": message, "message": "Payment link email queued for delivery."}
    else:
        if not phone:
            raise RegistrationUnavailable("participant phone is not available")
        if status not in {"confirmed", "checked_in"}:
            raise RegistrationUnavailable("only confirmed registrations can receive a ticket")
        ticket = _get(client, core_table_name, issued_ticket_key(organization_id, registration_id))
        if not ticket or _optional_text(ticket, "status") != "ready" or not _optional_text(ticket, "objectKey"):
            raise RegistrationUnavailable("the PDF ticket is not ready yet")
        ticket_access_token = new_ticket_access_token()
        ticket_access_update = {
            "Update": {
                "TableName": core_table_name,
                "Key": _typed_key(issued_ticket_key(organization_id, registration_id)),
                "UpdateExpression": "SET ticketAccessTokenHash = :hash, ticketAccessTokenExpiresAtEpoch = :expires",
                "ConditionExpression": "#status = :ready AND objectKey = :objectKey",
                "ExpressionAttributeNames": {"#status": "status"},
                "ExpressionAttributeValues": {
                    ":hash": {"S": ticket_access_token_hash(ticket_access_token)},
                    ":expires": {"N": str(ticket_access_expires_at(now))},
                    ":ready": {"S": "ready"},
                    ":objectKey": {"S": _optional_text(ticket, "objectKey") or ""},
                },
            }
        }
        template_id = "registration.confirmed"
        variables = {"event_name": event_name, "participant_name": name, "order_id": order_id, "ticket_url": ticket_url(registration_id, ticket_access_token)}
        channel = "whatsapp"
        response = {"status": "queued", "messageId": None} if route.endswith("/ticket") else {"status": "queued", "messageId": None, "recipient": phone, "template": "sportpass_registration_confirmed"}

    notification_outbox_id = uuid.uuid4().hex
    variables["registration_reference"] = _optional_text(registration, "registrationReference") or registration_id
    intent = build_notification_intent(
        org_id=organization_id,
        event_id=event_id,
        registration_id=registration_id,
        order_id=order_id,
        outbox_id=notification_outbox_id,
        recipient_ref=_optional_text(registration, "participantId") or registration_id,
        email=email,
        phone=phone,
        template_id=template_id,
        variables=variables,
        dedupe_key=f"organizer-{channel}-{route.split('/')[-1]}-{registration_id}-{uuid.uuid4().hex}",
        now_epoch=now,
        channel=channel,
        attachment_bucket=attachment_bucket,
        attachment_key=attachment_key,
        attachment_filename=attachment_filename,
        attachment_content_type=attachment_content_type,
    )
    _replace_table_name(intent, core_table_name)
    transaction = [intent]
    if route.endswith("resend-email") and is_confirmation_email(channel=channel, template_id=template_id):
        status_update = build_registration_email_status_update(
            org_id=organization_id,
            registration_id=registration_id,
            intent_id=notification_outbox_id,
            status=EMAIL_STATUS_QUEUED,
            now_epoch=now,
        )
        _replace_table_name(status_update, core_table_name)
        transaction.append(status_update)
    if ticket_access_update is not None:
        transaction.insert(0, ticket_access_update)
    client.transact_write_items(TransactItems=transaction)
    return response


def _replace_table_name(action: dict[str, Any], table_name: str) -> None:
    for action_name in ("Put", "Update"):
        operation = action.get(action_name)
        if isinstance(operation, dict):
            operation["TableName"] = table_name


def _finance_rows(
    client: Any,
    *,
    core_table_name: str,
    identity_table_name: str,
    user_id: str,
    environment: str,
) -> list[dict[str, Any]]:
    """Compose V1 payment rows from V2 event, roster, and order records."""

    if environment not in {"production", "sandbox"}:
        raise ValueError("environment must be production or sandbox")
    rows: list[dict[str, Any]] = []
    organizations = list_user_organizations(
        client,
        identity_table_name=identity_table_name,
        user_id=user_id,
    )
    for organization in organizations:
        if organization.get("status") != "active":
            continue
        organization_id = organization.get("organizationId")
        if not isinstance(organization_id, str) or not organization_id:
            continue
        events = list_organization_events(
            client,
            core_table_name=core_table_name,
            organization_id=organization_id,
        )
        for event in events:
            event_id = event.get("eventId")
            if not isinstance(event_id, str) or not event_id:
                continue
            roster_cursor: str | None = None
            while True:
                roster = list_event_registrations(
                    client,
                    core_table_name=core_table_name,
                    organization_id=organization_id,
                    event_id=event_id,
                    limit=100,
                    cursor=roster_cursor,
                )
                for registration in roster.get("registrations", []):
                    order_id = registration.get("orderId")
                    if not isinstance(order_id, str):
                        continue
                    order = _get(client, core_table_name, order_meta_key(organization_id, order_id))
                    if order is None:
                        continue
                    provider_environment = _optional_text(order, "paymentProviderEnvironment")
                    payment_status = _optional_text(order, "paymentStatus") or "pending"
                    if environment == "sandbox" and provider_environment not in {"sandbox", None}:
                        continue
                    if environment == "production" and provider_environment == "sandbox":
                        continue
                    participant = registration.get("participant") if isinstance(registration.get("participant"), dict) else {}
                    refund_id = _optional_text(order, "refundId")
                    refund_item = _get(client, core_table_name, refund_meta_key(organization_id, order_id, refund_id)) if refund_id else None
                    rows.append({
                        "registration_id": registration.get("registrationId"),
                        "registration_reference": registration.get("registrationReference") or (display_registration_reference(registration.get("registrationId")) if isinstance(registration.get("registrationId"), str) else None),
                        "participant_name": participant.get("fullName") or "Participant",
                        "participant_email": participant.get("email"),
                        "participant_phone": participant.get("phone"),
                        "event_id": event_id,
                        "event_name": event.get("name") or event_id,
                        "payment_mode": _payment_mode(event),
                        "provider_environment": provider_environment,
                        "ledger_status": _ledger_status(payment_status),
                        "payment_status": payment_status,
                        "amount_paise": _number(order, "participantPayablePaise", 0),
                        "organizer_amount_paise": _number(order, "organizerEntitlementPaise", 0),
                        "fee_paise": _number(order, "sportpassFeePaise", 0),
                        "refund_paise": _number(order, "refundedPaise", 0),
                        "created_at_epoch": _number(registration, "createdAtEpoch", 0),
                        "provider_order_id": _optional_text(order, "providerOrderId"),
                        "payment_ids": [_optional_text(order, "paymentId")] if _optional_text(order, "paymentId") else [],
                        "refund_status": _optional_text(order, "refundStatus"),
                        "organizer_decision": _optional_text(order, "refundDecision"),
                        "refund_id": refund_id,
                        "refund_amount_paise": _number(order, "refundAmountPaise", 0),
                        "refund_reason": _optional_text(refund_item or {}, "reason") or _optional_text(order, "refundReason"),
                        "refund_comments": _optional_text(order, "refundComments") or _optional_text(refund_item or {}, "organizerComments"),
                        "refund_utr": _optional_text(refund_item or {}, "refundUtr") or _optional_text(order, "refundUtr"),
                        "provider_refund_id": _optional_text(refund_item or {}, "providerRefundId"),
                        "provider_refund_status": _optional_text(refund_item or {}, "providerRefundStatus") or _optional_text(order, "refundStatus"),
                        "refund_reviewed_at_epoch": _number(refund_item or {}, "reviewedAtEpoch", _number(order, "refundReviewedAtEpoch", 0)),
                        "refund_refunded_at_epoch": _number(refund_item or {}, "refundedAtEpoch", _number(order, "refundedAtEpoch", 0)),
                        "refund_confirmed_at_epoch": _number(order, "refundConfirmedAtEpoch", 0),
                        "currency": _optional_text(order, "currency") or "INR",
                        "ticket_name": registration.get("ticketId") or "General admission",
                        "manual": bool(registration.get("manualEntry")),
                    })
                roster_cursor = roster.get("nextCursor")
                if not isinstance(roster_cursor, str) or not roster_cursor:
                    break
    rows.sort(key=lambda row: row.get("created_at_epoch", 0), reverse=True)
    return rows


def _finance_overview(rows: list[dict[str, Any]], event_id: str | None) -> dict[str, Any]:
    scoped = [row for row in rows if not event_id or row.get("event_id") == event_id]
    events_by_id: dict[str, dict[str, Any]] = {}
    for row in rows:
        events_by_id.setdefault(row["event_id"], {
            "id": row["event_id"],
            "name": row["event_name"],
            "paymentMode": row["payment_mode"],
        })
    event_reports = []
    for event in events_by_id.values():
        event_rows = [row for row in rows if row["event_id"] == event["id"]]
        paid = [row for row in event_rows if row["payment_status"] in {"captured", "free"}]
        refunded = sum(row["refund_paise"] for row in event_rows)
        organizer_amount = sum(row["organizer_amount_paise"] for row in paid)
        event_reports.append({
            "eventId": event["id"],
            "eventName": event["name"],
            "totalRegistrationCount": len(event_rows),
            "paidRegistrationCount": len(paid),
            "organizerAmountPaise": organizer_amount,
            "refundsPaise": refunded,
            "netOrganizerAmountPaise": max(0, organizer_amount - refunded),
        })
    paid = [row for row in scoped if row["payment_status"] in {"captured", "free"}]
    organizer_amount = sum(row["organizer_amount_paise"] for row in paid)
    refunds = sum(row["refund_paise"] for row in scoped)
    return {
        "events": list(events_by_id.values()),
        "summary": {
            "organizerPayablePaise": max(0, organizer_amount - refunds),
            "settledAmountPaise": 0,
            "outstandingAmountPaise": max(0, organizer_amount - refunds),
            "pendingSettlementPaise": max(0, organizer_amount - refunds),
            "totalRegistrationCount": len(scoped),
            "paidRegistrationCount": len(paid),
            "organizerAmountPaise": organizer_amount,
            "refundsPaise": refunds,
            "netOrganizerAmountPaise": max(0, organizer_amount - refunds),
        },
        "eventReports": event_reports,
        "payouts": [],
        "environment": "sandbox" if any(row.get("provider_environment") == "sandbox" for row in scoped) else "production",
        "settlementEligible": False,
    }


def _filter_payment_rows(rows: list[dict[str, Any]], event: dict[str, Any]) -> list[dict[str, Any]]:
    event_id = _query_value(event, "event_id")
    search = (_query_value(event, "search") or "").lower()
    status = _query_value(event, "status") or "all"
    date_from = _query_value(event, "date_from")
    date_to = _query_value(event, "date_to")
    filtered = []
    for row in rows:
        if event_id and row["event_id"] != event_id:
            continue
        haystack = " ".join(str(row.get(key) or "") for key in ("participant_name", "participant_email", "event_name", "provider_order_id", "registration_reference", "registration_id")).lower()
        if search and search not in haystack:
            continue
        if status != "all" and row["ledger_status"] != status:
            continue
        created = _iso_date(row["created_at_epoch"])
        if date_from and created < date_from:
            continue
        if date_to and created > date_to:
            continue
        filtered.append(row)
    return filtered


def _payment_response(rows: list[dict[str, Any]], event: dict[str, Any]) -> dict[str, Any]:
    page = _positive_int(_query_value(event, "page") or "1", "page")
    page_size = 50
    start = (page - 1) * page_size
    items = rows[start:start + page_size]
    return {
        "total": len(rows),
        "summary": {
            "collectedPaise": sum(row["amount_paise"] for row in rows if row["ledger_status"] == "successful"),
            "organizerAmountPaise": sum(row["organizer_amount_paise"] for row in rows if row["ledger_status"] == "successful"),
            "refundedPaise": sum(row["refund_paise"] for row in rows),
        },
        "items": [_payment_view(row) for row in items],
    }


def _create_manual_refund(client: Any, event: dict[str, Any], auth: Any, table: str, request_id: str) -> dict[str, Any]:
    body = _json_body(event)
    event_id = _bounded_text(body.get("event_id"), "event_id", 1, 160)
    event_lookup = _get(client, table, event_lookup_key(event_id))
    organization_id = _optional_text(event_lookup, "organizationId") if event_lookup else None
    if not organization_id:
        raise RegistrationUnavailable("event is not available")
    require_organization_membership(
        client,
        identity_table_name=_required_environment("IDENTITY_TABLE_NAME"),
        auth=auth,
        organization_id=organization_id,
    )
    registration_id = _optional_bounded_text(body.get("registration_id"), "registration_id", 1, 160)
    participant_name = _bounded_text(body.get("participant_name"), "participant_name", 1, 200)
    participant_contact = _optional_bounded_text(body.get("participant_contact"), "participant_contact", 0, 320)
    amount_paise = body.get("amount_paise")
    if isinstance(amount_paise, bool) or not isinstance(amount_paise, int) or amount_paise <= 0:
        raise ValueError("amount_paise must be a positive integer")
    reason = _bounded_text(body.get("refund_reason"), "refund_reason", 1, 500)
    notes = _optional_bounded_text(body.get("notes"), "notes", 0, 2000)
    utr = _optional_bounded_text(body.get("refund_utr"), "refund_utr", 0, 160)
    order_id: str
    order: dict[str, Any] | None = None
    registration_lookup: dict[str, Any] | None = None
    if registration_id:
        registration_lookup = _get(client, table, registration_lookup_key(registration_id))
        if not registration_lookup or _optional_text(registration_lookup, "eventId") != event_id or _optional_text(registration_lookup, "orgId") != organization_id:
            raise RegistrationUnavailable("registration is not available")
        order_id = _optional_text(registration_lookup, "orderId") or ""
        order = _get(client, table, order_meta_key(organization_id, order_id)) if order_id else None
        if not order:
            raise RegistrationUnavailable("registration order is not available")
        paid = _number(order, "participantPayablePaise", 0)
        if amount_paise > paid or _optional_text(order, "refundStatus") in {"requested", "approved", "confirmed"}:
            raise ValueError("refund amount exceeds the unpaid balance or a refund already exists")
    else:
        order_id = f"manual-{uuid.uuid4().hex}"
    refund_id = f"manual-refund-{uuid.uuid4().hex}"
    now = int(time.time())
    status = "confirmed" if utr else "approved"
    event_meta = _get(client, table, event_meta_key(organization_id, event_id))
    refund_item = {
        **_typed_item(refund_meta_key(organization_id, order_id, refund_id)),
        "entityType": {"S": "REFUND"}, "manual": {"BOOL": True},
        "orgId": {"S": organization_id}, "orderId": {"S": order_id}, "refundId": {"S": refund_id},
        "registrationId": {"S": registration_id or ""}, "eventId": {"S": event_id},
        "registrationReference": {"S": _optional_text(registration_lookup or {}, "registrationReference") or registration_id or ""},
        "eventName": {"S": _optional_text(event_meta, "name") if event_meta else event_id},
        "participantName": {"S": participant_name}, "participantContact": {"S": participant_contact or ""},
        "amountPaise": {"N": str(amount_paise)}, "approvedAmountPaise": {"N": str(amount_paise)},
        "reason": {"S": reason}, "organizerComments": {"S": notes or ""}, "status": {"S": status},
        "refundUtr": {"S": utr or ""}, "createdAtEpoch": {"N": str(now)},
        "G1PK": {"S": f"ORG#{organization_id}#REFUNDS"}, "G1SK": {"S": f"{now:013d}#{refund_id}"},
    }
    writes = [{"Put": {"TableName": table, "Item": refund_item, "ConditionExpression": "attribute_not_exists(PK)"}}]
    if order is not None:
        writes.append({"Update": {"TableName": table, "Key": _typed_item(order_meta_key(organization_id, order_id)), "UpdateExpression": "SET refundId = :refund, refundStatus = :status, refundAmountPaise = :amount, refundedPaise = :amount, refundReason = :reason, refundComments = :comments, refundUtr = :utr, refundCreatedAtEpoch = :now", "ConditionExpression": "attribute_exists(PK) AND attribute_not_exists(refundId)", "ExpressionAttributeValues": {":refund": {"S": refund_id}, ":status": {"S": status}, ":amount": {"N": str(amount_paise)}, ":reason": {"S": reason}, ":comments": {"S": notes or ""}, ":utr": {"S": utr or ""}, ":now": {"N": str(now)}}}})
    else:
        writes.append({"Put": {"TableName": table, "Item": {**_typed_item(order_meta_key(organization_id, order_id)), "entityType": {"S": "MANUAL_REFUND_ORDER"}, "orgId": {"S": organization_id}, "orderId": {"S": order_id}, "eventId": {"S": event_id}, "refundId": {"S": refund_id}, "refundStatus": {"S": status}, "refundAmountPaise": {"N": str(amount_paise)}, "refundedPaise": {"N": str(amount_paise)}, "createdAtEpoch": {"N": str(now)}}, "ConditionExpression": "attribute_not_exists(PK)"}})
    client.transact_write_items(TransactItems=writes)
    return _response(201, _refund_response([_manual_refund_row(refund_item)], event)["refunds"][0], request_id)


def _manual_refund_rows(client: Any, *, core_table_name: str, identity_table_name: str, user_id: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    organizations = list_user_organizations(client, identity_table_name=identity_table_name, user_id=user_id)
    for organization in organizations:
        organization_id = organization.get("organizationId") if isinstance(organization, dict) else None
        if not isinstance(organization_id, str):
            continue
        response = client.query(TableName=core_table_name, IndexName="OwnerIndex", KeyConditionExpression="G1PK = :pk", ExpressionAttributeValues={":pk": {"S": f"ORG#{organization_id}#REFUNDS"}}, ScanIndexForward=False, Limit=100)
        rows.extend(_manual_refund_row(item) for item in response.get("Items", []) if isinstance(item, dict) and item.get("manual", {}).get("BOOL") is True)
    return rows


def _manual_refund_row(item: dict[str, Any]) -> dict[str, Any]:
    contact = _optional_text(item, "participantContact")
    return {
        "refund_id": _optional_text(item, "refundId"), "refund_status": _optional_text(item, "status"),
        "refund_amount_paise": _number(item, "approvedAmountPaise", _number(item, "amountPaise", 0)),
        "amount_paise": _number(item, "amountPaise", 0), "fee_paise": 0, "refund_paise": _number(item, "amountPaise", 0),
        "event_id": _optional_text(item, "eventId") or "", "event_name": _optional_text(item, "eventName") or "Event",
        "registration_id": _optional_text(item, "registrationId"), "registration_reference": _optional_text(item, "registrationReference") or (display_registration_reference(_optional_text(item, "registrationId")) if _optional_text(item, "registrationId") else "Manual refund"),
        "participant_name": _optional_text(item, "participantName") or "Participant", "participant_email": contact if contact and "@" in contact else None, "participant_phone": contact if contact and "@" not in contact else None,
        "payment_mode": "DIRECT_UPI", "payment_ids": [], "ticket_name": "Manual refund", "created_at_epoch": _number(item, "createdAtEpoch", 0),
        "manual": True, "refund_reason": _optional_text(item, "reason"), "refund_comments": _optional_text(item, "organizerComments"), "refund_utr": _optional_text(item, "refundUtr"),
    }


def _typed_item(key: dict[str, str]) -> dict[str, dict[str, str]]:
    return {name: {"S": value} for name, value in key.items()}


def _payment_view(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "registration_id": row["registration_id"],
        "registration_reference": row["registration_reference"],
        "participant_name": row["participant_name"],
        "event_name": row["event_name"],
        "ledger_status": row["ledger_status"],
        "amount_paise": row["amount_paise"],
        "organizer_amount_paise": row["organizer_amount_paise"],
        "fee_paise": row["fee_paise"],
        "refund_paise": row["refund_paise"],
        "created_at": datetime.fromtimestamp(row["created_at_epoch"], tz=timezone.utc).isoformat(),
        "provider_order_id": row["provider_order_id"],
        "payment_ids": row["payment_ids"],
    }


def _refund_response(rows: list[dict[str, Any]], event: dict[str, Any]) -> dict[str, Any]:
    event_id = _query_value(event, "event_id")
    status_filter = _query_value(event, "refund_status")
    refunds = []
    for row in rows:
        if event_id and row["event_id"] != event_id:
            continue
        if not row.get("refund_id") and not row.get("refund_status"):
            continue
        status = _refund_status(row.get("refund_status"))
        if status_filter and status_filter != "all" and status != status_filter:
            continue
        is_manual = bool(row.get("manual"))
        refunds.append({
            "id": row.get("refund_id") or f"refund-{row['registration_id']}",
            "registrationId": row.get("registration_id"),
            "eventId": row.get("event_id"),
            "participantId": None,
            "isManualRefund": is_manual,
            "manualParticipantName": row.get("participant_name") if is_manual else None,
            "manualParticipantContact": (row.get("participant_email") or row.get("participant_phone")) if is_manual else None,
            "paymentMethod": row.get("payment_mode"),
            "paymentProvider": "CASHFREE" if row.get("payment_ids") else "DIRECT_UPI",
            "originalRegistrationAmount": row.get("amount_paise", 0),
            "originalPlatformFee": row.get("fee_paise", 0),
            "originalTotalPaid": row.get("amount_paise", 0),
            "requestedRefundAmount": row.get("refund_amount_paise", 0),
            "approvedRefundAmount": row.get("refund_amount_paise", 0),
            "platformFeeRefundAmount": 0,
            "refundReason": row.get("refund_reason") or "Participant cancellation",
            "participantComments": None,
            "organizerComments": row.get("refund_comments"),
            "status": status,
            "refundUtr": row.get("refund_utr"),
            "organizerDecision": row.get("organizer_decision"),
            "providerRefundId": row.get("provider_refund_id"),
            "providerRefundStatus": row.get("provider_refund_status") or row.get("refund_status"),
            "requestedAt": datetime.fromtimestamp(row["created_at_epoch"], tz=timezone.utc).isoformat(),
            "reviewedAt": datetime.fromtimestamp(row["refund_reviewed_at_epoch"], tz=timezone.utc).isoformat() if row.get("refund_reviewed_at_epoch") else None,
            "refundedAt": datetime.fromtimestamp(row["refund_refunded_at_epoch"], tz=timezone.utc).isoformat() if row.get("refund_refunded_at_epoch") else None,
            "confirmedAt": datetime.fromtimestamp(row["refund_confirmed_at_epoch"], tz=timezone.utc).isoformat() if row.get("refund_confirmed_at_epoch") else None,
            "event": {"id": row["event_id"], "name": row["event_name"]},
            "participant": {"id": None, "name": row["participant_name"], "email": row["participant_email"], "phone": row["participant_phone"]},
            "registration": None if is_manual and not row.get("registration_id") else {"id": row["registration_id"], "registrationReference": row["registration_reference"], "ticket": {"name": row["ticket_name"]}},
        })
    return {"refunds": refunds, "hasMore": False, "nextCursor": None}


def _payment_csv(rows: list[dict[str, Any]]) -> str:
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Registration", "Participant", "Event", "Status", "Amount paise", "Organizer amount paise", "Refund paise", "Created at"])
    for row in rows:
        writer.writerow([row["registration_reference"], row["participant_name"], row["event_name"], row["ledger_status"], row["amount_paise"], row["organizer_amount_paise"], row["refund_paise"], _iso_date(row["created_at_epoch"])])
    return output.getvalue()


def _payment_mode(event: dict[str, Any]) -> str:
    compatibility = event.get("compatibility") if isinstance(event.get("compatibility"), dict) else {}
    settings = compatibility.get("paymentSettings") if isinstance(compatibility.get("paymentSettings"), dict) else {}
    value = settings.get("paymentMethod")
    return value if isinstance(value, str) and value else "DIRECT_UPI"


def _ledger_status(payment_status: str) -> str:
    if payment_status in {"captured", "free", "approved"}:
        return "successful"
    if payment_status in {"failed", "expired", "rejected"}:
        return payment_status
    return "awaiting"


def _refund_status(value: Any) -> str:
    return {
        "requested": "REQUESTED",
        "pending": "PROCESSING",
        "confirmed": "REFUNDED",
        "approved": "APPROVED",
        "rejected": "REJECTED",
        "failed": "FAILED",
        "needs_review": "NEEDS_REVIEW",
    }.get(value, "REQUESTED")


def _registration_refund_view(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": _optional_text(item, "refundId") or "refund",
        "status": _refund_status(_optional_text(item, "status")),
        "requestedRefundAmount": _number(item, "amountPaise", 0),
        "approvedRefundAmount": _number(item, "approvedAmountPaise", 0) if item.get("approvedAmountPaise") else None,
        "refundUtr": _optional_text(item, "refundUtr"),
        "organizerComments": _optional_text(item, "organizerComments"),
        "requestedAt": _iso_timestamp(_number(item, "createdAtEpoch", 0)),
        "refundedAt": _iso_timestamp(_number(item, "refundedAtEpoch", 0)) if item.get("refundedAtEpoch") else None,
    }


def _update_refund_state(
    client: Any,
    table: str,
    refund_key: dict[str, str],
    order_key: dict[str, str],
    *,
    next_status: str,
    amount_paise: int,
    requested_amount_paise: int,
    comments: str | None,
    utr: str | None = None,
    now: int,
    actor_id: str,
    notification_action: dict[str, Any] | None = None,
) -> None:
    if next_status not in {"approved", "rejected", "confirmed"}:
        raise ValueError("refund state transition is unsupported")
    if requested_amount_paise < 0 or amount_paise < 0 or amount_paise > requested_amount_paise:
        raise ValueError("refund amount is invalid")
    refund_values = {
        ":status": {"S": next_status},
        ":amount": {"N": str(amount_paise)},
        ":comments": {"S": comments or ""},
        ":actor": {"S": actor_id},
        ":now": {"N": str(now)},
        ":requested": {"S": "requested"},
        ":approved": {"S": "approved"},
        ":needsReview": {"S": "needs_review"},
        ":decision": {"S": next_status if next_status in {"approved", "rejected"} else ""},
    }
    refund_update = "SET #status = :status, approvedAmountPaise = :amount, organizerComments = :comments, organizerDecision = :decision, reviewedBy = :actor, reviewedAtEpoch = :now"
    refund_names = {"#status": "status"}
    if utr:
        refund_update += ", refundUtr = :utr, refundedAtEpoch = :now"
        refund_values[":utr"] = {"S": utr}
    order_values = {
        ":status": {"S": next_status},
        ":amount": {"N": str(amount_paise)},
        ":comments": {"S": comments or ""},
        ":decision": {"S": next_status if next_status in {"approved", "rejected"} else "approved"},
        ":now": {"N": str(now)},
        ":refundId": {"S": refund_key["SK"].removeprefix("REFUND#")},
    }
    order_assignments = [
        "refundStatus = :status",
        "refundAmountPaise = :amount",
        "refundComments = :comments",
        "refundDecision = :decision",
        "refundReviewedAtEpoch = :now",
    ]
    order_condition = "attribute_exists(PK) AND refundId = :refundId"
    if next_status == "confirmed":
        order_assignments.append("refundedPaise = :amount")
    elif next_status in {"approved", "rejected"}:
        release_amount = requested_amount_paise if next_status == "rejected" else requested_amount_paise - amount_paise
        if release_amount:
            order_assignments.append("refundReservedPaise = refundReservedPaise - :release")
            order_values[":release"] = {"N": str(release_amount)}
            order_condition += " AND refundReservedPaise >= :release"
    actions: list[dict[str, Any]] = [
        {"Update": {"TableName": table, "Key": {name: {"S": value} for name, value in refund_key.items()}, "UpdateExpression": refund_update, "ConditionExpression": "attribute_exists(PK) AND #status IN (:requested, :approved, :needsReview)", "ExpressionAttributeNames": refund_names, "ExpressionAttributeValues": refund_values}},
        {"Update": {"TableName": table, "Key": {name: {"S": value} for name, value in order_key.items()}, "UpdateExpression": "SET " + ", ".join(order_assignments), "ConditionExpression": order_condition, "ExpressionAttributeValues": order_values}},
    ]
    if notification_action is not None:
        actions.append(notification_action)
    client.transact_write_items(TransactItems=actions)


def _refund_review_notification(
    client: Any,
    table: str,
    *,
    row: dict[str, Any],
    lookup: dict[str, Any],
    org_id: str,
    order_id: str,
    refund_id: str,
    status: str,
    amount_paise: int,
    comments: str | None,
    table_name: str,
    now: int,
) -> dict[str, Any] | None:
    participant_email = row.get("participant_email")
    registration_id = row.get("registration_id")
    event_id = row.get("event_id")
    recipient_ref = _optional_text(lookup, "participantId")
    if not all(isinstance(value, str) and value for value in (participant_email, registration_id, event_id, recipient_ref)):
        return None
    action = build_notification_intent(
        org_id=org_id,
        event_id=event_id,
        registration_id=registration_id,
        order_id=order_id,
        outbox_id=f"refund-review-notification-{refund_id}-{status}",
        recipient_ref=recipient_ref,
        email=participant_email,
        phone=row.get("participant_phone") if isinstance(row.get("participant_phone"), str) else None,
        template_id="refund.reviewed",
        variables={
            "registration_reference": str(row.get("registration_reference") or registration_id),
            "event_name": str(row.get("event_name") or event_id),
            "participant_name": str(row.get("participant_name") or "Participant"),
            "order_id": order_id,
            "refund_status": "APPROVED" if status == "approved" else "REJECTED",
            "refund_amount_display": format_paise(amount_paise),
            "reviewer_note": comments or "",
        },
        dedupe_key=f"refund-review-{refund_id}-{status}",
        now_epoch=now,
    )
    action["Put"]["TableName"] = table_name
    return action


def _iso_date(epoch: Any) -> str:
    try:
        return datetime.fromtimestamp(int(epoch), tz=timezone.utc).date().isoformat()
    except (TypeError, ValueError, OverflowError):
        return "1970-01-01"


def _iso_timestamp(epoch: Any) -> str:
    try:
        return datetime.fromtimestamp(int(epoch), tz=timezone.utc).isoformat()
    except (TypeError, ValueError, OverflowError):
        return "1970-01-01T00:00:00+00:00"


def _positive_int(value: str, name: str) -> int:
    try:
        result = int(value)
    except ValueError as error:
        raise ValueError(f"{name} must be an integer") from error
    if result < 1:
        raise ValueError(f"{name} must be positive")
    return result


def _csv_response(body: str, filename: str) -> dict[str, Any]:
    return {
        "statusCode": 200,
        "headers": {
            "content-type": "text/csv; charset=utf-8",
            "content-disposition": f'attachment; filename="{filename}"',
            "cache-control": "private, no-store",
        },
        "body": body,
    }


def _get(client: Any, table_name: str, key: dict[str, str]) -> dict[str, Any] | None:
    response = client.get_item(
        TableName=table_name,
        Key={name: {"S": value} for name, value in key.items()},
        ConsistentRead=True,
    )
    item = response.get("Item") if isinstance(response, dict) else None
    return item if isinstance(item, dict) else None


def _optional_text(item: dict[str, Any] | None, name: str) -> str | None:
    if not isinstance(item, dict):
        return None
    value = item.get(name)
    return value.get("S") if isinstance(value, dict) and isinstance(value.get("S"), str) and value["S"] else None


def _optional_bounded_text(value: Any, name: str, minimum: int, maximum: int) -> str | None:
    if value is None:
        return None
    return _bounded_text(value, name, minimum, maximum)


def _refund_result(result: Any) -> dict[str, Any] | None:
    if not getattr(result, "refund_id", None):
        return None
    return {"id": result.refund_id, "status": result.refund_status, "requestedRefundAmount": result.refund_amount_paise, "registrationReference": result.registration_reference}


def _compat_roster_items(
    client: Any,
    core_table_name: str,
    organization_id: str,
    event_id: str,
    registrations: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Shape canonical V2 roster rows for the copied V1 registrations screen."""

    event_item = _get(client, core_table_name, event_meta_key(organization_id, event_id)) or {}
    event_name = _optional_text(event_item, "name") or event_id
    ticket_id = _optional_text(event_item, "ticketId")
    ticket_names: dict[str, str] = {}
    category_by_ticket: dict[str, dict[str, str]] = {}
    if ticket_id:
        ticket = _get(client, core_table_name, ticket_meta_key(organization_id, event_id, ticket_id))
        ticket_name = _optional_text(ticket, "name") if ticket else None
        if ticket_name:
            ticket_names[ticket_id] = ticket_name

    compatibility: dict[str, Any] = {}
    compatibility_json = _optional_text(event_item, "compatibilityJson")
    if compatibility_json:
        try:
            parsed = json.loads(compatibility_json)
            if isinstance(parsed, dict):
                compatibility = parsed
        except json.JSONDecodeError:
            compatibility = {}
    categories = compatibility.get("categories") if isinstance(compatibility.get("categories"), list) else []
    for category_index, category in enumerate(categories):
        if not isinstance(category, dict):
            continue
        category_id = category.get("id") if isinstance(category.get("id"), str) else f"category-{category_index}"
        category_name = category.get("name") if isinstance(category.get("name"), str) else category_id
        tickets = category.get("tickets") if isinstance(category.get("tickets"), list) else []
        if not tickets:
            tickets = [{}]
        for ticket_index, ticket in enumerate(tickets):
            ticket = ticket if isinstance(ticket, dict) else {}
            resolved_ticket_id = ticket.get("id") if isinstance(ticket.get("id"), str) else (
                ticket_id if category_index == 0 and ticket_index == 0 else f"ticket-{category_index}"
            )
            resolved_name = ticket.get("name") if isinstance(ticket.get("name"), str) else category_name
            ticket_names.setdefault(resolved_ticket_id, resolved_name)
            category_by_ticket[resolved_ticket_id] = {"id": category_id, "name": category_name}

    order_amounts: dict[str, int] = {}
    for row in registrations:
        order_id = row.get("orderId")
        if not isinstance(order_id, str) or order_id in order_amounts:
            continue
        order = _get(client, core_table_name, order_meta_key(organization_id, order_id))
        order_amounts[order_id] = _number(order, "participantPayablePaise", 0) if order else 0

    result: list[dict[str, Any]] = []
    for row in registrations:
        view = _compat_registration_view(row, event_id, event_name, ticket_names, order_amounts)
        ticket = view.get("ticket")
        ticket_id_value = ticket.get("id") if isinstance(ticket, dict) else None
        if isinstance(ticket, dict):
            ticket["category"] = category_by_ticket.get(ticket_id_value) if isinstance(ticket_id_value, str) else None
        result.append(view)
    return result


def _event_compatibility(item: dict[str, Any]) -> dict[str, Any]:
    raw = _optional_text(item, "compatibilityJson")
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def _registrations_csv(items: list[dict[str, Any]]) -> str:
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Registration", "Participant", "Email", "Phone", "Ticket", "Status", "Payment", "Amount paise", "Created at"])
    for item in items:
        participant = item.get("participant") if isinstance(item.get("participant"), dict) else {}
        ticket = item.get("ticket") if isinstance(item.get("ticket"), dict) else {}
        writer.writerow([
            item.get("registrationReference") or item.get("id"),
            participant.get("name"),
            participant.get("email"),
            participant.get("phone"),
            ticket.get("name"),
            item.get("status"),
            item.get("paymentStatus"),
            item.get("amountPaise", 0),
            item.get("createdAt"),
        ])
    return output.getvalue()


def _compat_registration_view(row: dict[str, Any], event_id: str, event_name: str, ticket_names: dict[str, str], order_amounts: dict[str, int]) -> dict[str, Any]:
    participant = row.get("participant") if isinstance(row.get("participant"), dict) else {}
    participants = row.get("participants") if isinstance(row.get("participants"), list) else []
    if not participants:
        participants = [{"index": 0, "participant": participant}]
    registration_status = row.get("status", "pending")
    payment_status = row.get("paymentStatus", "pending")
    if payment_status == "free":
        normalized_payment = "not_required"
    else:
        normalized_payment = payment_status
    created_at_epoch = row.get("createdAtEpoch")
    from datetime import datetime, timezone

    created_at = datetime.fromtimestamp(created_at_epoch, tz=timezone.utc).isoformat() if isinstance(created_at_epoch, int) else None
    registration_id = row.get("registrationId")
    return {
        "id": registration_id,
        "registrationReference": row.get("registrationReference") or (display_registration_reference(registration_id) if isinstance(registration_id, str) else None),
        "event": {"id": event_id, "name": event_name},
        "participant": {"name": participant.get("fullName") or "Participant", "email": participant.get("email"), "phone": participant.get("phone")},
        "participants": [
            {
                "index": member.get("index", index),
                "participant": {
                    "name": (member.get("participant") or {}).get("fullName") or "Participant",
                    "email": (member.get("participant") or {}).get("email"),
                    "phone": (member.get("participant") or {}).get("phone"),
                },
            }
            for index, member in enumerate(participants)
            if isinstance(member, dict)
        ],
        "participantCount": row.get("participantCount", 1),
        "ticket": {"id": row.get("ticketId"), "name": ticket_names.get(row.get("ticketId"), row.get("ticketId")), "category": None},
        "amountPaise": order_amounts.get(row.get("orderId"), 0),
        "receivedAmountPaise": None,
        "source": "manual" if row.get("manualEntry") else "online",
        "isManualEntry": bool(row.get("manualEntry")),
        "status": "awaiting_payment" if registration_status == "pending_payment" else registration_status,
        "paymentStatus": normalized_payment,
        "emailStatus": row.get("emailStatus") if isinstance(row.get("emailStatus"), str) else None,
        "checkInStatus": row.get("checkInStatus") or "not_checked_in",
        "checkedInAt": None,
        "utrReference": None,
        "createdAt": created_at,
        "submittedAt": created_at,
        "decisionReason": None,
        "reviewedAt": None,
        "responses": row.get("responses") if isinstance(row.get("responses"), dict) else {},
        "selections": row.get("selections") if isinstance(row.get("selections"), dict) else {},
        "computedTotal": {"totalPaise": order_amounts.get(row.get("orderId"), 0)},
        "refundStatus": None,
        "refundAmount": 0,
    }


def _number(item: dict[str, Any], name: str, default: int | None = None) -> int:
    value = item.get(name)
    if value is None and default is not None:
        return default
    try:
        return int(value["N"])
    except (KeyError, TypeError, ValueError) as error:
        raise RegistrationUnavailable(f"record is missing {name}") from error


def _query_value(event: dict[str, Any], name: str) -> str | None:
    query = event.get("queryStringParameters")
    if not isinstance(query, dict):
        return None
    value = query.get(name)
    return value if isinstance(value, str) and value else None


def _header(event: dict[str, Any], name: str) -> str:
    headers = event.get("headers")
    if not isinstance(headers, dict):
        raise ValueError(f"{name} header is required")
    wanted = name.lower()
    value = next((item for key, item in headers.items() if isinstance(key, str) and key.lower() == wanted), None)
    return _bounded_text(value, name, 16, 128)


def _typed_key(key: dict[str, str]) -> dict[str, dict[str, str]]:
    return {name: {"S": value} for name, value in key.items()}


def _json_body(event: dict[str, Any]) -> dict[str, Any]:
    raw_body = event.get("body")
    if not isinstance(raw_body, str) or not raw_body:
        return {}
    if event.get("isBase64Encoded") is True:
        try:
            raw_body = base64.b64decode(raw_body, validate=True).decode("utf-8")
        except (ValueError, UnicodeDecodeError) as error:
            raise ValueError("request body is not valid UTF-8") from error
    try:
        body = json.loads(raw_body)
    except json.JSONDecodeError as error:
        raise ValueError("request body must be valid JSON") from error
    if not isinstance(body, dict):
        raise ValueError("request body must be an object")
    return body


def _path_value(event: dict[str, Any], name: str) -> str:
    parameters = event.get("pathParameters")
    if not isinstance(parameters, dict):
        raise ValueError("request path is required")
    return _bounded_text(parameters.get(name), name, 1, 160)


def _bounded_text(value: Any, name: str, minimum: int, maximum: int) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    value = value.strip()
    if not minimum <= len(value) <= maximum:
        raise ValueError(f"{name} has an invalid length")
    return value


def _required_environment(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"missing required environment setting: {name}")
    return value


def _domain_error(error: Exception, request_id: str) -> dict[str, Any]:
    if isinstance(error, PermissionError):
        if str(error) in {"authentication required", "authenticated subject is invalid"}:
            return _response(401, {"code": "authentication_required", "message": "Authentication required"}, request_id)
        return _response(403, {"code": "access_denied", "message": str(error)}, request_id)
    if isinstance(error, RegistrationUnavailable):
        return _response(409, {"code": "roster_unavailable", "message": str(error)}, request_id)
    return _response(422, {"code": "invalid_request", "message": str(error)}, request_id)


def _safe_error_metadata(error: Exception) -> dict[str, str]:
    """Return bounded provider details without logging request payloads or secrets."""

    metadata = {"errorType": type(error).__name__}
    response = getattr(error, "response", None)
    if isinstance(response, dict):
        provider_error = response.get("Error")
        if isinstance(provider_error, dict):
            if isinstance(provider_error.get("Code"), str):
                metadata["errorCode"] = provider_error["Code"]
            if isinstance(provider_error.get("Message"), str):
                metadata["reason"] = _log_text(provider_error["Message"])
        cancellation_reasons = response.get("CancellationReasons")
        if isinstance(cancellation_reasons, list):
            codes = [
                item.get("Code")
                for item in cancellation_reasons
                if isinstance(item, dict) and isinstance(item.get("Code"), str)
            ]
            if codes:
                metadata["cancellationCodes"] = ",".join(codes[:10])
    operation_name = getattr(error, "operation_name", None)
    if isinstance(operation_name, str):
        metadata["operation"] = operation_name
    if "reason" not in metadata:
        reason = str(error).strip()
        if reason:
            metadata["reason"] = _log_text(reason)
    return metadata


def _log_text(value: str) -> str:
    return " ".join(value.split())[:300]


def _safe_route(event: dict[str, Any]) -> str:
    try:
        return _route(event)
    except Exception:
        return "unknown"


def _response(status_code: int, body: dict[str, Any], request_id: str) -> dict[str, Any]:
    return {
        "statusCode": status_code,
        "headers": {
            "content-type": "application/json",
            "cache-control": "private, no-store",
            "x-content-type-options": "nosniff",
            "x-request-id": request_id,
        },
        "body": json.dumps(body, separators=(",", ":")),
    }


def _request_id(event: dict[str, Any], context: Any) -> str:
    request_context = event.get("requestContext")
    if isinstance(request_context, dict) and isinstance(request_context.get("requestId"), str):
        return request_context["requestId"]
    aws_request_id = getattr(context, "aws_request_id", None)
    return aws_request_id if isinstance(aws_request_id, str) else uuid.uuid4().hex
