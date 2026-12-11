"""Organizer event setup and public published-event HTTP adapters."""

from __future__ import annotations

import base64
import binascii
import csv
import json
import os
import uuid
from email import policy as email_policy
from email.parser import BytesParser
from io import StringIO
from typing import Any

from backend.api.auth import require_authenticated, require_organization_membership
from backend.domain.errors import DomainError, EventConflict, EventUnavailable, IdempotencyConflict
from backend.persistence.event_service import (
    EventDraft,
    create_event,
    get_public_event,
    list_public_events,
    list_organization_events,
    publish_event,
)
from backend.persistence.keys import event_inventory_key, event_meta_key, event_lookup_key, public_event_projection_key, ticket_inventory_key, ticket_meta_key
from backend.persistence.checkpoint_service import (
    create_event_checkpoint,
    delete_event_checkpoint,
    list_event_checkpoints,
    update_event_checkpoint,
)
from backend.persistence.organizer_dashboard_service import get_organizer_event_dashboard
from backend.persistence.registration_roster_service import list_event_registrations
from backend.persistence.event_operations_service import load_operation_snapshot, save_operation_snapshot
from backend.reference_ids import display_registration_reference
from backend.domain.allocation import allocation_change_error, allocation_reconciliation, build_auto_assignments
from backend.domain.start_list import build_start_list_draft, category_group_id, normalize_sort_rules, validate_start_list_entries
from backend.persistence.organization_service import list_user_organizations
from toolkit.cache import CachePolicy, validate_query_keys
from toolkit.responses import json_response


def _authenticated(event: dict[str, Any]):
    """Resolve API Gateway claims and fall back to Cognito groups when needed."""

    auth = require_authenticated(event)
    if auth.roles:
        return auth
    import boto3

    return require_authenticated(event, cognito_client=boto3.client("cognito-idp"))


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    request_id = _request_id(event, context)
    try:
        route = _route(event)

        if route == "GET /cashfree/availability":
            return _response(
                200,
                {
                    "enabled": bool(
                        os.environ.get("PAYMENT_MERCHANT_ACCOUNT_ID")
                        and os.environ.get("PAYMENT_COMMAND_QUEUE_URL")
                    )
                },
                request_id,
            )

        # Compatibility routes used by the reused V1 organizer workspace. They
        # still resolve every organization through the authenticated Cognito
        # subject and delegate writes to the same V2 event transaction.
        if route == "GET /organizer/events":
            auth = _authenticated(event)
            import boto3

            dynamodb = boto3.client("dynamodb")
            organizations = list_user_organizations(
                dynamodb,
                identity_table_name=_required_environment("IDENTITY_TABLE_NAME"),
                user_id=auth.subject,
            )
            events: list[dict[str, Any]] = []
            for organization in organizations:
                if organization.get("status") != "active":
                    continue
                events.extend(list_organization_events(
                    dynamodb,
                    core_table_name=_required_environment("CORE_TABLE_NAME"),
                    organization_id=organization["organizationId"],
                ))
            s3 = boto3.client("s3")
            return _response(200, [_compat_event_view(item, s3_client=s3) for item in events], request_id)

        if route in {"GET /organizer/events/{eventId}", "PUT /organizer/events/{eventId}"}:
            auth = _authenticated(event)
            import boto3

            dynamodb = boto3.client("dynamodb")
            core_table_name = _required_environment("CORE_TABLE_NAME")
            event_id = _path_value(event, "eventId")
            lookup = dynamodb.get_item(
                TableName=core_table_name,
                Key={"PK": {"S": f"UNIQUE#EVENT#{event_id}"}, "SK": {"S": "OWNER"}},
                ConsistentRead=True,
            ).get("Item")
            organization_id = _optional_text(lookup, "organizationId")
            if not organization_id:
                raise EventUnavailable("event is not available")
            require_organization_membership(
                dynamodb,
                identity_table_name=_required_environment("IDENTITY_TABLE_NAME"),
                auth=auth,
                organization_id=organization_id,
            )
            if route == "GET /organizer/events/{eventId}":
                events = list_organization_events(dynamodb, core_table_name=core_table_name, organization_id=organization_id)
                view = next((item for item in events if item.get("eventId") == event_id), None)
                if view is None:
                    raise EventUnavailable("event is not available")
                return _response(200, _compat_event_view(view, s3_client=boto3.client("s3")), request_id)

            result = _update_compat_event(
                dynamodb,
                core_table_name=core_table_name,
                organization_id=organization_id,
                event_id=event_id,
                draft=_compat_event_payload(_json_body(event)),
            )
            return _response(200, result, request_id)

        if route == "POST /organizer/events/{eventId}/banner":
            auth = _authenticated(event)
            import boto3

            dynamodb = boto3.client("dynamodb")
            s3 = boto3.client("s3")
            event_id = _path_value(event, "eventId")
            organization_id, meta = _organizer_event_context(dynamodb, event_id=event_id, auth=auth)
            content_type, extension, payload = _banner_upload(event)
            bucket = _required_environment("EVENT_MEDIA_BUCKET")
            key = f"events/{organization_id}/{event_id}/banner-{uuid.uuid4().hex}.{extension}"
            previous_key = _compatibility_from_item(meta).get("bannerKey")
            try:
                s3.put_object(
                    Bucket=bucket,
                    Key=key,
                    Body=payload,
                    ContentType=content_type,
                    ServerSideEncryption="AES256",
                )
                url = s3.generate_presigned_url(
                    "get_object",
                    Params={"Bucket": bucket, "Key": key},
                    ExpiresIn=3600,
                )
                _patch_event_compatibility(
                    dynamodb,
                    organization_id=organization_id,
                    event_id=event_id,
                    meta=meta,
                    updates={"bannerKey": key, "bannerUrl": url},
                )
            except Exception:
                try:
                    s3.delete_object(Bucket=bucket, Key=key)
                except Exception:
                    pass
                raise
            if isinstance(previous_key, str) and previous_key and previous_key != key:
                try:
                    s3.delete_object(Bucket=bucket, Key=previous_key)
                except Exception as cleanup_error:
                    print(json.dumps({"event": "event_banner_cleanup_failed", "requestId": request_id, **_safe_error_metadata(cleanup_error)}, sort_keys=True))
            return _response(201, {"url": url}, request_id)

        if route == "POST /organizer/events/ai/rewrite-description":
            auth = _authenticated(event)
            import boto3

            body = _json_body(event)
            organization_id = _bounded_text(body.get("organization_id"), "organization_id", 1, 160)
            description = _bounded_text(body.get("description"), "description", 3, 5000)
            require_organization_membership(
                boto3.client("dynamodb"),
                identity_table_name=_required_environment("IDENTITY_TABLE_NAME"),
                auth=auth,
                organization_id=organization_id,
            )
            # V2 keeps the same V1 contract even when no private model provider
            # is configured: the organizer can continue with their authored
            # copy and the UI can explain that no rewrite was applied.
            return _response(200, {"description": description, "used_original": True}, request_id)

        if route == "GET /organizer/event-options":
            auth = _authenticated(event)
            import boto3

            dynamodb = boto3.client("dynamodb")
            organizations = list_user_organizations(
                dynamodb,
                identity_table_name=_required_environment("IDENTITY_TABLE_NAME"),
                user_id=auth.subject,
            )
            options: list[dict[str, Any]] = []
            for organization in organizations:
                if organization.get("status") != "active":
                    continue
                options.extend({
                    "id": item["eventId"],
                    "name": item["name"],
                    "isArchived": item.get("status") == "archived",
                } for item in list_organization_events(
                    dynamodb,
                    core_table_name=_required_environment("CORE_TABLE_NAME"),
                    organization_id=organization["organizationId"],
                ))
            return _response(200, options, request_id)

        if route == "POST /organizer/events":
            auth = _authenticated(event)
            body = _json_body(event)
            organization_id = _bounded_text(body.get("organization_id"), "organization_id", 1, 160)
            import boto3

            dynamodb = boto3.client("dynamodb")
            require_organization_membership(
                dynamodb,
                identity_table_name=_required_environment("IDENTITY_TABLE_NAME"),
                auth=auth,
                organization_id=organization_id,
            )
            result = create_event(
                dynamodb,
                core_table_name=_required_environment("CORE_TABLE_NAME"),
                organization_id=organization_id,
                actor_id=auth.subject,
                draft=_compat_event_payload(body),
                sportpass_fee_paise=_environment_int("SPORTPASS_DEFAULT_FEE_PAISE", 0),
                fee_bearer=_required_environment("SPORTPASS_DEFAULT_FEE_BEARER"),
                pricing_policy_id=_required_environment("SPORTPASS_PRICING_POLICY_ID"),
                pricing_policy_version=_environment_int("SPORTPASS_PRICING_POLICY_VERSION", 1),
                idempotency_key=_header(event, "idempotency-key"),
            )
            return _response(200 if result.reused_idempotent_result else 201, {"id": result.event_id, **_event_result(result)}, request_id)

        if route == "POST /organizer/events/{eventId}/publish":
            auth = _authenticated(event)
            import boto3

            dynamodb = boto3.client("dynamodb")
            event_id = _path_value(event, "eventId")
            lookup = dynamodb.get_item(
                TableName=_required_environment("CORE_TABLE_NAME"),
                Key={"PK": {"S": f"UNIQUE#EVENT#{event_id}"}, "SK": {"S": "OWNER"}},
                ConsistentRead=True,
            ).get("Item")
            if not isinstance(lookup, dict) or not isinstance(lookup.get("organizationId"), dict):
                raise EventUnavailable("event is not available")
            organization_id = lookup["organizationId"].get("S")
            if not isinstance(organization_id, str) or not organization_id:
                raise EventUnavailable("event is not available")
            require_organization_membership(
                dynamodb,
                identity_table_name=_required_environment("IDENTITY_TABLE_NAME"),
                auth=auth,
                organization_id=organization_id,
            )
            result = publish_event(
                dynamodb,
                core_table_name=_required_environment("CORE_TABLE_NAME"),
                organization_id=organization_id,
                event_id=event_id,
            )
            return _response(200 if result.reused_idempotent_result else 202, _event_result(result), request_id)

        if route == "GET /organizer/events/{eventId}/dashboard":
            auth = _authenticated(event)
            import boto3

            dynamodb = boto3.client("dynamodb")
            core_table_name = _required_environment("CORE_TABLE_NAME")
            event_id = _path_value(event, "eventId")
            lookup = dynamodb.get_item(
                TableName=core_table_name,
                Key={"PK": {"S": f"UNIQUE#EVENT#{event_id}"}, "SK": {"S": "OWNER"}},
                ConsistentRead=True,
            ).get("Item")
            organization_id = _optional_text(lookup, "organizationId")
            if not organization_id:
                raise EventUnavailable("event is not available")
            require_organization_membership(
                dynamodb,
                identity_table_name=_required_environment("IDENTITY_TABLE_NAME"),
                auth=auth,
                organization_id=organization_id,
            )
            dashboard = get_organizer_event_dashboard(
                dynamodb,
                core_table_name=core_table_name,
                organization_id=organization_id,
                event_id=event_id,
            )
            dashboard["event"] = _compat_event_view(dashboard["event"], s3_client=boto3.client("s3"))
            return _response(200, dashboard, request_id)

        if route in {
            "GET /organizer/events/{eventId}/operational-features",
            "PUT /organizer/events/{eventId}/operational-features",
            "GET /organizer/events/{eventId}/payment-settings",
            "PUT /organizer/events/{eventId}/payment-settings",
            "POST /organizer/events/{eventId}/registration-status",
            "POST /organizer/events/{eventId}/archive",
            "GET /organizer/events/{eventId}/check-in-matrix",
            "GET /organizer/events/{eventId}/addons.csv",
            "POST /organizer/events/{eventId}/addons/ai-summary",
        }:
            auth = _authenticated(event)
            import boto3

            dynamodb = boto3.client("dynamodb")
            organization_id, meta = _organizer_event_context(
                dynamodb,
                event_id=_path_value(event, "eventId"),
                auth=auth,
            )
            compatibility = _compatibility_from_item(meta)
            if route == "GET /organizer/events/{eventId}/operational-features":
                return _response(200, _operational_features(compatibility), request_id)
            if route == "GET /organizer/events/{eventId}/check-in-matrix":
                return _response(
                    200,
                    _checkin_matrix(
                        dynamodb,
                        organization_id=organization_id,
                        event_id=_path_value(event, "eventId"),
                    ),
                    request_id,
                )
            if route == "GET /organizer/events/{eventId}/addons.csv":
                import csv
                from io import StringIO

                addons_config = compatibility.get("addonConfig") if isinstance(compatibility.get("addonConfig"), dict) else {}
                addons = addons_config.get("addons") if isinstance(addons_config.get("addons"), list) else []
                output = StringIO()
                writer = csv.writer(output)
                writer.writerow(["id", "name", "price_paise", "required", "active"])
                for addon in addons:
                    if isinstance(addon, dict):
                        writer.writerow([addon.get("id", ""), addon.get("name", ""), addon.get("price_paise", 0), addon.get("required", False), addon.get("active", True)])
                return _response(200, output.getvalue(), request_id)
            if route == "POST /organizer/events/{eventId}/addons/ai-summary":
                return _response(200, _addon_summary(_json_body(event)), request_id)
            if route == "GET /organizer/events/{eventId}/payment-settings":
                settings = compatibility.get("paymentSettings") if isinstance(compatibility.get("paymentSettings"), dict) else None
                return _response(
                    200,
                    {
                        "paymentDestinationStatus": compatibility.get("paymentDestinationStatus", "NOT_SUBMITTED"),
                        "paymentSettings": settings,
                    },
                    request_id,
                )
            if route == "PUT /organizer/events/{eventId}/operational-features":
                body = _json_body(event)
                features = {
                    "bibNumbersEnabled": _boolean(body.get("bib_numbers_enabled", body.get("bibNumbersEnabled", False)), "bib_numbers_enabled"),
                    "resultsEnabled": _boolean(body.get("results_enabled", body.get("resultsEnabled", False)), "results_enabled"),
                }
                _patch_event_compatibility(
                    dynamodb,
                    organization_id=organization_id,
                    event_id=_path_value(event, "eventId"),
                    meta=meta,
                    updates={"operationalFeatures": features},
                )
                return _response(200, features, request_id)
            if route == "PUT /organizer/events/{eventId}/payment-settings":
                body = _json_body(event)
                upi_id = _bounded_text(body.get("upi_id", body.get("upiId")), "upi_id", 3, 240)
                payee_name = _bounded_text(body.get("payee_name", body.get("payeeName")), "payee_name", 2, 240)
                instructions = _optional_bounded_text(body.get("instructions"), 0, 2000) or "Pay the exact amount using UPI, then submit your UTR/reference."
                _patch_event_compatibility(
                    dynamodb,
                    organization_id=organization_id,
                    event_id=_path_value(event, "eventId"),
                    meta=meta,
                    updates={
                        "paymentSettings": {"method": "DIRECT_UPI", "upiId": upi_id, "payeeName": payee_name, "instructions": instructions},
                        "paymentDestinationStatus": "UNDER_REVIEW",
                    },
                )
                return _response(200, {"paymentDestinationStatus": "UNDER_REVIEW"}, request_id)
            if route == "POST /organizer/events/{eventId}/registration-status":
                requested = _bounded_text(_json_body(event).get("status"), "status", 4, 6).lower()
                if requested not in {"open", "closed"}:
                    raise ValueError("registration status must be open or closed")
                state = _patch_event_compatibility(
                    dynamodb,
                    organization_id=organization_id,
                    event_id=_path_value(event, "eventId"),
                    meta=meta,
                    registration_open=requested == "open",
                )
                return _response(200, {"registrationStatus": "open" if state["registrationOpen"] else "closed"}, request_id)
            state = _patch_event_compatibility(
                dynamodb,
                organization_id=organization_id,
                event_id=_path_value(event, "eventId"),
                meta=meta,
                status="archived",
                registration_open=False,
                updates={"archivedAt": __import__("time").time()},
            )
            return _response(200, {"eventId": _path_value(event, "eventId"), "status": state["status"]}, request_id)

        if route in {
            "GET /organizer/events/{eventId}/checkpoints",
            "POST /organizer/events/{eventId}/checkpoints",
            "PUT /organizer/events/{eventId}/checkpoints/{checkpointId}",
            "DELETE /organizer/events/{eventId}/checkpoints/{checkpointId}",
        }:
            auth = _authenticated(event)
            import boto3

            dynamodb = boto3.client("dynamodb")
            core_table_name = _required_environment("CORE_TABLE_NAME")
            event_id = _path_value(event, "eventId")
            lookup = dynamodb.get_item(
                TableName=core_table_name,
                Key={"PK": {"S": f"UNIQUE#EVENT#{event_id}"}, "SK": {"S": "OWNER"}},
                ConsistentRead=True,
            ).get("Item")
            organization_id = _optional_text(lookup, "organizationId")
            if not organization_id:
                raise EventUnavailable("event is not available")
            require_organization_membership(
                dynamodb,
                identity_table_name=_required_environment("IDENTITY_TABLE_NAME"),
                auth=auth,
                organization_id=organization_id,
            )
            if route == "GET /organizer/events/{eventId}/checkpoints":
                return _response(200, list_event_checkpoints(dynamodb, core_table_name=core_table_name, organization_id=organization_id, event_id=event_id), request_id)
            if route == "POST /organizer/events/{eventId}/checkpoints":
                body = _json_body(event)
                result = create_event_checkpoint(
                    dynamodb,
                    core_table_name=core_table_name,
                    organization_id=organization_id,
                    event_id=event_id,
                    name=_bounded_text(body.get("name"), "name", 1, 160),
                    position=_optional_integer(body.get("position"), "position"),
                )
                return _response(201, result, request_id)
            checkpoint_id = _path_value(event, "checkpointId")
            if route == "PUT /organizer/events/{eventId}/checkpoints/{checkpointId}":
                body = _json_body(event)
                result = update_event_checkpoint(
                    dynamodb,
                    core_table_name=core_table_name,
                    organization_id=organization_id,
                    event_id=event_id,
                    checkpoint_id=checkpoint_id,
                    name=_bounded_text(body.get("name"), "name", 1, 160),
                    position=_integer(body.get("position"), "position", 1),
                )
                return _response(200, result, request_id)
            delete_event_checkpoint(
                dynamodb,
                core_table_name=core_table_name,
                organization_id=organization_id,
                event_id=event_id,
                checkpoint_id=checkpoint_id,
            )
            return _response(204, {}, request_id)

        if route == "GET /events/{eventId}":
            import boto3

            validate_query_keys(event.get("queryStringParameters"), set())
            dynamodb = boto3.client("dynamodb")
            view = get_public_event(
                dynamodb,
                core_table_name=_required_environment("CORE_TABLE_NAME"),
                event_id=_path_value(event, "eventId"),
            )
            return _response(
                200,
                _public_view(view, s3_client=boto3.client("s3")),
                request_id,
                cache_policy=CachePolicy.public_projection(),
                if_none_match=_optional_header(event, "if-none-match"),
            )

        if route == "GET /events":
            import boto3

            validate_query_keys(event.get("queryStringParameters"), {"limit", "cursor"})
            dynamodb = boto3.client("dynamodb")
            page = list_public_events(
                dynamodb,
                core_table_name=_required_environment("CORE_TABLE_NAME"),
                limit=_query_limit(event),
                start_key=_decode_cursor(_query_value(event, "cursor")),
            )
            s3 = boto3.client("s3")
            return _response(
                200,
                {
                    "events": [_public_view(view, s3_client=s3) for view in page.events],
                    "nextCursor": _encode_cursor(page.next_key),
                },
                request_id,
                cache_policy=CachePolicy.public_projection(),
                if_none_match=_optional_header(event, "if-none-match"),
            )

        if route in {
            "GET /events/{eventId}/results",
            "GET /events/{eventId}/announcements",
            "GET /events/{eventId}/number-list",
            "GET /events/{eventId}/start-list",
            "GET /events/{eventId}/race-results",
            "GET /events/{eventId}/standings",
            "GET /events/{eventId}/categories/{categoryId}/standings",
        }:
            import boto3

            dynamodb = boto3.client("dynamodb")
            view = get_public_event(
                dynamodb,
                core_table_name=_required_environment("CORE_TABLE_NAME"),
                event_id=_path_value(event, "eventId"),
            )
            event_view = _public_board_event(view)
            if route == "GET /events/{eventId}/announcements":
                return _response(200, {"event": event_view, "announcements": _public_announcements(view.compatibility)}, request_id)
            if route == "GET /events/{eventId}/number-list":
                return _response(
                    200,
                    _public_number_list(
                        dynamodb,
                        organization_id=view.organization_id,
                        event_id=view.event_id,
                        view=view,
                    ),
                    request_id,
                )
            if route == "GET /events/{eventId}/start-list":
                return _response(
                    200,
                    _public_start_list(
                        dynamodb,
                        organization_id=view.organization_id,
                        event_id=view.event_id,
                        view=view,
                    ),
                    request_id,
                    cache_policy=CachePolicy.public_projection(),
                )
            if route == "GET /events/{eventId}/race-results":
                return _response(200, _public_race_results(dynamodb, view), request_id)
            if route == "GET /events/{eventId}/standings":
                return _response(200, _competition_standings(view.compatibility, None, approved_only=True), request_id)
            if route == "GET /events/{eventId}/categories/{categoryId}/standings":
                return _response(200, _competition_standings(view.compatibility, _path_value(event, "categoryId"), approved_only=True), request_id)
            return _response(200, _public_results(view), request_id)

        if route in {
            "GET /organizer/events/{eventId}/start-list",
            "PUT /organizer/events/{eventId}/start-list",
            "POST /organizer/events/{eventId}/start-list/publish",
            "GET /organizer/events/{eventId}/start-list.csv",
        }:
            auth = _authenticated(event)
            import boto3

            dynamodb = boto3.client("dynamodb")
            event_id = _path_value(event, "eventId")
            organization_id, meta = _organizer_event_context(dynamodb, event_id=event_id, auth=auth)
            compatibility = _compatibility_from_item(meta)
            normalized_operations = _normalized_operations_enabled(meta)
            allocations, allocations_version = (
                _load_normalized_operation(
                    dynamodb,
                    organization_id=organization_id,
                    event_id=event_id,
                    kind="allocations",
                    default={"items": {}, "plan": None},
                )
                if normalized_operations
                else (_allocation_state(compatibility), 0)
            )
            try:
                event_date_epoch = _number_from_item(meta, "startsAtEpoch")
            except EventUnavailable:
                event_date_epoch = None
            rows = _race_registration_rows(
                dynamodb,
                organization_id=organization_id,
                event_id=event_id,
                compatibility=compatibility,
                event_date_epoch=event_date_epoch,
            )
            state, start_list_version = (
                _load_normalized_operation(
                    dynamodb,
                    organization_id=organization_id,
                    event_id=event_id,
                    kind="start_list",
                    default={"draft": None, "published": None, "history": []},
                )
                if normalized_operations
                else (_start_list_state(compatibility), 0)
            )
            event_name = _optional_text(meta, "name") or event_id
            event_date = _iso_date(event_date_epoch) if event_date_epoch is not None else None
            payload_kwargs = {
                "rows": rows,
                "allocations": allocations["items"],
                "state": state,
                "event_name": event_name,
                "event_date": event_date,
                "event_location": _allocation_location(compatibility),
                "number_label": _allocation_config(compatibility)["number_label"],
            }
            if route == "GET /organizer/events/{eventId}/start-list":
                return _response(200, _start_list_payload(**payload_kwargs), request_id)
            if route == "GET /organizer/events/{eventId}/start-list.csv":
                payload = _start_list_payload(**payload_kwargs)
                return _csv_response(_start_list_csv(payload), f"start-list-{event_id}.csv", request_id)

            if route == "PUT /organizer/events/{eventId}/start-list":
                body = _json_body(event)
                raw_entries = body.get("entries")
                if not isinstance(raw_entries, list) or len(raw_entries) > 2000:
                    raise ValueError("entries must be a list")
                by_id = _start_list_group_rows(rows)
                active_ids = {
                    registration_id
                    for registration_id, row in by_id.items()
                    if allocations["items"].get(registration_id, {}).get("status") != "withdrawn"
                }
                canonical_entries: list[dict[str, Any]] = []
                for index, raw_entry in enumerate(raw_entries, start=1):
                    if not isinstance(raw_entry, dict):
                        raise ValueError("each start-list entry must be an object")
                    registration_id = raw_entry.get("registrationId", raw_entry.get("registration_id"))
                    if not isinstance(registration_id, str) or registration_id not in active_ids:
                        raise EventUnavailable(f"start-list registration {registration_id or 'unknown'} is not active")
                    group_id = raw_entry.get("groupId", raw_entry.get("group_id"))
                    expected_group = category_group_id(by_id[registration_id])
                    if group_id != expected_group:
                        raise ValueError("start-list entries must stay in their category group")
                    position = raw_entry.get("position", index)
                    if isinstance(position, bool) or not isinstance(position, int) or position < 1:
                        raise ValueError("start-list position must be a positive integer")
                    canonical_entries.append({
                        "registrationId": registration_id,
                        "groupId": group_id,
                        "position": position,
                    })
                validation_errors = validate_start_list_entries(rows, allocations["items"], canonical_entries)
                if validation_errors:
                    raise EventConflict("; ".join(validation_errors[:3]))
                raw_groups = body.get("groups", [])
                if not isinstance(raw_groups, list) or len(raw_groups) > 100:
                    raise ValueError("groups must be a list")
                group_ids = []
                for raw_group in raw_groups:
                    if not isinstance(raw_group, dict) or not isinstance(raw_group.get("id"), str):
                        raise ValueError("each start-list group must have an id")
                    group_id = raw_group["id"]
                    if group_id in group_ids:
                        raise ValueError("start-list groups cannot be duplicated")
                    group_ids.append(group_id)
                for entry in canonical_entries:
                    if entry["groupId"] not in group_ids:
                        group_ids.append(entry["groupId"])
                groups_by_id = {category_group_id(row): row for row in rows}
                canonical_groups = []
                for group_position, group_id in enumerate(group_ids, start=1):
                    source = groups_by_id.get(group_id)
                    if not source:
                        raise ValueError("start-list group is not available")
                    canonical_groups.append({
                        "id": group_id,
                        "label": source.get("categoryName") or "General admission",
                        "categoryId": source.get("categoryId"),
                        "position": group_position,
                    })
                import time

                now = _iso_timestamp(int(time.time()))
                previous_version = state.get("draft", {}).get("version", 0) if isinstance(state.get("draft"), dict) else 0
                state["draft"] = {
                    "version": previous_version + 1,
                    "sortRules": normalize_sort_rules(body.get("sortRules", body.get("sort_rules"))),
                    "groups": canonical_groups,
                    "entries": canonical_entries,
                    "updatedAt": now,
                    "updatedBy": auth.subject,
                }
                state["history"].append({
                    "action": "draft_saved",
                    "version": previous_version + 1,
                    "changedAt": now,
                    "changedBy": auth.subject,
                })
                state["history"] = state["history"][-2000:]
                if normalized_operations:
                    start_list_version = _save_normalized_operation(
                        dynamodb,
                        organization_id=organization_id,
                        event_id=event_id,
                        kind="start_list",
                        state=state,
                        expected_version=start_list_version,
                        actor_id=auth.subject,
                        operation_version_guard=("allocations", allocations_version),
                    )
                else:
                    _patch_event_compatibility(dynamodb, organization_id=organization_id, event_id=event_id, meta=meta, updates={"startList": state})
                updated_payload = _start_list_payload(**{**payload_kwargs, "state": state})
                return _response(200, updated_payload, request_id)

            draft = _effective_start_list_draft(state, rows, allocations["items"])
            draft_entries = draft.get("entries", []) if isinstance(draft.get("entries"), list) else []
            validation_errors = validate_start_list_entries(rows, allocations["items"], draft_entries)
            active_rows = [
                row for row in rows
                if allocations["items"].get(str(row.get("registrationId")), {}).get("status") != "withdrawn"
            ]
            missing_bibs = [
                row.get("participantName") or row.get("registrationId")
                for row in active_rows
                if allocations["items"].get(str(row.get("registrationId")), {}).get("status") != "published"
                or not isinstance(allocations["items"].get(str(row.get("registrationId")), {}).get("allocationNumber"), int)
            ]
            if validation_errors or missing_bibs:
                messages = validation_errors + ([f"{len(missing_bibs)} participant(s) need published bib numbers first"] if missing_bibs else [])
                raise EventConflict("; ".join(messages[:3]))
            import time

            now = _iso_timestamp(int(time.time()))
            published_entries = []
            by_id = _start_list_group_rows(rows)
            for raw_entry in draft_entries:
                registration_id = raw_entry.get("registrationId")
                source = by_id.get(registration_id, {})
                allocation = allocations["items"].get(registration_id, {})
                group = next((item for item in draft.get("groups", []) if item.get("id") == raw_entry.get("groupId")), {})
                published_entries.append({
                    "registrationId": registration_id,
                    "groupId": raw_entry.get("groupId"),
                    "groupLabel": group.get("label") or source.get("categoryName") or "General admission",
                    "position": raw_entry.get("position"),
                    "participantName": source.get("participantName") or "Participant",
                    "categoryId": source.get("categoryId"),
                    "categoryName": source.get("categoryName"),
                    "registrationReference": source.get("registrationReference"),
                    "bibNumber": allocation.get("allocationNumber"),
                })
            state["published"] = {
                "version": (state.get("published", {}).get("version", 0) if isinstance(state.get("published"), dict) else 0) + 1,
                "publishedAt": now,
                "publishedBy": auth.subject,
                "groups": draft.get("groups", []),
                "entries": published_entries,
            }
            state["history"].append({
                "action": "published",
                "version": state["published"]["version"],
                "publishedAt": now,
                "publishedBy": auth.subject,
            })
            state["history"] = state["history"][-2000:]
            if normalized_operations:
                start_list_version = _save_normalized_operation(
                    dynamodb,
                    organization_id=organization_id,
                    event_id=event_id,
                    kind="start_list",
                    state=state,
                    expected_version=start_list_version,
                    actor_id=auth.subject,
                    operation_version_guard=("allocations", allocations_version),
                )
            else:
                _patch_event_compatibility(dynamodb, organization_id=organization_id, event_id=event_id, meta=meta, updates={"startList": state})
            return _response(200, _start_list_payload(**{**payload_kwargs, "state": state}), request_id)

        if route in {
            "GET /organizer/events/{eventId}/allocations",
            "GET /organizer/events/{eventId}/allocations/summary",
            "GET /organizer/events/{eventId}/allocations/reconciliation",
            "GET /organizer/events/{eventId}/allocations.csv",
            "POST /organizer/events/{eventId}/allocations/batch",
            "POST /organizer/events/{eventId}/allocations/unassign",
            "POST /organizer/events/{eventId}/allocations/bulk-unassign",
            "POST /organizer/events/{eventId}/allocations/auto-assign",
            "POST /organizer/events/{eventId}/allocations/publish",
            "PATCH /organizer/events/{eventId}/allocations/{registrationId}",
            "GET /organizer/events/{eventId}/allocations/history",
            "GET /organizer/events/{eventId}/allocations/sport-config",
        }:
            auth = _authenticated(event)
            import boto3

            dynamodb = boto3.client("dynamodb")
            event_id = _path_value(event, "eventId")
            organization_id, meta = _organizer_event_context(dynamodb, event_id=event_id, auth=auth)
            compatibility = _compatibility_from_item(meta)
            normalized_operations = _normalized_operations_enabled(meta)
            allocations, allocations_version = (
                _load_normalized_operation(
                    dynamodb,
                    organization_id=organization_id,
                    event_id=event_id,
                    kind="allocations",
                    default={"items": {}, "plan": None},
                )
                if normalized_operations
                else (_allocation_state(compatibility), 0)
            )
            try:
                event_date_epoch = _number_from_item(meta, "startsAtEpoch")
            except EventUnavailable:
                event_date_epoch = None
            rows = _allocation_views(
                dynamodb,
                organization_id=organization_id,
                event_id=event_id,
                compatibility=compatibility,
                allocations=allocations,
                event_date_epoch=event_date_epoch,
            )

            def save_allocations_state() -> None:
                nonlocal allocations_version
                if normalized_operations:
                    allocations_version = _save_normalized_operation(
                        dynamodb,
                        organization_id=organization_id,
                        event_id=event_id,
                        kind="allocations",
                        state=allocations,
                        expected_version=allocations_version,
                        actor_id=auth.subject,
                    )
                else:
                    _patch_event_compatibility(
                        dynamodb,
                        organization_id=organization_id,
                        event_id=event_id,
                        meta=meta,
                        updates={"allocations": allocations},
                    )

            if route == "GET /organizer/events/{eventId}/allocations":
                return _response(200, rows, request_id)
            if route == "GET /organizer/events/{eventId}/allocations/summary":
                return _response(200, _allocation_summary(rows), request_id)
            if route == "GET /organizer/events/{eventId}/allocations/reconciliation":
                return _response(200, allocation_reconciliation(rows, allocations["items"], plan=allocations.get("plan")), request_id)
            if route == "GET /organizer/events/{eventId}/allocations.csv":
                event_name = _optional_text(meta, "name") or event_id
                try:
                    event_date = _iso_date(_number_from_item(meta, "startsAtEpoch"))
                except EventUnavailable:
                    event_date = None
                return _csv_response(
                    _allocation_csv(
                        rows,
                        event_name=event_name,
                        event_date=event_date,
                        event_location=_allocation_location(compatibility),
                    ),
                    f"allocations-{event_id}.csv",
                    request_id,
                )
            if route == "GET /organizer/events/{eventId}/allocations/history":
                history = [
                    {
                        **entry,
                        "registration_reference": next((row.get("registration_reference") for row in rows if row["id"] == entry.get("registration_id")), None) or entry.get("registration_reference") or (
                            display_registration_reference(entry["registration_id"])
                            if isinstance(entry.get("registration_id"), str)
                            else None
                        ),
                    }
                    for entry in allocations["history"]
                ]
                return _response(200, history, request_id)
            if route == "GET /organizer/events/{eventId}/allocations/sport-config":
                return _response(200, _allocation_config(compatibility), request_id)
            if route == "POST /organizer/events/{eventId}/allocations/batch":
                body = _json_body(event)
                assignments = body.get("assignments")
                if not isinstance(assignments, list) or len(assignments) > 1000:
                    raise ValueError("assignments must be a list")
                by_id = {row["id"]: row for row in rows}
                requested: list[tuple[str, int, dict[str, Any]]] = []
                requested_ids: set[str] = set()
                errors: list[str] = []
                for assignment in assignments:
                    if not isinstance(assignment, dict):
                        errors.append("assignment must be an object")
                        continue
                    registration_id = assignment.get("registration_id", assignment.get("registrationId"))
                    number = assignment.get("allocation_number", assignment.get("allocationNumber"))
                    if not isinstance(registration_id, str) or registration_id not in by_id:
                        errors.append(f"registration {registration_id or 'unknown'} is not available")
                        continue
                    if registration_id in requested_ids:
                        errors.append(f"registration {registration_id} appears more than once")
                        continue
                    try:
                        number = _positive_integer(number, "allocation_number")
                    except ValueError as error:
                        errors.append(str(error))
                        continue
                    saved = allocations["items"].get(registration_id, {})
                    if isinstance(saved, dict) and saved.get("status") == "withdrawn":
                        errors.append(f"registration {registration_id} is withdrawn")
                        continue
                    previous_number = saved.get("allocationNumber") if isinstance(saved, dict) else None
                    safety_error = allocation_change_error(
                        check_in_status=by_id[registration_id].get("check_in_status"),
                        current_number=previous_number if isinstance(previous_number, int) else None,
                        new_number=number,
                    )
                    if safety_error:
                        errors.append(f"registration {registration_id}: {safety_error}")
                        continue
                    requested_ids.add(registration_id)
                    requested.append((registration_id, number, saved if isinstance(saved, dict) else {}))

                requested_numbers = [number for _, number, _ in requested]
                valid_requested = requested
                if len(requested_numbers) != len(set(requested_numbers)):
                    errors.append("batch contains duplicate allocation numbers")
                    valid_requested = []
                else:
                    existing_owners = {
                        item["allocationNumber"]: registration_id
                        for registration_id, item in allocations["items"].items()
                        if isinstance(item, dict) and item.get("status") != "withdrawn" and isinstance(item.get("allocationNumber"), int)
                    }
                    retired_numbers = {
                        item.get("retiredNumber")
                        for item in allocations["items"].values()
                        if isinstance(item, dict) and isinstance(item.get("retiredNumber"), int)
                    }
                    for registration_id, number, _ in requested:
                        owner = existing_owners.get(number)
                        if owner is not None and owner != registration_id and owner not in requested_ids:
                            errors.append(f"allocation number {number} is already assigned")
                        elif number in retired_numbers and owner != registration_id:
                            errors.append(f"allocation number {number} is reserved from reuse")
                    # A batch is one user action: do not partially apply it.
                    if errors:
                        valid_requested = []
                valid_requested_ids = {registration_id for registration_id, _, _ in valid_requested}
                used = {
                    number
                    for registration_id, item in allocations["items"].items()
                    if registration_id not in valid_requested_ids and isinstance(item, dict)
                    for number in (
                        ([item.get("allocationNumber")] if item.get("status") != "withdrawn" else [])
                        + [item.get("retiredNumber")]
                    )
                    if isinstance(number, int)
                }
                if valid_requested and any(number in used for _, number, _ in valid_requested):
                    errors.append("one or more allocation numbers are already assigned")
                    valid_requested = []
                assigned = 0
                skipped = 0
                previous_numbers: dict[str, int | None] = {}
                applied_assignments: list[dict[str, Any]] = []
                for registration_id, number, previous in valid_requested:
                    previous_number = previous.get("allocationNumber") if isinstance(previous, dict) else None
                    previous_numbers.setdefault(registration_id, previous_number)
                    used.add(number)
                    allocations["items"][registration_id] = {
                        "allocationNumber": number,
                        "status": "draft",
                        "assignedAt": previous.get("assignedAt") if isinstance(previous, dict) else None,
                        "updatedAt": _iso_timestamp(int(__import__("time").time())),
                        "allocationVersion": (previous.get("allocationVersion", 0) if isinstance(previous, dict) and isinstance(previous.get("allocationVersion", 0), int) else 0) + 1,
                    }
                    applied_assignments.append({"registration_id": registration_id, "allocation_number": number})
                    assigned += 1
                skipped = max(0, len(assignments) - assigned)
                allocations["history"].extend(_allocation_history_rows(auth.subject, rows, applied_assignments, allocations, previous_numbers))
                if assigned:
                    save_allocations_state()
                return _response(200, {"total_processed": len(assignments), "assigned": assigned, "skipped": skipped, "errors": errors}, request_id)
            if route in {
                "POST /organizer/events/{eventId}/allocations/unassign",
                "POST /organizer/events/{eventId}/allocations/bulk-unassign",
            }:
                body = _json_body(event)
                raw_registration_ids = body.get("registration_ids", body.get("registrationIds"))
                if (
                    not isinstance(raw_registration_ids, list)
                    or not raw_registration_ids
                    or len(raw_registration_ids) > 1000
                    or any(not isinstance(registration_id, str) or not registration_id.strip() for registration_id in raw_registration_ids)
                ):
                    raise ValueError("registration_ids must contain between 1 and 1000 registration ids")
                registration_ids = [registration_id.strip() for registration_id in raw_registration_ids]
                if len(set(registration_ids)) != len(registration_ids):
                    raise ValueError("registration_ids must not contain duplicates")
                expected_versions = body.get("expected_allocation_versions", body.get("expectedAllocationVersions"))
                if expected_versions is not None and not isinstance(expected_versions, dict):
                    raise ValueError("expected_allocation_versions must be an object")
                reason = body.get("reason")
                if reason is not None and (not isinstance(reason, str) or not 3 <= len(reason.strip()) <= 240):
                    raise ValueError("reason must be between 3 and 240 characters")
                reason_text = reason.strip() if isinstance(reason, str) else "Organizer bulk unassigned bibs"

                by_id = {row["id"]: row for row in rows}
                missing = [registration_id for registration_id in registration_ids if registration_id not in by_id]
                if missing:
                    raise EventUnavailable("one or more registrations are not available")

                now = _iso_timestamp(int(__import__("time").time()))
                updates: list[tuple[str, dict[str, Any], int]] = []
                for registration_id in registration_ids:
                    row = by_id[registration_id]
                    previous = allocations["items"].get(registration_id, {})
                    previous = previous if isinstance(previous, dict) else {}
                    current_version = previous.get("allocationVersion", 0) if isinstance(previous.get("allocationVersion", 0), int) else 0
                    if isinstance(expected_versions, dict) and registration_id in expected_versions:
                        expected_version = expected_versions[registration_id]
                        if isinstance(expected_version, bool) or not isinstance(expected_version, int) or expected_version < 0:
                            raise ValueError("expected_allocation_versions values must be non-negative integers")
                        if expected_version != current_version:
                            raise EventConflict("allocation changed; refresh the list and try again")
                    current_number = previous.get("allocationNumber") if isinstance(previous.get("allocationNumber"), int) else None
                    if current_number is None:
                        raise EventConflict(f"registration {registration_id} has no assigned number")
                    safety_error = allocation_change_error(
                        check_in_status=row.get("check_in_status"),
                        current_number=current_number,
                        requested_status="unassigned",
                    )
                    if safety_error:
                        raise EventConflict(f"registration {registration_id}: {safety_error}")
                    updates.append((registration_id, previous, current_number))

                history_entries = []
                for registration_id, previous, old_number in updates:
                    allocations["items"][registration_id] = {
                        "allocationNumber": None,
                        "status": "unassigned",
                        "assignedAt": previous.get("assignedAt"),
                        "updatedAt": now,
                        "allocationVersion": (previous.get("allocationVersion", 0) if isinstance(previous.get("allocationVersion", 0), int) else 0) + 1,
                        **({"retiredNumber": previous.get("retiredNumber")} if isinstance(previous.get("retiredNumber"), int) else {}),
                    }
                    registration_reference = by_id[registration_id].get("registration_reference") or display_registration_reference(registration_id)
                    history_entries.append({
                        "id": f"allocation-history-{uuid.uuid4().hex}",
                        "registration_id": registration_id,
                        "registration_reference": registration_reference,
                        "old_number": old_number,
                        "new_number": None,
                        "changed_by_user_id": auth.subject,
                        "changed_by_user_name": None,
                        "changed_at": now,
                        "reason": reason_text,
                    })
                allocations["history"] = (allocations.get("history", []) + history_entries)[-2000:]
                save_allocations_state()
                return _response(200, {"total_processed": len(registration_ids), "unassigned": len(registration_ids), "skipped": 0, "errors": []}, request_id)
            if route == "POST /organizer/events/{eventId}/allocations/auto-assign":
                body = _json_body(event)
                start_number = _positive_integer(body.get("start_number", body.get("startNumber")), "start_number")
                end_number = _positive_integer(body.get("end_number", body.get("endNumber")), "end_number")
                if end_number < start_number:
                    raise ValueError("end_number must be greater than or equal to start_number")
                rule = body.get("rule", "registration_date")
                if not isinstance(rule, str):
                    raise ValueError("rule must be a string")
                category_name = body.get("category_name", body.get("categoryName"))
                if category_name is not None and not isinstance(category_name, str):
                    raise ValueError("category_name must be a string or null")
                raw_registration_ids = body.get("registration_ids", body.get("registrationIds"))
                registration_ids: set[str] | None = None
                if raw_registration_ids is not None:
                    if not isinstance(raw_registration_ids, list) or any(not isinstance(value, str) or not value for value in raw_registration_ids):
                        raise ValueError("registration_ids must be a list of registration ids")
                    registration_ids = set(raw_registration_ids)
                    available_ids = {row["id"] for row in rows}
                    if registration_ids - available_ids:
                        raise EventUnavailable("one or more registrations are not available")
                result = build_auto_assignments(
                    rows,
                    allocations["items"],
                    start_number=start_number,
                    end_number=end_number,
                    rule=rule,
                    category_name=category_name,
                    registration_ids=registration_ids,
                )
                import time

                now = _iso_timestamp(int(time.time()))
                previous_numbers: dict[str, int | None] = {}
                for assignment in result["assignments"]:
                    registration_id = assignment["registration_id"]
                    previous = allocations["items"].get(registration_id, {})
                    previous_numbers[registration_id] = previous.get("allocationNumber") if isinstance(previous, dict) else None
                    allocations["items"][registration_id] = {
                        "allocationNumber": assignment["allocation_number"],
                        "status": "draft",
                        "assignedAt": previous.get("assignedAt") if isinstance(previous, dict) else now,
                        "updatedAt": now,
                        "allocationVersion": (previous.get("allocationVersion", 0) if isinstance(previous, dict) and isinstance(previous.get("allocationVersion", 0), int) else 0) + 1,
                    }
                allocations["plan"] = {
                    "startNumber": start_number,
                    "endNumber": end_number,
                    "rule": rule,
                    "preserveExisting": True,
                    "categoryName": category_name,
                    "registrationIds": sorted(registration_ids) if registration_ids is not None else None,
                    "updatedAt": now,
                }
                if result["assignments"] or result["skipped"] or allocations.get("plan"):
                    allocations["history"].extend(_allocation_history_rows(auth.subject, rows, result["assignments"], allocations, previous_numbers, reason=f"auto_assign:{rule}"))
                    save_allocations_state()
                return _response(200, {**result, "assigned": len(result["assignments"]), "skipped_count": len(result["skipped"])}, request_id)
            if route == "POST /organizer/events/{eventId}/allocations/publish":
                publish_body = _json_body(event)
                notify = publish_body.get("notify_participants", publish_body.get("notifyParticipants", False))
                if not isinstance(notify, bool):
                    raise ValueError("notify_participants must be a boolean")
                reconciliation = allocation_reconciliation(rows, allocations["items"], plan=allocations.get("plan"))
                if not reconciliation["ready_for_publish"]:
                    raise EventConflict("resolve allocation conflicts and assign every active participant before publishing")
                previous_published = sum(1 for item in allocations["items"].values() if isinstance(item, dict) and item.get("status") == "published")
                for item in allocations["items"].values():
                    if isinstance(item, dict) and item.get("status") != "withdrawn" and isinstance(item.get("allocationNumber"), int):
                        item["status"] = "published"
                        item["updatedAt"] = _iso_timestamp(int(__import__("time").time()))
                        item["allocationVersion"] = (item.get("allocationVersion", 0) if isinstance(item.get("allocationVersion", 0), int) else 0) + 1
                save_allocations_state()
                return _response(200, {"total_published": sum(1 for item in allocations["items"].values() if isinstance(item, dict) and item.get("status") == "published"), "previous_published_count": previous_published, "notify_sent": False if notify else False}, request_id)
            registration_id = _path_value(event, "registrationId")
            if registration_id not in {row["id"] for row in rows}:
                raise EventUnavailable("registration is not available")
            body = _json_body(event)
            row = next(row for row in rows if row["id"] == registration_id)
            previous = allocations["items"].get(registration_id, {})
            registration_reference = next(row["registration_reference"] for row in rows if row["id"] == registration_id)
            previous = previous if isinstance(previous, dict) else {}
            now = _iso_timestamp(int(__import__("time").time()))
            requested_status = body.get("status")
            reason = body.get("reason")
            expected_allocation_version = body.get("expected_allocation_version", body.get("expectedAllocationVersion"))
            if expected_allocation_version is not None:
                if isinstance(expected_allocation_version, bool) or not isinstance(expected_allocation_version, int) or expected_allocation_version < 0:
                    raise ValueError("expected_allocation_version must be a non-negative integer")
                current_allocation_version = previous.get("allocationVersion", 0) if isinstance(previous.get("allocationVersion", 0), int) else 0
                if expected_allocation_version != current_allocation_version:
                    raise EventConflict("allocation changed; refresh the list and try again")
            if reason is not None and (not isinstance(reason, str) or not 3 <= len(reason.strip()) <= 240):
                raise ValueError("reason must be between 3 and 240 characters")
            if requested_status is not None:
                if requested_status not in {"unassigned", "withdrawn"}:
                    raise ValueError("status must be unassigned or withdrawn")
                safety_error = allocation_change_error(
                    check_in_status=row.get("check_in_status"),
                    current_number=previous.get("allocationNumber") if isinstance(previous.get("allocationNumber"), int) else None,
                    requested_status=requested_status,
                )
                if safety_error:
                    raise EventConflict(safety_error)
                old_number = previous.get("allocationNumber") if isinstance(previous.get("allocationNumber"), int) else None
                allocations["items"][registration_id] = {
                    "allocationNumber": None,
                    "status": requested_status,
                    "assignedAt": previous.get("assignedAt"),
                    "updatedAt": now,
                    "allocationVersion": (previous.get("allocationVersion", 0) if isinstance(previous.get("allocationVersion", 0), int) else 0) + 1,
                    **({"retiredNumber": previous.get("retiredNumber")} if isinstance(previous.get("retiredNumber"), int) else {}),
                    **({"retiredNumber": old_number} if requested_status == "withdrawn" and previous.get("status") == "published" and old_number is not None else {}),
                    **({"withdrawnReason": reason.strip(), "withdrawnAt": now} if requested_status == "withdrawn" else {}),
                }
                entry = {"id": f"allocation-history-{uuid.uuid4().hex}", "registration_id": registration_id, "registration_reference": registration_reference, "old_number": old_number, "new_number": None, "changed_by_user_id": auth.subject, "changed_by_user_name": None, "changed_at": now, "reason": reason.strip() if isinstance(reason, str) else requested_status}
                allocations["history"].append(entry)
            else:
                number = _positive_integer(body.get("new_number", body.get("newNumber")), "new_number")
                safety_error = allocation_change_error(
                    check_in_status=row.get("check_in_status"),
                    current_number=previous.get("allocationNumber") if isinstance(previous.get("allocationNumber"), int) else None,
                    new_number=number,
                )
                if safety_error:
                    raise EventConflict(safety_error)
                used = {
                    number
                    for key, item in allocations["items"].items()
                    if key != registration_id and isinstance(item, dict)
                    for number in (([item.get("allocationNumber")] if item.get("status") != "withdrawn" else []) + [item.get("retiredNumber")])
                    if isinstance(number, int)
                }
                if number in used:
                    raise EventConflict("allocation number is already assigned")
                allocations["items"][registration_id] = {"allocationNumber": number, "status": "draft", "assignedAt": previous.get("assignedAt") or now, "updatedAt": now, "allocationVersion": (previous.get("allocationVersion", 0) if isinstance(previous.get("allocationVersion", 0), int) else 0) + 1}
                allocations["history"].append({"id": f"allocation-history-{uuid.uuid4().hex}", "registration_id": registration_id, "registration_reference": registration_reference, "old_number": previous.get("allocationNumber"), "new_number": number, "changed_by_user_id": auth.subject, "changed_by_user_name": None, "changed_at": now, **({"reason": reason.strip()} if isinstance(reason, str) else {})})
            save_allocations_state()
            updated = next(row for row in _allocation_views(dynamodb, organization_id=organization_id, event_id=event_id, compatibility=compatibility, allocations=allocations, event_date_epoch=event_date_epoch) if row["id"] == registration_id)
            return _response(200, updated, request_id)

        if route in {
            "GET /organizer/events/{eventId}/race-results",
            "POST /organizer/events/{eventId}/race-results",
            "POST /organizer/events/{eventId}/race-results/publish",
            "POST /organizer/events/{eventId}/race-results/unpublish",
        }:
            auth = _authenticated(event)
            import boto3

            dynamodb = boto3.client("dynamodb")
            event_id = _path_value(event, "eventId")
            organization_id, meta = _organizer_event_context(dynamodb, event_id=event_id, auth=auth)
            compatibility = _compatibility_from_item(meta)
            normalized_operations = _normalized_operations_enabled(meta)
            allocations = (
                _load_normalized_operation(
                    dynamodb,
                    organization_id=organization_id,
                    event_id=event_id,
                    kind="allocations",
                    default={"items": {}, "plan": None},
                )[0]
                if normalized_operations
                else _allocation_state(compatibility)
            )
            if route == "GET /organizer/events/{eventId}/race-results":
                return _response(200, _organizer_race_results(dynamodb, organization_id=organization_id, event_id=event_id, compatibility=compatibility, allocations=allocations, event_name=_optional_text(meta, "name"), sport=_optional_text(meta, "sport")), request_id)
            state = _race_result_state(compatibility)
            if route == "POST /organizer/events/{eventId}/race-results":
                body = _json_body(event)
                incoming = body.get("entries")
                if not isinstance(incoming, list) or len(incoming) > 2000:
                    raise ValueError("entries must be a list")
                category_scope = body.get("categoryId", body.get("category_id"))
                if category_scope is not None and not isinstance(category_scope, str):
                    raise ValueError("categoryId must be a string or null")
                valid_rows = _race_registration_rows(dynamodb, organization_id=organization_id, event_id=event_id, compatibility=compatibility)
                valid_ids = {row["registrationId"] for row in valid_rows}
                saved = [item for item in state["entries"] if category_scope is None or item.get("categoryId") == category_scope]
                replacements = []
                for item in incoming:
                    if not isinstance(item, dict):
                        raise ValueError("result entry must be an object")
                    registration_id = item.get("registrationId", item.get("registration_id"))
                    if not isinstance(registration_id, str) or registration_id not in valid_ids:
                        raise EventUnavailable("result registration is not available")
                    result_status = item.get("resultStatus", item.get("result_status"))
                    if result_status not in {"Finished", "DNS", "DNF", "DSQ"}:
                        raise ValueError("resultStatus is invalid")
                    finish = item.get("finishTimeHhmmss", item.get("finish_time_hhmmss"))
                    if finish is not None and not isinstance(finish, str):
                        raise ValueError("finishTimeHhmmss must be a string or null")
                    if result_status == "Finished" and not _valid_hhmmss(finish):
                        raise ValueError("Finished results require a valid HH:MM:SS time")
                    source = next(row for row in valid_rows if row["registrationId"] == registration_id)
                    replacements.append({"registrationId": registration_id, "participantId": source["participantId"], "categoryId": source["categoryId"], "categoryName": source["categoryName"], "resultStatus": result_status, "finishTimeHhmmss": finish if result_status == "Finished" else None})
                state["entries"] = [item for item in state["entries"] if category_scope is not None and item.get("categoryId") != category_scope]
                state["entries"].extend(replacements)
                if category_scope is None:
                    state["publishedCategories"] = []
                else:
                    state["publishedCategories"] = [item for item in state["publishedCategories"] if item != category_scope]
                _patch_event_compatibility(dynamodb, organization_id=organization_id, event_id=event_id, meta=meta, updates={"raceResults": state})
                return _response(200, _organizer_race_results(dynamodb, organization_id=organization_id, event_id=event_id, compatibility={**compatibility, "raceResults": state}, allocations=allocations, event_name=_optional_text(meta, "name"), sport=_optional_text(meta, "sport")), request_id)
            category_scope = _query_value(event, "category_id")
            categories = {row["categoryId"] for row in _race_registration_rows(dynamodb, organization_id=organization_id, event_id=event_id, compatibility=compatibility)}
            if category_scope is not None and category_scope not in categories:
                raise EventUnavailable("result category is not available")
            if route.endswith("/publish"):
                requested = categories if category_scope is None else {category_scope}
                state["publishedCategories"] = sorted(set(state["publishedCategories"]) | requested)
            else:
                if category_scope is None:
                    state["publishedCategories"] = []
                else:
                    state["publishedCategories"] = [item for item in state["publishedCategories"] if item != category_scope]
            _patch_event_compatibility(dynamodb, organization_id=organization_id, event_id=event_id, meta=meta, updates={"raceResults": state})
            return _response(200, _organizer_race_results(dynamodb, organization_id=organization_id, event_id=event_id, compatibility={**compatibility, "raceResults": state}, allocations=allocations, event_name=_optional_text(meta, "name"), sport=_optional_text(meta, "sport")), request_id)

        if route in {
            "GET /organizer/events/{eventId}/tournament-format",
            "PUT /organizer/events/{eventId}/tournament-format",
            "GET /organizer/events/{eventId}/courts",
            "POST /organizer/events/{eventId}/courts",
            "PUT /organizer/events/{eventId}/courts/{courtId}",
            "DELETE /organizer/events/{eventId}/courts/{courtId}",
            "GET /organizer/events/{eventId}/scoring-config",
            "PUT /organizer/events/{eventId}/categories/{categoryId}/scoring-config",
            "GET /organizer/events/{eventId}/categories/{categoryId}/team-scoring",
            "PUT /organizer/events/{eventId}/categories/{categoryId}/team-scoring",
            "GET /organizer/events/{eventId}/tournament-rounds",
            "PUT /organizer/events/{eventId}/categories/{categoryId}/tournament-rounds",
            "GET /organizer/events/{eventId}/match-entries",
            "GET /organizer/events/{eventId}/matches",
            "POST /organizer/events/{eventId}/matches/conflicts",
            "POST /organizer/events/{eventId}/matches",
            "PUT /organizer/events/{eventId}/matches/{matchId}",
            "DELETE /organizer/events/{eventId}/matches/{matchId}",
            "GET /organizer/events/{eventId}/matches/{matchId}/bouts",
            "POST /organizer/events/{eventId}/matches/{matchId}/bouts",
            "PUT /organizer/events/{eventId}/matches/{matchId}/bouts/{boutId}",
            "DELETE /organizer/events/{eventId}/matches/{matchId}/bouts/{boutId}",
            "PUT /organizer/events/{eventId}/matches/{matchId}/result-approval",
            "GET /organizer/events/{eventId}/categories/{categoryId}/standings",
        }:
            auth = _authenticated(event)
            import boto3

            dynamodb = boto3.client("dynamodb")
            event_id = _path_value(event, "eventId")
            organization_id, meta = _organizer_event_context(dynamodb, event_id=event_id, auth=auth)
            compatibility = _compatibility_from_item(meta)
            state = _competition_state(compatibility)

            if route == "GET /organizer/events/{eventId}/tournament-format":
                return _response(200, {"tournament_format": state["tournamentFormat"]}, request_id)
            if route == "PUT /organizer/events/{eventId}/tournament-format":
                tournament_format = _bounded_text(_json_body(event).get("tournament_format"), "tournament_format", 6, 20)
                if tournament_format not in {"league", "knockout", "league_knockout"}:
                    raise ValueError("tournament_format is invalid")
                state["tournamentFormat"] = tournament_format
                sport_config = compatibility.get("sportConfig") if isinstance(compatibility.get("sportConfig"), dict) else {}
                sport_config["tournament_format"] = tournament_format
                _patch_event_compatibility(dynamodb, organization_id=organization_id, event_id=event_id, meta=meta, updates={"competition": state, "sportConfig": sport_config})
                return _response(200, {"tournament_format": tournament_format}, request_id)

            if route == "GET /organizer/events/{eventId}/courts":
                return _response(200, state["courts"], request_id)
            if route in {"POST /organizer/events/{eventId}/courts", "PUT /organizer/events/{eventId}/courts/{courtId}"}:
                body = _json_body(event)
                name = _bounded_text(body.get("name"), "name", 1, 120)
                courts = state["courts"]
                court_id = _path_value(event, "courtId") if route.endswith("/{courtId}") else f"court-{uuid.uuid4().hex}"
                if any(item.get("name", "").casefold() == name.casefold() and item.get("id") != court_id for item in courts):
                    raise EventConflict("court name already exists")
                existing = next((item for item in courts if item.get("id") == court_id), None)
                now = _iso_timestamp(int(__import__("time").time()))
                court = {"id": court_id, "eventId": event_id, "name": name, "createdAt": existing.get("createdAt", now) if existing else now}
                if existing:
                    courts[courts.index(existing)] = court
                else:
                    courts.append(court)
                _patch_event_compatibility(dynamodb, organization_id=organization_id, event_id=event_id, meta=meta, updates={"competition": state})
                return _response(200 if existing else 201, court, request_id)
            if route == "DELETE /organizer/events/{eventId}/courts/{courtId}":
                court_id = _path_value(event, "courtId")
                before = len(state["courts"])
                state["courts"] = [item for item in state["courts"] if item.get("id") != court_id]
                if len(state["courts"]) == before:
                    raise EventUnavailable("court is not available")
                _patch_event_compatibility(dynamodb, organization_id=organization_id, event_id=event_id, meta=meta, updates={"competition": state})
                return _response(204, {}, request_id)

            if route == "GET /organizer/events/{eventId}/scoring-config":
                return _response(200, {"categories": _scoring_config_views(compatibility)}, request_id)
            if route == "PUT /organizer/events/{eventId}/categories/{categoryId}/scoring-config":
                category_id = _path_value(event, "categoryId")
                category = _competition_category(compatibility, category_id)
                body = _json_body(event)
                games_to_win = _integer(body.get("games_to_win"), "games_to_win", 1)
                points_per_game = _integer(body.get("points_per_game"), "points_per_game", 1)
                if games_to_win > 5:
                    raise ValueError("games_to_win must be at most 5")
                scoring = state["scoringConfig"]
                scoring[category_id] = {"categoryId": category_id, "categoryName": category["name"], "gamesToWin": games_to_win, "pointsPerGame": points_per_game}
                _patch_event_compatibility(dynamodb, organization_id=organization_id, event_id=event_id, meta=meta, updates={"competition": state})
                return _response(200, scoring[category_id], request_id)
            if route in {"GET /organizer/events/{eventId}/categories/{categoryId}/team-scoring", "PUT /organizer/events/{eventId}/categories/{categoryId}/team-scoring"}:
                category_id = _path_value(event, "categoryId")
                _competition_category(compatibility, category_id)
                if route.startswith("GET"):
                    return _response(200, state["teamScoring"].get(category_id, {"categoryId": category_id, "pointsForWin": 3, "pointsForDraw": 1, "pointsForLoss": 0, "winnerBy": "manual"}), request_id)
                body = _json_body(event)
                settings = {"categoryId": category_id, "pointsForWin": _nonnegative_integer(body.get("points_for_win"), "points_for_win"), "pointsForDraw": _nonnegative_integer(body.get("points_for_draw"), "points_for_draw"), "pointsForLoss": _nonnegative_integer(body.get("points_for_loss"), "points_for_loss"), "winnerBy": "manual"}
                state["teamScoring"][category_id] = settings
                _patch_event_compatibility(dynamodb, organization_id=organization_id, event_id=event_id, meta=meta, updates={"competition": state})
                return _response(200, settings, request_id)

            if route == "GET /organizer/events/{eventId}/tournament-rounds":
                category_id = _query_value(event, "category_id")
                if not category_id:
                    raise ValueError("category_id is required")
                _competition_category(compatibility, category_id)
                return _response(200, state["rounds"].get(category_id, []), request_id)
            if route == "PUT /organizer/events/{eventId}/categories/{categoryId}/tournament-rounds":
                category_id = _path_value(event, "categoryId")
                _competition_category(compatibility, category_id)
                body_rounds = _json_body(event).get("rounds")
                if not isinstance(body_rounds, list) or len(body_rounds) > 32:
                    raise ValueError("rounds must be a list")
                now = _iso_timestamp(int(__import__("time").time()))
                rounds = []
                for position, item in enumerate(body_rounds):
                    if not isinstance(item, dict):
                        raise ValueError("round must be an object")
                    name = _bounded_text(item.get("name"), "round name", 1, 160)
                    rounds.append({"id": item.get("id") if isinstance(item.get("id"), str) and not item["id"].startswith("new-") else f"round-{uuid.uuid4().hex}", "eventId": event_id, "categoryId": category_id, "name": name, "position": position, "createdAt": now, "updatedAt": now})
                state["rounds"][category_id] = rounds
                _patch_event_compatibility(dynamodb, organization_id=organization_id, event_id=event_id, meta=meta, updates={"competition": state})
                return _response(200, rounds, request_id)

            if route == "GET /organizer/events/{eventId}/match-entries":
                category_id = _query_value(event, "category_id")
                if not category_id:
                    raise ValueError("category_id is required")
                _competition_category(compatibility, category_id)
                return _response(200, _competition_entries(dynamodb, organization_id=organization_id, event_id=event_id, category_id=category_id, compatibility=compatibility), request_id)
            if route == "GET /organizer/events/{eventId}/matches":
                return _response(200, state["matches"], request_id)
            if route == "POST /organizer/events/{eventId}/matches/conflicts":
                conflict_body = _json_body(event)
                conflict_body["match_id"] = _query_value(event, "match_id")
                return _response(200, _match_conflicts(state["matches"], conflict_body), request_id)
            if route in {"POST /organizer/events/{eventId}/matches", "PUT /organizer/events/{eventId}/matches/{matchId}"}:
                match = _competition_match_payload(
                    dynamodb,
                    organization_id=organization_id,
                    event_id=event_id,
                    compatibility=compatibility,
                    state=state,
                    body=_json_body(event),
                    existing=next((item for item in state["matches"] if item.get("id") == _path_value(event, "matchId")), None) if route.startswith("PUT") else None,
                )
                if route.startswith("PUT"):
                    match_id = _path_value(event, "matchId")
                    index = next((index for index, item in enumerate(state["matches"]) if item.get("id") == match_id), None)
                    if index is None:
                        raise EventUnavailable("match is not available")
                    state["matches"][index] = match
                else:
                    state["matches"].append(match)
                _patch_event_compatibility(dynamodb, organization_id=organization_id, event_id=event_id, meta=meta, updates={"competition": state})
                return _response(200 if route.startswith("PUT") else 201, match, request_id)
            if route == "DELETE /organizer/events/{eventId}/matches/{matchId}":
                match_id = _path_value(event, "matchId")
                before = len(state["matches"])
                state["matches"] = [item for item in state["matches"] if item.get("id") != match_id]
                if len(state["matches"]) == before:
                    raise EventUnavailable("match is not available")
                _patch_event_compatibility(dynamodb, organization_id=organization_id, event_id=event_id, meta=meta, updates={"competition": state})
                return _response(204, {}, request_id)
            if route == "PUT /organizer/events/{eventId}/matches/{matchId}/result-approval":
                match = _competition_match_or_error(state, _path_value(event, "matchId"))
                approved = _boolean(_json_body(event).get("approved"), "approved")
                match["resultApproved"] = approved
                match["resultApprovedAt"] = _iso_timestamp(int(__import__("time").time())) if approved else None
                _patch_event_compatibility(dynamodb, organization_id=organization_id, event_id=event_id, meta=meta, updates={"competition": state})
                return _response(200, match, request_id)
            if route in {"GET /organizer/events/{eventId}/matches/{matchId}/bouts", "POST /organizer/events/{eventId}/matches/{matchId}/bouts", "PUT /organizer/events/{eventId}/matches/{matchId}/bouts/{boutId}", "DELETE /organizer/events/{eventId}/matches/{matchId}/bouts/{boutId}"}:
                match = _competition_match_or_error(state, _path_value(event, "matchId"))
                bouts = match.setdefault("bouts", [])
                if route == "GET /organizer/events/{eventId}/matches/{matchId}/bouts":
                    return _response(200, bouts, request_id)
                if route == "POST /organizer/events/{eventId}/matches/{matchId}/bouts":
                    body = _json_body(event)
                    now = _iso_timestamp(int(__import__("time").time()))
                    bout = _bout_payload(event_id, match["id"], body, None, now)
                    bouts.append(bout)
                    _patch_event_compatibility(dynamodb, organization_id=organization_id, event_id=event_id, meta=meta, updates={"competition": state})
                    return _response(201, bout, request_id)
                bout_id = _path_value(event, "boutId")
                index = next((index for index, item in enumerate(bouts) if item.get("id") == bout_id), None)
                if index is None:
                    raise EventUnavailable("bout is not available")
                if route == "DELETE /organizer/events/{eventId}/matches/{matchId}/bouts/{boutId}":
                    bouts.pop(index)
                    _patch_event_compatibility(dynamodb, organization_id=organization_id, event_id=event_id, meta=meta, updates={"competition": state})
                    return _response(204, {}, request_id)
                bout = _bout_payload(event_id, match["id"], _json_body(event), bouts[index], _iso_timestamp(int(__import__("time").time())))
                bouts[index] = bout
                _patch_event_compatibility(dynamodb, organization_id=organization_id, event_id=event_id, meta=meta, updates={"competition": state})
                return _response(200, bout, request_id)
            if route == "GET /organizer/events/{eventId}/categories/{categoryId}/standings":
                return _response(200, _competition_standings(compatibility, _path_value(event, "categoryId")), request_id)

        if route in {
            "GET /organizer/events/{eventId}/announcements",
            "POST /organizer/events/{eventId}/announcements",
            "PATCH /organizer/events/{eventId}/announcements/{announcementId}",
            "DELETE /organizer/events/{eventId}/announcements/{announcementId}",
            "POST /organizer/events/{eventId}/announcements/{announcementId}/broadcast-email",
        }:
            auth = _authenticated(event)
            import boto3

            dynamodb = boto3.client("dynamodb")
            organization_id, meta = _organizer_event_context(
                dynamodb,
                event_id=_path_value(event, "eventId"),
                auth=auth,
            )
            compatibility = _compatibility_from_item(meta)
            announcements = _organizer_announcements(compatibility)
            if route == "GET /organizer/events/{eventId}/announcements":
                return _response(200, announcements, request_id)
            if route == "POST /organizer/events/{eventId}/announcements":
                item = _announcement_payload(_json_body(event), None)
                item["eventId"] = _path_value(event, "eventId")
                announcements.insert(0, item)
                _patch_event_compatibility(
                    dynamodb,
                    organization_id=organization_id,
                    event_id=_path_value(event, "eventId"),
                    meta=meta,
                    updates={"announcements": announcements[:50]},
                )
                return _response(201, item, request_id)
            announcement_id = _path_value(event, "announcementId")
            index = next((position for position, item in enumerate(announcements) if item.get("id") == announcement_id), None)
            if index is None:
                raise EventUnavailable("announcement is not available")
            if route == "DELETE /organizer/events/{eventId}/announcements/{announcementId}":
                announcements.pop(index)
                _patch_event_compatibility(
                    dynamodb,
                    organization_id=organization_id,
                    event_id=_path_value(event, "eventId"),
                    meta=meta,
                    updates={"announcements": announcements},
                )
                return _response(204, {}, request_id)
            if route == "POST /organizer/events/{eventId}/announcements/{announcementId}/broadcast-email":
                return _response(200, {"sent": 0, "pending": 0, "failed": 0, "skipped": 1}, request_id)
            item = _announcement_payload(_json_body(event), announcements[index])
            announcements[index] = item
            _patch_event_compatibility(
                dynamodb,
                organization_id=organization_id,
                event_id=_path_value(event, "eventId"),
                meta=meta,
                updates={"announcements": announcements},
            )
            return _response(200, item, request_id)

        auth = _authenticated(event)
        organization_id = _path_value(event, "organizationId")
        draft = _event_payload(_json_body(event)) if route == "POST /organizations/{organizationId}/events" else None
        import boto3

        dynamodb = boto3.client("dynamodb")
        identity_table_name = _required_environment("IDENTITY_TABLE_NAME")
        core_table_name = _required_environment("CORE_TABLE_NAME")
        require_organization_membership(
            dynamodb,
            identity_table_name=identity_table_name,
            auth=auth,
            organization_id=organization_id,
        )

        if route == "GET /organizations/{organizationId}/events":
            s3 = boto3.client("s3")
            return _response(
                200,
                {
                    "events": [
                        _event_summary_with_resolved_banner(item, s3_client=s3)
                        for item in list_organization_events(
                            dynamodb,
                            core_table_name=core_table_name,
                            organization_id=organization_id,
                        )
                    ]
                },
                request_id,
            )

        if route == "POST /organizations/{organizationId}/events":
            if draft is None:
                raise ValueError("event draft is required")
            result = create_event(
                dynamodb,
                core_table_name=core_table_name,
                organization_id=organization_id,
                actor_id=auth.subject,
                draft=draft,
                sportpass_fee_paise=_environment_int("SPORTPASS_DEFAULT_FEE_PAISE", 0),
                fee_bearer=_required_environment("SPORTPASS_DEFAULT_FEE_BEARER"),
                pricing_policy_id=_required_environment("SPORTPASS_PRICING_POLICY_ID"),
                pricing_policy_version=_environment_int("SPORTPASS_PRICING_POLICY_VERSION", 1),
                idempotency_key=_header(event, "idempotency-key"),
            )
            return _response(
                200 if result.reused_idempotent_result else 201,
                _event_result(result),
                request_id,
            )

        if route == "POST /organizations/{organizationId}/events/{eventId}/publish":
            result = publish_event(
                dynamodb,
                core_table_name=core_table_name,
                organization_id=organization_id,
                event_id=_path_value(event, "eventId"),
            )
            return _response(200 if result.reused_idempotent_result else 202, _event_result(result), request_id)

        return _response(404, {"code": "not_found", "message": "Route not found"}, request_id)
    except (ValueError, DomainError, PermissionError) as error:
        return _domain_error(error, request_id)
    except Exception as error:  # pragma: no cover - provider/runtime boundary
        log_context = {
            "event": "event_unexpected_error",
            "requestId": request_id,
            "route": _safe_route(event),
            "stage": os.environ.get("SPORTPASS_STAGE", "unknown"),
            **_safe_error_metadata(error),
        }
        if type(error).__name__ == "TransactionCanceledException":
            log_context["event"] = "event_transaction_cancelled"
            print(json.dumps(log_context, sort_keys=True))
            return _response(409, {"code": "event_changed", "message": "Event changed; retry the command"}, request_id)
        print(json.dumps(log_context, sort_keys=True))
        response_body: dict[str, Any] = {
            "code": "internal_error",
            "message": "Unable to process event request",
        }
        if os.environ.get("SPORTPASS_STAGE", "").lower() != "prod":
            for key in ("errorCode", "reason", "operation"):
                if isinstance(log_context.get(key), str):
                    response_body[key] = log_context[key]
        return _response(500, response_body, request_id)


def _route(event: dict[str, Any]) -> str:
    route = event.get("routeKey")
    if isinstance(route, str):
        return route
    request_context = event.get("requestContext")
    http = request_context.get("http") if isinstance(request_context, dict) else None
    method = http.get("method") if isinstance(http, dict) else event.get("httpMethod")
    path = http.get("path") if isinstance(http, dict) else event.get("path")
    if not isinstance(method, str) or not isinstance(path, str):
        raise ValueError("request route is required")
    if method == "GET" and path == "/events":
        return "GET /events"
    if method == "GET" and path == "/cashfree/availability":
        return "GET /cashfree/availability"
    if method == "POST" and path == "/organizer/events/ai/rewrite-description":
        return "POST /organizer/events/ai/rewrite-description"
    if method == "GET" and path.startswith("/events/") and path.count("/") == 2:
        return "GET /events/{eventId}"
    if method == "GET" and path.startswith("/events/"):
        suffixes = {
            "/results": "GET /events/{eventId}/results",
            "/announcements": "GET /events/{eventId}/announcements",
            "/number-list": "GET /events/{eventId}/number-list",
            "/start-list": "GET /events/{eventId}/start-list",
            "/race-results": "GET /events/{eventId}/race-results",
            "/standings": "GET /events/{eventId}/standings",
        }
        for suffix, route_name in suffixes.items():
            if path.endswith(suffix) and path.count("/") == 3:
                return route_name
        if method == "GET" and path.startswith("/events/") and "/categories/" in path and path.endswith("/standings"):
            return "GET /events/{eventId}/categories/{categoryId}/standings"
    if method == "GET" and path.endswith("/events") and path.startswith("/organizations/"):
        return "GET /organizations/{organizationId}/events"
    if method == "GET" and path.startswith("/organizer/events/") and path.count("/") == 3:
        return "GET /organizer/events/{eventId}"
    if method == "PUT" and path.startswith("/organizer/events/") and path.count("/") == 3:
        return "PUT /organizer/events/{eventId}"
    if method == "GET" and path.startswith("/organizer/events/") and path.endswith("/tournament-format"):
        return "GET /organizer/events/{eventId}/tournament-format"
    if method == "PUT" and path.startswith("/organizer/events/") and path.endswith("/tournament-format"):
        return "PUT /organizer/events/{eventId}/tournament-format"
    if method == "GET" and path.startswith("/organizer/events/") and path.endswith("/courts"):
        return "GET /organizer/events/{eventId}/courts"
    if method == "POST" and path.startswith("/organizer/events/") and path.endswith("/courts"):
        return "POST /organizer/events/{eventId}/courts"
    if method == "PUT" and path.startswith("/organizer/events/") and "/courts/" in path:
        return "PUT /organizer/events/{eventId}/courts/{courtId}"
    if method == "DELETE" and path.startswith("/organizer/events/") and "/courts/" in path:
        return "DELETE /organizer/events/{eventId}/courts/{courtId}"
    if method == "GET" and path.startswith("/organizer/events/") and path.endswith("/scoring-config") and "/categories/" not in path:
        return "GET /organizer/events/{eventId}/scoring-config"
    if method == "PUT" and path.startswith("/organizer/events/") and path.endswith("/scoring-config") and "/categories/" in path:
        return "PUT /organizer/events/{eventId}/categories/{categoryId}/scoring-config"
    if method == "GET" and path.startswith("/organizer/events/") and path.endswith("/team-scoring"):
        return "GET /organizer/events/{eventId}/categories/{categoryId}/team-scoring"
    if method == "PUT" and path.startswith("/organizer/events/") and path.endswith("/team-scoring"):
        return "PUT /organizer/events/{eventId}/categories/{categoryId}/team-scoring"
    if method == "GET" and path.startswith("/organizer/events/") and path.endswith("/tournament-rounds"):
        return "GET /organizer/events/{eventId}/tournament-rounds"
    if method == "PUT" and path.startswith("/organizer/events/") and path.endswith("/tournament-rounds"):
        return "PUT /organizer/events/{eventId}/categories/{categoryId}/tournament-rounds"
    if method == "GET" and path.startswith("/organizer/events/") and path.endswith("/match-entries"):
        return "GET /organizer/events/{eventId}/match-entries"
    if method == "POST" and path.startswith("/organizer/events/") and path.endswith("/matches/conflicts"):
        return "POST /organizer/events/{eventId}/matches/conflicts"
    if method == "GET" and path.startswith("/organizer/events/") and path.endswith("/matches"):
        return "GET /organizer/events/{eventId}/matches"
    if method == "POST" and path.startswith("/organizer/events/") and path.endswith("/matches"):
        return "POST /organizer/events/{eventId}/matches"
    if method == "PUT" and path.startswith("/organizer/events/") and "/matches/" in path and path.endswith("/result-approval"):
        return "PUT /organizer/events/{eventId}/matches/{matchId}/result-approval"
    if method == "GET" and path.startswith("/organizer/events/") and path.endswith("/bouts"):
        return "GET /organizer/events/{eventId}/matches/{matchId}/bouts"
    if method == "POST" and path.startswith("/organizer/events/") and path.endswith("/bouts"):
        return "POST /organizer/events/{eventId}/matches/{matchId}/bouts"
    if method == "PUT" and path.startswith("/organizer/events/") and "/bouts/" in path:
        return "PUT /organizer/events/{eventId}/matches/{matchId}/bouts/{boutId}"
    if method == "DELETE" and path.startswith("/organizer/events/") and "/bouts/" in path:
        return "DELETE /organizer/events/{eventId}/matches/{matchId}/bouts/{boutId}"
    if method == "PUT" and path.startswith("/organizer/events/") and "/matches/" in path:
        return "PUT /organizer/events/{eventId}/matches/{matchId}"
    if method == "DELETE" and path.startswith("/organizer/events/") and "/matches/" in path:
        return "DELETE /organizer/events/{eventId}/matches/{matchId}"
    if method == "GET" and path.startswith("/organizer/events/") and "/categories/" in path and path.endswith("/standings"):
        return "GET /organizer/events/{eventId}/categories/{categoryId}/standings"
    if method == "GET" and path.startswith("/organizer/events/") and path.endswith("/operational-features"):
        return "GET /organizer/events/{eventId}/operational-features"
    if method == "PUT" and path.startswith("/organizer/events/") and path.endswith("/operational-features"):
        return "PUT /organizer/events/{eventId}/operational-features"
    if method == "GET" and path.startswith("/organizer/events/") and path.endswith("/payment-settings"):
        return "GET /organizer/events/{eventId}/payment-settings"
    if method == "PUT" and path.startswith("/organizer/events/") and path.endswith("/payment-settings"):
        return "PUT /organizer/events/{eventId}/payment-settings"
    if method == "POST" and path.startswith("/organizer/events/") and path.endswith("/registration-status"):
        return "POST /organizer/events/{eventId}/registration-status"
    if method == "POST" and path.startswith("/organizer/events/") and path.endswith("/archive"):
        return "POST /organizer/events/{eventId}/archive"
    if method == "GET" and path.startswith("/organizer/events/") and path.endswith("/check-in-matrix"):
        return "GET /organizer/events/{eventId}/check-in-matrix"
    if method == "GET" and path.startswith("/organizer/events/") and path.endswith("/race-results"):
        return "GET /organizer/events/{eventId}/race-results"
    if method == "POST" and path.startswith("/organizer/events/") and path.endswith("/race-results"):
        return "POST /organizer/events/{eventId}/race-results"
    if method == "POST" and path.startswith("/organizer/events/") and path.endswith("/race-results/publish"):
        return "POST /organizer/events/{eventId}/race-results/publish"
    if method == "POST" and path.startswith("/organizer/events/") and path.endswith("/race-results/unpublish"):
        return "POST /organizer/events/{eventId}/race-results/unpublish"
    if method == "GET" and path.startswith("/organizer/events/") and path.endswith("/allocations"):
        return "GET /organizer/events/{eventId}/allocations"
    if method == "GET" and path.startswith("/organizer/events/") and path.endswith("/start-list"):
        return "GET /organizer/events/{eventId}/start-list"
    if method == "PUT" and path.startswith("/organizer/events/") and path.endswith("/start-list"):
        return "PUT /organizer/events/{eventId}/start-list"
    if method == "POST" and path.startswith("/organizer/events/") and path.endswith("/start-list/publish"):
        return "POST /organizer/events/{eventId}/start-list/publish"
    if method == "GET" and path.startswith("/organizer/events/") and path.endswith("/start-list.csv"):
        return "GET /organizer/events/{eventId}/start-list.csv"
    if method == "GET" and path.startswith("/organizer/events/") and path.endswith("/allocations/summary"):
        return "GET /organizer/events/{eventId}/allocations/summary"
    if method == "GET" and path.startswith("/organizer/events/") and path.endswith("/allocations/reconciliation"):
        return "GET /organizer/events/{eventId}/allocations/reconciliation"
    if method == "GET" and path.startswith("/organizer/events/") and path.endswith("/allocations.csv"):
        return "GET /organizer/events/{eventId}/allocations.csv"
    if method == "POST" and path.startswith("/organizer/events/") and path.endswith("/allocations/batch"):
        return "POST /organizer/events/{eventId}/allocations/batch"
    if method == "POST" and path.startswith("/organizer/events/") and path.endswith("/allocations/unassign"):
        return "POST /organizer/events/{eventId}/allocations/unassign"
    if method == "POST" and path.startswith("/organizer/events/") and path.endswith("/allocations/bulk-unassign"):
        return "POST /organizer/events/{eventId}/allocations/bulk-unassign"
    if method == "POST" and path.startswith("/organizer/events/") and path.endswith("/allocations/auto-assign"):
        return "POST /organizer/events/{eventId}/allocations/auto-assign"
    if method == "POST" and path.startswith("/organizer/events/") and path.endswith("/allocations/publish"):
        return "POST /organizer/events/{eventId}/allocations/publish"
    if method == "PATCH" and path.startswith("/organizer/events/") and "/allocations/" in path:
        return "PATCH /organizer/events/{eventId}/allocations/{registrationId}"
    if method == "GET" and path.startswith("/organizer/events/") and path.endswith("/allocations/history"):
        return "GET /organizer/events/{eventId}/allocations/history"
    if method == "GET" and path.startswith("/organizer/events/") and path.endswith("/allocations/sport-config"):
        return "GET /organizer/events/{eventId}/allocations/sport-config"
    if method == "GET" and path.startswith("/organizer/events/") and path.endswith("/addons.csv"):
        return "GET /organizer/events/{eventId}/addons.csv"
    if method == "POST" and path.startswith("/organizer/events/") and path.endswith("/addons/ai-summary"):
        return "POST /organizer/events/{eventId}/addons/ai-summary"
    if method == "GET" and path.startswith("/organizer/events/") and path.endswith("/announcements"):
        return "GET /organizer/events/{eventId}/announcements"
    if method == "POST" and path.startswith("/organizer/events/") and path.endswith("/announcements"):
        return "POST /organizer/events/{eventId}/announcements"
    if method == "PATCH" and path.startswith("/organizer/events/") and "/announcements/" in path and not path.endswith("/broadcast-email"):
        return "PATCH /organizer/events/{eventId}/announcements/{announcementId}"
    if method == "DELETE" and path.startswith("/organizer/events/") and "/announcements/" in path:
        return "DELETE /organizer/events/{eventId}/announcements/{announcementId}"
    if method == "POST" and path.startswith("/organizer/events/") and path.endswith("/broadcast-email"):
        return "POST /organizer/events/{eventId}/announcements/{announcementId}/broadcast-email"
    if method == "POST" and path.endswith("/events") and path.startswith("/organizations/"):
        return "POST /organizations/{organizationId}/events"
    if method == "POST" and path.startswith("/organizations/") and path.endswith("/publish"):
        return "POST /organizations/{organizationId}/events/{eventId}/publish"
    if method == "GET" and path.startswith("/organizer/events/") and path.endswith("/checkpoints"):
        return "GET /organizer/events/{eventId}/checkpoints"
    if method == "POST" and path.startswith("/organizer/events/") and path.endswith("/checkpoints"):
        return "POST /organizer/events/{eventId}/checkpoints"
    if method == "GET" and path.startswith("/organizer/events/") and path.endswith("/dashboard"):
        return "GET /organizer/events/{eventId}/dashboard"
    if method == "PUT" and path.startswith("/organizer/events/") and "/checkpoints/" in path:
        return "PUT /organizer/events/{eventId}/checkpoints/{checkpointId}"
    if method == "DELETE" and path.startswith("/organizer/events/") and "/checkpoints/" in path:
        return "DELETE /organizer/events/{eventId}/checkpoints/{checkpointId}"
    raise ValueError("request route is not supported")


def _event_payload(body: dict[str, Any]) -> EventDraft:
    allowed = {
        "name", "sport", "startsAtEpoch", "endsAtEpoch", "registrationStartEpoch",
        "registrationEndEpoch", "capacity", "ticketName", "ticketPricePaise",
        "currency", "holdDurationSeconds", "refundPolicyType", "refundCutoffAtEpoch",
        "refundPercentage",
    }
    required = {
        "name", "sport", "startsAtEpoch", "endsAtEpoch", "registrationStartEpoch",
        "registrationEndEpoch", "capacity", "ticketName", "ticketPricePaise",
    }
    if set(body) - allowed or not required.issubset(body):
        raise ValueError("event body contains unsupported or missing fields")
    refund_type = body.get("refundPolicyType")
    if refund_type is not None:
        refund_type = _bounded_text(refund_type, "refundPolicyType", 1, 64)
    return EventDraft(
        name=_bounded_text(body.get("name"), "name", 2, 160),
        sport=_bounded_text(body.get("sport"), "sport", 1, 40).lower(),
        starts_at_epoch=_integer(body.get("startsAtEpoch"), "startsAtEpoch", 1),
        ends_at_epoch=_integer(body.get("endsAtEpoch"), "endsAtEpoch", 1),
        registration_start_epoch=_integer(body.get("registrationStartEpoch"), "registrationStartEpoch", 1),
        registration_end_epoch=_integer(body.get("registrationEndEpoch"), "registrationEndEpoch", 1),
        capacity=_integer(body.get("capacity"), "capacity", 1),
        ticket_name=_bounded_text(body.get("ticketName"), "ticketName", 2, 120),
        ticket_price_paise=_integer(body.get("ticketPricePaise"), "ticketPricePaise", 0),
        currency=_bounded_text(body.get("currency", "INR"), "currency", 3, 3).upper(),
        hold_duration_seconds=_integer(body.get("holdDurationSeconds", 900), "holdDurationSeconds", 1),
        refund_policy_type=refund_type,
        refund_cutoff_at_epoch=_optional_integer(body.get("refundCutoffAtEpoch"), "refundCutoffAtEpoch"),
        refund_percentage=_optional_integer(body.get("refundPercentage"), "refundPercentage"),
    )


def _compat_event_payload(body: dict[str, Any]) -> EventDraft:
    """Reduce the V1 editor payload to the V2 event aggregate.

    V2 intentionally starts with one canonical ticket per event. The V1
    editor can still be used as the presentation surface; until category/add-on
    aggregates are migrated, the first category/ticket is the authoritative
    registration offer and the remaining V1-only fields are not persisted.
    """

    categories = body.get("categories")
    first_category = categories[0] if isinstance(categories, list) and categories and isinstance(categories[0], dict) else {}
    tickets = first_category.get("tickets") if isinstance(first_category, dict) else None
    first_ticket = tickets[0] if isinstance(tickets, list) and tickets and isinstance(tickets[0], dict) else {}
    event_date = _bounded_text(body.get("event_date"), "event_date", 10, 40)
    start = _date_epoch(event_date, default_hour=9)
    end = _date_epoch(_optional_bounded_text(body.get("event_end_date"), 10, 40) or event_date, default_hour=11)
    if end <= start:
        end = start + 2 * 60 * 60
    registration_start = _date_epoch(_optional_bounded_text(body.get("registration_open"), 10, 40), default_hour=0) if body.get("registration_open") else start - 7 * 86400
    registration_end = _date_epoch(_optional_bounded_text(body.get("registration_close"), 10, 40), default_hour=0) if body.get("registration_close") else start - 3600
    if registration_end >= start:
        registration_end = start - 3600
    if registration_start >= registration_end:
        registration_start = min(start - 7 * 86400, registration_end - 3600)
    quantity = first_ticket.get("quantity", body.get("max_participants", 1))
    price_rupees = first_ticket.get("price_rupees", 0)
    return EventDraft(
        name=_bounded_text(body.get("name"), "name", 2, 160),
        sport=_bounded_text(body.get("sport", "other"), "sport", 1, 40).lower(),
        starts_at_epoch=start,
        ends_at_epoch=end,
        registration_start_epoch=registration_start,
        registration_end_epoch=registration_end,
        capacity=_integer(quantity, "capacity", 1),
        ticket_name=_bounded_text(first_ticket.get("name", first_category.get("name", "General admission")), "ticketName", 2, 120),
        ticket_price_paise=_price_paise(price_rupees),
        currency="INR",
        hold_duration_seconds=900,
        refund_policy_type="no_refund",
        compatibility={
            "description": _optional_bounded_text(body.get("description"), 0, 4000) or "",
            "location": {
                "name": _optional_bounded_text(body.get("location_name"), 0, 240),
                "address": _optional_bounded_text(body.get("address"), 0, 500),
                "city": _optional_bounded_text(body.get("city"), 0, 120),
                "state": _optional_bounded_text(body.get("state"), 0, 120),
                "country": _optional_bounded_text(body.get("country"), 0, 120) or "India",
                "latitude": body.get("latitude") if isinstance(body.get("latitude"), (int, float)) else None,
                "longitude": body.get("longitude") if isinstance(body.get("longitude"), (int, float)) else None,
            },
            "whatsappGroupUrl": _optional_bounded_text(body.get("whatsapp_group_url"), 0, 1000),
            "bannerUrl": _optional_bounded_text(body.get("banner_url"), 0, 2000),
            "rules": [item for item in body.get("rules", []) if isinstance(item, str)][:100] if isinstance(body.get("rules"), list) else [],
            "schedule": body.get("schedule", []) if isinstance(body.get("schedule"), list) else [],
            "fieldConfig": body.get("field_config", {}) if isinstance(body.get("field_config"), dict) else {},
            "addonConfig": body.get("addon_config", {}) if isinstance(body.get("addon_config"), dict) else {},
            "waiver": body.get("waiver", {}) if isinstance(body.get("waiver"), dict) else {},
            "pickupPoints": body.get("pickup_points", {}) if isinstance(body.get("pickup_points"), dict) else {},
            "sportConfig": body.get("sport_config", {}) if isinstance(body.get("sport_config"), dict) else {},
            "waitlistEnabled": bool(body.get("waitlist_enabled", False)),
            "waitlistOfferWindow": body.get("waitlist_offer_window", "30"),
            "approvalRequired": bool(body.get("approval_required", False)),
            "allowUnder18": bool(body.get("allow_under_18", False)),
            "paymentCollectionMethod": body.get("payment_collection_method", "CASHFREE_MANAGED"),
            "platformFeeBearer": body.get("platform_fee_bearer", "ORGANIZER"),
            "refundPolicyText": _optional_bounded_text(body.get("refund_policy_text"), 0, 2000),
            "categories": categories if isinstance(categories, list) else [],
        },
    )


def _event_banner_url(compatibility: dict[str, Any], *, s3_client: Any | None = None) -> str | None:
    """Resolve an event banner from its durable S3 key on every API read.

    Banner URLs are bearer credentials and intentionally expire.  The key is
    the durable record; the URL saved during upload is only a legacy fallback
    for records created before key-based resolution was added.
    """

    current_url = compatibility.get("bannerUrl")
    banner_key = compatibility.get("bannerKey")
    if not isinstance(banner_key, str) or not banner_key:
        return current_url if isinstance(current_url, str) and current_url else None

    bucket = os.environ.get("EVENT_MEDIA_BUCKET")
    if not bucket:
        return current_url if isinstance(current_url, str) and current_url else None

    if s3_client is None:
        import boto3

        s3_client = boto3.client("s3")
    return s3_client.generate_presigned_url(
        "get_object",
        Params={"Bucket": bucket, "Key": banner_key},
        ExpiresIn=_environment_int("EVENT_MEDIA_SIGNED_URL_TTL_SECONDS", 900),
    )


def _presentation_compatibility(compatibility: dict[str, Any] | None, *, s3_client: Any | None = None) -> dict[str, Any]:
    """Return compatibility metadata without exposing private storage keys."""

    result = dict(compatibility) if isinstance(compatibility, dict) else {}
    result.pop("bannerKey", None)
    # Draft start-list ordering and organizer history are private until the
    # dedicated public start-list projection is requested.
    result.pop("startList", None)
    banner_url = _event_banner_url(compatibility or {}, s3_client=s3_client)
    if banner_url:
        result["bannerUrl"] = banner_url
    else:
        result.pop("bannerUrl", None)
    return result


def _event_summary_with_resolved_banner(item: dict[str, Any], *, s3_client: Any | None = None) -> dict[str, Any]:
    """Prepare a V2 event summary for organizer clients."""

    result = dict(item)
    if "compatibility" in result:
        result["compatibility"] = _presentation_compatibility(result.get("compatibility"), s3_client=s3_client)
    return result


def _compat_event_view(item: dict[str, Any], *, s3_client: Any | None = None) -> dict[str, Any]:
    starts = int(item.get("startsAtEpoch", 0))
    ends = int(item.get("endsAtEpoch", starts))
    ticket = item.get("ticket") if isinstance(item.get("ticket"), dict) else {}
    inventory = item.get("inventory") if isinstance(item.get("inventory"), dict) else {}
    capacity = int(inventory.get("capacity", 0))
    confirmed = int(inventory.get("confirmed", 0))
    held = int(inventory.get("held", 0))
    ticket_id = ticket.get("ticketId", f"ticket-{item.get('eventId', '')}")
    ticket_name = ticket.get("name", "General admission")
    price = int(ticket.get("pricePaise", 0))
    compatibility = item.get("compatibility") if isinstance(item.get("compatibility"), dict) else {}
    location = compatibility.get("location") if isinstance(compatibility.get("location"), dict) else {}
    registration_open = item.get("registrationOpen") is True
    registration_start = item.get("registrationStartEpoch")
    registration_end = item.get("registrationEndEpoch")
    categories = _compat_categories(compatibility.get("categories"), ticket_name, capacity, confirmed, held, price, ticket_id)
    return {
        "id": item.get("eventId"),
        "organizationId": item.get("organizationId"),
        "name": item.get("name"),
        "sport": item.get("sport"),
        "sportConfig": compatibility.get("sportConfig") if isinstance(compatibility.get("sportConfig"), dict) else {},
        "description": compatibility.get("description") or f"{item.get('name')} on SportPass India.",
        "eventDate": _iso_date(starts),
        "eventEndDate": _iso_date(ends),
        "location": {"name": location.get("name") or "SportPass India", "address": location.get("address"), "city": location.get("city"), "state": location.get("state"), "country": location.get("country") or "India", "latitude": location.get("latitude"), "longitude": location.get("longitude")},
        "bannerUrl": _event_banner_url(compatibility, s3_client=s3_client),
        "whatsappGroupUrl": compatibility.get("whatsappGroupUrl"),
        "status": item.get("status"),
        "registrationOpen": _iso_timestamp(int(registration_start)) if isinstance(registration_start, int) and registration_open else None,
        "registrationClose": _iso_timestamp(int(registration_end)) if isinstance(registration_end, int) else None,
        "registrationStatus": "open" if registration_open else "closed",
        "archivedAt": None,
        "isArchived": item.get("status") == "archived",
        "participants": confirmed,
        "totalParticipants": confirmed,
        "lockedParticipants": 0,
        "visibility": None,
        "maxParticipants": capacity,
        "rules": compatibility.get("rules") if isinstance(compatibility.get("rules"), list) else [],
        "schedule": compatibility.get("schedule") if isinstance(compatibility.get("schedule"), list) else [],
        "categories": categories,
        "fieldConfig": compatibility.get("fieldConfig") if isinstance(compatibility.get("fieldConfig"), dict) else {"fields": []},
        "addonConfig": compatibility.get("addonConfig") if isinstance(compatibility.get("addonConfig"), dict) else {"addons": []},
        "waiver": compatibility.get("waiver") if isinstance(compatibility.get("waiver"), dict) else {"enabled": False},
        "pickupPoints": compatibility.get("pickupPoints") if isinstance(compatibility.get("pickupPoints"), dict) else {"enabled": False},
        "waitlistEnabled": bool(compatibility.get("waitlistEnabled", False)),
        "waitlistOfferWindow": compatibility.get("waitlistOfferWindow", "30"),
        "approvalRequired": bool(compatibility.get("approvalRequired", False)),
        "allowUnder18": bool(compatibility.get("allowUnder18", False)),
        "operationalFeatures": _operational_features(compatibility),
        "paymentSettings": compatibility.get("paymentSettings") if isinstance(compatibility.get("paymentSettings"), dict) else None,
    }


def _update_compat_event(
    client: Any,
    *,
    core_table_name: str,
    organization_id: str,
    event_id: str,
    draft: EventDraft,
) -> dict[str, Any]:
    """Persist the V1 editor's event metadata on the V2 event aggregate.

    Existing registrations keep their original order pricing.  Capacity may
    only be reduced to the number already held or confirmed, so an organizer
    cannot strand active reservations by editing the event.
    """

    import time

    meta = client.get_item(TableName=core_table_name, Key=_typed_key(event_meta_key(organization_id, event_id)), ConsistentRead=True).get("Item")
    ticket_id = _optional_text(meta, "ticketId")
    if not isinstance(meta, dict) or not ticket_id:
        raise EventUnavailable("event is not available")
    ticket = client.get_item(TableName=core_table_name, Key=_typed_key(ticket_meta_key(organization_id, event_id, ticket_id)), ConsistentRead=True).get("Item")
    inventory = client.get_item(TableName=core_table_name, Key=_typed_key(event_inventory_key(organization_id, event_id)), ConsistentRead=True).get("Item")
    ticket_inventory = client.get_item(TableName=core_table_name, Key=_typed_key(ticket_inventory_key(organization_id, event_id, ticket_id)), ConsistentRead=True).get("Item")
    if not isinstance(ticket, dict) or not isinstance(inventory, dict) or not isinstance(ticket_inventory, dict):
        raise EventUnavailable("event inventory is not available")
    current_event_version = _number_from_item(meta, "version")
    current_ticket_version = _number_from_item(ticket, "version")
    current_inventory_version = _number_from_item(inventory, "version")
    current_ticket_inventory_version = _number_from_item(ticket_inventory, "version")
    held = _number_from_item(inventory, "held")
    confirmed = _number_from_item(inventory, "confirmed")
    if draft.capacity < held + confirmed:
        raise EventConflict("capacity cannot be lower than current reservations")
    available = draft.capacity - held - confirmed
    now = int(time.time())
    compatibility = dict(draft.compatibility or {})
    existing_compatibility = _compatibility_from_item(meta)
    # The V1-compatible editor sends the current signed URL back on a normal
    # event edit. Preserve the durable key so later reads can mint a fresh URL
    # and never turn a saved image back into an expired link.
    existing_banner_key = existing_compatibility.get("bannerKey")
    if isinstance(existing_banner_key, str) and existing_banner_key:
        compatibility["bannerKey"] = existing_banner_key
        compatibility["bannerUrl"] = existing_compatibility.get("bannerUrl")
    metadata_json = json.dumps(compatibility, ensure_ascii=False, separators=(",", ":"))
    event_update = {
        "Update": {
            "TableName": core_table_name,
            "Key": _typed_key(event_meta_key(organization_id, event_id)),
            "UpdateExpression": "SET #name = :name, #sport = :sport, #starts = :starts, #ends = :ends, #registrationStart = :registrationStart, #registrationEnd = :registrationEnd, #capacity = :capacity, compatibilityJson = :compatibility, updatedAtEpoch = :now, #version = :nextVersion",
            "ConditionExpression": "#version = :currentVersion",
            "ExpressionAttributeNames": {"#name": "name", "#sport": "sport", "#starts": "startsAtEpoch", "#ends": "endsAtEpoch", "#registrationStart": "registrationStartEpoch", "#registrationEnd": "registrationEndEpoch", "#capacity": "capacity", "#version": "version"},
            "ExpressionAttributeValues": {":name": {"S": draft.name}, ":sport": {"S": draft.sport}, ":starts": {"N": str(draft.starts_at_epoch)}, ":ends": {"N": str(draft.ends_at_epoch)}, ":registrationStart": {"N": str(draft.registration_start_epoch)}, ":registrationEnd": {"N": str(draft.registration_end_epoch)}, ":capacity": {"N": str(draft.capacity)}, ":compatibility": {"S": metadata_json}, ":now": {"N": str(now)}, ":currentVersion": {"N": str(current_event_version)}, ":nextVersion": {"N": str(current_event_version + 1)}},
        }
    }
    actions = [event_update,
        {"Update": {"TableName": core_table_name, "Key": _typed_key(event_lookup_key(event_id)), "UpdateExpression": "SET #name = :name, #version = :nextVersion", "ConditionExpression": "#version = :currentVersion", "ExpressionAttributeNames": {"#name": "name", "#version": "version"}, "ExpressionAttributeValues": {":name": {"S": draft.name}, ":currentVersion": {"N": str(current_event_version)}, ":nextVersion": {"N": str(current_event_version + 1)}}}},
        {"Update": {"TableName": core_table_name, "Key": _typed_key(ticket_meta_key(organization_id, event_id, ticket_id)), "UpdateExpression": "SET #name = :name, #price = :price, updatedAtEpoch = :now, #version = :nextVersion", "ConditionExpression": "#version = :currentVersion", "ExpressionAttributeNames": {"#name": "name", "#price": "unitPricePaise", "#version": "version"}, "ExpressionAttributeValues": {":name": {"S": draft.ticket_name}, ":price": {"N": str(draft.ticket_price_paise)}, ":now": {"N": str(now)}, ":currentVersion": {"N": str(current_ticket_version)}, ":nextVersion": {"N": str(current_ticket_version + 1)}}}},
        {"Update": {"TableName": core_table_name, "Key": _typed_key(event_inventory_key(organization_id, event_id)), "UpdateExpression": "SET #capacity = :capacity, #available = :available, updatedAtEpoch = :now, #version = :nextVersion", "ConditionExpression": "#version = :currentVersion", "ExpressionAttributeNames": {"#capacity": "capacity", "#available": "available", "#version": "version"}, "ExpressionAttributeValues": {":capacity": {"N": str(draft.capacity)}, ":available": {"N": str(available)}, ":now": {"N": str(now)}, ":currentVersion": {"N": str(current_inventory_version)}, ":nextVersion": {"N": str(current_inventory_version + 1)}}}},
        {"Update": {"TableName": core_table_name, "Key": _typed_key(ticket_inventory_key(organization_id, event_id, ticket_id)), "UpdateExpression": "SET #capacity = :capacity, #available = :available, updatedAtEpoch = :now, #version = :nextVersion", "ConditionExpression": "#version = :currentVersion", "ExpressionAttributeNames": {"#capacity": "capacity", "#available": "available", "#version": "version"}, "ExpressionAttributeValues": {":capacity": {"N": str(draft.capacity)}, ":available": {"N": str(available)}, ":now": {"N": str(now)}, ":currentVersion": {"N": str(current_ticket_inventory_version)}, ":nextVersion": {"N": str(current_ticket_inventory_version + 1)}}}},
    ]
    if _optional_text(meta, "status") == "published":
        actions.append({"Update": {"TableName": core_table_name, "Key": _typed_key(public_event_projection_key(event_id)), "UpdateExpression": "SET #name = :name, #sport = :sport, #starts = :starts, #ends = :ends, #registrationStart = :registrationStart, #registrationEnd = :registrationEnd, #capacity = :capacity, #ticketName = :ticketName, #ticketPrice = :ticketPrice, #g2sk = :g2sk, compatibilityJson = :compatibility", "ConditionExpression": "#status = :published", "ExpressionAttributeNames": {"#name": "name", "#sport": "sport", "#starts": "startsAtEpoch", "#ends": "endsAtEpoch", "#registrationStart": "registrationStartEpoch", "#registrationEnd": "registrationEndEpoch", "#capacity": "capacity", "#ticketName": "ticketName", "#ticketPrice": "ticketPricePaise", "#g2sk": "G2SK", "#status": "status"}, "ExpressionAttributeValues": {":name": {"S": draft.name}, ":sport": {"S": draft.sport}, ":starts": {"N": str(draft.starts_at_epoch)}, ":ends": {"N": str(draft.ends_at_epoch)}, ":registrationStart": {"N": str(draft.registration_start_epoch)}, ":registrationEnd": {"N": str(draft.registration_end_epoch)}, ":capacity": {"N": str(draft.capacity)}, ":ticketName": {"S": draft.ticket_name}, ":ticketPrice": {"N": str(draft.ticket_price_paise)}, ":g2sk": {"S": f"{draft.starts_at_epoch:013d}#{event_id}"}, ":compatibility": {"S": metadata_json}, ":published": {"S": "published"}}}})
    client.transact_write_items(TransactItems=actions)
    return {"id": event_id, "organizationId": organization_id, "version": current_event_version + 1}


def _typed_key(key: dict[str, str]) -> dict[str, dict[str, str]]:
    return {name: {"S": value} for name, value in key.items()}


def _number_from_item(item: dict[str, Any], name: str) -> int:
    value = item.get(name)
    try:
        return int(value["N"])
    except (KeyError, TypeError, ValueError) as error:
        raise EventUnavailable(f"record is missing {name}") from error


def _compat_categories(raw: Any, fallback_name: str, capacity: int, confirmed: int, held: int, price: int, ticket_id: str) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or not raw:
        raw = [{"name": fallback_name, "tickets": []}]
    result: list[dict[str, Any]] = []
    for index, category in enumerate(raw):
        if not isinstance(category, dict):
            continue
        tickets = category.get("tickets") if isinstance(category.get("tickets"), list) else []
        normalized_tickets: list[dict[str, Any]] = []
        for ticket in tickets:
            if not isinstance(ticket, dict):
                continue
            normalized_tickets.append({
                "id": ticket.get("id") or (ticket_id if index == 0 else f"ticket-{index}"),
                "name": ticket.get("name") or fallback_name,
                "description": ticket.get("description") or f"{ticket.get('name') or fallback_name} entry",
                "pricePaise": _price_paise(ticket.get("price_rupees", price / 100)),
                "quantityTotal": int(ticket.get("quantity", capacity)) if isinstance(ticket.get("quantity", capacity), (int, float)) else capacity,
                "quantitySold": confirmed if index == 0 else 0,
                "quantityReserved": held if index == 0 else 0,
                "available": max(0, capacity - confirmed - held) if index == 0 else int(ticket.get("quantity", capacity)) if isinstance(ticket.get("quantity", capacity), (int, float)) else capacity,
                "saleStart": ticket.get("sale_start"),
                "saleEnd": ticket.get("sale_end"),
                "maxPerUser": ticket.get("max_per_user"),
                "currency": "INR",
            })
        if not normalized_tickets:
            normalized_tickets = [{"id": ticket_id, "name": fallback_name, "description": f"{fallback_name} entry", "pricePaise": price, "quantityTotal": capacity, "quantitySold": confirmed, "quantityReserved": held, "available": max(0, capacity - confirmed - held), "currency": "INR"}]
        result.append({
            "id": category.get("id") or f"category-{index}",
            "name": category.get("name") or fallback_name,
            "distance": category.get("distance"),
            "description": category.get("description"),
            "ageMin": category.get("age_min"),
            "ageMax": category.get("age_max"),
            "gender": category.get("gender"),
            "entryType": category.get("entry_type") or "singles",
            "participantsPerEntry": category.get("participants_per_entry") or 1,
            "teamSizeMin": category.get("team_size_min"),
            "teamSizeMax": category.get("team_size_max"),
            "tickets": normalized_tickets,
        })
    return result or [{"id": f"category-{ticket_id}", "name": fallback_name, "distance": None, "description": None, "entryType": "singles", "participantsPerEntry": 1, "tickets": [{"id": ticket_id, "name": fallback_name, "description": f"{fallback_name} entry", "pricePaise": price, "quantityTotal": capacity, "quantitySold": confirmed, "quantityReserved": held, "available": max(0, capacity - confirmed - held), "currency": "INR"}]}]


def _date_epoch(value: str, *, default_hour: int) -> int:
    from datetime import datetime, time
    from zoneinfo import ZoneInfo

    normalized = value.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as error:
        raise ValueError("date must use ISO-8601 format") from error
    if parsed.tzinfo is None:
        parsed = datetime.combine(parsed.date(), time(default_hour), tzinfo=ZoneInfo("Asia/Kolkata"))
    return int(parsed.timestamp())


def _iso_date(epoch: int) -> str:
    from datetime import datetime, timezone

    return datetime.fromtimestamp(epoch, tz=timezone.utc).date().isoformat()


def _iso_timestamp(epoch: int) -> str:
    from datetime import datetime, timezone

    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat()


def _optional_bounded_text(value: Any, minimum: int, maximum: int) -> str | None:
    if value is None:
        return None
    return _bounded_text(value, "date", minimum, maximum)


def _optional_text(item: dict[str, Any] | None, name: str) -> str | None:
    if not isinstance(item, dict):
        return None
    value = item.get(name)
    return value.get("S") if isinstance(value, dict) and isinstance(value.get("S"), str) and value["S"] else None


def _price_paise(value: Any) -> int:
    try:
        parsed = float(value)
    except (TypeError, ValueError) as error:
        raise ValueError("price must be numeric") from error
    if parsed < 0 or parsed > 10_000_000:
        raise ValueError("price is invalid")
    return round(parsed * 100)


def _event_result(result: Any) -> dict[str, Any]:
    return {
        "eventId": result.event_id,
        "ticketId": result.ticket_id,
        "organizationId": result.organization_id,
        "name": result.name,
        "status": result.status,
        "version": result.version,
    }


def _public_view(view: Any, *, s3_client: Any | None = None) -> dict[str, Any]:
    return {
        "eventId": view.event_id,
        "organizationId": view.organization_id,
        "name": view.name,
        "sport": view.sport,
        "startsAtEpoch": view.starts_at_epoch,
        "endsAtEpoch": view.ends_at_epoch,
        "registrationStartEpoch": view.registration_start_epoch,
        "registrationEndEpoch": view.registration_end_epoch,
        "registrationOpen": view.registration_open,
        "capacity": view.capacity,
        "ticket": {
            "ticketId": view.ticket_id,
            "name": view.ticket_name,
            "pricePaise": view.ticket_price_paise,
        },
        "pricing": {
            "sportpassFeePaise": view.sportpass_fee_paise,
            "feeBearer": view.fee_bearer,
            "participantPayablePaise": view.participant_payable_paise,
            "currency": view.currency,
        },
        "status": view.status,
        "version": view.version,
        "confirmedParticipants": view.confirmed_participants,
        "compatibility": _presentation_compatibility(view.compatibility, s3_client=s3_client),
    }


def _public_board_event(view: Any) -> dict[str, Any]:
    """Return the small event descriptor used by V1 public event boards."""

    return {
        "id": view.event_id,
        "title": view.name,
        "date": _iso_date(view.starts_at_epoch),
        "category": view.sport,
    }


def _organizer_event_context(client: Any, *, event_id: str, auth: Any) -> tuple[str, dict[str, Any]]:
    core_table_name = _required_environment("CORE_TABLE_NAME")
    lookup = client.get_item(
        TableName=core_table_name,
        Key=_typed_key(event_lookup_key(event_id)),
        ConsistentRead=True,
    ).get("Item")
    organization_id = _optional_text(lookup, "organizationId")
    if not organization_id:
        raise EventUnavailable("event is not available")
    require_organization_membership(
        client,
        identity_table_name=_required_environment("IDENTITY_TABLE_NAME"),
        auth=auth,
        organization_id=organization_id,
    )
    meta = client.get_item(
        TableName=core_table_name,
        Key=_typed_key(event_meta_key(organization_id, event_id)),
        ConsistentRead=True,
    ).get("Item")
    if not isinstance(meta, dict):
        raise EventUnavailable("event is not available")
    return organization_id, meta


def _compatibility_from_item(item: dict[str, Any]) -> dict[str, Any]:
    raw = item.get("compatibilityJson")
    if not isinstance(raw, dict) or not isinstance(raw.get("S"), str):
        return {}
    try:
        value = json.loads(raw["S"])
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def _normalized_operations_enabled(meta: dict[str, Any]) -> bool:
    raw = meta.get("operationsStorageVersion")
    if not isinstance(raw, dict) or not isinstance(raw.get("N"), str):
        return False
    try:
        return int(raw["N"]) >= 2
    except ValueError:
        return False


def _load_normalized_operation(
    client: Any,
    *,
    organization_id: str,
    event_id: str,
    kind: str,
    default: dict[str, Any],
) -> tuple[dict[str, Any], int]:
    state, version, _ = load_operation_snapshot(
        client,
        table_name=_required_environment("CORE_TABLE_NAME"),
        organization_id=organization_id,
        event_id=event_id,
        kind=kind,
        default=default,
    )
    return state, version


def _save_normalized_operation(
    client: Any,
    *,
    organization_id: str,
    event_id: str,
    kind: str,
    state: dict[str, Any],
    expected_version: int,
    actor_id: str,
    operation_version_guard: tuple[str, int] | None = None,
) -> int:
    return save_operation_snapshot(
        client,
        table_name=_required_environment("CORE_TABLE_NAME"),
        organization_id=organization_id,
        event_id=event_id,
        kind=kind,
        state=state,
        expected_version=expected_version,
        actor_id=actor_id,
        operation_version_guard=operation_version_guard,
    )


def _operational_features(compatibility: dict[str, Any]) -> dict[str, bool]:
    raw = compatibility.get("operationalFeatures")
    return {
        "bibNumbersEnabled": bool(raw.get("bibNumbersEnabled", False)) if isinstance(raw, dict) else False,
        "resultsEnabled": bool(raw.get("resultsEnabled", False)) if isinstance(raw, dict) else False,
    }


def _organizer_announcements(compatibility: dict[str, Any]) -> list[dict[str, Any]]:
    raw = compatibility.get("announcements")
    return [dict(item) for item in raw if isinstance(item, dict) and isinstance(item.get("id"), str)] if isinstance(raw, list) else []


def _addon_summary(body: dict[str, Any]) -> dict[str, str]:
    """Return deterministic preparation guidance from organizer-supplied data.

    The V1 screen calls this an AI summary, but the V2 deployment does not have
    a private model provider configured. Keeping the calculation local makes
    the feature useful without claiming that an external model ran or that any
    event data was changed.
    """

    participants = body.get("confirmed_participants", 0)
    if isinstance(participants, bool) or not isinstance(participants, int) or participants < 0 or participants > 1_000_000:
        raise ValueError("confirmed_participants must be a non-negative integer")
    raw_addons = body.get("addons")
    if not isinstance(raw_addons, list) or len(raw_addons) > 100:
        raise ValueError("addons must be a list")
    addons: list[tuple[str, int, int, list[tuple[str, int]]]] = []
    for raw in raw_addons:
        if not isinstance(raw, dict):
            raise ValueError("each add-on must be an object")
        name = _bounded_text(raw.get("name"), "addon name", 1, 160)
        total_quantity = raw.get("total_quantity", 0)
        registration_count = raw.get("registration_count", 0)
        if any(isinstance(value, bool) or not isinstance(value, int) or value < 0 for value in (total_quantity, registration_count)):
            raise ValueError("add-on quantities must be non-negative integers")
        raw_options = raw.get("options", [])
        if not isinstance(raw_options, list) or len(raw_options) > 100:
            raise ValueError("add-on options must be a list")
        options: list[tuple[str, int]] = []
        for option in raw_options:
            if not isinstance(option, dict):
                raise ValueError("add-on option must be an object")
            option_name = _bounded_text(option.get("name"), "option name", 1, 160)
            count = option.get("count", 0)
            if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                raise ValueError("option count must be a non-negative integer")
            options.append((option_name, count))
        addons.append((name, total_quantity, registration_count, options))

    if not addons:
        return {
            "source": "local",
            "summary": f"Overview: {participants} confirmed participant{'s' if participants != 1 else ''}.\n\nPreparation: No add-on selections need preparation yet.",
        }

    lines = [f"Overview: {participants} confirmed participant{'s' if participants != 1 else ''}.", "", "Preparation:"]
    for name, quantity, registrations, options in addons:
        lines.append(f"- {name}: prepare {quantity} unit{'s' if quantity != 1 else ''} for {registrations} registration{'s' if registrations != 1 else ''}.")
        if options:
            breakdown = ", ".join(f"{option}: {count}" for option, count in options)
            lines.append(f"- {name} breakdown: {breakdown}.")
    lines.extend(["", "Next actions:", "- Confirm quantities with vendors before event day.", "- Recheck the preparation list after the final registration cutoff."])
    return {"source": "local", "summary": "\n".join(lines)}


def _public_announcements(compatibility: dict[str, Any] | None) -> list[dict[str, Any]]:
    items = _organizer_announcements(compatibility or {})
    result = []
    for item in items:
        if item.get("status") != "PUBLISHED":
            continue
        result.append({
            "id": item["id"],
            "title": item.get("title", ""),
            "body": item.get("body", ""),
            "publishedAt": item.get("publishedAt"),
            "updatedAt": item.get("updatedAt"),
            "isPinned": bool(item.get("isPinned", False)),
        })
    return result


def _announcement_payload(body: dict[str, Any], existing: dict[str, Any] | None) -> dict[str, Any]:
    import time

    now = _iso_timestamp(int(time.time()))
    current = existing or {}
    title = _bounded_text(body.get("title", current.get("title")), "title", 1, 180)
    message = _bounded_text(body.get("body", current.get("body")), "body", 1, 10_000)
    status = body.get("status", current.get("status", "DRAFT"))
    if status not in {"DRAFT", "SCHEDULED", "PUBLISHED", "ARCHIVED"}:
        raise ValueError("announcement status is invalid")
    scheduled_for = body.get("scheduled_for", current.get("scheduledFor"))
    if scheduled_for is not None and not isinstance(scheduled_for, str):
        raise ValueError("scheduled_for must be an ISO timestamp")
    is_pinned = body.get("is_pinned", current.get("isPinned", False))
    if not isinstance(is_pinned, bool):
        raise ValueError("is_pinned must be a boolean")
    published_at = current.get("publishedAt")
    if status == "PUBLISHED" and not published_at:
        published_at = now
    return {
        "id": current.get("id") or f"announcement-{uuid.uuid4().hex}",
        "eventId": current.get("eventId"),
        "title": title,
        "body": message,
        "status": status,
        "scheduledFor": scheduled_for if status == "SCHEDULED" else None,
        "publishedAt": published_at if status == "PUBLISHED" else None,
        "updatedAt": now,
        "isPinned": is_pinned if status == "PUBLISHED" else False,
    }


def _checkin_matrix(client: Any, *, organization_id: str, event_id: str) -> dict[str, Any]:
    core_table_name = _required_environment("CORE_TABLE_NAME")
    checkpoint_page = list_event_checkpoints(
        client,
        core_table_name=core_table_name,
        organization_id=organization_id,
        event_id=event_id,
    )
    checkpoints = checkpoint_page.get("checkpoints", [])
    rows: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        page = list_event_registrations(
            client,
            core_table_name=core_table_name,
            organization_id=organization_id,
            event_id=event_id,
            limit=100,
            cursor=cursor,
        )
        rows.extend(page.get("registrations", []))
        cursor = page.get("nextCursor")
        if not isinstance(cursor, str) or not cursor:
            break
    scan_response = client.query(
        TableName=core_table_name,
        IndexName="EventIndex",
        KeyConditionExpression="#g2pk = :g2pk",
        ExpressionAttributeNames={"#g2pk": "G2PK"},
        ExpressionAttributeValues={":g2pk": {"S": f"ORG#{organization_id}#EVENT#{event_id}#CHECKINS"}},
        Limit=1000,
    )
    scans_by_registration: dict[str, dict[str, dict[str, Any]]] = {}
    for item in scan_response.get("Items", []) if isinstance(scan_response, dict) else []:
        if not isinstance(item, dict):
            continue
        registration_id = _optional_text(item, "registrationId")
        checkpoint_id = _optional_text(item, "checkpointId")
        if registration_id and checkpoint_id:
            scans_by_registration.setdefault(registration_id, {})[checkpoint_id] = {
                "scannedAt": _iso_timestamp(_number_from_item(item, "checkedInAtEpoch")),
                "checkpointName": next((checkpoint.get("name") for checkpoint in checkpoints if checkpoint.get("id") == checkpoint_id), checkpoint_id),
            }
    confirmed = [row for row in rows if row.get("status") in {"confirmed", "checked_in"}]
    items = []
    for row in confirmed:
        registration_id = row.get("registrationId")
        participant = row.get("participant") if isinstance(row.get("participant"), dict) else {}
        scans = scans_by_registration.get(registration_id, {})
        timeline = sorted(scans.values(), key=lambda scan: scan.get("scannedAt") or "")
        items.append({
            "registrationId": registration_id,
            "registrationReference": row.get("registrationReference") or registration_id,
            "participantName": participant.get("fullName") or "Participant",
            "participantNames": [participant.get("fullName") or "Participant"],
            "participantCount": 1,
            "scans": {checkpoint.get("id"): scans.get(checkpoint.get("id")) for checkpoint in checkpoints},
            "timeline": timeline,
        })
    counts = [
        {
            "checkpointId": checkpoint.get("id"),
            "scanned": sum(1 for item in items if item["scans"].get(checkpoint.get("id"))),
            "total": len(items),
        }
        for checkpoint in checkpoints
    ]
    return {
        "eventName": checkpoint_page.get("eventName") or event_id,
        "checkpoints": checkpoints,
        "counts": counts,
        "items": items,
        "totalParticipants": len(items),
    }


def _allocation_state(compatibility: dict[str, Any]) -> dict[str, Any]:
    raw = compatibility.get("allocations")
    raw = raw if isinstance(raw, dict) else {}
    items = raw.get("items") if isinstance(raw.get("items"), dict) else {}
    history = raw.get("history") if isinstance(raw.get("history"), list) else []
    plan = raw.get("plan") if isinstance(raw.get("plan"), dict) else None
    return {
        "items": {str(key): dict(value) for key, value in items.items() if isinstance(value, dict)},
        "history": [dict(value) for value in history if isinstance(value, dict)][-2000:],
        "plan": dict(plan) if plan else None,
    }


def _allocation_config(compatibility: dict[str, Any]) -> dict[str, Any]:
    raw = compatibility.get("allocationConfig")
    if isinstance(raw, dict):
        return {
            "number_enabled": bool(raw.get("number_enabled", raw.get("numberEnabled", True))),
            "number_label": raw.get("number_label", raw.get("numberLabel", "Bib Number")),
            "scope": raw.get("scope", "individual"),
        }
    return {"number_enabled": True, "number_label": "Bib Number", "scope": "individual"}


def _allocation_views(client: Any, *, organization_id: str, event_id: str, compatibility: dict[str, Any], allocations: dict[str, Any], event_date_epoch: int | None = None) -> list[dict[str, Any]]:
    rows = _race_registration_rows(client, organization_id=organization_id, event_id=event_id, compatibility=compatibility, event_date_epoch=event_date_epoch)
    result = []
    for row in rows:
        saved = allocations["items"].get(row["registrationId"], {})
        saved_status = saved.get("status", "unassigned") if isinstance(saved, dict) else "unassigned"
        saved_number = saved.get("allocationNumber") if isinstance(saved, dict) else None
        retired_number = saved.get("retiredNumber") if isinstance(saved, dict) and isinstance(saved.get("retiredNumber"), int) else None
        # Treat a stale number on an unassigned/withdrawn record as cleared at
        # the read boundary. This keeps organizer/public exports consistent
        # while older compatibility records are being repaired.
        allocation_number = saved_number if saved_status in {"draft", "published"} and isinstance(saved_number, int) else None
        allocation_status = saved_status if saved_status in {"draft", "published", "withdrawn", "unassigned"} else "unassigned"
        if allocation_status in {"draft", "published"} and allocation_number is None:
            allocation_status = "unassigned"
        result.append({
            "id": row["registrationId"],
            "registration_reference": row.get("registrationReference") or display_registration_reference(row["registrationId"]),
            "status": row.get("status") or "confirmed",
            "participant_name": row["participantName"],
            "participant_email": row.get("participantEmail"),
            "participant_phone": row.get("participantPhone"),
            "check_in_status": row.get("checkInStatus") or "not_checked_in",
            "category_name": row.get("categoryName"),
            "ticket_name": row.get("ticketName") or row.get("categoryName") or "General admission",
            "team_name": None,
            "gender": row.get("gender"),
            "age": row.get("age"),
            "allocation_number": allocation_number,
            "allocation_retired_number": retired_number,
            "allocation_status": allocation_status,
            "allocation_assigned_at": saved.get("assignedAt") if isinstance(saved, dict) else None,
            "allocation_updated_at": saved.get("updatedAt") if isinstance(saved, dict) else None,
            "allocation_version": saved.get("allocationVersion", 0) if isinstance(saved, dict) and isinstance(saved.get("allocationVersion", 0), int) else 0,
            "created_at": row.get("createdAt"),
        })
    return result


def _allocation_summary(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for row in rows:
        category_id = row.get("category_name") or "general"
        summary = grouped.setdefault(category_id, {"category_id": category_id, "category_name": row.get("category_name") or "General admission", "total_registrations": 0, "unassigned": 0, "draft": 0, "published": 0, "withdrawn": 0})
        summary["total_registrations"] += 1
        status = row.get("allocation_status")
        if status in {"unassigned", "draft", "published", "withdrawn"}:
            summary[status] += 1
    return list(grouped.values())


def _allocation_csv(
    rows: list[dict[str, Any]],
    *,
    event_name: str | None = None,
    event_date: str | None = None,
    event_location: str | None = None,
) -> str:
    """Build a spreadsheet-safe organizer allocation export."""

    output = StringIO()
    writer = csv.writer(output)
    writer.writerow(["SportPass India"])
    writer.writerow(["Bib allocation list"])
    writer.writerow(["Event", _csv_cell(event_name)])
    writer.writerow(["Event date", _csv_cell(event_date)])
    writer.writerow(["Location", _csv_cell(event_location)])
    writer.writerow([])
    writer.writerow([
        "registration_reference",
        "participant_name",
        "participant_email",
        "participant_phone",
        "category",
        "ticket",
        "number",
        "allocation_status",
        "registration_status",
        "check_in_status",
        "registered_at",
        "allocation_updated_at",
    ])
    for row in sorted(rows, key=lambda item: (
        not (item.get("allocation_status") in {"draft", "published"} and isinstance(item.get("allocation_number"), int)),
        item.get("allocation_number") or 0,
        str(item.get("participant_name") or "").casefold(),
    )):
        # Keep assigned numbers at the top while retaining deterministic name order.
        number = row.get("allocation_number") if row.get("allocation_status") in {"draft", "published"} else None
        writer.writerow([
            _csv_cell(row.get("registration_reference")),
            _csv_cell(row.get("participant_name")),
            _csv_cell(row.get("participant_email")),
            _csv_cell(row.get("participant_phone")),
            _csv_cell(row.get("category_name")),
            _csv_cell(row.get("ticket_name")),
            _csv_cell(number),
            _csv_cell(row.get("allocation_status")),
            _csv_cell(row.get("status")),
            _csv_cell(row.get("check_in_status")),
            _csv_cell(row.get("created_at")),
            _csv_cell(row.get("allocation_updated_at")),
        ])
    return output.getvalue()


def _allocation_location(compatibility: dict[str, Any]) -> str | None:
    location = compatibility.get("location") if isinstance(compatibility, dict) else None
    if not isinstance(location, dict):
        return None
    parts = [
        location.get("name"),
        location.get("address"),
        location.get("city"),
        location.get("state"),
        location.get("country"),
    ]
    values = [str(value).strip() for value in parts if isinstance(value, str) and value.strip()]
    return ", ".join(dict.fromkeys(values)) or None


def _start_list_state(compatibility: dict[str, Any]) -> dict[str, Any]:
    raw = compatibility.get("startList") if isinstance(compatibility, dict) else None
    raw = raw if isinstance(raw, dict) else {}
    draft = raw.get("draft") if isinstance(raw.get("draft"), dict) else None
    published = raw.get("published") if isinstance(raw.get("published"), dict) else None
    history = raw.get("history") if isinstance(raw.get("history"), list) else []
    return {
        "draft": dict(draft) if draft else None,
        "published": dict(published) if published else None,
        "history": [dict(item) for item in history if isinstance(item, dict)][-2000:],
    }


def _start_list_group_rows(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {str(row.get("registrationId")): row for row in rows if isinstance(row.get("registrationId"), str)}


def _start_list_entry_views(
    document: dict[str, Any] | None,
    rows: list[dict[str, Any]],
    allocations: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    if not isinstance(document, dict):
        return []
    rows_by_id = _start_list_group_rows(rows)
    groups = {
        str(group.get("id")): group
        for group in document.get("groups", [])
        if isinstance(group, dict) and isinstance(group.get("id"), str)
    }
    raw_entries = document.get("entries") if isinstance(document.get("entries"), list) else []
    result: list[dict[str, Any]] = []
    for raw in raw_entries:
        if not isinstance(raw, dict):
            continue
        registration_id = raw.get("registrationId") or raw.get("registration_id")
        source = rows_by_id.get(registration_id) if isinstance(registration_id, str) else None
        if not source and not isinstance(registration_id, str):
            continue
        source = source or {}
        allocation = allocations.get(registration_id, {})
        group_id = raw.get("groupId") or raw.get("group_id") or category_group_id(source)
        group = groups.get(group_id, {})
        result.append({
            "registrationId": registration_id,
            "groupId": group_id,
            "groupLabel": group.get("label") or source.get("categoryName") or "General admission",
            "position": raw.get("position"),
            "participantName": raw.get("participantName") or source.get("participantName") or "Participant",
            "participantEmail": source.get("participantEmail"),
            "teamName": source.get("teamName"),
            "categoryId": source.get("categoryId"),
            "categoryName": raw.get("categoryName") or source.get("categoryName"),
            "gender": source.get("gender"),
            "age": source.get("age"),
            "registeredAt": source.get("createdAt"),
            "registrationReference": raw.get("registrationReference") or source.get("registrationReference"),
            "bibNumber": raw.get("bibNumber") if isinstance(raw.get("bibNumber"), int) else allocation.get("allocationNumber") if isinstance(allocation, dict) else None,
        })
    return sorted(result, key=lambda item: (
        next((group.get("position", 999999) for group in groups.values() if group.get("id") == item["groupId"]), 999999),
        item.get("position") if isinstance(item.get("position"), int) else 999999,
        str(item.get("registrationId")),
    ))


def _effective_start_list_draft(
    state: dict[str, Any],
    rows: list[dict[str, Any]],
    allocations: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    active_rows = [
        row for row in rows
        if allocations.get(str(row.get("registrationId")), {}).get("status") != "withdrawn"
    ]
    saved = state.get("draft")
    if not isinstance(saved, dict):
        return {
            **build_start_list_draft(active_rows, allocations),
            "version": 0,
            "updatedAt": None,
            "updatedBy": None,
        }
    rows_by_id = _start_list_group_rows(active_rows)
    draft = {
        "version": saved.get("version", 0),
        "sortRules": normalize_sort_rules(saved.get("sortRules")),
        "groups": [dict(group) for group in saved.get("groups", []) if isinstance(group, dict)],
        # Withdrawn or deleted registrations must fall out of the editable
        # draft automatically so the organizer can publish the remaining
        # roster without repairing stale rows by hand.
        "entries": [
            dict(entry)
            for entry in saved.get("entries", [])
            if isinstance(entry, dict)
            and isinstance(entry.get("registrationId"), str)
            and entry.get("registrationId") in rows_by_id
        ],
        "updatedAt": saved.get("updatedAt"),
        "updatedBy": saved.get("updatedBy"),
    }
    existing_ids = {
        str(entry.get("registrationId"))
        for entry in draft["entries"]
        if isinstance(entry.get("registrationId"), str) and entry.get("registrationId") in rows_by_id
    }
    group_by_id = {
        str(group.get("id")): group
        for group in draft["groups"]
        if isinstance(group.get("id"), str)
    }
    for row in active_rows:
        registration_id = str(row.get("registrationId"))
        if registration_id in existing_ids:
            continue
        group_id = category_group_id(row)
        group_by_id.setdefault(group_id, {
            "id": group_id,
            "label": row.get("categoryName") or "General admission",
            "categoryId": row.get("categoryId"),
            "position": len(group_by_id) + 1,
        })
        positions = [
            entry.get("position") for entry in draft["entries"]
            if entry.get("groupId") == group_id and isinstance(entry.get("position"), int)
        ]
        draft["entries"].append({
            "registrationId": registration_id,
            "groupId": group_id,
            "position": max(positions, default=0) + 1,
        })
    populated_group_ids = {entry.get("groupId") for entry in draft["entries"]}
    draft["groups"] = sorted(
        (group for group in group_by_id.values() if group.get("id") in populated_group_ids),
        key=lambda group: group.get("position", 999999),
    )
    return draft


def _start_list_signature(document: dict[str, Any] | None) -> list[tuple[int, str, int | None, int | None]]:
    if not isinstance(document, dict):
        return []
    group_order = {
        str(group.get("id")): group.get("position", 999999)
        for group in document.get("groups", [])
        if isinstance(group, dict) and isinstance(group.get("id"), str)
    }
    return sorted(
        (
            group_order.get(str(entry.get("groupId")), 999999),
            str(entry.get("registrationId")),
            entry.get("position") if isinstance(entry.get("position"), int) else None,
            entry.get("bibNumber") if isinstance(entry.get("bibNumber"), int) else None,
        )
        for entry in document.get("entries", [])
        if isinstance(entry, dict)
    )


def _start_list_payload(
    *,
    rows: list[dict[str, Any]],
    allocations: dict[str, dict[str, Any]],
    state: dict[str, Any],
    event_name: str,
    event_date: str | None,
    event_location: str | None,
    number_label: str,
) -> dict[str, Any]:
    draft = _effective_start_list_draft(state, rows, allocations)
    draft_entries = _start_list_entry_views(draft, rows, allocations)
    published = state.get("published") if isinstance(state.get("published"), dict) else None
    published_entries = _start_list_entry_views(published, rows, allocations)
    draft_validation = validate_start_list_entries(rows, allocations, draft.get("entries", []))
    active_rows = [
        row for row in rows
        if allocations.get(str(row.get("registrationId")), {}).get("status") != "withdrawn"
    ]
    missing_bibs = [
        row.get("participantName") or row.get("registrationId")
        for row in active_rows
        if not isinstance(allocations.get(str(row.get("registrationId")), {}).get("allocationNumber"), int)
        or allocations.get(str(row.get("registrationId")), {}).get("status") != "published"
    ]
    if missing_bibs:
        draft_validation.append(f"{len(missing_bibs)} participant(s) need published bib numbers first")
    status = "not_started"
    if published:
        published_signature = _start_list_signature({"groups": published.get("groups", []), "entries": [
            {
                **entry,
                "bibNumber": entry.get("bibNumber"),
            }
            for entry in published.get("entries", [])
            if isinstance(entry, dict)
        ]})
        current_signature = _start_list_signature({"groups": draft.get("groups", []), "entries": [
            {
                **entry,
                "bibNumber": allocations.get(str(entry.get("registrationId")), {}).get("allocationNumber"),
            }
            for entry in draft.get("entries", [])
            if isinstance(entry, dict)
        ]})
        status = "published" if published_signature == current_signature else "needs_republish"
    elif draft.get("entries"):
        status = "draft"
    return {
        "event": {
            "id": None,
            "name": event_name,
            "date": event_date,
            "location": event_location,
        },
        "numberLabel": number_label,
        "status": status,
        "draft": {**draft, "entries": draft_entries},
        "published": ({**published, "entries": published_entries} if published else None),
        "validation": {
            "readyToPublish": not draft_validation,
            "errors": draft_validation,
            "activeParticipants": len(active_rows),
            "assignedParticipants": len(active_rows) - len(missing_bibs),
        },
    }


def _start_list_csv(payload: dict[str, Any]) -> str:
    output = StringIO()
    writer = csv.writer(output)
    event = payload.get("event") if isinstance(payload.get("event"), dict) else {}
    writer.writerow(["SportPass India"])
    writer.writerow(["Start list"])
    writer.writerow(["Event", _csv_cell(event.get("name"))])
    writer.writerow(["Event date", _csv_cell(event.get("date"))])
    writer.writerow(["Location", _csv_cell(event.get("location"))])
    writer.writerow([])
    writer.writerow(["group", "position", "bib_number", "participant_name", "category", "registration_reference"])
    published = payload.get("published") if isinstance(payload.get("published"), dict) else {}
    entries = published.get("entries") if isinstance(published.get("entries"), list) else []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        writer.writerow([
            _csv_cell(entry.get("groupLabel")),
            _csv_cell(entry.get("position")),
            _csv_cell(entry.get("bibNumber")),
            _csv_cell(entry.get("participantName")),
            _csv_cell(entry.get("categoryName")),
            _csv_cell(entry.get("registrationReference")),
        ])
    return output.getvalue()


def _csv_cell(value: Any) -> str:
    text = "" if value is None else str(value)
    if text.startswith(("=", "+", "-", "@")):
        return "'" + text
    return text


def _allocation_history_rows(
    actor_id: str,
    rows: list[dict[str, Any]],
    assignments: list[Any],
    allocations: dict[str, Any],
    previous_numbers: dict[str, int | None],
    reason: str | None = None,
) -> list[dict[str, Any]]:
    row_ids = {row.get("id") for row in rows}
    now = _iso_timestamp(int(__import__("time").time()))
    history = []
    for assignment in assignments:
        if not isinstance(assignment, dict):
            continue
        registration_id = assignment.get("registration_id", assignment.get("registrationId"))
        if registration_id not in row_ids:
            continue
        number = assignment.get("allocation_number", assignment.get("allocationNumber"))
        if not isinstance(number, int):
            continue
        registration = next((row for row in rows if row.get("id") == registration_id), None)
        entry = {"id": f"allocation-history-{uuid.uuid4().hex}", "registration_id": registration_id, "registration_reference": (registration or {}).get("registration_reference") or display_registration_reference(registration_id), "old_number": previous_numbers.get(registration_id), "new_number": number, "changed_by_user_id": actor_id, "changed_by_user_name": None, "changed_at": now}
        if reason:
            entry["reason"] = reason
        history.append(entry)
    return history


def _positive_integer(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1 or value > 1_000_000:
        raise ValueError(f"{name} must be a positive integer")
    return value


def _race_result_state(compatibility: dict[str, Any]) -> dict[str, Any]:
    raw = compatibility.get("raceResults")
    raw = raw if isinstance(raw, dict) else {}
    entries = raw.get("entries") if isinstance(raw.get("entries"), list) else []
    published = raw.get("publishedCategories") if isinstance(raw.get("publishedCategories"), list) else []
    return {"entries": [dict(item) for item in entries if isinstance(item, dict)], "publishedCategories": [item for item in published if isinstance(item, str)]}


def _valid_hhmmss(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    parts = value.split(":")
    if len(parts) != 3:
        return False
    try:
        hours, minutes, seconds = (int(part) for part in parts)
    except ValueError:
        return False
    return 0 <= hours < 100 and 0 <= minutes < 60 and 0 <= seconds < 60 and all(len(part) == 2 for part in parts)


def _seconds_hhmmss(value: str | None) -> int | None:
    if not _valid_hhmmss(value):
        return None
    hours, minutes, seconds = (int(part) for part in value.split(":"))
    return hours * 3600 + minutes * 60 + seconds


def _race_registration_rows(client: Any, *, organization_id: str, event_id: str, compatibility: dict[str, Any] | None = None, event_date_epoch: int | None = None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        page = list_event_registrations(client, core_table_name=_required_environment("CORE_TABLE_NAME"), organization_id=organization_id, event_id=event_id, limit=100, cursor=cursor)
        rows.extend(page.get("registrations", []))
        cursor = page.get("nextCursor")
        if not isinstance(cursor, str) or not cursor:
            break
    return [_race_registration_view(row, compatibility or {}, event_date_epoch=event_date_epoch) for row in rows if row.get("status") in {"confirmed", "checked_in"}]


def _race_registration_view(row: dict[str, Any], compatibility: dict[str, Any], *, event_date_epoch: int | None = None) -> dict[str, Any]:
    participant = row.get("participant") if isinstance(row.get("participant"), dict) else {}
    responses = row.get("responses") if isinstance(row.get("responses"), dict) else participant.get("responses") if isinstance(participant.get("responses"), dict) else {}
    raw_age = responses.get("age")
    age = raw_age if isinstance(raw_age, int) and not isinstance(raw_age, bool) and 0 <= raw_age <= 130 else None
    if age is None and isinstance(raw_age, str) and raw_age.strip().isdigit():
        parsed_age = int(raw_age.strip())
        age = parsed_age if 0 <= parsed_age <= 130 else None
    if age is None and isinstance(responses.get("date_of_birth"), str) and event_date_epoch is not None:
        try:
            from datetime import date, datetime, timezone
            date_of_birth = date.fromisoformat(responses["date_of_birth"])
            event_date = datetime.fromtimestamp(event_date_epoch, tz=timezone.utc).date()
            age = event_date.year - date_of_birth.year - ((event_date.month, event_date.day) < (date_of_birth.month, date_of_birth.day))
            if age < 0 or age > 130:
                age = None
        except (TypeError, ValueError, OverflowError):
            age = None
    raw_gender = responses.get("gender")
    gender = raw_gender.strip() if isinstance(raw_gender, str) and raw_gender.strip() else None
    category = _category_for_ticket(compatibility, row.get("ticketId"))
    return {
        "registrationId": row.get("registrationId"),
        "status": row.get("status") or "confirmed",
        "checkInStatus": row.get("checkInStatus") or "not_checked_in",
        "registrationReference": row.get("registrationReference") or (display_registration_reference(row["registrationId"]) if isinstance(row.get("registrationId"), str) else None),
        "participantId": row.get("participantId") if isinstance(row.get("participantId"), str) else row.get("registrationId"),
        "participantName": participant.get("fullName") or row.get("registrationId"),
        "participantEmail": participant.get("email"),
        "participantPhone": participant.get("phone"),
        "gender": gender,
        "age": age,
        "responses": responses,
        "categoryId": category["id"] if category else None,
        "categoryName": category["name"] if category else None,
        "ticketName": _ticket_name(category, row.get("ticketId")),
        "createdAt": _iso_timestamp(row.get("createdAtEpoch")) if isinstance(row.get("createdAtEpoch"), int) else None,
    }


def _category_for_ticket(compatibility: dict[str, Any], ticket_id: Any) -> dict[str, Any] | None:
    categories = _competition_categories(compatibility)
    if isinstance(ticket_id, str):
        for category in categories:
            tickets = category.get("tickets") if isinstance(category.get("tickets"), list) else []
            if any(isinstance(ticket, dict) and ticket.get("id") == ticket_id for ticket in tickets):
                return category
    return categories[0] if len(categories) == 1 else None


def _ticket_name(category: dict[str, Any] | None, ticket_id: Any) -> str | None:
    if category:
        tickets = category.get("tickets") if isinstance(category.get("tickets"), list) else []
        for ticket in tickets:
            if isinstance(ticket, dict) and ticket.get("id") == ticket_id and isinstance(ticket.get("name"), str):
                return ticket["name"]
        return category.get("name")
    return ticket_id if isinstance(ticket_id, str) else None


def _organizer_race_results(
    client: Any,
    *,
    organization_id: str,
    event_id: str,
    compatibility: dict[str, Any],
    allocations: dict[str, Any] | None = None,
    event_name: str | None = None,
    sport: str | None = None,
) -> dict[str, Any]:
    state = _race_result_state(compatibility)
    registration_rows = _race_registration_rows(client, organization_id=organization_id, event_id=event_id, compatibility=compatibility)
    by_id = {row["registrationId"]: row for row in registration_rows}
    entries = []
    for saved in state["entries"]:
        registration_id = saved.get("registrationId")
        source = by_id.get(registration_id)
        if not source:
            continue
        entries.append({**saved, "participantId": source["participantId"], "participantName": source["participantName"], "categoryName": saved.get("categoryName") or source.get("categoryName"), "bibNumber": _published_or_draft_bib(compatibility, registration_id, allocations=allocations), "rank": None, "paceSecondsPerKm": None, "speedKmhX100": None})
    existing_ids = {item.get("registrationId") for item in entries}
    for source in registration_rows:
        if source["registrationId"] in existing_ids:
            continue
        entries.append({"registrationId": source["registrationId"], "participantId": source["participantId"], "participantName": source["participantName"], "categoryId": source["categoryId"], "categoryName": source.get("categoryName"), "resultStatus": "Finished", "finishTimeHhmmss": None, "bibNumber": _published_or_draft_bib(compatibility, source["registrationId"], allocations=allocations), "rank": None, "paceSecondsPerKm": None, "speedKmhX100": None})
    category_groups: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        category_groups.setdefault(entry.get("categoryId") or "__none__", []).append(entry)
    for group in category_groups.values():
        finished = sorted((item for item in group if item.get("resultStatus") == "Finished" and _seconds_hhmmss(item.get("finishTimeHhmmss")) is not None), key=lambda item: _seconds_hhmmss(item.get("finishTimeHhmmss")) or 0)
        for rank, item in enumerate(finished, start=1):
            item["rank"] = rank
    categories = _competition_categories(compatibility)
    category_statuses = {category["id"]: "published" if category["id"] in state["publishedCategories"] else "draft" for category in categories}
    if any(item.get("categoryId") is None for item in entries):
        category_statuses["__none__"] = "published" if "__none__" in state["publishedCategories"] else "draft"
    all_category_keys = set(category_statuses)
    published = bool(all_category_keys) and all(key in state["publishedCategories"] for key in all_category_keys)
    return {"eventId": event_id, "eventName": event_name or event_id, "sport": sport or "", "resultSetStatus": "published" if published else "draft", "categoryStatuses": category_statuses, "entries": entries}


def _published_or_draft_bib(
    compatibility: dict[str, Any],
    registration_id: str,
    *,
    allocations: dict[str, Any] | None = None,
) -> int | None:
    if not isinstance(allocations, dict):
        allocations = _allocation_state(compatibility)
    item = allocations["items"].get(registration_id)
    return item.get("allocationNumber") if isinstance(item, dict) else None


def _public_number_list(client: Any, *, organization_id: str, event_id: str, view: Any) -> dict[str, Any]:
    compatibility = view.compatibility or {}
    allocations = (
        _load_normalized_operation(
            client,
            organization_id=organization_id,
            event_id=event_id,
            kind="allocations",
            default={"items": {}, "plan": None},
        )[0]
        if getattr(view, "operations_storage_version", 1) >= 2
        else _allocation_state(compatibility)
    )
    categories = [{"id": item["id"], "name": item["name"]} for item in _competition_categories(compatibility)]
    rows = _race_registration_rows(client, organization_id=organization_id, event_id=event_id, compatibility=compatibility)
    entries = []
    for row in rows:
        allocation = allocations["items"].get(row["registrationId"])
        if not isinstance(allocation, dict) or allocation.get("status") != "published" or not isinstance(allocation.get("allocationNumber"), int):
            continue
        entries.append({"allocationNumber": allocation["allocationNumber"], "displayName": row["participantName"], "categoryName": row.get("categoryName"), "teamName": None})
    entries.sort(key=lambda item: item["allocationNumber"])
    return {"event": {"id": view.event_id, "title": view.name, "date": _iso_date(view.starts_at_epoch), "sport": view.sport, "location": "SportPass India"}, "numberLabel": _allocation_config(compatibility)["number_label"], "categories": categories, "entries": entries}


def _public_start_list(client: Any, *, organization_id: str, event_id: str, view: Any) -> dict[str, Any]:
    compatibility = view.compatibility or {}
    if getattr(view, "operations_storage_version", 1) >= 2:
        allocations = _load_normalized_operation(
            client,
            organization_id=organization_id,
            event_id=event_id,
            kind="allocations",
            default={"items": {}, "plan": None},
        )[0]
        state = _load_normalized_operation(
            client,
            organization_id=organization_id,
            event_id=event_id,
            kind="start_list",
            default={"draft": None, "published": None, "history": []},
        )[0]
    else:
        allocations = _allocation_state(compatibility)
        state = _start_list_state(compatibility)
    published = state.get("published")
    if not isinstance(published, dict):
        return {
            "published": False,
            "event": {"id": view.event_id, "title": view.name, "date": _iso_date(view.starts_at_epoch), "sport": view.sport, "location": _allocation_location(compatibility) or "SportPass India"},
            "numberLabel": _allocation_config(compatibility)["number_label"],
            "groups": [],
            "entries": [],
        }
    rows = _race_registration_rows(client, organization_id=organization_id, event_id=event_id, compatibility=compatibility, event_date_epoch=view.starts_at_epoch)
    payload = _start_list_payload(
        rows=rows,
        allocations=allocations["items"],
        state=state,
        event_name=view.name,
        event_date=_iso_date(view.starts_at_epoch),
        event_location=_allocation_location(compatibility) or "SportPass India",
        number_label=_allocation_config(compatibility)["number_label"],
    )
    published_entries = payload.get("published", {}).get("entries", []) if isinstance(payload.get("published"), dict) else []
    groups = payload.get("published", {}).get("groups", []) if isinstance(payload.get("published"), dict) else []
    return {
        "published": True,
        "version": published.get("version"),
        "publishedAt": published.get("publishedAt"),
        "event": {"id": view.event_id, "title": view.name, "date": _iso_date(view.starts_at_epoch), "sport": view.sport, "location": _allocation_location(compatibility) or "SportPass India"},
        "numberLabel": _allocation_config(compatibility)["number_label"],
        "groups": groups,
        "entries": [
            {
                "position": entry.get("position"),
                "groupId": entry.get("groupId"),
                "groupLabel": entry.get("groupLabel"),
                "bibNumber": entry.get("bibNumber"),
                "displayName": entry.get("participantName"),
                "categoryName": entry.get("categoryName"),
                "teamName": entry.get("teamName"),
            }
            for entry in published_entries
            if isinstance(entry, dict) and isinstance(entry.get("bibNumber"), int)
        ],
    }


def _competition_state(compatibility: dict[str, Any]) -> dict[str, Any]:
    raw = compatibility.get("competition")
    raw = raw if isinstance(raw, dict) else {}
    courts = raw.get("courts") if isinstance(raw.get("courts"), list) else []
    rounds = raw.get("rounds") if isinstance(raw.get("rounds"), dict) else {}
    matches = raw.get("matches") if isinstance(raw.get("matches"), list) else []
    scoring = raw.get("scoringConfig") if isinstance(raw.get("scoringConfig"), dict) else {}
    team_scoring = raw.get("teamScoring") if isinstance(raw.get("teamScoring"), dict) else {}
    return {
        "tournamentFormat": raw.get("tournamentFormat") if raw.get("tournamentFormat") in {"league", "knockout", "league_knockout"} else "knockout",
        "courts": [dict(item) for item in courts if isinstance(item, dict)],
        "rounds": {str(key): [dict(item) for item in value if isinstance(item, dict)] for key, value in rounds.items() if isinstance(value, list)},
        "scoringConfig": {str(key): dict(value) for key, value in scoring.items() if isinstance(value, dict)},
        "teamScoring": {str(key): dict(value) for key, value in team_scoring.items() if isinstance(value, dict)},
        "matches": [dict(item) for item in matches if isinstance(item, dict)],
    }


def _competition_categories(compatibility: dict[str, Any]) -> list[dict[str, Any]]:
    raw = compatibility.get("categories")
    if not isinstance(raw, list) or not raw:
        return [{"id": "category-0", "name": "General admission", "entryType": "singles", "tickets": []}]
    categories: list[dict[str, Any]] = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            continue
        categories.append({
            "id": item.get("id") if isinstance(item.get("id"), str) and item.get("id") else f"category-{index}",
            "name": item.get("name") if isinstance(item.get("name"), str) and item.get("name") else f"Category {index + 1}",
            "entryType": item.get("entryType") if item.get("entryType") in {"singles", "doubles", "team"} else "singles",
            "tickets": item.get("tickets") if isinstance(item.get("tickets"), list) else [],
        })
    return categories or [{"id": "category-0", "name": "General admission", "entryType": "singles", "tickets": []}]


def _competition_category(compatibility: dict[str, Any], category_id: str) -> dict[str, Any]:
    category = next((item for item in _competition_categories(compatibility) if item["id"] == category_id), None)
    if category is None:
        raise EventUnavailable("event category is not available")
    return category


def _scoring_config_views(compatibility: dict[str, Any]) -> list[dict[str, Any]]:
    state = _competition_state(compatibility)
    result = []
    for category in _competition_categories(compatibility):
        configured = state["scoringConfig"].get(category["id"], {})
        result.append({
            "categoryId": category["id"],
            "categoryName": category["name"],
            "gamesToWin": int(configured.get("gamesToWin", 2)),
            "pointsPerGame": int(configured.get("pointsPerGame", 21)),
        })
    return result


def _nonnegative_integer(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer")
    return value


def _competition_entries(client: Any, *, organization_id: str, event_id: str, category_id: str, compatibility: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        page = list_event_registrations(
            client,
            core_table_name=_required_environment("CORE_TABLE_NAME"),
            organization_id=organization_id,
            event_id=event_id,
            limit=100,
            cursor=cursor,
        )
        rows.extend(page.get("registrations", []))
        cursor = page.get("nextCursor")
        if not isinstance(cursor, str) or not cursor:
            break
    category = _competition_category(compatibility, category_id)
    ticket_name = category["name"]
    tickets = category.get("tickets") if isinstance(category.get("tickets"), list) else []
    if tickets and isinstance(tickets[0], dict):
        ticket_name = tickets[0].get("name") or ticket_name
    entries = []
    for row in rows:
        if not isinstance(row, dict) or row.get("status") not in {"confirmed", "checked_in"}:
            continue
        registration_id = row.get("registrationId")
        if not isinstance(registration_id, str):
            continue
        participant = row.get("participant") if isinstance(row.get("participant"), dict) else {}
        name = participant.get("fullName") or registration_id
        participant_id = row.get("participantId") if isinstance(row.get("participantId"), str) else registration_id
        entries.append({
            "registrationId": registration_id,
            "registrationReference": row.get("registrationReference") or registration_id,
            "participantName": name,
            "participantNames": [name],
            "members": [{"regParticipantId": participant_id, "name": name}],
            "participantCount": 1,
            "teamName": None,
            "displayName": name,
            "ticketName": ticket_name,
            "categoryId": category_id,
        })
    return entries


def _competition_match_payload(client: Any, *, organization_id: str, event_id: str, compatibility: dict[str, Any], state: dict[str, Any], body: dict[str, Any], existing: dict[str, Any] | None) -> dict[str, Any]:
    category_id = _bounded_text(body.get("category_id", existing.get("category", {}).get("id") if existing else None), "category_id", 1, 160)
    category = _competition_category(compatibility, category_id)
    entries = _competition_entries(client, organization_id=organization_id, event_id=event_id, category_id=category_id, compatibility=compatibility)
    entry_a_id = _bounded_text(body.get("entry_a_registration_id", existing.get("entryA", {}).get("registrationId") if existing else None), "entry_a_registration_id", 1, 160)
    entry_b_id = _bounded_text(body.get("entry_b_registration_id", existing.get("entryB", {}).get("registrationId") if existing else None), "entry_b_registration_id", 1, 160)
    if entry_a_id == entry_b_id:
        raise ValueError("match entries must be different")
    entry_a = next((item for item in entries if item["registrationId"] == entry_a_id), None)
    entry_b = next((item for item in entries if item["registrationId"] == entry_b_id), None)
    if entry_a is None or entry_b is None:
        raise EventUnavailable("match entry is not available")
    court_id = _bounded_text(body.get("court_id", existing.get("court", {}).get("id") if existing else None), "court_id", 1, 160)
    court = next((item for item in state["courts"] if item.get("id") == court_id), None)
    if court is None:
        raise EventUnavailable("court is not available")
    round_id = body.get("round_id", existing.get("roundId") if existing else None)
    if round_id is not None and not isinstance(round_id, str):
        raise ValueError("round_id must be a string or null")
    rounds = state["rounds"].get(category_id, [])
    round_view = next((item for item in rounds if item.get("id") == round_id), None) if round_id else None
    status = body.get("status", existing.get("status", "scheduled") if existing else "scheduled")
    if status not in {"scheduled", "in_progress", "completed"}:
        raise ValueError("match status is invalid")
    winner = body.get("winner", existing.get("winner") if existing else None)
    if winner not in {None, "entry_a", "entry_b"}:
        raise ValueError("match winner is invalid")
    if status == "completed" and winner is None:
        raise ValueError("completed match requires a winner")
    match_type = body.get("match_type", existing.get("matchType") if existing else None)
    if match_type not in {None, "singles", "doubles"}:
        raise ValueError("match_type is invalid")
    member_by_id = {member["regParticipantId"]: member for entry in (entry_a, entry_b) for member in entry.get("members", [])}
    players_a = [{"regParticipantId": item, "name": member_by_id[item]["name"]} for item in body.get("player_a_participant_ids", existing.get("playerIdsA", []) if existing else []) if isinstance(item, str) and item in member_by_id]
    players_b = [{"regParticipantId": item, "name": member_by_id[item]["name"]} for item in body.get("player_b_participant_ids", existing.get("playerIdsB", []) if existing else []) if isinstance(item, str) and item in member_by_id]
    configured = state["scoringConfig"].get(category_id, {})
    now = _iso_timestamp(int(__import__("time").time()))
    scheduled_time = body.get("scheduled_time", existing.get("scheduledTime") if existing else None)
    if scheduled_time is not None and not isinstance(scheduled_time, str):
        raise ValueError("scheduled_time must be an ISO timestamp or null")
    duration = body.get("duration_minutes", existing.get("durationMinutes", 30) if existing else 30)
    duration = _integer(duration, "duration_minutes", 1)
    if duration > 1440:
        raise ValueError("duration_minutes must be at most 1440")
    raw_games = body.get("games", existing.get("games", []) if existing else [])
    games = []
    if not isinstance(raw_games, list):
        raise ValueError("games must be a list")
    for index, game in enumerate(raw_games, start=1):
        if not isinstance(game, dict):
            raise ValueError("game must be an object")
        games.append({"gameNumber": _integer(game.get("game_number", game.get("gameNumber", index)), "game_number", 1), "scoreA": _nonnegative_integer(game.get("score_a", game.get("scoreA")), "score_a"), "scoreB": _nonnegative_integer(game.get("score_b", game.get("scoreB")), "score_b")})
    match_id = existing.get("id") if existing else f"match-{uuid.uuid4().hex}"
    return {
        "id": match_id,
        "eventId": event_id,
        "category": {"id": category_id, "name": category["name"], "entryType": category.get("entryType", "singles")},
        "entryA": entry_a,
        "entryB": entry_b,
        "matchType": match_type,
        "playersA": players_a or None,
        "playersB": players_b or None,
        "playerIdsA": [item["regParticipantId"] for item in players_a],
        "playerIdsB": [item["regParticipantId"] for item in players_b],
        "court": {"id": court["id"], "name": court["name"]},
        "roundId": round_id,
        "round": {"id": round_view["id"], "name": round_view["name"], "position": round_view["position"]} if round_view else None,
        "roundLabel": round_view["name"] if round_view else _bounded_text(body.get("round_label", existing.get("roundLabel", "Match") if existing else "Match"), "round_label", 1, 160),
        "bracketPosition": existing.get("bracketPosition") if existing else None,
        "autoAdvance": bool(body.get("auto_advance", existing.get("autoAdvance", False) if existing else False)),
        "nextMatchId": existing.get("nextMatchId") if existing else None,
        "nextMatchSlot": existing.get("nextMatchSlot") if existing else None,
        "scheduledTime": scheduled_time,
        "durationMinutes": duration,
        "status": status,
        "winner": winner,
        "winnerBy": "manual",
        "resultApproved": bool(existing.get("resultApproved", False)) if existing else False,
        "resultApprovedAt": existing.get("resultApprovedAt") if existing else None,
        "createdAt": existing.get("createdAt", now) if existing else now,
        "updatedAt": now,
        "gamesToWin": int(configured.get("gamesToWin", 2)),
        "pointsPerGame": int(configured.get("pointsPerGame", 21)),
        "games": games,
        "bouts": [dict(item) for item in (existing.get("bouts", []) if existing else []) if isinstance(item, dict)],
    }


def _competition_match_or_error(state: dict[str, Any], match_id: str) -> dict[str, Any]:
    match = next((item for item in state["matches"] if item.get("id") == match_id), None)
    if not isinstance(match, dict):
        raise EventUnavailable("match is not available")
    return match


def _bout_payload(event_id: str, match_id: str, body: dict[str, Any], existing: dict[str, Any] | None, now: str) -> dict[str, Any]:
    status = body.get("status", existing.get("status", "scheduled") if existing else "scheduled")
    if status not in {"scheduled", "in_progress", "completed"}:
        raise ValueError("bout status is invalid")
    winner = body.get("winner", existing.get("winner") if existing else None)
    if winner not in {None, "player_a", "player_b", "draw"}:
        raise ValueError("bout winner is invalid")
    score_a = body.get("score_a", existing.get("scoreA") if existing else None)
    score_b = body.get("score_b", existing.get("scoreB") if existing else None)
    if score_a is not None:
        score_a = _nonnegative_integer(score_a, "score_a")
    if score_b is not None:
        score_b = _nonnegative_integer(score_b, "score_b")
    court_id = body.get("court_id", existing.get("courtId") if existing else None)
    return {
        "id": existing.get("id") if existing else f"bout-{uuid.uuid4().hex}",
        "matchId": match_id,
        "eventId": event_id,
        "courtId": court_id if isinstance(court_id, str) else None,
        "court": {"id": court_id, "name": body.get("court_name") or court_id} if isinstance(court_id, str) else None,
        "playerARegParticipantId": body.get("player_a_reg_participant_id", existing.get("playerARegParticipantId") if existing else None),
        "playerBRegParticipantId": body.get("player_b_reg_participant_id", existing.get("playerBRegParticipantId") if existing else None),
        "playerAName": body.get("player_a_name", existing.get("playerAName") if existing else None),
        "playerBName": body.get("player_b_name", existing.get("playerBName") if existing else None),
        "status": status,
        "winner": winner,
        "scoreA": score_a,
        "scoreB": score_b,
        "scheduledTime": body.get("scheduled_time", existing.get("scheduledTime") if existing else None),
        "createdAt": existing.get("createdAt", now) if existing else now,
        "updatedAt": now,
    }


def _match_conflicts(matches: list[dict[str, Any]], body: dict[str, Any]) -> dict[str, Any]:
    court_id = body.get("court_id")
    scheduled_time = body.get("scheduled_time")
    if not isinstance(court_id, str) or not isinstance(scheduled_time, str):
        return {"conflicts": []}
    match_id = _query_value({"queryStringParameters": body}, "match_id")
    conflicts = ["A match is already scheduled on this court at that time."] if any(item.get("id") != match_id and item.get("court", {}).get("id") == court_id and item.get("scheduledTime") == scheduled_time for item in matches) else []
    return {"conflicts": conflicts}


def _competition_standings(compatibility: dict[str, Any] | None, category_id: str | None, approved_only: bool = False) -> list[dict[str, Any]]:
    state = _competition_state(compatibility or {})
    standings: dict[str, dict[str, Any]] = {}
    for match in state["matches"]:
        category = match.get("category") if isinstance(match.get("category"), dict) else {}
        if category_id and category.get("id") != category_id:
            continue
        if match.get("status") != "completed" or (approved_only and match.get("resultApproved") is not True):
            continue
        entries = [match.get("entryA"), match.get("entryB")]
        settings = state["teamScoring"].get(category.get("id"), {})
        points_win = int(settings.get("pointsForWin", 3))
        points_draw = int(settings.get("pointsForDraw", 1))
        points_loss = int(settings.get("pointsForLoss", 0))
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            registration_id = entry.get("registrationId")
            if not isinstance(registration_id, str):
                continue
            standings.setdefault(registration_id, {"displayName": entry.get("displayName"), "registrationId": registration_id, "teamName": entry.get("teamName") or entry.get("displayName") or registration_id, "captainName": entry.get("participantName") or entry.get("displayName") or registration_id, "matchesPlayed": 0, "wins": 0, "draws": 0, "losses": 0, "points": 0})
        winner = match.get("winner")
        a = standings.get(entries[0].get("registrationId")) if isinstance(entries[0], dict) else None
        b = standings.get(entries[1].get("registrationId")) if isinstance(entries[1], dict) else None
        if not a or not b:
            continue
        a["matchesPlayed"] += 1
        b["matchesPlayed"] += 1
        if winner == "entry_a":
            a["wins"] += 1; b["losses"] += 1; a["points"] += points_win; b["points"] += points_loss
        elif winner == "entry_b":
            b["wins"] += 1; a["losses"] += 1; b["points"] += points_win; a["points"] += points_loss
        else:
            a["draws"] += 1; b["draws"] += 1; a["points"] += points_draw; b["points"] += points_draw
    return sorted(standings.values(), key=lambda item: (-item["points"], -item["wins"], str(item["displayName"])))


def _public_results(view: Any) -> dict[str, Any]:
    compatibility = view.compatibility or {}
    state = _competition_state(compatibility)
    matches = [_public_match(item) for item in state["matches"] if item.get("status") == "completed" and item.get("resultApproved") is True]
    categories = [{"id": item["id"], "name": item["name"], "distance": None, "entryType": item.get("entryType")} for item in _competition_categories(compatibility)]
    return {"event": _public_board_event(view), "categories": categories, "matches": matches}


def _public_race_results(client: Any, view: Any) -> dict[str, Any]:
    timed = _public_timed_race_results(client, view)
    if timed is not None:
        return timed
    results = _public_results(view)
    return {"eventId": view.event_id, "eventName": view.name, "sport": view.sport, "resultSetStatus": "published" if results["matches"] else "draft", "categories": results["categories"], "matches": results["matches"]}


def _public_timed_race_results(client: Any, view: Any) -> dict[str, Any] | None:
    compatibility = view.compatibility or {}
    state = _race_result_state(compatibility)
    if not state["entries"] and not state["publishedCategories"]:
        return None
    allocations = (
        _load_normalized_operation(
            client,
            organization_id=view.organization_id,
            event_id=view.event_id,
            kind="allocations",
            default={"items": {}, "plan": None},
        )[0]
        if getattr(view, "operations_storage_version", 1) >= 2
        else _allocation_state(compatibility)
    )
    registration_rows = _race_registration_rows(client, organization_id=view.organization_id, event_id=view.event_id, compatibility=compatibility)
    by_id = {row["registrationId"]: row for row in registration_rows}
    visible = []
    for saved in state["entries"]:
        registration_id = saved.get("registrationId")
        source = by_id.get(registration_id)
        if not source or (saved.get("categoryId") or "__none__") not in state["publishedCategories"]:
            continue
        visible.append({**saved, "participantName": source["participantName"], "bibNumber": _published_or_draft_bib(compatibility, registration_id, allocations=allocations)})
    categories = []
    for category in _competition_categories(compatibility):
        category_id = category["id"]
        entries = [item for item in visible if item.get("categoryId") == category_id]
        finished = sorted((item for item in entries if item.get("resultStatus") == "Finished" and _seconds_hhmmss(item.get("finishTimeHhmmss")) is not None), key=lambda item: _seconds_hhmmss(item.get("finishTimeHhmmss")) or 0)
        ranks = {item.get("registrationId"): index for index, item in enumerate(finished, start=1)}
        categories.append({
            "categoryId": category_id,
            "categoryName": category.get("name") or category_id,
            "distance": category.get("distance"),
            "participantCount": len(entries),
            "entries": [{
                "rank": ranks.get(item.get("registrationId")),
                "participantName": item.get("participantName") or "Participant",
                "bibNumber": item.get("bibNumber"),
                "resultStatus": item.get("resultStatus"),
                "finishTimeHhmmss": item.get("finishTimeHhmmss"),
                "paceDisplay": None,
                "speedDisplay": None,
            } for item in entries],
        })
    if any((item.get("categoryId") or "__none__") == "__none__" for item in visible):
        entries = [item for item in visible if (item.get("categoryId") or "__none__") == "__none__"]
        categories.append({"categoryId": None, "categoryName": "General", "distance": None, "participantCount": len(entries), "entries": [{"rank": None, "participantName": item.get("participantName") or "Participant", "bibNumber": item.get("bibNumber"), "resultStatus": item.get("resultStatus"), "finishTimeHhmmss": item.get("finishTimeHhmmss"), "paceDisplay": None, "speedDisplay": None} for item in entries]})
    published = bool(categories) and all((category["categoryId"] or "__none__") in state["publishedCategories"] for category in categories)
    return {"eventId": view.event_id, "eventName": view.name, "sport": view.sport, "resultSetStatus": "published" if published else "draft", "categories": categories}


def _public_match(match: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": match.get("id"),
        "category": match.get("category"),
        "roundId": match.get("roundId"),
        "round": match.get("round"),
        "roundLabel": match.get("roundLabel"),
        "court": {"name": match.get("court", {}).get("name", "")},
        "scheduledTime": match.get("scheduledTime"),
        "durationMinutes": match.get("durationMinutes"),
        "status": match.get("status"),
        "resultApproved": True,
        "approvedAt": match.get("resultApprovedAt"),
        "finalStatus": "Final",
        "winner": match.get("winner"),
        "entryA": {"displayName": match.get("entryA", {}).get("displayName", "")},
        "entryB": {"displayName": match.get("entryB", {}).get("displayName", "")},
        "gamesToWin": match.get("gamesToWin", 2),
        "pointsPerGame": match.get("pointsPerGame", 21),
        "games": match.get("games", []),
    }


def _patch_event_compatibility(
    client: Any,
    *,
    organization_id: str,
    event_id: str,
    meta: dict[str, Any],
    updates: dict[str, Any] | None = None,
    status: str | None = None,
    registration_open: bool | None = None,
) -> dict[str, Any]:
    """Atomically patch compatibility state and the event lifecycle mirrors."""

    import time

    core_table_name = _required_environment("CORE_TABLE_NAME")
    current_version = _number_from_item(meta, "version")
    next_version = current_version + 1
    current_status = _optional_text(meta, "status") or "draft"
    next_status = status or current_status
    current_registration_open = _boolean_value(meta.get("registrationOpen"), False)
    next_registration_open = current_registration_open if registration_open is None else registration_open
    compatibility = _compatibility_from_item(meta)
    if updates:
        compatibility.update(updates)
    metadata_json = json.dumps(compatibility, ensure_ascii=False, separators=(",", ":"))
    now = int(time.time())
    meta_values = {
        ":status": {"S": next_status},
        ":registrationOpen": {"BOOL": next_registration_open},
        ":compatibility": {"S": metadata_json},
        ":now": {"N": str(now)},
        ":currentVersion": {"N": str(current_version)},
        ":nextVersion": {"N": str(next_version)},
    }
    lookup_values = {
        ":status": {"S": next_status},
        ":currentVersion": {"N": str(current_version)},
        ":nextVersion": {"N": str(next_version)},
    }
    actions: list[dict[str, Any]] = [
        {
            "Update": {
                "TableName": core_table_name,
                "Key": _typed_key(event_meta_key(organization_id, event_id)),
                "UpdateExpression": "SET #status = :status, registrationOpen = :registrationOpen, compatibilityJson = :compatibility, updatedAtEpoch = :now, #version = :nextVersion",
                "ConditionExpression": "#version = :currentVersion",
                "ExpressionAttributeNames": {"#status": "status", "#version": "version"},
                "ExpressionAttributeValues": meta_values,
            }
        },
        {
            "Update": {
                "TableName": core_table_name,
                "Key": _typed_key(event_lookup_key(event_id)),
                "UpdateExpression": "SET #status = :status, #version = :nextVersion",
                "ConditionExpression": "#version = :currentVersion",
                "ExpressionAttributeNames": {"#status": "status", "#version": "version"},
                "ExpressionAttributeValues": lookup_values,
            }
        },
    ]
    projection = client.get_item(
        TableName=core_table_name,
        Key=_typed_key(public_event_projection_key(event_id)),
        ConsistentRead=True,
    ).get("Item")
    if isinstance(projection, dict):
        actions.append({
            "Update": {
                "TableName": core_table_name,
                "Key": _typed_key(public_event_projection_key(event_id)),
                "UpdateExpression": "SET #status = :status, registrationOpen = :registrationOpen, compatibilityJson = :compatibility, version = :nextVersion",
                "ConditionExpression": "#status = :published",
                "ExpressionAttributeNames": {"#status": "status"},
                "ExpressionAttributeValues": {
                    ":status": {"S": next_status},
                    ":registrationOpen": {"BOOL": next_registration_open},
                    ":compatibility": {"S": metadata_json},
                    ":nextVersion": {"N": str(next_version)},
                    ":published": {"S": "published"},
                },
            }
        })
    client.transact_write_items(TransactItems=actions)
    return {"status": next_status, "registrationOpen": next_registration_open, "compatibility": compatibility}


def _boolean(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be a boolean")
    return value


def _boolean_value(value: Any, default: bool) -> bool:
    if isinstance(value, dict) and isinstance(value.get("BOOL"), bool):
        return value["BOOL"]
    return default


def _json_body(event: dict[str, Any]) -> dict[str, Any]:
    raw_body = event.get("body")
    if not isinstance(raw_body, str) or not raw_body:
        raise ValueError("request body is required")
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


def _query_value(event: dict[str, Any], name: str) -> str | None:
    query = event.get("queryStringParameters")
    if not isinstance(query, dict):
        return None
    value = query.get(name)
    return value if isinstance(value, str) and value else None


def _query_limit(event: dict[str, Any]) -> int:
    raw = _query_value(event, "limit")
    if raw is None:
        return 24
    try:
        value = int(raw)
    except ValueError as error:
        raise ValueError("limit must be an integer") from error
    if not 1 <= value <= 48:
        raise ValueError("limit must be between 1 and 48")
    return value


def _encode_cursor(key: dict[str, str] | None) -> str | None:
    if key is None:
        return None
    expected = {"PK", "SK", "G2PK", "G2SK"}
    if set(key) != expected or key.get("G2PK") != "PUBLIC#EVENTS" or key.get("SK") != "META":
        return None
    payload = {"version": 1, "scope": "public-events", "key": key}
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(value: str | None) -> dict[str, str] | None:
    if value is None:
        return None
    if len(value) > 2048:
        raise ValueError("cursor is invalid")
    try:
        padded = value + "=" * (-len(value) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError, binascii.Error) as error:
        raise ValueError("cursor is invalid") from error
    key = payload.get("key") if isinstance(payload, dict) else None
    if not isinstance(payload, dict) or payload.get("version") != 1 or payload.get("scope") != "public-events" or not isinstance(key, dict):
        raise ValueError("cursor is invalid")
    expected = {"PK", "SK", "G2PK", "G2SK"}
    if set(key) != expected or key.get("G2PK") != "PUBLIC#EVENTS" or key.get("SK") != "META":
        raise ValueError("cursor is invalid")
    if not all(isinstance(item, str) and item for item in key.values()):
        raise ValueError("cursor is invalid")
    return key


def _header(event: dict[str, Any], name: str) -> str:
    headers = event.get("headers")
    if not isinstance(headers, dict):
        raise ValueError(f"{name} header is required")
    for key, value in headers.items():
        if isinstance(key, str) and key.lower() == name.lower():
            return _bounded_text(value, name, 16, 128)
    raise ValueError(f"{name} header is required")


def _banner_upload(event: dict[str, Any]) -> tuple[str, str, bytes]:
    headers = event.get("headers") if isinstance(event.get("headers"), dict) else {}
    content_type = next(
        (
            str(value)
            for key, value in headers.items()
            if isinstance(key, str) and key.lower() == "content-type" and value
        ),
        "",
    )
    if not content_type.lower().startswith("multipart/form-data"):
        raise ValueError("multipart banner upload is required")
    raw = event.get("body")
    if not isinstance(raw, str) or not raw:
        raise ValueError("banner upload is empty")
    try:
        payload = base64.b64decode(raw, validate=True) if event.get("isBase64Encoded") is True else raw.encode("utf-8")
        message = BytesParser(policy=email_policy.default).parsebytes(
            (f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n").encode("utf-8") + payload
        )
    except (ValueError, TypeError, UnicodeEncodeError) as error:
        raise ValueError("banner upload is invalid") from error
    extensions = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}
    for part in message.iter_attachments():
        content_type = part.get_content_type()
        payload = part.get_payload(decode=True)
        if not part.get_filename() or not isinstance(payload, bytes):
            continue
        if content_type not in extensions:
            raise ValueError("Only JPEG, PNG, and WebP banners are supported")
        if len(payload) > 5 * 1024 * 1024:
            raise ValueError("Banner must be 5 MB or smaller")
        valid_signature = (
            (content_type == "image/jpeg" and payload.startswith(b"\xff\xd8\xff"))
            or (content_type == "image/png" and payload.startswith(b"\x89PNG\r\n\x1a\n"))
            or (content_type == "image/webp" and payload.startswith(b"RIFF") and payload[8:12] == b"WEBP")
        )
        if not valid_signature:
            raise ValueError("Banner content does not match its declared type")
        return content_type, extensions[content_type], payload
    raise ValueError("A banner image is required")


def _optional_header(event: dict[str, Any], name: str) -> str | None:
    headers = event.get("headers")
    if not isinstance(headers, dict):
        return None
    for key, value in headers.items():
        if isinstance(key, str) and key.lower() == name.lower() and isinstance(value, str):
            return value[:128]
    return None


def _bounded_text(value: Any, name: str, minimum: int, maximum: int) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    value = value.strip()
    if not minimum <= len(value) <= maximum:
        raise ValueError(f"{name} has an invalid length")
    return value


def _integer(value: Any, name: str, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return value


def _optional_integer(value: Any, name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer")
    return value


def _environment_int(name: str, default: int) -> int:
    value = os.environ.get(name)
    if value is None:
        return default
    try:
        parsed = int(value)
    except ValueError as error:
        raise RuntimeError(f"{name} must be an integer") from error
    return parsed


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
    if isinstance(error, IdempotencyConflict):
        return _response(409, {"code": "idempotency_conflict", "message": str(error)}, request_id)
    if isinstance(error, EventConflict):
        return _response(409, {"code": "event_conflict", "message": str(error)}, request_id)
    if isinstance(error, EventUnavailable):
        return _response(409, {"code": "event_unavailable", "message": str(error)}, request_id)
    return _response(422, {"code": "invalid_request", "message": str(error)}, request_id)


def _safe_error_metadata(error: Exception) -> dict[str, str]:
    """Return non-sensitive provider details useful for correlating failures."""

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


def _response(
    status_code: int,
    body: dict[str, Any],
    request_id: str,
    *,
    cache_policy: CachePolicy | None = None,
    if_none_match: str | None = None,
) -> dict[str, Any]:
    return json_response(
        status_code,
        body,
        request_id=request_id,
        cache_policy=cache_policy,
        if_none_match=if_none_match,
    )


def _csv_response(body: str, filename: str, request_id: str) -> dict[str, Any]:
    return {
        "statusCode": 200,
        "headers": {
            "content-type": "text/csv; charset=utf-8",
            "content-disposition": f'attachment; filename="{filename}"',
            "cache-control": "private, no-store",
            "x-request-id": request_id,
        },
        "body": body,
    }


def _request_id(event: dict[str, Any], context: Any) -> str:
    request_context = event.get("requestContext")
    if isinstance(request_context, dict) and isinstance(request_context.get("requestId"), str):
        return request_context["requestId"]
    aws_request_id = getattr(context, "aws_request_id", None)
    return aws_request_id if isinstance(aws_request_id, str) else uuid.uuid4().hex
