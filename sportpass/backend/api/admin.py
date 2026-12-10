"""MFA-protected admin views for the V1 console.

The V1 admin pages expect denormalized reports.  V2 keeps organizations,
events, registrations, orders, and participant snapshots as separate records,
so this adapter composes the reports from those canonical records. Admin-owned
compatibility records are persisted in CoreTable and never authorize other
actor classes.
"""

from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import os
import re
import time
import uuid
from typing import Any

from backend.api.auth import require_privileged_admin
from backend.integration.notification_intent import build_application_notification_intent, build_paid_verification_notification_intent, organizer_setup_url
from backend.integration.notification_credentials import credential_status, update_credentials
from backend.persistence.keys import event_deletion_state_key, event_inventory_key, event_lookup_key, event_meta_key, order_meta_key, organization_profile_key, public_event_projection_key, refund_meta_key, registration_meta_key, registration_reference_key, ticket_inventory_key, ticket_lookup_key, ticket_meta_key
from backend.persistence.organization_service import add_organizer_membership
from backend.reference_ids import display_registration_reference


class EventDeletionBlocked(ValueError):
    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


class EventDeletionRetryable(RuntimeError):
    pass


class EventDeletionInProgress(EventDeletionRetryable):
    pass


class EventDeletionCompleted(ValueError):
    pass


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    request_id = _request_id(event, context)
    try:
        require_privileged_admin(event)
        route = _route(event)
        import boto3

        client = boto3.client("dynamodb")
        cognito = boto3.client("cognito-idp")
        table = _required_environment("CORE_TABLE_NAME")
        if route.startswith("PUT /admin/organizers/") and route.endswith("/platform-pricing"):
            organization_id = _path_value(event, "organizationId")
            body = _json_body(event)
            allowed = {"mode", "percentage_basis_points", "minimum_fee_paise", "maximum_fee_paise", "fixed_fee_paise"}
            if set(body) - allowed:
                raise ValueError("body contains unsupported pricing fields")
            mode = _bounded(body.get("mode"), "mode", 1, 40)
            if mode not in {"DEFAULT", "CUSTOM_PERCENTAGE", "FIXED_PER_PARTICIPANT"}:
                raise ValueError("pricing mode is invalid")
            pricing = {
                "mode": mode,
                "percentageBasisPoints": _bounded_integer(body.get("percentage_basis_points"), "percentage_basis_points", 0, 10000) if mode == "CUSTOM_PERCENTAGE" else 400,
                "minimumFeePaise": _bounded_integer(body.get("minimum_fee_paise"), "minimum_fee_paise", 0, 100000000) if mode == "CUSTOM_PERCENTAGE" else 2000,
                "maximumFeePaise": _bounded_integer(body.get("maximum_fee_paise"), "maximum_fee_paise", 0, 100000000) if mode == "CUSTOM_PERCENTAGE" else 6000,
                "fixedFeePaise": _bounded_integer(body.get("fixed_fee_paise"), "fixed_fee_paise", 0, 100000000) if mode == "FIXED_PER_PARTICIPANT" else None,
            }
            profile = _update_organization_compatibility(client, table, organization_id, {"platformPricing": pricing})
            return _response(200, _admin_organization_view(profile), request_id)
        if route.startswith("PUT /admin/organizers/") and route.endswith("/fee-settings"):
            organization_id = _path_value(event, "organizationId")
            body = _json_body(event)
            fee_type = _bounded(body.get("fee_type"), "fee_type", 1, 40)
            if fee_type not in {"none", "fixed_per_registration", "percentage"}:
                raise ValueError("fee_type is invalid")
            fee_value = _bounded_integer(body.get("fee_value_paise", 0), "fee_value_paise", 0, 100000000)
            fee_percentage = _bounded_integer(body.get("fee_percentage_basis_points", 0), "fee_percentage_basis_points", 0, 10000)
            settings = {"feeType": fee_type, "feeValuePaise": fee_value, "feePercentageBasisPoints": fee_percentage, "currency": "INR", "collectionStatus": "not_collected"}
            profile = _update_organization_compatibility(client, table, organization_id, {"feeSettings": settings})
            return _response(200, _admin_organization_view(profile), request_id)
        if (route == "POST /admin/events/{eventId}/restore" or (route.startswith("POST /admin/events/") and route.endswith("/restore"))):
            event_id = _path_value(event, "eventId")
            deletion_marker = _get(client, table, event_deletion_state_key(event_id))
            deletion_status = _optional_text(deletion_marker or {}, "status")
            if deletion_status == "completed":
                raise EventDeletionCompleted("the event has already been permanently deleted")
            if deletion_status == "in_progress":
                raise EventDeletionInProgress("event deletion is already in progress; restore is unavailable")
            if deletion_status == "failed":
                raise ValueError("event deletion must be completed or abandoned before restoring")
            lookup = _get(client, table, event_lookup_key(event_id))
            organization_id = ((_optional_text(lookup, "organizationId") or _optional_text(lookup, "orgId")) if lookup else None)
            if not organization_id:
                raise ValueError("event is not available")
            meta = _get(client, table, event_meta_key(organization_id, event_id))
            if not meta:
                raise ValueError("event is not available")
            current_version = _number(meta, "version", 0)
            values = {":archived": {"S": "archived"}, ":draft": {"S": "draft"}, ":false": {"BOOL": False}, ":now": {"N": str(int(time.time()))}, ":current": {"N": str(current_version)}, ":next": {"N": str(current_version + 1)}}
            actions = [
                {"Update": {"TableName": table, "Key": _typed_key(event_meta_key(organization_id, event_id)), "UpdateExpression": "SET #status = :draft, registrationOpen = :false, updatedAtEpoch = :now, #version = :next REMOVE archivedAtEpoch", "ConditionExpression": "#status = :archived AND #version = :current", "ExpressionAttributeNames": {"#status": "status", "#version": "version"}, "ExpressionAttributeValues": values}},
                {"Update": {"TableName": table, "Key": _typed_key(event_lookup_key(event_id)), "UpdateExpression": "SET #status = :draft, #version = :next", "ConditionExpression": "#status = :archived AND #version = :current", "ExpressionAttributeNames": {"#status": "status", "#version": "version"}, "ExpressionAttributeValues": values}},
            ]
            projection = _get(client, table, public_event_projection_key(event_id))
            if projection:
                actions.append({"Update": {"TableName": table, "Key": _typed_key(public_event_projection_key(event_id)), "UpdateExpression": "SET #status = :draft, registrationOpen = :false, version = :next", "ConditionExpression": "#status = :archived", "ExpressionAttributeNames": {"#status": "status"}, "ExpressionAttributeValues": values}})
            client.transact_write_items(TransactItems=actions)
            return _response(200, {"eventId": event_id, "status": "draft", "registrationStatus": "closed"}, request_id)
        if route.startswith("DELETE /admin/events/"):
            event_id = _path_value(event, "eventId")
            body = _json_body(event)
            if set(body) != {"event_name", "confirmation"}:
                raise ValueError("body must contain only event_name and confirmation")
            if body.get("confirmation") != "DELETE" or not isinstance(body.get("event_name"), str):
                raise ValueError("event name and DELETE confirmation are required")
            deletion_marker = _get(client, table, event_deletion_state_key(event_id))
            if _optional_text(deletion_marker or {}, "status") == "completed":
                raise EventDeletionCompleted("the event has already been permanently deleted")
            lookup = _get(client, table, event_lookup_key(event_id))
            lookup_organization_id = _optional_text(lookup or {}, "organizationId") or _optional_text(lookup or {}, "orgId")
            marker_organization_id = _optional_text(deletion_marker or {}, "organizationId") or _optional_text(deletion_marker or {}, "orgId")
            if lookup_organization_id and marker_organization_id and lookup_organization_id != marker_organization_id:
                raise ValueError("event is not available")
            organization_id = lookup_organization_id or marker_organization_id
            if not organization_id:
                raise ValueError("event is not available")
            event_item = _get(client, table, event_meta_key(organization_id, event_id)) if organization_id else None
            if event_item:
                if not (_bool(event_item, "isArchived", False) or _optional_text(event_item, "status") == "archived"):
                    raise ValueError("only archived events can be permanently deleted")
                event_name = _optional_text(event_item, "name") or "Event"
            elif _optional_text(deletion_marker or {}, "status") in {"failed", "in_progress"}:
                event_name = _optional_text(deletion_marker or {}, "eventName") or ""
                if not event_name:
                    raise ValueError("event is not available")
            else:
                raise ValueError("event is not available")
            if body["event_name"] != event_name:
                raise ValueError("event name confirmation does not match")
            records = _event_records(client, table, event_id, organization_id or "")
            blocker = _event_financial_blocker(records, event_id)
            if blocker:
                raise EventDeletionBlocked(blocker)
            _claim_event_deletion(client, table, event_id, organization_id, event_name, deletion_marker)
            keys: list[dict[str, str]] = []
            try:
                # Claiming the marker closes the restore/delete race. Recheck
                # the archived version once more when the event row still
                # exists; on a retry after a partial delete, its absence is
                # expected and the durable marker is the source of truth.
                if event_item is not None:
                    latest_event_item = _get(client, table, event_meta_key(organization_id, event_id))
                    latest_event_name = _optional_text(latest_event_item or {}, "name")
                    if (
                        latest_event_item is None
                        or not (_bool(latest_event_item, "isArchived", False) or _optional_text(latest_event_item, "status") == "archived")
                        or latest_event_name != event_name
                    ):
                        raise RuntimeError("event changed after deletion preflight")
                _cancel_event_jobs(client, table, records, event_id)
                s3 = boto3.client("s3")
                deleted_media = _delete_versioned_s3_prefix(
                    s3,
                    _required_environment("EVENT_MEDIA_BUCKET"),
                    f"events/{organization_id}/{event_id}/",
                )
                deleted_tickets = _delete_versioned_s3_prefix(
                    s3,
                    _required_environment("TICKETS_BUCKET"),
                    f"tickets/{organization_id}/{event_id}/",
                )
                keys = _event_delete_keys(records, event_id, organization_id or "")
                _batch_delete(client, table, keys)
                _mark_event_deletion_state(
                    client,
                    table,
                    event_id,
                    organization_id,
                    event_name,
                    "completed",
                    phase="complete",
                    deleted_records=len(keys),
                    deleted_event_media_objects=deleted_media,
                    deleted_ticket_objects=deleted_tickets,
                )
            except Exception as error:
                try:
                    _mark_event_deletion_state(
                        client,
                        table,
                        event_id,
                        organization_id,
                        event_name,
                        "failed",
                        phase="retryable_failure",
                        reason=type(error).__name__,
                    )
                except Exception:
                    pass
                raise EventDeletionRetryable("event deletion did not complete; retry the archived event") from error
            return _response(
                200,
                {
                    "id": event_id,
                    "name": event_name,
                    "status": "deleted",
                    "deletedAt": _iso(int(time.time())),
                    "deletedRecords": len(keys),
                    "deletedEventMediaObjects": deleted_media,
                    "deletedTicketObjects": deleted_tickets,
                },
                request_id,
            )
        if route.startswith("PUT /admin/organizations/") and route.endswith("/direct-upi"):
            organization_id = _path_value(event, "organizationId")
            body = _json_body(event)
            if not isinstance(body.get("allow"), bool):
                raise ValueError("allow must be boolean")
            profile = _get(client, table, organization_profile_key(organization_id))
            if not profile:
                raise ValueError("organization is not available")
            if body["allow"] and (_optional_text(profile, "paidVerificationStatus") != "VERIFIED" or _optional_text(profile, "directUpiDestinationStatus") not in {"APPROVED", "LEGACY_APPROVED"}):
                raise ValueError("Direct UPI requires verified organization and approved payment destination")
            audit = _compatibility(profile).get("directUpiAudit", [])
            if not isinstance(audit, list): audit = []
            previous = _bool(profile, "allowDirectUpi", False)
            audit = ([*audit, {"id": uuid.uuid4().hex, "allowDirectUpi": body["allow"], "previousValue": previous, "adminName": _actor(event), "changedAt": _iso(int(time.time()))}])[-50:]
            profile = _update_paid_verification_admin(client, table, organization_id, {"allowDirectUpi": body["allow"]})
            profile = _update_organization_compatibility(client, table, organization_id, {"directUpiAudit": audit})
            return _response(200, {"allowDirectUpi": body["allow"], "activeDirectUpiEvents": []}, request_id)
        if route.startswith("PUT /admin/organizations/") and route.endswith("/cashfree"):
            organization_id = _path_value(event, "organizationId")
            body = _json_body(event)
            if not isinstance(body.get("allow"), bool):
                raise ValueError("allow must be boolean")
            profile = _get(client, table, organization_profile_key(organization_id))
            if not profile:
                raise ValueError("organization is not available")
            if body["allow"] and _optional_text(profile, "paidVerificationStatus") != "VERIFIED":
                raise ValueError("Cashfree requires a verified organization")
            _update_paid_verification_admin(client, table, organization_id, {"allowCashfree": body["allow"]})
            return _response(200, {"allowCashfree": body["allow"], "activeCashfreeEvents": []}, request_id)
        if route.startswith("GET /admin/organizations/") and route.endswith("/direct-upi/audit"):
            profile = _get(client, table, organization_profile_key(_path_value(event, "organizationId")))
            if not profile: raise ValueError("organization is not available")
            audit = _compatibility(profile).get("directUpiAudit", [])
            return _response(200, audit if isinstance(audit, list) else [], request_id)
        if route.startswith("GET /admin/organizations/") and route.endswith("/payment-destinations"):
            profile = _get(client, table, organization_profile_key(_path_value(event, "organizationId")))
            if not profile: raise ValueError("organization is not available")
            upi_id = _optional_text(profile, "upiId")
            if not upi_id: return _response(200, [], request_id)
            return _response(200, [{"id": "primary", "upiId": upi_id, "payeeName": _optional_text(profile, "payeeName") or "", "status": _optional_text(profile, "directUpiDestinationStatus") or "UNDER_REVIEW", "submittedAt": _iso(_number(profile, "submittedAtEpoch", 0)), "reviewedAt": _iso(_number(profile, "reviewedAtEpoch", 0)), "rejectionReason": _optional_text(profile, "rejectionReason")}], request_id)
        if route.startswith("POST /admin/organizations/") and "/payment-destinations/" in route and route.endswith("/review"):
            organization_id = _path_value(event, "organizationId")
            destination_id = _path_value(event, "destinationId")
            if destination_id != "primary":
                raise ValueError("payment destination is not available")
            body = _json_body(event)
            status = body.get("status")
            if status not in {"APPROVED", "REJECTED"}:
                raise ValueError("status must be APPROVED or REJECTED")
            reason = _optional_bounded(body.get("rejection_reason"), "rejection_reason", 0, 2000)
            if status == "REJECTED" and not reason: raise ValueError("rejection_reason is required when rejecting")
            profile = _update_paid_verification_admin(client, table, organization_id, {"directUpiDestinationStatus": status, "rejectionReason": reason or "", "reviewedAtEpoch": int(time.time()), **({"allowDirectUpi": False} if status == "REJECTED" else {})})
            return _response(200, {"id": "primary", "upiId": _optional_text(profile, "upiId"), "payeeName": _optional_text(profile, "payeeName"), "status": status, "submittedAt": _iso(_number(profile, "submittedAtEpoch", 0)), "reviewedAt": _iso(_number(profile, "reviewedAtEpoch", 0)), "rejectionReason": reason}, request_id)
        if route.endswith("/paid-verification/review") and route.startswith("POST /admin/organizations/"):
            organization_id = _path_value(event, "organizationId")
            body = _json_body(event)
            status = body.get("status")
            if status not in {"VERIFIED", "REJECTED"}:
                raise ValueError("status must be VERIFIED or REJECTED")
            rejection_reason = _optional_bounded(body.get("rejection_reason"), "rejection_reason", 0, 2000)
            if status == "REJECTED" and not rejection_reason:
                raise ValueError("rejection_reason is required when rejecting")
            enable_direct = body.get("enable_direct_upi") is True if status == "VERIFIED" else False
            enable_cashfree = body.get("enable_cashfree") is True if status == "VERIFIED" else False
            profile = _get(client, table, organization_profile_key(organization_id))
            if not profile:
                raise ValueError("organization is not available")
            email = _optional_text(profile, "email")
            if not email:
                raise ValueError("organizer email is unavailable for paid verification notifications")
            now = int(time.time())
            enabled_methods = [label for enabled, label in ((enable_direct, "Direct UPI"), (enable_cashfree, "Cashfree")) if enabled]
            notification_details = rejection_reason or (
                f"Enabled payment methods: {', '.join(enabled_methods)}."
                if enabled_methods
                else "Your paid-event verification is approved."
            )
            previous_status = _optional_text(profile, "paidVerificationStatus") or "NOT_SUBMITTED"
            decision_id = hashlib.sha256(
                f"{organization_id}|paid-verification|{previous_status}|{status}|{rejection_reason or ''}|{enable_direct}|{enable_cashfree}|{_actor(event)}".encode()
            ).hexdigest()[:24]
            compatibility = _compatibility(profile)
            recipient_ref = compatibility.get("applicationUserId") or organization_id
            if not isinstance(recipient_ref, str) or not recipient_ref:
                recipient_ref = organization_id
            notification_action = _paid_verification_notification_action(
                organization_id=organization_id,
                profile=profile,
                recipient_ref=recipient_ref,
                status=status,
                details=notification_details,
                dedupe_key=decision_id,
                table=table,
                now=now,
            )
            updates = {
                "paidVerificationStatus": status,
                "allowDirectUpi": enable_direct,
                "allowCashfree": enable_cashfree,
                "directUpiDestinationStatus": "APPROVED" if enable_direct else _optional_text(profile, "directUpiDestinationStatus") or "",
                "rejectionReason": rejection_reason or "",
                "suspensionReason": "",
                "reviewedAtEpoch": now,
                "updatedAtEpoch": now,
            }
            client.transact_write_items(
                TransactItems=[
                    _paid_verification_review_update_action(organization_id, profile, table, updates),
                    notification_action,
                ],
                ClientRequestToken=f"pv-{decision_id}",
            )
            profile = _get(client, table, organization_profile_key(organization_id)) or profile
            return _response(200, _admin_organization_view(profile), request_id)
        if route.endswith("/paid-verification/suspend") and route.startswith("POST /admin/organizations/"):
            organization_id = _path_value(event, "organizationId")
            body = _json_body(event)
            reason = _bounded(body.get("reason"), "reason", 3, 2000)
            profile = _update_paid_verification_admin(client, table, organization_id, {
                "paidVerificationStatus": "SUSPENDED",
                "allowDirectUpi": False,
                "allowCashfree": False,
                "suspensionReason": reason,
                "reviewedAtEpoch": int(time.time()),
            })
            return _response(200, _admin_organization_view(profile), request_id)
        if route.startswith("POST /admin/organizer-applications/"):
            application_id = _path_value(event, "applicationId")
            if route.endswith("/id-proof"):
                profile = _get(client, table, organization_profile_key(application_id))
                document = next(iter(_stored_documents(profile or {})), None)
                if not document or not isinstance(document.get("objectKey"), str):
                    raise ValueError("identity proof is not available")
                import boto3

                url = boto3.client("s3").generate_presigned_url(
                    "get_object",
                    Params={"Bucket": _required_environment("VERIFICATION_BUCKET"), "Key": document["objectKey"]},
                    ExpiresIn=300,
                )
                return _response(200, {"url": url}, request_id)
            action = route.rsplit("/", 1)[-1]
            if action not in {"approve", "reject", "request-changes"}:
                raise ValueError("application action is not supported")
            body = _json_body(event)
            reason = _optional_bounded(body.get("reason"), "reason", 3, 1000)
            status = {"approve": "approved", "reject": "rejected", "request-changes": "changes_requested"}[action]
            profile = _get(client, table, organization_profile_key(application_id))
            if not profile:
                raise ValueError("organizer application is not available")
            compatibility = _compatibility(profile)
            if compatibility.get("applicationStatus", "pending") != "pending":
                raise ValueError("only pending organizer applications can be reviewed")
            if not _cognito_email_verified(cognito, _optional_text(profile, "email") or ""):
                raise ValueError("organizer email must be verified before reviewing the application")
            history = compatibility.get("applicationHistory", [])
            if not isinstance(history, list): history = []
            actor = _actor(event)
            decision_id = hashlib.sha256(
                f"{application_id}|{status}|{actor}|{json.dumps(compatibility, sort_keys=True, separators=(',', ':'))}".encode()
            ).hexdigest()[:24]
            now = int(time.time())
            history = ([*history, {"id": decision_id, "action": status, "actor": actor, "createdAt": _iso(now), "details": {"reason": reason}}])[-50:]
            compatibility.update({"applicationStatus": status, "applicationRejectionReason": reason, "applicationHistory": history})
            notification_action = _application_notification_action(
                application_id=application_id,
                profile=profile,
                status=status,
                reason=reason,
                dedupe_key=decision_id,
                table=table,
                now=now,
            )
            application_user_id = compatibility.get("applicationUserId")
            if action == "approve" and (not isinstance(application_user_id, str) or not application_user_id):
                raise ValueError("organizer application account is missing; request a new application")
            if action == "approve":
                approval_action = _application_approval_update_action(application_id, profile, table, compatibility)
                try:
                    add_organizer_membership(
                        client,
                        client,
                        cognito,
                        identity_table_name=_required_environment("IDENTITY_TABLE_NAME"),
                        core_table_name=table,
                        user_pool_id=_required_environment("COGNITO_USER_POOL_ID"),
                        organization_id=application_id,
                        user_id=application_user_id,
                        actor_id=_actor(event),
                        idempotency_key=f"organizer-application-approve-{application_id}",
                        additional_core_actions=[approval_action, notification_action],
                    )
                except Exception as error:
                    # Two admin clicks can race after both read the pending
                    # profile. DynamoDB cancels the loser atomically, but the
                    # approval did complete if the winner already committed.
                    # Treat that safe state as an idempotent success.
                    if _aws_error_code(error) == "TransactionCanceledException":
                        completed = _get(client, table, organization_profile_key(application_id))
                        if completed and _application_is_approved(completed):
                            profile = completed
                        else:
                            raise
                    else:
                        raise
                profile = _get(client, table, organization_profile_key(application_id)) or profile
            else:
                client.transact_write_items(
                    TransactItems=[
                        _application_decision_update_action(application_id, profile, table, compatibility),
                        notification_action,
                    ],
                    ClientRequestToken=f"oa-{decision_id}",
                )
                profile = _get(client, table, organization_profile_key(application_id)) or profile
            return _response(200, {"application": _application_view(profile, cognito), "emailNotification": {"success": True, "status": "queued", "message": "Application decision email queued for delivery."}}, request_id)
        if route.startswith("PUT /admin/organizer-applications/") and route.endswith("/contact"):
            application_id = _path_value(event, "applicationId")
            body = _json_body(event)
            profile = _update_organization_compatibility(client, table, application_id, {"responsiblePerson": _optional_bounded(body.get("responsible_person"), "responsible_person", 0, 160), "email": _optional_bounded(body.get("email"), "email", 0, 320), "phone": _optional_bounded(body.get("phone"), "phone", 0, 40)})
            return _response(200, _admin_organization_view(profile), request_id)
        if route.startswith("GET /admin/organizer-applications/") and route.endswith("/history"):
            profile = _get(client, table, organization_profile_key(_path_value(event, "applicationId")))
            if not profile: raise ValueError("organizer application is not available")
            return _response(200, {"items": _compatibility(profile).get("applicationHistory", [])}, request_id)
        if route == "POST /admin/events/{eventId}/feature-override" or (route.startswith("POST /admin/events/") and route.endswith("/feature-override")):
            event_id = _path_value(event, "eventId")
            body = _json_body(event)
            features_unlocked = body.get("features_unlocked")
            if not isinstance(features_unlocked, bool):
                raise ValueError("features_unlocked must be a boolean")
            event_item = client.get_item(TableName=table, Key={"PK": {"S": f"UNIQUE#EVENT#{event_id}"}, "SK": {"S": "OWNER"}}, ConsistentRead=True).get("Item")
            if not isinstance(event_item, dict):
                raise ValueError("event is not available")
            compatibility = _compatibility(event_item)
            compatibility["adminFeatureOverride"] = features_unlocked
            client.update_item(
                TableName=table,
                Key={"PK": {"S": f"UNIQUE#EVENT#{event_id}"}, "SK": {"S": "OWNER"}},
                UpdateExpression="SET compatibilityJson = :compatibility, adminFeatureOverride = :enabled, updatedAtEpoch = :now",
                ExpressionAttributeValues={":compatibility": {"S": json.dumps(compatibility, separators=(",", ":"))}, ":enabled": {"BOOL": features_unlocked}, ":now": {"N": str(int(time.time()))}},
            )
            return _response(200, {"eventId": event_id, "featuresUnlocked": features_unlocked}, request_id)
        if route == "GET /admin/dashboard":
            return _response(200, _dashboard(client, table), request_id)
        if route == "GET /admin/organizers/overview":
            return _response(200, _organizers(client, table, _query(event)), request_id)
        if route == "GET /admin/organizations/{organizationId}/events" or (route.startswith("GET /admin/organizations/") and route.endswith("/events")):
            return _response(200, _organization_events(client, table, _path_value(event, "organizationId")), request_id)
        if route.startswith("GET /admin/organizers/") and route.endswith("/events"):
            return _response(200, _organization_events(client, table, _path_value(event, "organizationId")), request_id)
        if route.startswith("PUT /admin/organizations/") and route.endswith("/organizer-contact"):
            organization_id = _path_value(event, "organizationId")
            return _response(200, _update_organizer_contact(client, table, organization_id, _json_body(event)), request_id)
        if route == "GET /admin/events":
            return _response(200, _events_page(client, table, _query(event)), request_id)
        if route == "GET /admin/transactions/options":
            return _response(200, _transaction_options(client, table), request_id)
        if route == "GET /admin/transactions":
            return _response(200, _transactions(client, table, _query(event)), request_id)
        if route == "GET /admin/transactions/detail":
            return _response(200, _transaction_history(client, table, event), request_id)
        if route == "GET /admin/cashfree-ledger/export":
            return _csv_response(_transaction_csv(_all_transaction_rows(client, table, _query(event))), "cashfree-registration-ledger.csv", request_id)
        if route == "GET /admin/cashfree/payment-reviews":
            return _response(200, _cashfree_payment_reviews(client, table, _query(event)), request_id)
        if route.startswith("POST /admin/cashfree/payment-reviews/"):
            review_id = _path_segment(route, 4)
            action = _path_segment(route, 5)
            if action == "reconcile":
                return _response(200, _cashfree_payment_review_action(client, table, review_id, "reconcile", _actor(event)), request_id)
            if action == "resolve":
                body = _json_body(event)
                return _response(200, _cashfree_payment_review_action(client, table, review_id, "resolve", _actor(event), body), request_id)
            return _response(404, {"code": "route_not_found", "message": "payment review action is not supported"}, request_id)
        if route == "GET /admin/refunds/filter-options":
            return _response(200, _refund_filter_options(client, table, _query(event)), request_id)
        if route == "GET /admin/refunds":
            query = _query(event)
            refunds = _admin_refunds(client, table, query)
            if query.get("export_csv") == "true":
                return _csv_response(_refund_csv(refunds["refunds"]), "refund-ledger.csv", request_id)
            return _response(200, refunds, request_id)
        if route.startswith("GET /admin/refunds/"):
            refund_id = _admin_refund_id(event, route)
            if route.endswith("/history"):
                return _response(200, {"items": _refund_history(client, table, refund_id)}, request_id)
            return _response(200, _admin_refund(client, table, refund_id), request_id)
        if route.startswith("POST /admin/refunds/"):
            refund_id = _admin_refund_id(event, route)
            if route.endswith("/cashfree/process"):
                return _response(
                    409,
                    {
                        "code": "automatic_refunds_disabled",
                        "message": "Initiate the successful refund in Cashfree Dashboard, then record its Refund ID here.",
                    },
                    request_id,
                )
            if route.endswith("/cashfree/reconcile"):
                return _response(200, _cashfree_refund_action(client, table, refund_id, "reconcile", _actor(event)), request_id)
            if route.endswith("/cashfree/link"):
                return _response(200, _cashfree_refund_action(client, table, refund_id, "link", _actor(event), _json_body(event)), request_id)
            return _response(404, {"code": "route_not_found", "message": "refund action is not supported"}, request_id)
        if route == "GET /admin/paid-verifications":
            return _response(200, [_admin_organization_view(item) for item in _records(client, table) if _text(item, "entityType") == "ORGANIZATION" and (_optional_text(item, "paidVerificationStatus") or "NOT_SUBMITTED") == (_query(event).get("status") or "UNDER_REVIEW")], request_id)
        if route == "GET /admin/credits/payment-settings":
            return _response(200, _credit_payment_settings(client, table, _query(event)), request_id)
        if route == "GET /admin/credits/ledger":
            return _response(200, _admin_credit_ledger(client, table, _query(event)), request_id)
        if route == "GET /admin/credits/topups":
            return _response(200, _admin_credit_topups(client, table, _query(event)), request_id)
        if route.startswith("GET /admin/credits/events/") and route.endswith("/summary"):
            return _response(200, _credit_event_summary(client, table, _path_segment(route, 4)), request_id)
        if route.startswith("GET /admin/credits/organizations/") and route.endswith("/balance"):
            return _response(200, _credit_balance(client, table, _path_segment(route, 4)), request_id)
        if route == "PUT /admin/credits/payment-settings":
            return _response(200, _save_credit_payment_settings(client, table, _json_body(event)), request_id)
        if route == "POST /admin/credits/subtract":
            return _response(200, _admin_credit_subtract(client, table, _json_body(event)), request_id)
        if route.startswith("POST /admin/credits/topups/"):
            body = _json_body(event) if event.get("body") else {}
            return _response(200, _admin_credit_topup_action(client, table, route, body), request_id)
        if route.startswith("POST /admin/credits/events/") and route.endswith("/discount"):
            return _response(200, _admin_credit_discount(client, table, _path_segment(route, 4), _json_body(event)), request_id)
        if route == "GET /admin/settlement-events":
            return _response(200, _settlement_events(client, table, _query(event)), request_id)
        if route.startswith("GET /admin/events/") and route.endswith("/settlement-summary"):
            return _response(200, _settlement_summary(client, table, _path_segment(route, 3)), request_id)
        if route.startswith("GET /admin/events/") and route.endswith("/settlements"):
            return _response(200, {"items": _settlements(client, table, _path_segment(route, 3))}, request_id)
        if route.startswith("GET /admin/events/") and route.endswith("/settlement-collections"):
            return _response(200, _settlement_collections(client, table, _path_segment(route, 3), _query(event)), request_id)
        if route.startswith("GET /admin/events/") and route.endswith("/settlement-adjustments"):
            return _response(200, {"items": _settlement_adjustments(client, table, _path_segment(route, 3))}, request_id)
        if route.startswith("POST /admin/events/") and route.endswith("/settlements"):
            return _response(201, _create_settlement(client, table, _path_segment(route, 3), _json_body(event), _actor(event)), request_id)
        if route.startswith("PATCH /admin/settlements/"):
            return _response(200, _update_settlement(client, table, _path_segment(route, 3), _json_body(event)), request_id)
        if route.startswith("POST /admin/events/") and route.endswith("/settlement-adjustments"):
            return _response(201, _create_settlement_adjustment(client, table, _path_segment(route, 3), _json_body(event), _actor(event)), request_id)
        if route == "GET /admin/bills":
            return _response(200, _bills(client, table, _query(event)), request_id)
        if route.startswith("GET /admin/bills/customer/"):
            return _response(200, _bill_customer(client, table, _path_segment(route, 4)), request_id)
        if route == "POST /admin/bills":
            return _response(201, _create_bill(client, table, _json_body(event), _actor(event)), request_id)
        if route.startswith("PATCH /admin/bills/"):
            return _response(200, _update_bill(client, table, _path_segment(route, 3), _json_body(event), _actor(event)), request_id)
        if route == "GET /admin/communication":
            return _response(200, _communication_settings(client, table), request_id)
        if route == "GET /admin/communication/provider-credentials":
            return _response(200, credential_status(), request_id)
        if route == "PUT /admin/communication/provider-credentials":
            return _response(200, update_credentials(_json_body(event), _actor(event)), request_id)
        if route == "PUT /admin/communication":
            return _response(200, _save_communication_settings(client, table, _json_body(event), _actor(event)), request_id)
        if route == "POST /admin/communication/test-email":
            return _response(202, _queue_communication_test(client, table, _json_body(event), _actor(event), "email"), request_id)
        if route == "POST /admin/communication/test-whatsapp":
            return _response(202, _queue_communication_test(client, table, _json_body(event), _actor(event), "whatsapp"), request_id)
        if route == "GET /admin/notifications/unknown":
            return _response(200, _unknown_notification_page(client, table, _query(event)), request_id)
        if route == "POST /admin/notifications/{outboxId}/retry":
            return _response(202, _retry_unknown_notification(client, table, _path_value(event, "outboxId"), _json_body(event), _actor(event)), request_id)
        if route == "POST /admin/notifications/{outboxId}/reconcile":
            return _response(200, _reconcile_unknown_notification(client, table, _path_value(event, "outboxId"), _json_body(event), _actor(event)), request_id)
        if route == "POST /admin/communication/test-ai":
            return _response(200, {"success": False, "modelAvailable": False, "detail": "AI communication testing is not configured in the V2 stack."}, request_id)
        if route in {"GET /admin/communication/load-test-ai", "POST /admin/communication/load-test-ai"}:
            return _response(200, {"status": "failed", "stage": 0, "stageTotal": 0, "completed": 0, "total": 0, "successes": 0, "failures": 0, "error": "AI load testing is not configured in the V2 stack."}, request_id)
        if route == "GET /admin/email-usage":
            return _response(200, _email_usage(client, table), request_id)
        if route == "GET /admin/observability":
            return _response(200, _observability_snapshot(client, table, _query(event)), request_id)
        if route == "GET /admin/observability/health":
            return _response(200, _observability_health(client, table), request_id)
        if route == "GET /admin/observability/events":
            return _response(200, _observability_events(client, table, _query(event)), request_id)
        if route == "GET /admin/whatsapp/summary":
            return _response(200, _whatsapp_summary(client, table, _query(event)), request_id)
        if route == "GET /admin/whatsapp/messages":
            return _response(200, _whatsapp_messages(client, table, _query(event)), request_id)
        if route == "GET /admin/whatsapp/events":
            return _response(200, _whatsapp_events(client, table, _query(event)), request_id)
        if route.startswith("GET /admin/"):
            # Keep the rest of the V1 console navigable while a V2 projection
            # is being built. These responses are read-only and explicitly
            # report empty state where V2 has no canonical aggregate yet; they
            # never invent balances, payment receipts, or verification state.
            return _response(200, _compat_get(route, client, table, _query(event), cognito), request_id)
        return _response(404, {"code": "not_found", "message": "Route not found"}, request_id)
    except PermissionError as error:
        if str(error) in {"authentication required", "authenticated subject is invalid"}:
            return _response(401, {"code": "authentication_required", "message": "Authentication required"}, request_id)
        return _response(403, {"code": "access_denied", "message": str(error)}, request_id)
    except EventDeletionBlocked as error:
        return _response(409, {"code": "event_deletion_financial_blocked", "reason": error.reason, "message": "Financial or provider evidence must be retained; keep the event archived."}, request_id)
    except EventDeletionInProgress as error:
        return _response(409, {"code": "event_deletion_in_progress", "message": str(error)}, request_id)
    except EventDeletionCompleted as error:
        return _response(410, {"code": "event_already_deleted", "message": str(error)}, request_id)
    except EventDeletionRetryable as error:
        return _response(503, {"code": "event_deletion_retryable", "message": str(error)}, request_id)
    except ValueError as error:
        return _response(422, {"code": "invalid_request", "message": str(error)}, request_id)
    except Exception as error:  # pragma: no cover - provider/runtime boundary
        print(json.dumps({"event": "admin_unexpected_error", "requestId": request_id, "errorType": type(error).__name__, "errorCode": _aws_error_code(error), "errorMessage": _aws_error_message(error)}))
        return _response(500, {"code": "internal_error", "message": "Unable to load the admin report"}, request_id)


def _dashboard(client: Any, table: str) -> dict[str, Any]:
    records = _records(client, table)
    now = datetime.now(timezone.utc)
    month_start = datetime(now.year, now.month, 1, tzinfo=timezone.utc).timestamp()
    events = [item for item in records if _text(item, "entityType") == "EVENT"]
    organizations = [item for item in records if _text(item, "entityType") == "ORGANIZATION"]
    applications = [item for item in organizations if isinstance(_compatibility(item).get("applicationUserId"), str)]
    pending_applications = [item for item in applications if _compatibility(item).get("applicationStatus") == "pending"]
    registrations = [item for item in records if _text(item, "entityType") == "REGISTRATION"]
    orders = [item for item in records if _text(item, "entityType") == "ORDER"]
    active_events = [item for item in events if _text(item, "status") == "published"]
    month_registrations = [item for item in registrations if _number(item, "createdAtEpoch", 0) >= month_start]
    sales = sum(
        _number(order, "participantPayablePaise", 0)
        for order in orders
        if _number(order, "createdAtEpoch", 0) >= month_start and _text(order, "paymentStatus") in {"captured", "free"}
    )
    incomplete = [
        _organization_view(item)
        for item in organizations
        if not all(_optional_text(item, field) for field in ("organizationType", "city", "state"))
    ]
    return {
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "period": {"label": now.strftime("%B %Y"), "start": datetime.fromtimestamp(month_start, timezone.utc).date().isoformat(), "end": now.date().isoformat()},
        "metrics": {
            "pendingOrganizerApplications": len(pending_applications),
            "incompleteOnboardingOrganizations": len(incomplete),
            "activeRaces": len(active_events),
            "racesPublishedThisMonth": sum(1 for item in active_events if _number(item, "createdAtEpoch", 0) >= month_start),
            "registrationsThisMonth": len(month_registrations),
            "participantSalesThisMonthPaise": sales,
        },
        "pendingApplications": [
            {
                "id": _text(item, "organizationId"),
                "organizationName": _optional_text(item, "name") or "Organization",
                "applicantName": _optional_text(item, "responsiblePerson") or "Organizer",
                "email": _optional_text(item, "email") or "",
                "createdAt": _iso(_number(item, "createdAtEpoch", 0)),
            }
            for item in sorted(pending_applications, key=lambda value: _number(value, "createdAtEpoch", 0), reverse=True)[:20]
        ],
        "incompleteOrganizations": incomplete[:20],
        "monthlyTrend": _monthly_trend(registrations, orders, active_events, now),
        "emailUsage": {"used": 0, "warningLimit": 0, "hardLimit": 0, "status": "normal", "sent": 0, "pending": 0, "failed": 0},
        "topEventsByEmail": [],
        "marketingAttribution": {"periodDays": 30, "sources": [], "campaigns": [], "daily": _daily_zeroes(now), "region": {"india": 0, "outsideIndia": 0, "unknown": len(registrations)}},
    }


def _organizers(client: Any, table: str, query: dict[str, str]) -> dict[str, Any]:
    records = _records(client, table)
    profiles = [item for item in records if _text(item, "entityType") == "ORGANIZATION"]
    events = [item for item in records if _text(item, "entityType") == "EVENT"]
    registrations = [item for item in records if _text(item, "entityType") == "REGISTRATION"]
    orders = [item for item in records if _text(item, "entityType") == "ORDER"]
    search = query.get("q", "").strip().lower()
    requested = query.get("organization_id")
    verification = query.get("verification_status")
    rows = []
    for profile in profiles:
        organization_id = _text(profile, "organizationId")
        status = _optional_text(profile, "paidVerificationStatus") or "NOT_SUBMITTED"
        if requested and requested != organization_id:
            continue
        if verification and verification != status:
            continue
        name = _optional_text(profile, "name") or "Organization"
        if search and search not in f"{name} {organization_id} {_optional_text(profile, 'city') or ''}".lower():
            continue
        owned_events = [item for item in events if _optional_text(item, "organizationId") == organization_id]
        owned_regs = [item for item in registrations if _optional_text(item, "orgId") == organization_id]
        owned_orders = [item for item in orders if _optional_text(item, "orgId") == organization_id]
        rows.append({
            "organizationId": organization_id,
            "organizationName": name,
            "responsiblePerson": _optional_text(profile, "responsiblePerson"),
            "email": _optional_text(profile, "email"),
            "phone": _optional_text(profile, "phone"),
            "city": _optional_text(profile, "city"),
            "state": _optional_text(profile, "state"),
            "status": _optional_text(profile, "status") or "active",
            "createdAt": _iso(_number(profile, "createdAtEpoch", 0)),
            "eventsTotal": len(owned_events),
            "eventsPublished": sum(1 for item in owned_events if _optional_text(item, "status") == "published"),
            "totalParticipants": sum(_number(item, "participantCount", 1) for item in owned_regs),
            "approvedRevenuePaise": sum(_number(item, "participantPayablePaise", 0) for item in owned_orders if _optional_text(item, "paymentStatus") in {"captured", "free"}),
            "paidVerificationStatus": status,
            "allowDirectUpi": _bool(profile, "allowDirectUpi", False),
            "allowCashfree": _bool(profile, "allowCashfree", False),
            "platformPricing": _compatibility(profile).get("platformPricing"),
            "feeType": (_compatibility(profile).get("feeSettings") or {}).get("feeType", "none"),
            "feeValuePaise": (_compatibility(profile).get("feeSettings") or {}).get("feeValuePaise", 0),
            "feePercentageBasisPoints": (_compatibility(profile).get("feeSettings") or {}).get("feePercentageBasisPoints", 0),
            "currency": "INR",
            "collectionStatus": "not_collected",
        })
    rows.sort(key=lambda item: item["createdAt"] or "", reverse=True)
    page = max(1, _int_query(query, "page", 1))
    page_size = min(100, max(1, _int_query(query, "page_size", 24)))
    start = (page - 1) * page_size
    return {
        "items": rows[start:start + page_size],
        "total": len(rows),
        "summary": {
            "organizers": len(profiles),
            "pendingVerification": sum(1 for item in profiles if (_optional_text(item, "paidVerificationStatus") or "NOT_SUBMITTED") == "UNDER_REVIEW"),
            "participants": sum(_number(item, "participantCount", 1) for item in registrations),
            "approvedRevenuePaise": sum(_number(item, "participantPayablePaise", 0) for item in orders if _optional_text(item, "paymentStatus") in {"captured", "free"}),
        },
    }


def _organization_events(client: Any, table: str, organization_id: str) -> dict[str, Any]:
    records = _records(client, table)
    profile = next((item for item in records if _text(item, "entityType") == "ORGANIZATION" and _optional_text(item, "organizationId") == organization_id), None)
    if profile is None:
        raise ValueError("organization is not available")
    events = [item for item in records if _text(item, "entityType") == "EVENT" and _optional_text(item, "organizationId") == organization_id]
    registrations = [item for item in records if _text(item, "entityType") == "REGISTRATION" and _optional_text(item, "orgId") == organization_id]
    items = [_event_view(item, organization_id, _number(item, "participantCount", 1)) for item in events]
    for item in items:
        item["participantCount"] = sum(_number(reg, "participantCount", 1) for reg in registrations if _optional_text(reg, "eventId") == item["id"])
    return {
        "organization": {"name": _optional_text(profile, "name") or "Organization", "status": _optional_text(profile, "status") or "active"},
        "items": items,
        "total": len(items),
        "summary": {"events": len(items), "participants": sum(item["participantCount"] for item in items), "openEvents": sum(1 for item in items if item["registrationStatus"] == "open"), "archivedEvents": sum(1 for item in items if item["isArchived"])},
    }


def _update_organizer_contact(client: Any, table: str, organization_id: str, body: dict[str, Any]) -> dict[str, Any]:
    profile = _get(client, table, organization_profile_key(organization_id))
    if not profile:
        raise ValueError("organization is not available")
    email = _bounded(body.get("email"), "email", 3, 320)
    phone = _bounded(body.get("phone"), "phone", 3, 32)
    if "@" not in email or any(character.isspace() for character in email):
        raise ValueError("email is invalid")
    updated = _update_paid_verification_admin(client, table, organization_id, {"email": email.lower(), "phone": phone})
    return {"responsiblePerson": _optional_text(updated, "responsiblePerson") or _optional_text(updated, "name") or "Organizer", "email": _optional_text(updated, "email") or email.lower(), "phone": _optional_text(updated, "phone") or phone}


def _events_page(client: Any, table: str, query: dict[str, str]) -> dict[str, Any]:
    records = _records(client, table)
    profiles = {_text(item, "organizationId"): item for item in records if _text(item, "entityType") == "ORGANIZATION"}
    registrations = [item for item in records if _text(item, "entityType") == "REGISTRATION"]
    events = []
    archived_filter = query.get("archived") == "true"
    for event in records:
        if _text(event, "entityType") != "EVENT":
            continue
        event_id = _text(event, "eventId")
        organization_id = _text(event, "organizationId")
        archived = _bool(event, "isArchived", False) or _optional_text(event, "status") == "archived"
        if archived != archived_filter:
            continue
        events.append(_event_view(event, organization_id, sum(_number(reg, "participantCount", 1) for reg in registrations if _optional_text(reg, "eventId") == event_id)))
        events[-1]["organization"] = {"id": organization_id, "name": _optional_text(profiles.get(organization_id, {}), "name") or "Organization"}
    events.sort(key=lambda item: item["eventDate"] or "", reverse=True)
    page = max(1, _int_query(query, "page", 1))
    page_size = min(100, max(1, _int_query(query, "page_size", 25)))
    start = (page - 1) * page_size
    return {"items": events[start:start + page_size], "total": len(events), "summary": {"participants": sum(item["participantCount"] for item in events), "organizations": len({item["organization"]["id"] for item in events}), "featuresUnlocked": sum(1 for item in events if item.get("featuresUnlocked"))}}


def _transaction_options(client: Any, table: str) -> dict[str, Any]:
    records = _records(client, table)
    organizations = [{"id": _text(item, "organizationId"), "name": _optional_text(item, "name") or "Organization"} for item in records if _text(item, "entityType") == "ORGANIZATION"]
    events = [{"id": _text(item, "eventId"), "name": _optional_text(item, "name") or "Event", "organization_id": _text(item, "organizationId")} for item in records if _text(item, "entityType") == "EVENT"]
    return {"organizers": organizations, "events": events}


def _transactions(client: Any, table: str, query: dict[str, str]) -> dict[str, Any]:
    records = _records(client, table)
    events = {_text(item, "eventId"): item for item in records if _text(item, "entityType") == "EVENT"}
    organizations = {_text(item, "organizationId"): item for item in records if _text(item, "entityType") == "ORGANIZATION"}
    participants = {_text(item, "PK").split("#REG#", 1)[1]: item for item in records if _text(item, "entityType") == "PARTICIPANT_SNAPSHOT" and "#REG#" in _text(item, "PK")}
    rows = []
    for order in records:
        if _text(order, "entityType") != "ORDER":
            continue
        org_id = _text(order, "orgId")
        event_id = _text(order, "eventId")
        payment_status = _optional_text(order, "paymentStatus") or "pending"
        status = {"captured": "successful", "free": "successful", "pending": "awaiting", "needs_review": "needs_review", "refunded": "refunded"}.get(payment_status, payment_status)
        participant = participants.get(_optional_text(order, "registrationId") or "", {})
        event = events.get(event_id, {})
        rows.append({
            "id": _text(order, "orderId"), "kind": "registration", "reference": _optional_text(order, "registrationReference") or (display_registration_reference(_optional_text(order, "registrationId")) if _optional_text(order, "registrationId") else None),
            "registration_id": _optional_text(order, "registrationId"),
            "customer": _optional_text(participant, "fullName") or "Participant", "event": _optional_text(event, "name") or "Event",
            "organizer": _optional_text(organizations.get(org_id, {}), "name") or "Organization", "method": "free" if payment_status == "free" else "cashfree",
            "status": status, "amount": _number(order, "participantPayablePaise", 0), "fee": _number(order, "sportpassFeePaise", 0),
            "refunded": _number(order, "refundedPaise", 0), "payment_reference": _optional_text(order, "paymentId"),
            "confirmation": f"Payment status: {payment_status}", "created_at": _iso(_number(order, "createdAtEpoch", 0)),
            "event_id": event_id, "organization_id": org_id,
        })
    search = query.get("search", "").strip().lower()
    kind = query.get("kind")
    status_filter = query.get("status")
    if search:
        rows = [row for row in rows if search in " ".join(str(row.get(key, "")) for key in ("customer", "reference", "event", "organizer", "payment_reference", "registration_id", "id")).lower()]
    if kind in {"registration", "merchandise"}:
        rows = [row for row in rows if row["kind"] == kind]
    if status_filter and status_filter != "all":
        rows = [row for row in rows if row["status"] == status_filter]
    rows.sort(key=lambda row: row["created_at"], reverse=True)
    page = max(1, _int_query(query, "page", 1))
    page_size = min(100, max(1, _int_query(query, "page_size", 25)))
    counts = {key: sum(1 for row in rows if row["status"] == key) for key in ("needs_review", "awaiting", "successful", "refunded")}
    counts["all"] = len(rows)
    start = (page - 1) * page_size
    return {"items": rows[start:start + page_size], "total": len(rows), "page": page, "pageSize": page_size, "counts": counts}


def _event_view(item: dict[str, Any], organization_id: str, participant_count: int) -> dict[str, Any]:
    status = _optional_text(item, "status") or "draft"
    archived = _bool(item, "isArchived", False) or status == "archived"
    return {"id": _text(item, "eventId"), "name": _optional_text(item, "name") or "Event", "organization": {"id": organization_id, "name": "Organization"}, "eventDate": _iso(_number(item, "startsAtEpoch", 0)), "status": status, "registrationStatus": "open" if _bool(item, "registrationOpen", False) else "closed", "archivedAt": _iso(_number(item, "archivedAtEpoch", 0)) if _number(item, "archivedAtEpoch", 0) else None, "isArchived": archived, "participantCount": participant_count, "featuresUnlocked": _bool(item, "adminFeatureOverride", False) or bool(_compatibility(item).get("adminFeatureOverride", False))}


def _organization_view(item: dict[str, Any]) -> dict[str, Any]:
    return {"id": _text(item, "organizationId"), "name": _optional_text(item, "name") or "Organization", "city": _optional_text(item, "city"), "state": _optional_text(item, "state"), "createdAt": _iso(_number(item, "createdAtEpoch", 0))}


def _monthly_trend(registrations: list[dict[str, Any]], orders: list[dict[str, Any]], events: list[dict[str, Any]], now: datetime) -> list[dict[str, Any]]:
    result = []
    for offset in range(11, -1, -1):
        month_date = datetime(now.year, now.month, 1, tzinfo=timezone.utc) - timedelta(days=offset * 30)
        key = month_date.strftime("%Y-%m")
        result.append({"month": key, "label": month_date.strftime("%b %Y"), "registrations": sum(1 for row in registrations if _iso(_number(row, "createdAtEpoch", 0))[:7] == key), "participantSalesPaise": sum(_number(order, "participantPayablePaise", 0) for order in orders if _iso(_number(order, "createdAtEpoch", 0))[:7] == key and _optional_text(order, "paymentStatus") in {"captured", "free"}), "racesPublished": sum(1 for event in events if _optional_text(event, "status") == "published" and _iso(_number(event, "createdAtEpoch", 0))[:7] == key)})
    return result


def _daily_zeroes(now: datetime) -> list[dict[str, Any]]:
    return [{"date": (now.date() - timedelta(days=offset)).isoformat(), "count": 0} for offset in range(29, -1, -1)]


def _credit_payment_settings(client: Any, table: str, query: dict[str, str]) -> dict[str, Any]:
    from backend.api.merchandise import _credit_qr

    item = _get(client, table, {"PK": "ADMIN#SETTINGS", "SK": "CREDITS"}) or {}
    upi_id = _optional_text(item, "upiId")
    payee_name = _optional_text(item, "payeeName") or "SportPass India"
    amount = _int_query(query, "amount_paise", 0)
    return {"method": "UPI", "upiId": upi_id, "payeeName": payee_name, "qrDataUrl": _credit_qr(upi_id, payee_name, amount) if upi_id and amount > 0 else None, "configured": bool(upi_id)}


def _save_credit_payment_settings(client: Any, table: str, body: dict[str, Any]) -> dict[str, Any]:
    method = body.get("method", "UPI")
    upi_id = _bounded(body.get("upi_id"), "upi_id", 3, 255)
    payee_name = _bounded(body.get("payee_name", "SportPass India"), "payee_name", 2, 160)
    if method != "UPI":
        raise ValueError("Only UPI top-ups are enabled currently")
    client.put_item(TableName=table, Item={**_typed_key({"PK": "ADMIN#SETTINGS", "SK": "CREDITS"}), "entityType": {"S": "ADMIN_CREDIT_SETTINGS"}, "method": {"S": "UPI"}, "upiId": {"S": upi_id}, "payeeName": {"S": payee_name}, "updatedAtEpoch": {"N": str(int(time.time()))}})
    return _credit_payment_settings(client, table, {})


def _admin_credit_topups(client: Any, table: str, query: dict[str, str]) -> dict[str, Any]:
    from backend.api.merchandise import _all_topups, _credit_topup_view

    rows = _all_topups(client, table)
    if query.get("status"):
        rows = [row for row in rows if _optional_text(row, "status") == query["status"]]
    if query.get("organization_id"):
        rows = [row for row in rows if _optional_text(row, "organizationId") == query["organization_id"]]
    rows.sort(key=lambda row: _number(row, "requestedAtEpoch", 0), reverse=True)
    page = max(1, _int_query(query, "page", 1))
    page_size = min(100, max(1, _int_query(query, "page_size", 25)))
    profiles = {_text(item, "organizationId"): item for item in _records(client, table) if _text(item, "entityType") == "ORGANIZATION"}
    items = []
    for row in rows[(page - 1) * page_size:(page - 1) * page_size + page_size]:
        item = _credit_topup_view(row)
        profile = profiles.get(item["organizationId"], {})
        item["organizationName"] = _optional_text(profile, "name") or item["organizationId"]
        items.append(item)
    all_rows = _all_topups(client, table)
    return {"items": items, "total": len(rows), "page": page, "pageSize": page_size, "summary": {"total": len(all_rows), "pending": sum(1 for row in all_rows if _optional_text(row, "status") == "PENDING"), "approvedCreditsPaise": sum(_number(row, "creditsPaise", 0) for row in all_rows if _optional_text(row, "status") == "APPROVED")}}


def _admin_credit_ledger(client: Any, table: str, query: dict[str, str]) -> dict[str, Any]:
    from backend.api.merchandise import _credit_rows, _credit_transaction_view

    profiles = {_text(item, "organizationId"): item for item in _records(client, table) if _text(item, "entityType") == "ORGANIZATION"}
    organization_ids = set(profiles)
    if query.get("organization_id"):
        organization_ids &= {query["organization_id"]}
    rows = _credit_rows(client, table, organization_ids)
    if query.get("event_id"):
        rows = [row for row in rows if _optional_text(row, "eventId") == query["event_id"]]
    rows.sort(key=lambda row: _number(row, "createdAtEpoch", 0), reverse=True)
    page = max(1, _int_query(query, "page", 1))
    page_size = min(100, max(1, _int_query(query, "page_size", 50)))
    items = []
    for row in rows[(page - 1) * page_size:(page - 1) * page_size + page_size]:
        item = _credit_transaction_view(row)
        item["organizationName"] = _optional_text(profiles.get(item["organizationId"], {}), "name") or item["organizationId"]
        items.append(item)
    options = _transaction_options(client, table)
    return {"items": items, "total": len(rows), "page": page, "pageSize": page_size, "organizerOptions": options["organizers"], "eventOptions": options["events"], "truncated": len(rows) > 5000}


def _credit_balance(client: Any, table: str, organization_id: str) -> dict[str, Any]:
    account = _get(client, table, {"PK": f"ORG#{organization_id}#CREDITS", "SK": "ACCOUNT"})
    return {"organizationId": organization_id, "balancePaise": _number(account, "balancePaise", 0) if account else 0}


def _admin_credit_topup_action(client: Any, table: str, route: str, body: dict[str, Any]) -> dict[str, Any]:
    parts = route.split("/")
    topup_id = parts[4] if len(parts) > 5 else ""
    action = parts[-1]
    topup = _get(client, table, {"PK": f"CREDIT#TOPUP#{topup_id}", "SK": "META"})
    if not topup:
        raise ValueError("Top-up request not found")
    if _optional_text(topup, "status") != "PENDING":
        raise ValueError("Top-up request has already been decided")
    if action == "reject":
        reason = _bounded(body.get("rejection_reason"), "rejection_reason", 3, 1000)
        updated = dict(topup)
        updated.update({"status": {"S": "REJECTED"}, "rejectionReason": {"S": reason}, "reviewedAtEpoch": {"N": str(int(time.time()))}})
        client.put_item(TableName=table, Item=updated, ConditionExpression="#status = :pending", ExpressionAttributeNames={"#status": "status"}, ExpressionAttributeValues={":pending": {"S": "PENDING"}})
        return {"id": topup_id, "status": "REJECTED"}
    if action != "approve":
        raise ValueError("top-up action is invalid")
    organization_id = _text(topup, "organizationId")
    amount = _number(topup, "creditsPaise", 0)
    result = _credit_mutation(client, table, organization_id=organization_id, amount_paise=amount, direction="CREDIT", transaction_type="TOPUP", description="Approved UPI credit top-up", reason="UPI top-up approved", source_type="CREDIT_TOPUP", source_id=topup_id)
    updated = dict(topup)
    updated.update({"status": {"S": "APPROVED"}, "approvedAtEpoch": {"N": str(int(time.time()))}})
    account_put: dict[str, Any] = {"TableName": table, "Item": result["account"], "ConditionExpression": "attribute_not_exists(PK)"}
    if result.get("accountExists"):
        account_put.update({"ConditionExpression": "#balance = :before", "ExpressionAttributeNames": {"#balance": "balancePaise"}, "ExpressionAttributeValues": {":before": {"N": str(result["before"])}}})
    client.transact_write_items(TransactItems=[{"Put": account_put}, {"Put": {"TableName": table, "Item": result["ledger"], "ConditionExpression": "attribute_not_exists(PK)"}}, {"Put": {"TableName": table, "Item": updated, "ConditionExpression": "#status = :pending", "ExpressionAttributeNames": {"#status": "status"}, "ExpressionAttributeValues": {":pending": {"S": "PENDING"}}}}])
    return {"id": topup_id, "status": "APPROVED", "balanceAfterPaise": result["after"]}


def _admin_credit_subtract(client: Any, table: str, body: dict[str, Any]) -> dict[str, Any]:
    organization_id = _bounded(body.get("organization_id"), "organization_id", 1, 160)
    amount = _bounded_integer(body.get("amount_paise"), "amount_paise", 1, 2_147_483_647)
    reason = _bounded(body.get("reason"), "reason", 3, 1000)
    source_id = _bounded(body.get("idempotency_key"), "idempotency_key", 8, 200)
    result = _credit_mutation(client, table, organization_id=organization_id, amount_paise=amount, direction="DEBIT", transaction_type="ADMIN_ADJUSTMENT", description="Admin Credit subtraction", reason=reason, source_type="ADMIN_CREDIT_SUBTRACTION", source_id=source_id)
    _commit_credit_mutation(client, table, result)
    return {"transactionId": _text(result["ledger"], "transactionId"), "balanceAfterPaise": result["after"]}


def _credit_event_summary(client: Any, table: str, event_id: str) -> dict[str, Any]:
    event = next((item for item in _records(client, table) if _text(item, "entityType") == "EVENT" and _optional_text(item, "eventId") == event_id), None)
    if not event:
        raise ValueError("Event not found")
    organization_id = _text(event, "organizationId")
    from backend.api.merchandise import _credit_rows
    rows = [row for row in _credit_rows(client, table, {organization_id}) if _optional_text(row, "eventId") == event_id]
    charged = sum(_number(row, "amountPaise", 0) for row in rows if _optional_text(row, "direction") == "DEBIT")
    discounts = sum(_number(row, "amountPaise", 0) for row in rows if _optional_text(row, "type") == "DISCOUNT_CREDIT")
    registrations = [
        row["registration"]
        for row in _event_registrations(client, table, event)
        if _optional_text(row["registration"], "status") in {"confirmed", "checked_in"}
    ]
    account = _get(client, table, {"PK": f"ORG#{organization_id}#CREDITS", "SK": "ACCOUNT"})
    return {"eventId": event_id, "eventName": _optional_text(event, "name") or "Event", "organizationId": organization_id, "registrationCount": len(registrations), "confirmedParticipantCount": sum(_number(item, "participantCount", 1) for item in registrations), "categoryCounts": [], "calculatedFeePaise": charged, "chargedPaise": charged, "discountPaise": discounts, "netFeePaise": max(0, charged - discounts), "availablePaise": _number(account, "balancePaise", 0) if account else 0}


def _admin_credit_discount(client: Any, table: str, event_id: str, body: dict[str, Any]) -> dict[str, Any]:
    summary = _credit_event_summary(client, table, event_id)
    amount = _bounded_integer(body.get("amount_paise"), "amount_paise", 1, summary["netFeePaise"])
    reason = _bounded(body.get("reason"), "reason", 3, 2000)
    source_id = _bounded(body.get("idempotency_key", event_id), "idempotency_key", 8, 200)
    result = _credit_mutation(client, table, organization_id=summary["organizationId"], amount_paise=amount, direction="CREDIT", transaction_type="DISCOUNT_CREDIT", description="Post-event SportPass discount", reason=reason, source_type="EVENT_DISCOUNT", source_id=source_id, event_id=event_id, event_name=summary["eventName"])
    _commit_credit_mutation(client, table, result)
    return {"transactionId": _text(result["ledger"], "transactionId"), "balanceAfterPaise": result["after"]}


def _credit_mutation(client: Any, table: str, *, organization_id: str, amount_paise: int, direction: str, transaction_type: str, description: str, reason: str, source_type: str, source_id: str, event_id: str | None = None, event_name: str | None = None) -> dict[str, Any]:
    from hashlib import sha256

    digest = sha256(f"{source_type}\x00{source_id}".encode("utf-8")).hexdigest()
    ledger_key = {"PK": f"CREDIT#TX#{digest}", "SK": "META"}
    existing = _get(client, table, ledger_key)
    if existing:
        return {"account": _get(client, table, {"PK": f"ORG#{organization_id}#CREDITS", "SK": "ACCOUNT"}) or {}, "ledger": existing, "before": _number(existing, "balanceBeforePaise", 0), "after": _number(existing, "balanceAfterPaise", 0), "existing": True, "accountExists": True}
    account_key = {"PK": f"ORG#{organization_id}#CREDITS", "SK": "ACCOUNT"}
    account = _get(client, table, account_key)
    before = _number(account, "balancePaise", 0) if account else 0
    after = before + amount_paise if direction == "CREDIT" else before - amount_paise
    if after < 0:
        raise ValueError("Insufficient SportPass Credits")
    now = int(time.time())
    transaction_id = uuid.uuid4().hex
    account_item = account or {**_typed_key(account_key), "entityType": {"S": "CREDIT_ACCOUNT"}, "organizationId": {"S": organization_id}, "createdAtEpoch": {"N": str(now)}}
    account_item.update({"balancePaise": {"N": str(after)}, "updatedAtEpoch": {"N": str(now)}})
    ledger = {**_typed_key(ledger_key), "entityType": {"S": "CREDIT_TRANSACTION"}, "transactionId": {"S": transaction_id}, "organizationId": {"S": organization_id}, "type": {"S": transaction_type}, "amountPaise": {"N": str(amount_paise)}, "direction": {"S": direction}, "balanceBeforePaise": {"N": str(before)}, "balanceAfterPaise": {"N": str(after)}, "description": {"S": description}, "reason": {"S": reason}, "sourceType": {"S": source_type}, "sourceId": {"S": source_id}, "createdAtEpoch": {"N": str(now)}, "G1PK": {"S": f"ORG#{organization_id}#CREDIT_LEDGER"}, "G1SK": {"S": f"{now:013d}#{transaction_id}"}}
    if event_id: ledger["eventId"] = {"S": event_id}
    if event_name: ledger["eventName"] = {"S": event_name}
    return {"account": account_item, "ledger": ledger, "before": before, "after": after, "existing": False, "accountExists": account is not None}


def _commit_credit_mutation(client: Any, table: str, result: dict[str, Any]) -> None:
    if result.get("existing"):
        return
    account = result["account"]
    client.transact_write_items(TransactItems=[{"Put": {"TableName": table, "Item": account, "ConditionExpression": "#balance = :before" if result["accountExists"] else "attribute_not_exists(PK)", "ExpressionAttributeNames": {"#balance": "balancePaise"}, "ExpressionAttributeValues": {":before": {"N": str(result["before"])}}}}, {"Put": {"TableName": table, "Item": result["ledger"], "ConditionExpression": "attribute_not_exists(PK)"}}])


def _path_segment(route: str, index: int) -> str:
    parts = route.split("/")
    if index >= len(parts) or not parts[index]:
        raise ValueError("request path is invalid")
    return parts[index]


def _query_all(
    client: Any,
    table: str,
    *,
    attribute: str,
    value: str,
    index_name: str | None = None,
) -> list[dict[str, Any]]:
    """Read one bounded key partition/index stream without scanning CoreTable."""
    items: list[dict[str, Any]] = []
    start_key: dict[str, Any] | None = None
    while True:
        kwargs: dict[str, Any] = {
            "TableName": table,
            "KeyConditionExpression": f"#{attribute.lower()} = :value",
            "ExpressionAttributeNames": {f"#{attribute.lower()}": attribute},
            "ExpressionAttributeValues": {":value": {"S": value}},
            "Limit": 1000,
        }
        if index_name:
            kwargs["IndexName"] = index_name
        if start_key:
            kwargs["ExclusiveStartKey"] = start_key
        response = client.query(**kwargs)
        page = response.get("Items") if isinstance(response, dict) else None
        items.extend(item for item in page or [] if isinstance(item, dict))
        next_key = response.get("LastEvaluatedKey") if isinstance(response, dict) else None
        if not isinstance(next_key, dict) or not next_key:
            return items
        start_key = next_key


def _event_records(
    client: Any,
    table: str,
    event_id: str,
    organization_id: str,
) -> list[dict[str, Any]]:
    """Enumerate event-owned records through exact keys and sparse indexes."""
    records: dict[tuple[str, str], dict[str, Any]] = {}

    def add(item: dict[str, Any] | None) -> None:
        if not item:
            return
        pk = _optional_text(item, "PK")
        sk = _optional_text(item, "SK")
        if pk and sk:
            records[(pk, sk)] = item

    add(_get(client, table, event_lookup_key(event_id)))
    add(_get(client, table, public_event_projection_key(event_id)))
    add(_get(client, table, event_meta_key(organization_id, event_id)))
    for item in _query_all(
        client,
        table,
        attribute="PK",
        value=f"ORG#{organization_id}#EVENT#{event_id}",
    ):
        add(item)
    for item in _query_all(
        client,
        table,
        attribute="G2PK",
        value=f"ORG#{organization_id}#EVENT#{event_id}#REGS",
        index_name="EventIndex",
    ):
        add(item)
    for item in _query_all(
        client,
        table,
        attribute="PK",
        value=f"WAITLIST#EVENT#{event_id}",
    ):
        add(item)
    for item in _query_all(
        client,
        table,
        attribute="G2PK",
        value=f"WAITLIST#EVENT#{event_id}",
        index_name="EventIndex",
    ):
        add(item)
    for item in _query_all(
        client,
        table,
        attribute="G2PK",
        value=f"ORG#{organization_id}#EVENT#{event_id}#JOBS",
        index_name="EventIndex",
    ):
        add(item)
    for item in _query_all(
        client,
        table,
        attribute="G1PK",
        value=f"EVENT#{event_id}#SETTLEMENTS",
        index_name="OwnerIndex",
    ):
        add(item)

    registration_ids = {
        registration_id
        for item in records.values()
        if _optional_text(item, "eventId") == event_id
        for registration_id in [_optional_text(item, "registrationId")]
        if registration_id
    }
    order_ids = {
        order_id
        for item in records.values()
        if _optional_text(item, "eventId") == event_id
        for order_id in [_optional_text(item, "orderId")]
        if order_id
    }
    ticket_ids = {
        ticket_id
        for item in records.values()
        if _optional_text(item, "eventId") == event_id
        for ticket_id in [_optional_text(item, "ticketId")]
        if ticket_id
    }
    for registration_id in registration_ids:
        for item in _query_all(
            client,
            table,
            attribute="PK",
            value=f"ORG#{organization_id}#REG#{registration_id}",
        ):
            add(item)
        add(_get(client, table, {"PK": f"UNIQUE#REGISTRATION#{registration_id}", "SK": "OWNER"}))
        registration = records.get((f"ORG#{organization_id}#REG#{registration_id}", "META"))
        reference = _optional_text(registration or {}, "registrationReference")
        if reference:
            add(_get(client, table, registration_reference_key(reference)))
    for order_id in order_ids:
        for item in _query_all(
            client,
            table,
            attribute="PK",
            value=f"ORG#{organization_id}#ORDER#{order_id}",
        ):
            add(item)
    for ticket_id in ticket_ids:
        add(_get(client, table, ticket_lookup_key(ticket_id)))
    for item in list(records.values()):
        if _optional_text(item, "eventId") != event_id or _optional_text(item, "entityType") != "WAITLIST_ENTRY":
            continue
        email = _optional_text(item, "email")
        if email:
            digest = hashlib.sha256(email.lower().encode("utf-8")).hexdigest()
            add(_get(client, table, {"PK": f"WAITLIST#EMAIL#{event_id}#{digest}", "SK": "META"}))

    return list(records.values())


def _event_record(client: Any, table: str, event_id: str) -> dict[str, Any] | None:
    lookup = _get(client, table, event_lookup_key(event_id))
    organization_id = _optional_text(lookup or {}, "organizationId") or _optional_text(lookup or {}, "orgId")
    if not organization_id:
        return None
    return _get(client, table, event_meta_key(organization_id, event_id))


def _organization_name(client: Any, table: str, organization_id: str) -> str:
    profile = _get(client, table, organization_profile_key(organization_id))
    return _optional_text(profile or {}, "name") or "Organization"


def _event_payment_mode(event: dict[str, Any]) -> str:
    compatibility = _compatibility(event)
    return _optional_text(event, "paymentCollectionMethod") or compatibility.get("paymentCollectionMethod") or "DIRECT_UPI"


def _event_registrations(client: Any, table: str, event: dict[str, Any]) -> list[dict[str, Any]]:
    event_id = _text(event, "eventId")
    organization_id = _text(event, "organizationId")
    rows: list[dict[str, Any]] = []
    for lookup in _records(client, table):
        if _text(lookup, "entityType") != "REGISTRATION_LOOKUP" or _optional_text(lookup, "eventId") != event_id:
            continue
        registration_id = _optional_text(lookup, "registrationId")
        order_id = _optional_text(lookup, "orderId")
        if not registration_id or not order_id:
            continue
        registration = _get(client, table, {"PK": f"ORG#{organization_id}#REG#{registration_id}", "SK": "META"}) or {}
        order = _get(client, table, {"PK": f"ORG#{organization_id}#ORDER#{order_id}", "SK": "META"}) or {}
        rows.append({"lookup": lookup, "registration": registration, "order": order})
    return rows


def _paid_registration_rows(client: Any, table: str, event: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        row
        for row in _event_registrations(client, table, event)
        if _optional_text(row["order"], "paymentStatus") in {"captured", "free", "approved"}
        and _optional_text(row["registration"], "status") not in {"cancelled", "rejected"}
    ]


def _organizer_payable(row: dict[str, Any]) -> int:
    order = row["order"]
    entitlement = _number(order, "organizerEntitlementPaise", -1)
    if entitlement >= 0:
        return entitlement
    return max(0, _number(order, "participantPayablePaise", 0) - _number(order, "sportpassFeePaise", 0))


def _settlement_summary(client: Any, table: str, event_id: str) -> dict[str, Any]:
    event = _event_record(client, table, event_id)
    if not event:
        raise ValueError("Event not found")
    organization_id = _text(event, "organizationId")
    rows = _paid_registration_rows(client, table, event)
    gross = sum(_number(row["order"], "participantPayablePaise", 0) for row in rows)
    payable = sum(_organizer_payable(row) for row in rows)
    refunds = sum(_number(row["order"], "refundedPaise", 0) for row in rows)
    adjustments = sum(_number(item, "amountPaise", 0) for item in _settlement_adjustment_records(client, table, event_id))
    settlements = _settlement_records(client, table, event_id)
    settled = sum(_number(item, "amountPaise", 0) for item in settlements if _optional_text(item, "status") == "PAID")
    pending = sum(_number(item, "amountPaise", 0) for item in settlements if _optional_text(item, "status") == "PENDING")
    organizer_payable = max(0, payable - refunds + adjustments)
    outstanding = organizer_payable - settled
    return {
        "eventId": event_id,
        "eventName": _optional_text(event, "name") or event_id,
        "organizerId": organization_id,
        "organizerName": _organization_name(client, table, organization_id),
        "paymentMode": _event_payment_mode(event),
        "paidRegistrationCount": len(rows),
        "totalRegistrationCount": len(_event_registrations(client, table, event)),
        "paidParticipantCount": sum(_number(row["registration"], "participantCount", 1) for row in rows),
        "refundedRegistrationCount": sum(1 for row in rows if _number(row["order"], "refundedPaise", 0) > 0),
        "grossCollectionsPaise": gross,
        "grossOrganizerPayablePaise": payable,
        "refundsPaise": refunds,
        "adjustmentsPaise": adjustments,
        "organizerPayablePaise": organizer_payable,
        "settledAmountPaise": settled,
        "recordedPaidPaise": settled,
        "reversedPaise": 0,
        "pendingSettlementPaise": pending,
        "outstandingAmountPaise": outstanding,
        "availableToSettlePaise": max(0, outstanding - pending),
        "recoverablePaise": max(0, -outstanding),
        "reservationShortfallPaise": max(0, pending - max(0, outstanding)),
    }


def _settlement_events(client: Any, table: str, query: dict[str, str]) -> dict[str, Any]:
    profiles = {_text(item, "organizationId"): item for item in _records(client, table) if _text(item, "entityType") == "ORGANIZATION"}
    events: list[dict[str, Any]] = []
    event_filter = query.get("event_id")
    organization_filter = query.get("organization_id")
    search = query.get("search", "").strip().lower()
    for event in _records(client, table):
        if _text(event, "entityType") != "EVENT":
            continue
        event_id = _text(event, "eventId")
        organization_id = _text(event, "organizationId")
        if event_filter and event_id != event_filter or organization_filter and organization_id != organization_filter:
            continue
        mode = _event_payment_mode(event)
        if query.get("managed_only") == "true" and mode != "CASHFREE_MANAGED":
            continue
        organization_name = _optional_text(profiles.get(organization_id, {}), "name") or "Organization"
        if search and search not in f"{_optional_text(event, 'name') or event_id} {organization_name}".lower():
            continue
        events.append(_settlement_summary(client, table, event_id))
    events.sort(key=lambda item: item["eventName"].lower())
    page = max(1, _int_query(query, "page", 1))
    start = (page - 1) * 20
    return {"items": events[start:start + 20], "total": len(events), "page": page}


def _settlement_records(client: Any, table: str, event_id: str) -> list[dict[str, Any]]:
    return [item for item in _records(client, table) if _text(item, "entityType") == "ADMIN_SETTLEMENT" and _optional_text(item, "eventId") == event_id]


def _settlement_adjustment_records(client: Any, table: str, event_id: str) -> list[dict[str, Any]]:
    return [item for item in _records(client, table) if _text(item, "entityType") == "ADMIN_SETTLEMENT_ADJUSTMENT" and _optional_text(item, "eventId") == event_id]


def _settlement_view(item: dict[str, Any]) -> dict[str, Any]:
    return {"id": _text(item, "settlementId"), "organizerId": _text(item, "organizationId"), "eventId": _text(item, "eventId"), "version": _number(item, "version", 1), "amountPaise": _number(item, "amountPaise", 0), "method": _optional_text(item, "method") or "OTHER", "referenceNumber": _optional_text(item, "referenceNumber"), "settlementDate": _optional_text(item, "settlementDate"), "status": _optional_text(item, "status") or "PENDING", "notes": _optional_text(item, "notes"), "provider": "MANUAL", "providerTransferId": None, "createdBy": _optional_text(item, "createdBy"), "createdByName": _optional_text(item, "createdBy") or "Admin", "createdAt": _iso(_number(item, "createdAtEpoch", 0)), "updatedAt": _iso(_number(item, "updatedAtEpoch", 0))}


def _settlements(client: Any, table: str, event_id: str) -> list[dict[str, Any]]:
    return [_settlement_view(item) for item in sorted(_settlement_records(client, table, event_id), key=lambda row: _number(row, "createdAtEpoch", 0), reverse=True)]


def _settlement_adjustments(client: Any, table: str, event_id: str) -> list[dict[str, Any]]:
    rows = _settlement_adjustment_records(client, table, event_id)
    return [{"id": _text(row, "adjustmentId"), "amountPaise": _number(row, "amountPaise", 0), "reason": _optional_text(row, "reason") or "", "kind": "PAYABLE", "settlementId": _optional_text(row, "settlementId"), "createdAt": _iso(_number(row, "createdAtEpoch", 0)), "createdBy": _optional_text(row, "createdBy"), "createdByName": _optional_text(row, "createdBy") or "Admin"} for row in sorted(rows, key=lambda row: _number(row, "createdAtEpoch", 0), reverse=True)]


def _settlement_collections(client: Any, table: str, event_id: str, query: dict[str, str]) -> dict[str, Any]:
    event = _event_record(client, table, event_id)
    if not event:
        raise ValueError("Event not found")
    rows = _paid_registration_rows(client, table, event)
    items = []
    for row in rows:
        order = row["order"]
        items.append({"id": _text(row["registration"], "registrationId") or _text(row["lookup"], "registrationId"), "registrationId": _text(row["lookup"], "registrationId"), "registrationReference": _optional_text(row["registration"], "registrationReference") or _text(row["lookup"], "registrationId"), "providerPaymentId": _optional_text(order, "paymentId"), "totalPaidPaise": _number(order, "participantPayablePaise", 0), "platformFeePaise": _number(order, "sportpassFeePaise", 0), "organizerPayablePaise": _organizer_payable(row), "createdAt": _iso(_number(row["registration"], "createdAtEpoch", 0))})
    page = max(1, _int_query(query, "page", 1))
    start = (page - 1) * 50
    return {"total": len(items), "page": page, "items": items[start:start + 50]}


def _create_settlement(client: Any, table: str, event_id: str, body: dict[str, Any], actor: str) -> dict[str, Any]:
    summary = _settlement_summary(client, table, event_id)
    amount = _bounded_integer(body.get("amount_paise"), "amount_paise", 100, 2_147_483_647)
    method = _bounded(body.get("method"), "method", 1, 40)
    status = _bounded(body.get("status", "PAID"), "status", 1, 20)
    if method not in {"BANK_TRANSFER", "UPI", "OTHER"} or status not in {"PENDING", "PAID"}:
        raise ValueError("Invalid settlement method or status")
    reference = _optional_bounded(body.get("reference_number"), "reference_number", 1, 160)
    if status == "PAID" and not reference:
        raise ValueError("A bank / UPI reference is required for a paid transfer")
    date = _bounded(body.get("settlement_date"), "settlement_date", 10, 10)
    try:
        parsed_date = datetime.fromisoformat(date).date()
    except ValueError as error:
        raise ValueError("settlement_date is invalid") from error
    if parsed_date > datetime.now(timezone.utc).date():
        raise ValueError("Settlement date cannot be in the future")
    key = _bounded(body.get("idempotency_key"), "idempotency_key", 8, 120)
    existing = next((item for item in _settlement_records(client, table, event_id) if _optional_text(item, "idempotencyKey") == key), None)
    if existing:
        return _settlement_view(existing)
    if amount > summary["availableToSettlePaise"]:
        raise ValueError("Settlement amount exceeds the available outstanding balance")
    settlement_id = uuid.uuid4().hex
    now = int(time.time())
    item = {**_typed_key({"PK": f"ADMIN#SETTLEMENT#{settlement_id}", "SK": "META"}), "entityType": {"S": "ADMIN_SETTLEMENT"}, "settlementId": {"S": settlement_id}, "organizationId": {"S": summary["organizerId"]}, "eventId": {"S": event_id}, "amountPaise": {"N": str(amount)}, "method": {"S": method}, "status": {"S": status}, "settlementDate": {"S": date}, "idempotencyKey": {"S": key}, "createdBy": {"S": actor}, "createdAtEpoch": {"N": str(now)}, "updatedAtEpoch": {"N": str(now)}, "version": {"N": "1"}, "G1PK": {"S": f"EVENT#{event_id}#SETTLEMENTS"}, "G1SK": {"S": f"{now:013d}#{settlement_id}"}}
    if reference: item["referenceNumber"] = {"S": reference}
    if body.get("notes"): item["notes"] = {"S": _bounded(body["notes"], "notes", 1, 2000)}
    client.transact_write_items(TransactItems=[{"Put": {"TableName": table, "Item": item, "ConditionExpression": "attribute_not_exists(PK)"}}])
    return _settlement_view(item)


def _update_settlement(client: Any, table: str, settlement_id: str, body: dict[str, Any]) -> dict[str, Any]:
    item = next((row for row in _records(client, table) if _text(row, "entityType") == "ADMIN_SETTLEMENT" and _optional_text(row, "settlementId") == settlement_id), None)
    if not item:
        raise ValueError("Settlement not found")
    expected = _bounded_integer(body.get("expected_version"), "expected_version", 1, 1000000)
    if expected != _number(item, "version", 1):
        raise ValueError("Settlement changed; reload the ledger")
    status = _bounded(body.get("status"), "status", 1, 20)
    if status not in {"PENDING", "PAID", "FAILED", "CANCELLED"}:
        raise ValueError("Settlement status is invalid")
    method = _bounded(body.get("method"), "method", 1, 40)
    if method not in {"BANK_TRANSFER", "UPI", "OTHER"}:
        raise ValueError("Settlement method is invalid")
    reference = _optional_bounded(body.get("reference_number"), "reference_number", 1, 160)
    if status == "PAID" and not reference:
        raise ValueError("A bank / UPI reference is required for a paid transfer")
    date = _bounded(body.get("settlement_date"), "settlement_date", 10, 10)
    try:
        parsed_date = datetime.fromisoformat(date).date()
    except ValueError as error:
        raise ValueError("settlement_date is invalid") from error
    if parsed_date > datetime.now(timezone.utc).date():
        raise ValueError("Settlement date cannot be in the future")
    now = int(time.time())
    names = {"#version": "version", "#status": "status", "#amount": "amountPaise", "#method": "method", "#date": "settlementDate", "#updated": "updatedAtEpoch"}
    values = {":version": {"N": str(expected + 1)}, ":pending": {"S": "PENDING"}, ":status": {"S": status}, ":amount": {"N": str(_bounded_integer(body.get("amount_paise"), "amount_paise", 100, 2_147_483_647))}, ":method": {"S": method}, ":date": {"S": date}, ":now": {"N": str(now)}}
    assignments = ["#version = :version", "#status = :status", "#amount = :amount", "#method = :method", "#date = :date", "#updated = :now"]
    if reference: names["#reference"] = "referenceNumber"; values[":reference"] = {"S": reference}; assignments.append("#reference = :reference")
    if body.get("notes") is not None:
        names["#notes"] = "notes"; values[":notes"] = {"S": _bounded(body.get("notes"), "notes", 0, 2000)}; assignments.append("#notes = :notes")
    update_expression = "SET " + ", ".join(assignments)
    if not reference and _optional_text(item, "referenceNumber"):
        update_expression += " REMOVE referenceNumber"
    client.update_item(TableName=table, Key={"PK": item["PK"], "SK": item["SK"]}, UpdateExpression=update_expression, ConditionExpression="#version = :expected AND #status = :pending", ExpressionAttributeNames=names, ExpressionAttributeValues={**values, ":expected": {"N": str(expected)}})
    updated = dict(item); updated.update({"version": values[":version"], "status": values[":status"], "amountPaise": values[":amount"], "method": values[":method"], "settlementDate": values[":date"], "updatedAtEpoch": values[":now"]});
    if reference: updated["referenceNumber"] = {"S": reference}
    elif "referenceNumber" in updated: updated.pop("referenceNumber")
    if body.get("notes") is not None: updated["notes"] = values[":notes"]
    return _settlement_view(updated)


def _create_settlement_adjustment(client: Any, table: str, event_id: str, body: dict[str, Any], actor: str) -> dict[str, Any]:
    _settlement_summary(client, table, event_id)
    amount = _bounded_integer(body.get("amount_paise"), "amount_paise", -2_147_483_647, 2_147_483_647)
    if amount == 0: raise ValueError("Adjustment cannot be zero")
    reason = _bounded(body.get("reason"), "reason", 3, 2000)
    key = _bounded(body.get("idempotency_key"), "idempotency_key", 8, 120)
    existing = next((item for item in _settlement_adjustment_records(client, table, event_id) if _optional_text(item, "idempotencyKey") == key), None)
    if existing: return {"id": _text(existing, "adjustmentId"), "amountPaise": _number(existing, "amountPaise", 0), "reason": _optional_text(existing, "reason") or ""}
    adjustment_id = uuid.uuid4().hex; now = int(time.time())
    item = {**_typed_key({"PK": f"ADMIN#SETTLEMENT_ADJUSTMENT#{adjustment_id}", "SK": "META"}), "entityType": {"S": "ADMIN_SETTLEMENT_ADJUSTMENT"}, "adjustmentId": {"S": adjustment_id}, "eventId": {"S": event_id}, "amountPaise": {"N": str(amount)}, "reason": {"S": reason}, "idempotencyKey": {"S": key}, "createdBy": {"S": actor}, "createdAtEpoch": {"N": str(now)}, "G1PK": {"S": f"EVENT#{event_id}#SETTLEMENTS"}, "G1SK": {"S": f"ADJUSTMENT#{now:013d}#{adjustment_id}"}}
    if body.get("settlement_id"): item["settlementId"] = {"S": _bounded(body["settlement_id"], "settlement_id", 1, 160)}
    client.transact_write_items(TransactItems=[{"Put": {"TableName": table, "Item": item, "ConditionExpression": "attribute_not_exists(PK)"}}])
    return {"id": adjustment_id, "amountPaise": amount, "reason": reason}


def _bill_view(item: dict[str, Any]) -> dict[str, Any]:
    details = _json_attribute(item, "detailsJson", {})
    bill_id = _number(item, "billNumber", 0)
    return {"id": bill_id, "number": f"SPI-{_optional_text(item, 'issueYear') or str(datetime.now(timezone.utc).year)}-{bill_id:06d}", "organizationId": _text(item, "organizationId"), "details": details, "totalPaise": _number(item, "totalPaise", 0), "status": _optional_text(item, "status") or "PENDING", "paymentReference": _optional_text(item, "paymentReference"), "paidOn": _optional_text(item, "paidOn"), "cancellationReason": _optional_text(item, "cancellationReason")}


def _json_attribute(item: dict[str, Any], name: str, default: Any) -> Any:
    raw = _optional_text(item, name)
    if not raw: return default
    try: return json.loads(raw)
    except json.JSONDecodeError: return default


def _bill_records(client: Any, table: str) -> list[dict[str, Any]]:
    return [row for row in _records(client, table) if _text(row, "entityType") == "ADMIN_BILL"]


def _bills(client: Any, table: str, query: dict[str, str]) -> dict[str, Any]:
    rows = _bill_records(client, table)
    if query.get("organization_id"): rows = [row for row in rows if _optional_text(row, "organizationId") == query["organization_id"]]
    rows.sort(key=lambda row: _number(row, "billNumber", 0), reverse=True)
    page = max(1, _int_query(query, "page", 1)); start = (page - 1) * 20
    return {"items": [_bill_view(row) for row in rows[start:start + 20]], "total": len(rows)}


def _bill_customer(client: Any, table: str, organization_id: str) -> dict[str, Any]:
    profile = _get(client, table, organization_profile_key(organization_id))
    if not profile: raise ValueError("Organization not found")
    events = [{"id": _text(item, "eventId"), "name": _optional_text(item, "name") or "Event"} for item in _records(client, table) if _text(item, "entityType") == "EVENT" and _optional_text(item, "organizationId") == organization_id]
    latest = max(_bill_records(client, table), key=lambda row: _number(row, "billNumber", 0), default=None)
    issuer = {key: value for key, value in (_json_attribute(latest or {}, "detailsJson", {}) or {}).items() if isinstance(key, str) and key.startswith("issuer_")}
    address = ", ".join(filter(None, [_optional_text(profile, "address"), _optional_text(profile, "city"), _optional_text(profile, "state"), _optional_text(profile, "pincode")]))
    return {"name": _optional_text(profile, "billingName") or _optional_text(profile, "name") or "Organization", "address": address, "events": events, "issuer": issuer}


def _create_bill(client: Any, table: str, body: dict[str, Any], actor: str) -> dict[str, Any]:
    organization_id = _bounded(body.get("organization_id"), "organization_id", 1, 160)
    if not _get(client, table, organization_profile_key(organization_id)): raise ValueError("Organization not found")
    lines = body.get("lines")
    if not isinstance(lines, list) or not 1 <= len(lines) <= 20: raise ValueError("lines are invalid")
    subtotal = 0
    for line in lines:
        if not isinstance(line, dict) or not isinstance(line.get("quantity"), int) or not isinstance(line.get("unit_paise"), int) or line["quantity"] < 1 or line["unit_paise"] < 0: raise ValueError("bill line is invalid")
        subtotal += line["quantity"] * line["unit_paise"]
    discount = _bounded_integer(body.get("discount_paise", 0), "discount_paise", 0, subtotal)
    total = subtotal - discount
    key = _bounded(body.get("idempotency_key"), "idempotency_key", 8, 160)
    existing = next((row for row in _bill_records(client, table) if _optional_text(row, "idempotencyKey") == key), None)
    if existing: return _bill_view(existing)
    event_id = body.get("event_id") or None
    event = _event_record(client, table, event_id) if event_id else None
    if event_id and (not event or _text(event, "organizationId") != organization_id): raise ValueError("Select an event belonging to this organizer")
    status = _bounded(body.get("status", "PENDING"), "status", 1, 20)
    if status not in {"PENDING", "PAID", "CANCELLED"}:
        raise ValueError("Bill status is invalid")
    if status == "PAID":
        _bounded(body.get("payment_reference"), "payment_reference", 1, 200)
        _bounded(body.get("paid_on"), "paid_on", 10, 10)
    if status == "CANCELLED":
        _bounded(body.get("reason"), "reason", 3, 1000)
    bill_number = (max((_number(row, "billNumber", 0) for row in _bill_records(client, table)), default=0) + 1)
    now = int(time.time()); details = {key: value for key, value in body.items() if key not in {"idempotency_key", "status", "payment_reference", "paid_on"}}
    details["event_name"] = _optional_text(event or {}, "name") if event else None
    item = {**_typed_key({"PK": f"ADMIN#BILL#{bill_number}", "SK": "META"}), "entityType": {"S": "ADMIN_BILL"}, "billNumber": {"N": str(bill_number)}, "issueYear": {"S": str(datetime.now(timezone.utc).year)}, "organizationId": {"S": organization_id}, "totalPaise": {"N": str(total)}, "status": {"S": status}, "idempotencyKey": {"S": key}, "createdBy": {"S": actor}, "createdAtEpoch": {"N": str(now)}, "detailsJson": {"S": json.dumps(details, separators=(",", ":"))}}
    for name, value in (("eventId", event_id), ("paymentReference", body.get("payment_reference")), ("paidOn", body.get("paid_on"))):
        if value: item[name] = {"S": str(value)}
    client.transact_write_items(TransactItems=[{"Put": {"TableName": table, "Item": item, "ConditionExpression": "attribute_not_exists(PK)"}}])
    return _bill_view(item)


def _update_bill(client: Any, table: str, bill_number: str, body: dict[str, Any], actor: str) -> dict[str, Any]:
    item = _get(client, table, {"PK": f"ADMIN#BILL#{bill_number}", "SK": "META"})
    if not item: raise ValueError("Bill not found")
    current = _optional_text(item, "status") or "PENDING"; status = _bounded(body.get("status"), "status", 1, 20)
    if current != "PENDING":
        if status == current:
            return _bill_view(item)
        raise ValueError("Only pending bills can be marked paid or cancelled")
    now = int(time.time()); names = {"#status": "status", "#updated": "updatedAtEpoch"}; values = {":status": {"S": status}, ":now": {"N": str(now)}, ":pending": {"S": "PENDING"}}; assignments = ["#status = :status", "#updated = :now"]
    if status == "PAID":
        values[":reference"] = {"S": _bounded(body.get("payment_reference"), "payment_reference", 1, 200)}; values[":paidOn"] = {"S": _bounded(body.get("paid_on"), "paid_on", 10, 10)}; assignments += ["paymentReference = :reference", "paidOn = :paidOn"]
    elif status == "CANCELLED":
        values[":reason"] = {"S": _bounded(body.get("reason"), "reason", 3, 1000)}; assignments.append("cancellationReason = :reason")
    else: raise ValueError("Bill status is invalid")
    client.update_item(TableName=table, Key={"PK": item["PK"], "SK": item["SK"]}, UpdateExpression="SET " + ", ".join(assignments), ConditionExpression="#status = :pending", ExpressionAttributeNames=names, ExpressionAttributeValues=values)
    updated = dict(item); updated["status"] = values[":status"]; updated["updatedAtEpoch"] = values[":now"]
    for field, token in (("paymentReference", ":reference"), ("paidOn", ":paidOn"), ("cancellationReason", ":reason")):
        if token in values: updated[field] = values[token]
    return _bill_view(updated)


def _communication_settings(client: Any, table: str) -> dict[str, Any]:
    item = _get(client, table, {"PK": "ADMIN#SETTINGS", "SK": "COMMUNICATION"}) or {}
    return {
        "channel": "email_whatsapp",
        "enabled": _bool(item, "enabled", False),
        "sender_name": _optional_text(item, "senderName") or "SportPass India",
        "email_provider_primary": _optional_text(item, "emailPrimary") or "ses",
        "email_provider_secondary": _optional_text(item, "emailSecondary") or "",
        "email_providers": [
            {"id": "ses", "label": "Amazon SES", "secrets_managed_by": "Notifications service"},
            {"id": "resend", "label": "Resend", "secrets_managed_by": "Notifications service"},
        ],
        "whatsapp_enabled": _bool(item, "whatsappEnabled", False),
        "whatsapp_test_recipient": _optional_text(item, "whatsappTestRecipient") or "",
        "whatsapp_test_template_name": _optional_text(item, "whatsappTestTemplateName") or "",
        "whatsapp_test_template_language": _optional_text(item, "whatsappTestTemplateLanguage") or "en_US",
    }


def _save_communication_settings(client: Any, table: str, body: dict[str, Any], actor: str) -> dict[str, Any]:
    allowed = {
        "enabled",
        "sender_name",
        "email_provider_primary",
        "email_provider_secondary",
        "whatsapp_enabled",
        "whatsapp_test_recipient",
        "whatsapp_test_template_name",
        "whatsapp_test_template_language",
    }
    if set(body) - allowed:
        raise ValueError("communication settings contain unsupported fields")
    current = _communication_settings(client, table)
    sender = _bounded(body.get("sender_name", current["sender_name"]), "sender_name", 2, 120)
    primary = _bounded(body.get("email_provider_primary", current["email_provider_primary"]), "email_provider_primary", 3, 16).lower()
    secondary_value = body.get("email_provider_secondary", current["email_provider_secondary"])
    secondary = _bounded(secondary_value, "email_provider_secondary", 3, 16).lower() if secondary_value else ""
    if primary not in {"ses", "resend"} or (secondary and secondary not in {"ses", "resend"}):
        raise ValueError("email provider must be ses or resend")
    if secondary == primary:
        raise ValueError("primary and secondary email providers must be different")
    enabled = body.get("enabled", current["enabled"])
    whatsapp_enabled = body.get("whatsapp_enabled", current["whatsapp_enabled"])
    if not isinstance(enabled, bool) or not isinstance(whatsapp_enabled, bool):
        raise ValueError("enabled values must be boolean")
    if enabled or whatsapp_enabled:
        _require_communication_credentials(primary if enabled else None, secondary if enabled else None, whatsapp_enabled)
    recipient_value = body.get("whatsapp_test_recipient", current["whatsapp_test_recipient"])
    recipient = _communication_test_phone(recipient_value) if recipient_value else ""
    template_name_value = body.get("whatsapp_test_template_name", current["whatsapp_test_template_name"])
    template_name = _communication_template_name(template_name_value) if template_name_value else ""
    language_value = body.get("whatsapp_test_template_language", current["whatsapp_test_template_language"])
    language = _communication_template_language(language_value) if language_value else "en_US"
    now = int(time.time())
    item = {
        **_typed_key({"PK": "ADMIN#SETTINGS", "SK": "COMMUNICATION"}),
        "entityType": {"S": "ADMIN_COMMUNICATION_SETTINGS"},
        "senderName": {"S": sender},
        "emailPrimary": {"S": primary},
        "emailSecondary": {"S": secondary},
        "enabled": {"BOOL": enabled},
        "whatsappEnabled": {"BOOL": whatsapp_enabled},
        "whatsappTestRecipient": {"S": recipient},
        "whatsappTestTemplateName": {"S": template_name},
        "whatsappTestTemplateLanguage": {"S": language},
        "updatedBy": {"S": actor},
        "updatedAtEpoch": {"N": str(now)},
    }
    client.transact_write_items(TransactItems=[{"Put": {"TableName": table, "Item": item}}])
    return _communication_settings(client, table)


def _require_communication_credentials(primary: str | None, secondary: str | None, whatsapp_enabled: bool) -> None:
    readiness = credential_status()
    missing: list[str] = []
    selected = ({primary} if primary else set()) | ({secondary} if secondary else set())
    if "ses" in selected and not readiness["config"]["configured"]:
        missing.append("SES sender configuration")
    if "resend" in selected and not readiness["resend"]["configured"]:
        missing.append("Resend API key and from address")
    if whatsapp_enabled and not readiness["whatsapp"]["configured"]:
        missing.append("WhatsApp credentials")
    if missing:
        raise ValueError("configure these notification credentials before enabling delivery: " + ", ".join(missing))


def _queue_communication_test(client: Any, table: str, body: dict[str, Any], actor: str, channel: str) -> dict[str, Any]:
    allowed = {"recipient_email", "provider"} if channel == "email" else {"recipient_phone"}
    if set(body) - allowed:
        raise ValueError("communication test contains unsupported fields")
    settings = _communication_settings(client, table)
    now = int(time.time())
    test_id = uuid.uuid4().hex
    command: dict[str, Any] = {
        "template_id": "admin.provider_test",
        "template_version": 1,
        "channel": channel,
        "locale": "en-in",
        "purpose": "transactional",
        "recipient_ref": "admin-test",
        "email": None,
        "phone": None,
        "variables": {"provider_name": "", "admin_name": actor},
        "expires_at_epoch": now + 86_400,
        "dedupe_key": f"admin-communication-test-{test_id}",
    }
    if channel == "email":
        recipient = _communication_test_email(body.get("recipient_email"))
        provider = _bounded(body.get("provider"), "provider", 3, 16).lower()
        primary = settings["email_provider_primary"]
        secondary = settings["email_provider_secondary"]
        if provider not in {primary, secondary}:
            raise ValueError("provider must be the configured primary or secondary email provider")
        _require_communication_credentials(provider, "", False)
        command["email"] = recipient
        command["variables"]["provider_name"] = "Amazon SES" if provider == "ses" else "Resend"
        command["email_provider_primary"] = provider
    else:
        _require_communication_credentials(None, None, True)
        recipient = _communication_test_phone(body.get("recipient_phone") or settings["whatsapp_test_recipient"])
        command["phone"] = recipient
        command["variables"]["provider_name"] = "WhatsApp"
        # V2 now reads the provider-level test template from the WhatsApp
        # Secrets Manager document. Keep accepting the older Core settings
        # values so existing queued/admin clients continue to work.
        legacy_template_name = settings.get("whatsapp_test_template_name")
        legacy_language = settings.get("whatsapp_test_template_language")
        if isinstance(legacy_template_name, str) and legacy_template_name.strip():
            command["whatsapp_template_name"] = _communication_template_name(legacy_template_name)
        if command.get("whatsapp_template_name") and isinstance(legacy_language, str) and legacy_language.strip():
            command["whatsapp_template_language"] = _communication_template_language(legacy_language)
    digest = _notification_payload_digest(command)
    envelope = {
        "schema_version": 1,
        "command_id": f"sportpass-admin-test-{test_id}",
        "product_id": "sportpass",
        "tenant_id": "platform",
        "correlation_id": f"communication-test-{test_id}",
        "causation_id": f"admin-test-{test_id}",
        "occurred_at_epoch": now,
        "idempotency_key": f"notification-admin-test-{test_id}",
        "payload_digest": digest,
    }
    import boto3

    boto3.client("sqs").send_message(
        QueueUrl=_required_environment("NOTIFICATION_COMMAND_QUEUE_URL"),
        MessageBody=json.dumps({"command_type": "SendNotification", "envelope": envelope, "command": command}, separators=(",", ":")),
    )
    return {"success": True, "status": "queued", "channel": channel, "provider": command.get("email_provider_primary") or "whatsapp", "message": "Test notification queued. Check the recipient inbox or WhatsApp conversation."}


def _notification_payload_digest(command: dict[str, Any]) -> str:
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
    return hashlib.sha256(json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _communication_test_email(value: Any) -> str:
    text = _bounded(value, "recipient_email", 3, 320).lower()
    if "@" not in text or any(character.isspace() for character in text):
        raise ValueError("recipient_email is invalid")
    return text


def _communication_test_phone(value: Any) -> str:
    text = _bounded(value, "recipient_phone", 9, 16).strip()
    if re.fullmatch(r"[1-9][0-9]{9}", text):
        text = f"+91{text}"
    if not re.fullmatch(r"\+[1-9][0-9]{7,14}", text):
        raise ValueError("recipient_phone must be an E.164 phone number")
    return text


def _communication_template_name(value: Any) -> str:
    text = _bounded(value, "whatsapp_test_template_name", 1, 128)
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,127}", text):
        raise ValueError("whatsapp_test_template_name is invalid")
    return text


def _communication_template_language(value: Any) -> str:
    text = _bounded(value, "whatsapp_test_template_language", 2, 16)
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{1,15}", text):
        raise ValueError("whatsapp_test_template_language is invalid")
    return text


def _email_usage(client: Any, table: str) -> dict[str, Any]:
    rows = [item for item in _records(client, table) if _text(item, "entityType") == "JOB_INTENT" and _optional_text(item, "notificationChannel") == "email"]
    status_counts = {}
    for row in rows: status_counts[_optional_text(row, "status") or "pending"] = status_counts.get(_optional_text(row, "status") or "pending", 0) + 1
    used = sum(status_counts.values())
    return {"used": used, "warningLimit": 80, "hardLimit": 100, "status": "warning" if used >= 80 else "normal", "sent": status_counts.get("sent", 0) + status_counts.get("dispatched", 0), "pending": status_counts.get("pending", 0), "failed": status_counts.get("failed", 0), "limit": 100}


def _unknown_notification_page(client: Any, table: str, query: dict[str, str]) -> dict[str, Any]:
    """Return the narrow admin read model for uncertain provider outcomes.

    Notification delivery remains owned by the Notifications service. Core only
    exposes the result projection and the immutable command inputs needed for a
    deliberate, audited retry.
    """

    rows = [
        item
        for item in _records(client, table)
        if _text(item, "entityType") == "JOB_INTENT"
        and _optional_text(item, "jobType") == "SEND_NOTIFICATION"
        and _optional_text(item, "status") == "needs_review"
        and (not query.get("channel") or _optional_text(item, "notificationChannel") == query["channel"])
    ]
    rows.sort(key=lambda item: _number(item, "createdAtEpoch", 0), reverse=True)
    page = max(1, _int_query(query, "page", 1))
    page_size = min(100, max(1, _int_query(query, "page_size", 25)))
    start = (page - 1) * page_size
    counts = {"email": 0, "whatsapp": 0}
    for item in rows:
        channel = _optional_text(item, "notificationChannel")
        if channel in counts:
            counts[channel] += 1
    return {
        "items": [_notification_review_view(item) for item in rows[start:start + page_size]],
        "total": len(rows),
        "page": page,
        "pageSize": page_size,
        "summary": {"email": counts["email"], "whatsapp": counts["whatsapp"]},
    }


def _notification_review_record(client: Any, table: str, outbox_id: str) -> dict[str, Any]:
    item = next(
        (
            row
            for row in _records(client, table)
            if _text(row, "entityType") == "JOB_INTENT"
            and _optional_text(row, "jobType") == "SEND_NOTIFICATION"
            and _optional_text(row, "outboxId") == outbox_id
        ),
        None,
    )
    if not item:
        raise ValueError("notification is not available")
    return item


def _notification_review_view(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": _optional_text(item, "outboxId") or _text(item, "PK"),
        "outboxId": _optional_text(item, "outboxId") or _text(item, "PK"),
        "channel": _optional_text(item, "notificationChannel") or "unknown",
        "purpose": _optional_text(item, "notificationPurpose") or "transactional",
        "templateId": _optional_text(item, "notificationTemplateId") or "unknown",
        "recipient": _mask_notification_recipient(_optional_text(item, "notificationEmail") or _optional_text(item, "notificationPhone") or _optional_text(item, "notificationRecipientRef") or "unknown"),
        "recipientRef": _optional_text(item, "notificationRecipientRef"),
        "eventId": _optional_text(item, "eventId"),
        "registrationId": _optional_text(item, "registrationId"),
        "registrationReference": _optional_text(item, "registrationReference"),
        "orderId": _optional_text(item, "orderId"),
        "status": _optional_text(item, "status") or "unknown",
        "reason": _optional_text(item, "notificationResultReason") or _optional_text(item, "notificationSuppressionReason"),
        "resultEventType": _optional_text(item, "notificationResultEventType"),
        "createdAt": _iso(_number(item, "createdAtEpoch", 0)),
        "completedAt": _iso(_number(item, "notificationCompletedAtEpoch", 0)),
        "attempts": _number(item, "attempts", 0),
        "retryOutboxId": _optional_text(item, "notificationRetryOutboxId"),
        "retryOfOutboxId": _optional_text(item, "adminRetryOfOutboxId"),
        "retryRequestedBy": _optional_text(item, "notificationRetryRequestedBy") or _optional_text(item, "adminRetryActor"),
        "retryRequestedAt": _iso(_number(item, "notificationRetryRequestedAtEpoch", 0)) or _iso(_number(item, "adminRetryRequestedAtEpoch", 0)),
    }


def _mask_notification_recipient(value: str) -> str:
    if "@" in value:
        local, domain = value.split("@", 1)
        return f"{local[:1]}•••@{domain}" if local else f"•••@{domain}"
    if value.startswith("+") and len(value) >= 8:
        return f"{value[:3]}••••{value[-2:]}"
    return value[:2] + "•••" if len(value) > 2 else "•••"


def _retry_unknown_notification(client: Any, table: str, outbox_id: str, body: dict[str, Any], actor: str) -> dict[str, Any]:
    if set(body) != {"reason", "idempotency_key"}:
        raise ValueError("retry requires reason and idempotency_key")
    reason = _bounded(body.get("reason"), "reason", 3, 1000)
    idempotency_key = _bounded(body.get("idempotency_key"), "idempotency_key", 8, 160)
    existing = next(
        (
            item
            for item in _records(client, table)
            if _text(item, "entityType") == "JOB_INTENT"
            and _optional_text(item, "adminRetryIdempotencyKey") == idempotency_key
        ),
        None,
    )
    if existing:
        return {"status": "already_queued", "notification": _notification_review_view(existing)}

    source = _notification_review_record(client, table, outbox_id)
    if _optional_text(source, "status") != "needs_review":
        raise ValueError("only notifications marked needs_review can be retried")
    source_pk = _optional_text(source, "PK")
    source_sk = _optional_text(source, "SK")
    source_org = _optional_text(source, "orgId")
    source_dedupe = _optional_text(source, "notificationDedupeKey")
    if not source_pk or not source_sk or not source_org or not source_dedupe:
        raise ValueError("notification does not contain a complete retry contract")

    now = int(time.time())
    retry_token = hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()[:16]
    retry_id = uuid.uuid4().hex[:16]
    retry_outbox_id = f"{outbox_id[:120]}-retry-{retry_id}"
    retry_item = dict(source)
    retry_item.update({
        "PK": {"S": f"ORG#{source_org}#OUTBOX#{retry_outbox_id}"},
        "SK": {"S": "META"},
        "outboxId": {"S": retry_outbox_id},
        "status": {"S": "pending"},
        "attempts": {"N": "0"},
        "availableAtEpoch": {"N": str(now)},
        "createdAtEpoch": {"N": str(now)},
        "notificationDedupeKey": {"S": f"{source_dedupe}:manual-retry:{retry_token}"},
        "adminRetryOfOutboxId": {"S": outbox_id},
        "adminRetryActor": {"S": actor},
        "adminRetryReason": {"S": reason},
        "adminRetryIdempotencyKey": {"S": idempotency_key},
        "adminRetryRequestedAtEpoch": {"N": str(now)},
    })
    for field in ("dispatchedAtEpoch", "notificationProviderMessageId", "notificationResultEventType", "notificationCompletedAtEpoch", "notificationResultReason", "notificationSuppressionReason", "notificationRetryOutboxId", "notificationRetryRequestedBy", "notificationRetryRequestedAtEpoch"):
        retry_item.pop(field, None)
    try:
        client.transact_write_items(
            TransactItems=[
                {"Put": {"TableName": table, "Item": retry_item, "ConditionExpression": "attribute_not_exists(PK)"}},
                {"Update": {"TableName": table, "Key": {"PK": {"S": source_pk}, "SK": {"S": source_sk}}, "UpdateExpression": "SET notificationRetryOutboxId = :retry, notificationRetryRequestedBy = :actor, notificationRetryRequestedAtEpoch = :now, notificationRetryReason = :reason", "ConditionExpression": "#status = :unknown AND attribute_not_exists(notificationRetryOutboxId)", "ExpressionAttributeNames": {"#status": "status"}, "ExpressionAttributeValues": {":unknown": {"S": "needs_review"}, ":retry": {"S": retry_outbox_id}, ":actor": {"S": actor}, ":now": {"N": str(now)}, ":reason": {"S": reason}}}},
            ]
        )
    except Exception as error:
        if _aws_error_code(error) == "TransactionCanceledException":
            raise ValueError("notification was already retried; review the retry item") from error
        raise
    return {"status": "queued", "notification": _notification_review_view(retry_item)}


def _reconcile_unknown_notification(client: Any, table: str, outbox_id: str, body: dict[str, Any], actor: str) -> dict[str, Any]:
    if set(body) != {"status", "reason"}:
        raise ValueError("reconciliation requires status and reason")
    status = body.get("status")
    if status not in {"sent", "failed", "suppressed"}:
        raise ValueError("status must be sent, failed, or suppressed")
    reason = _bounded(body.get("reason"), "reason", 3, 1000)
    item = _notification_review_record(client, table, outbox_id)
    if _optional_text(item, "status") != "needs_review":
        raise ValueError("only notifications marked needs_review can be reconciled")
    key = {"PK": _optional_text(item, "PK") or "", "SK": _optional_text(item, "SK") or ""}
    now = int(time.time())
    client.update_item(
        TableName=table,
        Key=_typed_key(key),
        UpdateExpression="SET #status = :status, notificationResultEventType = :event, notificationResultReason = :reason, notificationCompletedAtEpoch = :now, notificationReconciledBy = :actor",
        ConditionExpression="#status = :unknown",
        ExpressionAttributeNames={"#status": "status"},
        ExpressionAttributeValues={":status": {"S": status}, ":event": {"S": "AdminReconciled"}, ":reason": {"S": reason}, ":now": {"N": str(now)}, ":actor": {"S": actor}, ":unknown": {"S": "needs_review"}},
    )
    updated = dict(item)
    updated.update({"status": {"S": status}, "notificationResultEventType": {"S": "AdminReconciled"}, "notificationResultReason": {"S": reason}, "notificationCompletedAtEpoch": {"N": str(now)}, "notificationReconciledBy": {"S": actor}})
    return {"status": "reconciled", "notification": _notification_review_view(updated)}


def _security_records(client: Any, table: str) -> list[dict[str, Any]]:
    return [item for item in _records(client, table) if _text(item, "entityType") in {"SECURITY_EVENT", "REQUEST_LOG"}]


def _period_start(period: str) -> int:
    hours = {"24h": 24, "7d": 24 * 7, "30d": 24 * 30}.get(period, 24)
    return int(time.time()) - hours * 3600


def _security_event_view(item: dict[str, Any]) -> dict[str, Any]:
    status = _number(item, "statusCode", 0) or None
    signal = _optional_text(item, "signal") or _optional_text(item, "threatType")
    return {
        "id": _optional_text(item, "id") or _text(item, "SK") or _text(item, "PK"),
        "requestId": _optional_text(item, "requestId"),
        "createdAt": _iso(_number(item, "createdAtEpoch", 0)),
        "method": _optional_text(item, "method") or "GET",
        "path": _optional_text(item, "path") or "/",
        "statusCode": status,
        "signal": signal,
        "source": _optional_text(item, "source") or "application",
        "responseTimeMs": _number(item, "responseTimeMs", 0) or None,
        "reason": _optional_text(item, "reason") or "Stored application security signal.",
        "isBot": _bool(item, "isBot", False),
        "threatType": signal,
        "userAgentFamily": _optional_text(item, "userAgentFamily") or "unknown",
    }


def _observability_events(client: Any, table: str, query: dict[str, str]) -> dict[str, Any]:
    period = query.get("period", "24h")
    rows = [_security_event_view(item) for item in _security_records(client, table) if _number(item, "createdAtEpoch", 0) >= _period_start(period)]
    for key in ("path", "source", "signal", "request_id"):
        value = query.get(key, "").strip().lower()
        if not value:
            continue
        field = "requestId" if key == "request_id" else key
        rows = [row for row in rows if value in str(row.get(field) or "").lower()]
    if query.get("status"):
        try:
            status = int(query["status"])
        except ValueError:
            status = -1
        rows = [row for row in rows if row["statusCode"] == status]
    rows.sort(key=lambda row: row["createdAt"] or "", reverse=True)
    offset = max(0, _int_query(query, "offset", 0))
    limit = min(10000, max(1, _int_query(query, "limit", 50)))
    page = rows[offset:offset + limit]
    before = page[-1]["createdAt"] if page else ""
    return {"events": page, "hasMore": offset + limit < len(rows), "before": before, "offset": offset, "limit": limit}


def _observability_health(client: Any, table: str) -> dict[str, Any]:
    records = _security_records(client, table)
    return {
        "checkedAt": datetime.now(timezone.utc).isoformat(),
        "deploymentVersion": os.environ.get("DEPLOYMENT_VERSION") or os.environ.get("GIT_SHA"),
        "checks": [
            {"key": "application_events", "label": "Application request events", "status": "connected" if records else "not_configured", "detail": "Stored application security events are available." if records else "The V2 stack has no request-event projection configured yet."},
            {"key": "trusted_proxy", "label": "Trusted proxy identity", "status": "unknown", "detail": "Validate trusted proxy forwarding before using source grouping for incident decisions."},
            {"key": "edge_events", "label": "Cloudflare edge events", "status": "not_configured", "detail": "Cloudflare edge security events are not connected to the V2 admin projection."},
        ],
    }


def _observability_snapshot(client: Any, table: str, query: dict[str, str]) -> dict[str, Any]:
    period = query.get("period", "24h")
    event_rows = _observability_events(client, table, {"period": period, "offset": "0", "limit": "10000"})["events"]
    now = datetime.now(timezone.utc)
    days = {"24h": 1, "7d": 7, "30d": 30}.get(period, 1)
    daily = []
    for offset in range(days - 1, -1, -1):
        date = (now.date() - timedelta(days=offset)).isoformat()
        same_day = [row for row in event_rows if (row["createdAt"] or "")[:10] == date]
        daily.append({"date": date, "visitors": len({row["source"] for row in same_day}), "pageViews": sum(1 for row in same_day if row["method"] == "GET"), "bots": sum(1 for row in same_day if row["isBot"]), "suspicious": sum(1 for row in same_day if row["threatType"] == "suspicious_probe")})
    metrics = {
        "uniqueVisitors": len({row["source"] for row in event_rows}),
        "pageViews": sum(1 for row in event_rows if row["method"] == "GET"),
        "serverRequests": len(event_rows),
        "botRequests": sum(1 for row in event_rows if row["isBot"]),
        "suspiciousEvents": sum(1 for row in event_rows if row["threatType"] == "suspicious_probe"),
        "rateLimitedRequests": sum(1 for row in event_rows if row["statusCode"] == 429 or row["signal"] == "rate_limited"),
        "authFailures": sum(1 for row in event_rows if row["statusCode"] in {401, 403} or row["signal"] in {"auth_failure", "access_denied"}),
    }
    paths: dict[str, int] = {}
    for row in event_rows:
        if row["threatType"]:
            paths[row["path"]] = paths.get(row["path"], 0) + 1
    return {
        "alerts": [],
        "sourceReliable": bool(event_rows),
        "generatedAt": now.isoformat(),
        "period": {"key": period, "label": {"24h": "Last 24 hours", "7d": "Last 7 days", "30d": "Last 30 days"}.get(period, period), "start": datetime.fromtimestamp(_period_start(period), timezone.utc).isoformat(), "end": now.isoformat()},
        "metrics": metrics,
        "daily": daily,
        "topThreatPaths": [{"path": path, "count": count} for path, count in sorted(paths.items(), key=lambda pair: pair[1], reverse=True)[:20]],
        "recentEvents": event_rows[:100],
        "privacyNote": "Application request-event data only. Edge events, request bodies, credentials, and full client identifiers are excluded." if event_rows else "The V2 stack has no request-event projection configured yet; empty metrics are not evidence that edge traffic is safe.",
    }


def _whatsapp_status(value: str | None) -> str:
    return {"pending": "queued", "dispatched": "accepted", "accepted": "accepted", "sent": "accepted", "delivered": "delivered", "read": "read", "failed": "failed"}.get(value or "pending", value or "queued")


def _whatsapp_records(client: Any, table: str, query: dict[str, str]) -> list[dict[str, Any]]:
    rows = []
    from_epoch = _date_query_epoch(query.get("date_from"), end=False)
    to_epoch = _date_query_epoch(query.get("date_to"), end=True)
    for item in _records(client, table):
        if _text(item, "entityType") != "JOB_INTENT" or _optional_text(item, "jobType") != "SEND_NOTIFICATION" or _optional_text(item, "notificationChannel") != "whatsapp":
            continue
        created = _number(item, "createdAtEpoch", 0)
        if from_epoch and created < from_epoch or to_epoch and created > to_epoch:
            continue
        if query.get("event_id") and _optional_text(item, "eventId") != query["event_id"]:
            continue
        status = _whatsapp_status(_optional_text(item, "status"))
        if query.get("status") and query["status"] != status:
            continue
        rows.append(item)
    return sorted(rows, key=lambda item: _number(item, "createdAtEpoch", 0), reverse=True)


def _date_query_epoch(value: str | None, *, end: bool) -> int | None:
    if not value:
        return None
    try:
        date = datetime.fromisoformat(value).replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    if end:
        date = date.replace(hour=23, minute=59, second=59)
    return int(date.timestamp())


def _whatsapp_view(item: dict[str, Any], events: dict[str, dict[str, Any]]) -> dict[str, Any]:
    event_id = _optional_text(item, "eventId") or ""
    event = events.get(event_id, {})
    status = _whatsapp_status(_optional_text(item, "status"))
    return {
        "id": _optional_text(item, "outboxId") or _text(item, "PK"),
        "eventId": event_id,
        "eventName": _optional_text(event, "name"),
        "recipient": _optional_text(item, "notificationPhone") or _optional_text(item, "notificationRecipientRef") or "",
        "status": status,
        "errorCode": _optional_text(item, "errorCode"),
        "errorMessage": _optional_text(item, "errorMessage"),
        "failureStage": _optional_text(item, "failureStage"),
        "triggeredBy": _optional_text(item, "triggeredBy") or _optional_text(item, "notificationPurpose"),
        "createdAt": _iso(_number(item, "createdAtEpoch", 0)),
    }


def _whatsapp_summary(client: Any, table: str, query: dict[str, str]) -> dict[str, Any]:
    records = _whatsapp_records(client, table, {key: value for key, value in query.items() if key != "status"})
    counts = {"queued": 0, "accepted": 0, "delivered": 0, "read": 0, "failed": 0}
    for item in records:
        counts[_whatsapp_status(_optional_text(item, "status"))] = counts.get(_whatsapp_status(_optional_text(item, "status")), 0) + 1
    total = sum(counts.values())
    accepted = counts["accepted"] + counts["delivered"] + counts["read"]
    delivered = counts["delivered"] + counts["read"]
    filtered = _whatsapp_records(client, table, query)
    if query.get("status"):
        counts = {"queued": 0, "accepted": 0, "delivered": 0, "read": 0, "failed": 0}
        for item in filtered:
            status = _whatsapp_status(_optional_text(item, "status"))
            counts[status] = counts.get(status, 0) + 1
        total = sum(counts.values())
        accepted = counts["accepted"] + counts["delivered"] + counts["read"]
        delivered = counts["delivered"] + counts["read"]
    return {"total": total, "accepted": accepted, "delivered": delivered, "read": counts["read"], "failed": counts["failed"], "pending": counts["queued"], "deliveryRate": round(delivered / total * 100, 2) if total else 0, "failureRate": round(counts["failed"] / total * 100, 2) if total else 0}


def _whatsapp_messages(client: Any, table: str, query: dict[str, str]) -> dict[str, Any]:
    rows = _whatsapp_records(client, table, query)
    events = {_text(item, "eventId"): item for item in _records(client, table) if _text(item, "entityType") == "EVENT"}
    page = max(1, _int_query(query, "page", 1))
    page_size = min(100, max(1, _int_query(query, "page_size", 50)))
    start = (page - 1) * page_size
    return {"items": [_whatsapp_view(item, events) for item in rows[start:start + page_size]], "total": len(rows), "page": page, "pageSize": page_size}


def _whatsapp_events(client: Any, table: str, query: dict[str, str]) -> dict[str, Any]:
    rows = _whatsapp_records(client, table, query)
    event_ids = {_optional_text(item, "eventId") for item in rows}
    event_map = {_text(item, "eventId"): item for item in _records(client, table) if _text(item, "entityType") == "EVENT"}
    items = [{"id": event_id, "name": _optional_text(event_map.get(event_id or "", {}), "name") or event_id or "Event"} for event_id in sorted(event_ids) if event_id]
    return {"items": items}


def _admin_refund_id(event: dict[str, Any], route: str) -> str:
    parameters = event.get("pathParameters") if isinstance(event.get("pathParameters"), dict) else {}
    value = parameters.get("refundId")
    if isinstance(value, str) and value:
        return value
    return _path_segment(route, 3)


def _refund_status_label(value: str | None) -> str:
    return {
        "requested": "REQUESTED",
        "pending": "PROCESSING",
        "confirmed": "REFUNDED",
        "approved": "APPROVED",
        "rejected": "REJECTED",
        "failed": "FAILED",
        "cancelled": "CANCELLED",
        "needs_review": "REQUESTED",
    }.get(value or "requested", value.upper() if value else "REQUESTED")


def _refund_records(client: Any, table: str) -> list[dict[str, Any]]:
    rows = [item for item in _records(client, table) if _text(item, "entityType") == "REFUND"]
    return sorted(rows, key=lambda item: _number(item, "createdAtEpoch", 0), reverse=True)


def _refund_context(client: Any, table: str, item: dict[str, Any]) -> dict[str, Any]:
    organization_id = _optional_text(item, "orgId") or _optional_text(item, "organizationId") or ""
    order_id = _optional_text(item, "orderId") or ""
    order = _get(client, table, {"PK": f"ORG#{organization_id}#ORDER#{order_id}", "SK": "META"}) if organization_id and order_id else None
    event_id = _optional_text(item, "eventId") or _optional_text(order or {}, "eventId") or ""
    event = _event_record(client, table, event_id) if event_id else None
    registration_id = _optional_text(item, "registrationId") or _optional_text(order or {}, "registrationId") or ""
    lookup = _get(client, table, {"PK": f"UNIQUE#REGISTRATION#{registration_id}", "SK": "OWNER"}) if registration_id else None
    if not organization_id and lookup:
        organization_id = _optional_text(lookup, "orgId") or ""
    participant = _get(client, table, {"PK": f"ORG#{organization_id}#REG#{registration_id}", "SK": "PERSON#PRIMARY"}) if organization_id and registration_id else None
    ticket_id = _optional_text(order or {}, "ticketId")
    ticket = _get(client, table, {"PK": f"ORG#{organization_id}#EVENT#{event_id}", "SK": f"TICKET#{ticket_id}"}) if organization_id and event_id and ticket_id else None
    organization = _get(client, table, organization_profile_key(organization_id)) if organization_id else None
    return {"organizationId": organization_id, "order": order or {}, "event": event or {}, "lookup": lookup or {}, "registrationId": registration_id, "participant": participant or {}, "ticket": ticket or {}, "organization": organization or {}}


def _admin_refund(client: Any, table: str, refund_id: str) -> dict[str, Any]:
    item = next((row for row in _refund_records(client, table) if _optional_text(row, "refundId") == refund_id), None)
    if not item:
        raise ValueError("Refund not found")
    return _refund_view(client, table, item)


def _refund_view(client: Any, table: str, item: dict[str, Any]) -> dict[str, Any]:
    context = _refund_context(client, table, item)
    order = context["order"]
    event = context["event"]
    participant = context["participant"]
    organization = context["organization"]
    registration_id = context["registrationId"]
    refund_id = _optional_text(item, "refundId") or f"refund-{registration_id or uuid.uuid4().hex}"
    total_paid = _number(order, "participantPayablePaise", _number(item, "amountPaise", 0))
    platform_fee = _number(order, "sportpassFeePaise", 0)
    requested = _number(item, "amountPaise", 0)
    approved = _number(item, "approvedAmountPaise", requested)
    payment_id = _optional_text(item, "paymentId") or _optional_text(order, "paymentId")
    payment_provider = "CASHFREE" if payment_id else "DIRECT_UPI"
    raw_status = _optional_text(item, "status")
    event_name = _optional_text(item, "eventName") or _optional_text(event, "name") or _optional_text(event, "eventId") or "Event"
    participant_name = _optional_text(item, "participantName") or _optional_text(participant, "fullName") or "Participant"
    participant_contact = _optional_text(item, "participantContact")
    participant_email = _optional_text(participant, "email") or (participant_contact if participant_contact and "@" in participant_contact else None)
    participant_phone = _optional_text(participant, "phone") or (participant_contact if participant_contact and "@" not in participant_contact else None)
    return {
        "id": refund_id,
        "registrationId": registration_id or None,
        "eventId": _optional_text(item, "eventId") or _optional_text(event, "eventId") or "",
        "participantId": _optional_text(context["lookup"], "participantId"),
        "isManualRefund": _bool(item, "manual", False),
        "manualParticipantName": _optional_text(item, "participantName"),
        "manualParticipantContact": participant_contact,
        "paymentMethod": payment_provider,
        "paymentProvider": payment_provider,
        "originalRegistrationAmount": max(0, total_paid - platform_fee),
        "originalPlatformFee": platform_fee,
        "originalTotalPaid": total_paid,
        "requestedRefundAmount": requested,
        "approvedRefundAmount": approved,
        "platformFeeRefundAmount": 0,
        "refundReason": _optional_text(item, "reason") or _optional_text(order, "refundReason") or "Participant cancellation",
        "participantComments": _optional_text(item, "participantComments") or _optional_text(item, "refundComments"),
        "organizerComments": _optional_text(item, "organizerComments") or _optional_text(item, "refundComments"),
        "status": _refund_status_label(raw_status),
        "refundUtr": _optional_text(item, "refundUtr"),
        "providerRefundId": _optional_text(item, "providerRefundId"),
        "providerRefundStatus": _optional_text(item, "providerRefundStatus") or raw_status,
        "organizerDecision": _optional_text(item, "organizerDecision"),
        "requestedAt": _iso(_number(item, "createdAtEpoch", 0)),
        "reviewedAt": _iso(_number(item, "reviewedAtEpoch", 0)),
        "refundedAt": _iso(_number(item, "refundedAtEpoch", 0)),
        "confirmedAt": _iso(_number(item, "confirmedAtEpoch", 0)),
        "event": {"id": _optional_text(event, "eventId") or _optional_text(item, "eventId") or "", "name": event_name},
        "participant": {"id": _optional_text(context["lookup"], "participantId"), "name": participant_name, "email": participant_email, "phone": participant_phone},
        "organization": {"id": context["organizationId"], "name": _optional_text(organization, "name") or context["organizationId"] or "Organization"},
        "registration": {"id": registration_id, "registrationReference": _optional_text(context["lookup"], "registrationReference") or _optional_text(order, "registrationReference") or display_registration_reference(registration_id), "ticket": {"name": _optional_text(context["ticket"], "name") or _optional_text(order, "ticketId") or "Registration"}} if registration_id else None,
    }


def _cashfree_refund_action(
    client: Any,
    table: str,
    refund_id: str,
    action: str,
    actor: str,
    body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Read or record an admin Cashfree refund action without provider calls.

    Core owns the product refund record. The admin completes the money movement
    in Cashfree Dashboard, then this endpoint creates a deterministic evidence
    command for Payments; a timeout or operator retry cannot create a second
    local refund.
    """

    item = next((row for row in _refund_records(client, table) if _optional_text(row, "refundId") == refund_id), None)
    if not item:
        raise ValueError("Refund not found")
    context = _refund_context(client, table, item)
    order = context["order"]
    payment_id = _optional_text(item, "paymentId") or _optional_text(order, "paymentId")
    organization_id = context["organizationId"]
    order_id = _optional_text(item, "orderId") or _optional_text(order, "orderId")
    if not payment_id or not organization_id or not order_id:
        raise ValueError("Cashfree refund is missing its payment order")
    if _optional_text(order, "paymentId") not in {None, payment_id}:
        raise ValueError("Cashfree refund does not match the order payment")
    if action == "reconcile":
        # Provider reconciliation is delivered by the signed payment webhook.
        # Returning the durable local projection lets the V1 polling UI remain
        # useful without claiming that a provider query was performed here.
        return _refund_view(client, table, item)
    if action == "link":
        return _record_manual_cashfree_refund(
            client,
            table,
            item,
            refund_id=refund_id,
            organization_id=organization_id,
            order_id=order_id,
            actor=actor,
            body=body or {},
        )
    if action == "process":
        raise ValueError("automatic Cashfree refunds are disabled; record a successful Dashboard refund instead")
    raise ValueError("Cashfree refund action is invalid")


def _record_manual_cashfree_refund(
    client: Any,
    table: str,
    item: dict[str, Any],
    *,
    refund_id: str,
    organization_id: str,
    order_id: str,
    actor: str,
    body: dict[str, Any],
) -> dict[str, Any]:
    """Record a successful Cashfree Dashboard refund for Payments to verify.

    This path never calls Cashfree. It creates a durable Core outbox command;
    the Payments service records provider evidence and emits the normal
    RefundConfirmed event, so the Core ledger is updated exactly once.
    """

    provider_refund_id = body.get("provider_refund_id")
    if not isinstance(provider_refund_id, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,200}", provider_refund_id.strip()):
        raise ValueError("provider_refund_id is invalid")
    provider_refund_id = provider_refund_id.strip()
    refund_utr = body.get("refund_utr")
    if refund_utr is not None and (not isinstance(refund_utr, str) or len(refund_utr.strip()) > 160):
        raise ValueError("refund_utr is invalid")
    refund_utr = refund_utr.strip() if isinstance(refund_utr, str) else ""

    raw_status = _optional_text(item, "status")
    existing_provider_refund_id = _optional_text(item, "providerRefundId")
    if existing_provider_refund_id:
        if existing_provider_refund_id != provider_refund_id:
            raise ValueError("a different provider refund ID is already recorded")
        if raw_status in {"pending", "confirmed"}:
            return _refund_view(client, table, item)
    organizer_decision = _optional_text(item, "organizerDecision")
    if raw_status not in {"approved", "needs_review"}:
        raise ValueError("organizer approval is required before recording a Cashfree refund")
    if raw_status == "approved" and organizer_decision not in {None, "approved"}:
        raise ValueError("organizer approval is required before recording a Cashfree refund")
    if raw_status == "needs_review" and organizer_decision != "approved":
        raise ValueError("organizer approval is required before recording a Cashfree refund")
    duplicate = next(
        (
            row
            for row in _refund_records(client, table)
            if _optional_text(row, "refundId") != refund_id
            and _optional_text(row, "providerRefundId") == provider_refund_id
        ),
        None,
    )
    if duplicate:
        raise ValueError("provider refund ID is already linked to another refund")

    amount_paise = _number(item, "approvedAmountPaise", _number(item, "amountPaise", 0))
    currency = _optional_text(item, "currency") or "INR"
    payment_id = _optional_text(item, "paymentId")
    reason = _optional_text(item, "reason") or "Admin-recorded Cashfree refund"
    if amount_paise <= 0 or currency != "INR" or not payment_id:
        raise ValueError("Cashfree refund evidence is incomplete")

    now = int(time.time())
    digest = hashlib.sha256(
        json.dumps(
            [refund_id, provider_refund_id, payment_id, order_id, amount_paise, currency],
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    idempotency_key = f"manual-refund-{digest[:48]}"
    outbox_id = f"manual-refund-{digest[:32]}"
    refund_key = refund_meta_key(organization_id, order_id, refund_id)
    outbox_key = {"PK": f"ORG#{organization_id}#OUTBOX#{outbox_id}", "SK": "META"}
    refund_update_values = {
        ":pending": {"S": "pending"},
        ":providerRefundId": {"S": provider_refund_id},
        ":providerStatus": {"S": "MANUAL_SUBMITTED"},
        ":utr": {"S": refund_utr},
        ":actor": {"S": actor},
        ":now": {"N": str(now)},
        ":approved": {"S": "approved"},
        ":needsReview": {"S": "needs_review"},
        ":approvedDecision": {"S": "approved"},
        ":empty": {"S": ""},
    }
    outbox_item = {
        "PK": {"S": outbox_key["PK"]},
        "SK": {"S": outbox_key["SK"]},
        "entityType": {"S": "JOB_INTENT"},
        "schemaVersion": {"N": "1"},
        "jobType": {"S": "RECORD_MANUAL_REFUND"},
        "aggregateType": {"S": "ORDER"},
        "aggregateId": {"S": order_id},
        "outboxId": {"S": outbox_id},
        "orgId": {"S": organization_id},
        "eventId": {"S": _optional_text(item, "eventId") or ""},
        "registrationId": {"S": _optional_text(item, "registrationId") or ""},
        "paymentId": {"S": payment_id},
        "refundId": {"S": refund_id},
        "amountPaise": {"N": str(amount_paise)},
        "currency": {"S": currency},
        "reason": {"S": reason},
        "providerRefundId": {"S": provider_refund_id},
        "manualRefundIdempotencyKey": {"S": idempotency_key},
        "manualRefundPayloadDigest": {"S": digest},
        "status": {"S": "pending"},
        "attempts": {"N": "0"},
        "availableAtEpoch": {"N": str(now)},
        "createdAtEpoch": {"N": str(now)},
    }
    client.transact_write_items(
        TransactItems=[
            {
                "Update": {
                    "TableName": table,
                    "Key": _typed_key(refund_key),
                    "UpdateExpression": (
                        "SET #status = :pending, providerRefundId = :providerRefundId, "
                        "providerRefundStatus = :providerStatus, refundUtr = :utr, "
                        "reviewedBy = :actor, reviewedAtEpoch = :now"
                    ),
                    "ConditionExpression": (
                        "(#status = :approved OR (#status = :needsReview AND organizerDecision = :approvedDecision)) AND "
                        "(attribute_not_exists(providerRefundId) OR providerRefundId = :empty OR providerRefundId = :providerRefundId)"
                    ),
                    "ExpressionAttributeNames": {"#status": "status"},
                    "ExpressionAttributeValues": refund_update_values,
                }
            },
            {
                "Put": {
                    "TableName": table,
                    "Item": outbox_item,
                    "ConditionExpression": "attribute_not_exists(PK)",
                }
            },
        ]
    )
    updated = dict(item)
    updated.update({
        "status": {"S": "pending"},
        "providerRefundId": {"S": provider_refund_id},
        "providerRefundStatus": {"S": "MANUAL_SUBMITTED"},
        "refundUtr": {"S": refund_utr},
        "organizerDecision": {"S": organizer_decision or "approved"},
        "reviewedBy": {"S": actor},
        "reviewedAtEpoch": {"N": str(now)},
    })
    return _refund_view(client, table, updated)


def _refund_in_date_range(item: dict[str, Any], query: dict[str, str]) -> bool:
    date_field = query.get("date_field", "requested")
    field = {"requested": "createdAtEpoch", "sent": "refundedAtEpoch", "completed": "confirmedAtEpoch"}.get(date_field, "createdAtEpoch")
    epoch = _number(item, field, 0)
    if not epoch:
        return False if query.get("date_from") or query.get("date_to") else True
    day = datetime.fromtimestamp(epoch, timezone.utc).date().isoformat()
    return (not query.get("date_from") or day >= query["date_from"]) and (not query.get("date_to") or day <= query["date_to"])


def _admin_refunds(client: Any, table: str, query: dict[str, str]) -> dict[str, Any]:
    records = _refund_records(client, table)
    views: list[dict[str, Any]] = []
    for record in records:
        if not _refund_in_date_range(record, query):
            continue
        view = _refund_view(client, table, record)
        if query.get("refund_status") and query["refund_status"] != "all" and view["status"] != query["refund_status"]:
            continue
        if query.get("event_id") and view["eventId"] != query["event_id"]:
            continue
        if query.get("organizer_id") and view["organization"]["id"] != query["organizer_id"]:
            continue
        views.append(view)
    limit = min(100, max(1, _int_query(query, "limit", 50)))
    try:
        start = max(0, int(query.get("cursor", "0") or "0"))
    except ValueError:
        start = 0
    page = views[start:start + limit]
    next_cursor = str(start + limit) if start + limit < len(views) else None
    return {"refunds": page, "hasMore": next_cursor is not None, "nextCursor": next_cursor}


def _refund_filter_options(client: Any, table: str, query: dict[str, str]) -> dict[str, Any]:
    search = query.get("search", "").strip().lower()
    events = []
    organizations = []
    seen_events: set[str] = set()
    seen_organizations: set[str] = set()
    for item in _refund_records(client, table):
        view = _refund_view(client, table, item)
        event_id = view["eventId"]
        organization_id = view["organization"]["id"]
        event_name = view["event"]["name"]
        organization_name = view["organization"]["name"]
        if search and search not in f"{event_name} {organization_name}".lower():
            continue
        if event_id and event_id not in seen_events:
            events.append({"id": event_id, "name": event_name})
            seen_events.add(event_id)
        if organization_id and organization_id not in seen_organizations:
            organizations.append({"id": organization_id, "name": organization_name})
            seen_organizations.add(organization_id)
    return {"events": events, "organizers": organizations}


def _refund_history(client: Any, table: str, refund_id: str) -> list[dict[str, Any]]:
    item = next((row for row in _refund_records(client, table) if _optional_text(row, "refundId") == refund_id), None)
    if not item:
        raise ValueError("Refund not found")
    labels = [("createdAtEpoch", "Refund requested"), ("reviewedAtEpoch", "Refund reviewed"), ("refundedAtEpoch", "Refund sent"), ("confirmedAtEpoch", "Refund confirmed")]
    history = []
    for field, label in labels:
        epoch = _number(item, field, 0)
        if epoch:
            history.append({"date": _iso(epoch), "label": label, "reference": _optional_text(item, "refundUtr") or _optional_text(item, "providerRefundId") or refund_id, "note": _optional_text(item, "reason") or _optional_text(item, "organizerComments")})
    return history


def _refund_csv(refunds: list[dict[str, Any]]) -> str:
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Refund ID", "Participant", "Organization", "Event", "Status", "Original total paise", "Refund paise", "Requested at"])
    for refund in refunds:
        writer.writerow([refund["id"], refund["participant"]["name"], refund["organization"]["name"], refund["event"]["name"], refund["status"], refund["originalTotalPaid"], refund["approvedRefundAmount"] or refund["requestedRefundAmount"], refund["requestedAt"] or ""])
    return output.getvalue()


def _transaction_history(client: Any, table: str, event: dict[str, Any]) -> dict[str, Any]:
    parameters = event.get("pathParameters") if isinstance(event.get("pathParameters"), dict) else {}
    transaction_id = parameters.get("id") or parameters.get("transaction_id")
    kind = parameters.get("kind") or "registration"
    if not isinstance(transaction_id, str): raise ValueError("request path is invalid")
    rows = [row for row in _records(client, table) if _optional_text(row, "orderId") == transaction_id or _optional_text(row, "registrationId") == transaction_id]
    order = next((row for row in rows if _text(row, "entityType") in {"ORDER", "MERCH_ORDER"}), None)
    if not order: raise ValueError("Transaction not found")
    history = [{"date": _iso(_number(order, "createdAtEpoch", 0)), "label": "Order created", "reference": _optional_text(order, "paymentId") or _optional_text(order, "paymentReference"), "note": None}]
    for field, label in (("reviewedAtEpoch", "Payment review"), ("refundedAtEpoch", "Refund processed"), ("cancelledAtEpoch", "Registration cancelled")):
        epoch = _number(order, field, 0)
        if epoch: history.append({"date": _iso(epoch), "label": label, "reference": _optional_text(order, "refundId") or _optional_text(order, "paymentId"), "note": _optional_text(order, "decisionReason") or _optional_text(order, "cancellationReason")})
    return {"history": sorted(history, key=lambda row: row["date"] or "")}


def _compat_get(route: str, client: Any, table: str, query: dict[str, str], cognito: Any | None = None) -> Any:
    """Return narrow read models for legacy admin screens not yet projected by V2.

    Durable projections are handled before this fallback in ``handler``. Any
    remaining response is explicit about provider or telemetry boundaries
    instead of pretending an operation succeeded.
    """

    if route == "GET /admin/organizers":
        rows = _organizers(client, table, query)["items"]
        return [
            {
                **row,
                "id": row["organizationId"],
                "name": row["organizationName"],
                "platformPricing": row.get("platformPricing") or {"mode": "DEFAULT", "percentageBasisPoints": 400, "minimumFeePaise": 2000, "maximumFeePaise": 6000, "fixedFeePaise": None},
                "feeType": row.get("feeType", "none"),
                "feeValuePaise": row.get("feeValuePaise", 0),
                "feePercentageBasisPoints": row.get("feePercentageBasisPoints", 0),
                "currency": row.get("currency", "INR"),
                "collectionStatus": row.get("collectionStatus", "not_collected"),
            }
            for row in rows
        ]

    if route in {"GET /admin/cashfree-ledger", "GET /admin/payment-reconciliation"}:
        report = _transactions(client, table, query)
        entries = [_ledger_entry(row) for row in report["items"]]
        collected = sum(row["collected_paise"] or 0 for row in entries)
        refunded = sum(row["refund_paise"] or 0 for row in entries)
        return {
            "items": entries,
            "total": report["total"],
            "page": report["page"],
            "pageSize": report["pageSize"],
            "summary": {"collectedPaise": collected, "refundedPaise": refunded, "attentionCount": sum(row["ledger_status"] in {"awaiting", "needs_review"} for row in entries)},
        }

    if route == "GET /admin/cashfree-ledger/events":
        options = _transaction_options(client, table)
        return {"items": [{"id": row["id"], "name": row["name"], "organizer": row.get("organization_id", "")} for row in options["events"]]}

    if route == "GET /admin/refunds/filter-options":
        options = _transaction_options(client, table)
        return {"events": [{"id": row["id"], "name": row["name"]} for row in options["events"]], "organizers": options["organizers"]}
    if route == "GET /admin/refunds":
        return {"refunds": [], "hasMore": False, "nextCursor": None}

    if route == "GET /admin/observability":
        now = datetime.now(timezone.utc)
        period = query.get("period", "24h")
        return {
            "alerts": [], "sourceReliable": False, "generatedAt": now.isoformat(),
            "period": {"key": period, "label": period, "start": now.isoformat(), "end": now.isoformat()},
            "metrics": {key: 0 for key in ("uniqueVisitors", "pageViews", "serverRequests", "botRequests", "suspiciousEvents", "rateLimitedRequests", "authFailures")},
            "daily": [], "topThreatPaths": [], "recentEvents": [],
            "privacyNote": "V2 observability data is not connected to the admin projection yet.",
        }
    if route == "GET /admin/observability/edge":
        return {"status": "unavailable", "message": "Edge security feed is not connected to the V2 admin projection.", "events": []}

    if route.startswith("GET /admin/whatsapp/"):
        if route == "GET /admin/whatsapp/events":
            records = _records(client, table)
            return {"items": [{"id": _text(item, "eventId"), "name": _optional_text(item, "name") or "Event"} for item in records if _text(item, "entityType") == "EVENT"]}
        if route.endswith("/summary"):
            return {"total": 0, "accepted": 0, "delivered": 0, "read": 0, "failed": 0, "pending": 0, "deliveryRate": 0, "failureRate": 0}
        return {"items": []}

    if route == "GET /admin/credits/payment-settings":
        return {"method": "UPI", "upiId": None, "payeeName": None, "updatedAt": None}
    if route == "GET /admin/credits/ledger":
        return {"items": [], "total": 0, "organizerOptions": _transaction_options(client, table)["organizers"], "eventOptions": _transaction_options(client, table)["events"]}
    if route == "GET /admin/credits/topups":
        return {"items": [], "total": 0, "summary": {"total": 0, "pending": 0, "approvedCreditsPaise": 0}}
    if route.startswith("GET /admin/credits/events/") and route.endswith("/summary"):
        event_id = route.split("/", 5)[4]
        return {"eventId": event_id, "eventName": event_id, "registrationCount": 0, "netFeePaise": 0, "categoryCounts": []}
    if route.startswith("GET /admin/credits/organizations/") and route.endswith("/balance"):
        return {"organizationId": route.split("/")[4], "balancePaise": 0}

    if route == "GET /admin/settlement-events":
        return {"items": [], "total": 0}
    if route in {"GET /admin/transactions/detail"} or route.startswith("GET /admin/events/") and any(token in route for token in ("/settlement-", "/settlements")):
        if route.endswith("/settlement-summary"):
            return {"eventId": route.split("/")[3], "eventName": route.split("/")[3], "organizerName": None, "paymentMode": "DIRECT_UPI", "paidRegistrationCount": 0, "paidParticipantCount": 0, "refundedRegistrationCount": 0, "grossCollectionsPaise": 0, "grossOrganizerPayablePaise": 0, "refundsPaise": 0, "adjustmentsPaise": 0, "organizerPayablePaise": 0, "settledAmountPaise": 0, "pendingSettlementPaise": 0, "outstandingAmountPaise": 0, "availableToSettlePaise": 0, "recoverablePaise": 0, "reservationShortfallPaise": 0}
        if route.endswith("/settlement-collections"):
            return {"items": [], "total": 0}
        if route.endswith("/settlement-adjustments") or route.endswith("/settlements"):
            return {"items": []}
        return {"history": []}

    if route == "GET /admin/bills":
        return {"items": [], "total": 0}
    if route.startswith("GET /admin/bills/customer/"):
        return {"name": "Organization", "address": "", "events": [], "issuer": {}}

    if route == "GET /admin/communication":
        return {"emailEnabled": False, "emailProvider": "ses", "fromEmail": None, "replyToEmail": None, "aiEnabled": False}
    if route == "GET /admin/email-usage":
        return {"sent": 0, "pending": 0, "failed": 0, "limit": 0, "warningLimit": 0, "status": "normal"}
    if route.startswith("GET /admin/organizer-applications"):
        if route.endswith("/history"):
            application_id = route.split("/")[3]
            profile = _get(client, table, organization_profile_key(application_id))
            return {"items": _compatibility(profile).get("applicationHistory", []) if profile else []}
        status_filter = query.get("status")
        applications = [_application_view(item, cognito) for item in _records(client, table) if _text(item, "entityType") == "ORGANIZATION" and isinstance(_compatibility(item).get("applicationUserId"), str)]
        if status_filter:
            applications = [item for item in applications if item["status"] == status_filter]
        page = max(1, _int_query(query, "page", 1))
        page_size = min(100, max(1, _int_query(query, "page_size", 25)))
        start = (page - 1) * page_size
        return {"items": applications[start:start + page_size], "total": len(applications), "page": page, "pageSize": page_size}

    return {"items": [], "total": 0}


def _compatibility(item: dict[str, Any]) -> dict[str, Any]:
    raw = item.get("compatibilityJson")
    if not isinstance(raw, dict) or not isinstance(raw.get("S"), str):
        return {}
    try:
        value = json.loads(raw["S"])
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def _ledger_entry(row: dict[str, Any]) -> dict[str, Any]:
    status = row.get("status", "awaiting")
    amount = int(row.get("amount", 0) or 0)
    return {
        "registration_id": row.get("registration_id"),
        "registration_reference": row.get("reference"),
        "registration_status": "confirmed" if status == "successful" else "pending_payment",
        "participant_name": row.get("customer") or "Participant",
        "event_id": row.get("event_id"), "event_name": row.get("event"), "organizer_name": row.get("organizer"),
        "checkout_id": row.get("id"), "provider_order_id": row.get("id") if status != "awaiting" else None,
        "payment_ids": [row["payment_reference"]] if row.get("payment_reference") else [],
        "environment": "sandbox", "created_at": row.get("created_at"),
        "ledger_status": status, "checkout_status": status,
        "amount_paise": amount, "fee_paise": int(row.get("fee", 0) or 0),
        "collected_paise": amount if status == "successful" else None, "refund_paise": int(row.get("refunded", 0) or 0),
        "resolution_reason": None, "resolution_status": None, "resolution_refund_id": None,
        "receipts": [], "refunds": [],
    }


def _all_transaction_rows(client: Any, table: str, query: dict[str, str]) -> list[dict[str, Any]]:
    first = _transactions(client, table, {**query, "page": "1", "page_size": "100"})
    rows = list(first["items"])
    page = 2
    while len(rows) < first["total"] and page <= 100:
        next_page = _transactions(client, table, {**query, "page": str(page), "page_size": "100"})
        rows.extend(next_page["items"])
        if not next_page["items"]:
            break
        page += 1
    return rows


def _transaction_csv(rows: list[dict[str, Any]]) -> str:
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Registration", "Participant", "Event", "Organizer", "Status", "Amount paise", "Fee paise", "Refund paise", "Created at"])
    for row in rows:
        writer.writerow([row.get("reference") or row.get("id"), row.get("customer"), row.get("event"), row.get("organizer"), row.get("status"), row.get("amount", 0), row.get("fee", 0), row.get("refunded", 0), row.get("created_at") or ""])
    return output.getvalue()


def _cashfree_payment_reviews(client: Any, table: str, query: dict[str, str]) -> dict[str, Any]:
    records = _records(client, table)
    events = {_text(item, "eventId"): item for item in records if _text(item, "entityType") == "EVENT"}
    organizations = {_text(item, "organizationId"): item for item in records if _text(item, "entityType") == "ORGANIZATION"}
    include_resolved = query.get("include_resolved", "false").lower() == "true"
    reviews = []
    search = query.get("search", "").strip().lower()
    for order in records:
        if _text(order, "entityType") != "ORDER":
            continue
        resolution_action = _optional_text(order, "paymentReviewResolution")
        payment_status = _optional_text(order, "paymentStatus") or "pending"
        if payment_status != "needs_review" and not (include_resolved and resolution_action):
            continue
        event = events.get(_optional_text(order, "eventId") or "", {})
        organization = organizations.get(_optional_text(order, "orgId") or "", {})
        event_name = _optional_text(event, "name") or _optional_text(order, "eventName") or "Event"
        organization_name = _optional_text(organization, "name") or "Organization"
        provider_order_id = _optional_text(order, "providerOrderId") or _optional_text(order, "paymentId") or _text(order, "orderId")
        if search and search not in f"{event_name} {organization_name} {provider_order_id} {_text(order, 'orderId')}".lower():
            continue
        created = _number(order, "createdAtEpoch", 0)
        resolution = None
        if resolution_action:
            refund = next((row for row in records if _text(row, "entityType") == "REFUND" and _optional_text(row, "orderId") == _text(order, "orderId") and _optional_text(row, "refundId") == _optional_text(order, "paymentReviewRefundId")), None)
            resolution = {
                "action": resolution_action,
                "reason": _optional_text(order, "paymentReviewReason") or "",
                "initiatedBy": _optional_text(order, "paymentReviewResolvedBy") or "admin",
                "providerRefundId": _optional_text(refund or {}, "providerRefundId"),
                "providerStatus": _optional_text(refund or {}, "providerRefundStatus") or _optional_text(refund or {}, "status"),
            }
        display_status = (
            "REFUNDED"
            if resolution_action == "REFUND" and _optional_text(order, "refundStatus") == "confirmed"
            else "refund_in_progress"
            if resolution_action == "REFUND"
            else "successful"
            if resolution_action == "FULFILL"
            else "needs_review"
        )
        reviews.append({
            "kind": "event",
            "id": _text(order, "orderId"),
            "orderId": _text(order, "orderId"),
            "providerOrderId": provider_order_id,
            "environment": _optional_text(order, "paymentProviderEnvironment") or "unknown",
            "eventName": event_name,
            "organizerName": organization_name,
            "amountPaise": _number(order, "participantPayablePaise", 0),
            "status": display_status,
            "resolution": resolution,
            "history": [
                {"id": f"review-{_text(order, 'orderId')}", "action": "PAYMENT_CAPTURE_REVIEW", "actor": "payment-consumer", "createdAt": _iso(created), "details": {"paymentStatus": payment_status, "providerOrderId": provider_order_id}},
                *([{"id": f"resolution-{_text(order, 'orderId')}", "action": f"PAYMENT_REVIEW_{resolution_action}", "actor": _optional_text(order, "paymentReviewResolvedBy") or "admin", "createdAt": _iso(_number(order, "paymentReviewResolvedAtEpoch", 0)), "details": {"reason": _optional_text(order, "paymentReviewReason") or ""}}] if resolution_action else []),
            ],
        })
    reviews.sort(key=lambda item: item["history"][0]["createdAt"] or "", reverse=True)
    page = max(1, _int_query(query, "page", 1))
    page_size = min(100, max(1, _int_query(query, "page_size", 20)))
    start = (page - 1) * page_size
    return {"items": reviews[start:start + page_size], "total": len(reviews), "page": page, "pageSize": page_size}


def _cashfree_payment_review_action(
    client: Any,
    table: str,
    order_id: str,
    action: str,
    actor: str,
    body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    order = next((row for row in _records(client, table) if _text(row, "entityType") == "ORDER" and _optional_text(row, "orderId") == order_id), None)
    if not order:
        raise ValueError("payment review is not available")
    if action == "reconcile":
        rows = _cashfree_payment_reviews(client, table, {"include_resolved": "true", "search": order_id, "page": "1", "page_size": "1"})["items"]
        return rows[0] if rows else {"id": order_id, "status": "needs_review", "resolution": None}
    if action != "resolve":
        raise ValueError("payment review action is invalid")
    resolution = (body or {}).get("action")
    reason = (body or {}).get("reason")
    if resolution not in {"FULFILL", "REFUND"}:
        raise ValueError("action must be FULFILL or REFUND")
    if not isinstance(reason, str) or not 5 <= len(reason.strip()) <= 1000:
        raise ValueError("reason must contain 5 to 1000 characters")
    if _optional_text(order, "paymentReviewResolution"):
        raise ValueError("payment review has already been resolved")
    if _optional_text(order, "paymentStatus") != "needs_review":
        raise ValueError("payment review is no longer pending")
    message = _payment_review_capture_message(order, order_id)
    now = int(time.time())
    if resolution == "FULFILL":
        from backend.integration.payment_event_consumer import _apply_capture

        _apply_capture(client, table, message, order)
        client.update_item(
            TableName=table,
            Key=_typed_key(order_meta_key(_text(order, "orgId"), order_id)),
            UpdateExpression="SET paymentReviewResolution = :resolution, paymentReviewReason = :reason, paymentReviewResolvedBy = :actor, paymentReviewResolvedAtEpoch = :now",
            ConditionExpression="#status = :confirmed AND #paymentStatus = :captured",
            ExpressionAttributeNames={"#status": "status", "#paymentStatus": "paymentStatus"},
            ExpressionAttributeValues={":resolution": {"S": "FULFILL"}, ":reason": {"S": reason.strip()}, ":actor": {"S": actor}, ":now": {"N": str(now)}, ":confirmed": {"S": "confirmed"}, ":captured": {"S": "captured"}},
        )
    else:
        _admin_payment_review_refund(client, table, order, actor, reason.strip(), now)
    rows = _cashfree_payment_reviews(client, table, {"include_resolved": "true", "search": order_id, "page": "1", "page_size": "1"})["items"]
    return rows[0] if rows else {"id": order_id, "status": "successful" if resolution == "FULFILL" else "refund_in_progress", "resolution": {"action": resolution, "reason": reason.strip(), "initiatedBy": actor, "providerRefundId": None, "providerStatus": "pending" if resolution == "REFUND" else None}}


def _payment_review_capture_message(order: dict[str, Any], order_id: str) -> dict[str, Any]:
    payment_id = _optional_text(order, "paymentId")
    if not payment_id:
        raise ValueError("payment review is missing its payment ID")
    return {
        "event_type": "PaymentCaptured",
        "event_id": f"admin-review-{order_id}",
        "payment_id": payment_id,
        "product_order_id": order_id,
        "tenant_id": _text(order, "orgId"),
        "amount_paise": _number(order, "participantPayablePaise", 0),
        "currency": _optional_text(order, "currency") or "INR",
        "provider_order_id": _optional_text(order, "providerOrderId") or payment_id,
        "provider_payment_id": _optional_text(order, "providerPaymentId") or payment_id,
    }


def _admin_payment_review_refund(client: Any, table: str, order: dict[str, Any], actor: str, reason: str, now: int) -> None:
    from backend.persistence.cancellation_transaction import CancellationTransactionInput, build_cancellation_transaction

    org_id = _text(order, "orgId")
    event_id = _text(order, "eventId")
    registration_id = _text(order, "registrationId")
    ticket_id = _text(order, "ticketId")
    registration = _get(client, table, registration_meta_key(org_id, registration_id))
    event = _get(client, table, event_meta_key(org_id, event_id))
    participant = _get(client, table, registration_meta_key(org_id, registration_id) | {"SK": "PERSON#PRIMARY"})
    event_inventory = _get(client, table, event_inventory_key(org_id, event_id))
    ticket_inventory = _get(client, table, ticket_inventory_key(org_id, event_id, ticket_id))
    ticket = _get(client, table, ticket_meta_key(org_id, event_id, ticket_id))
    if not all((registration, event, participant, event_inventory, ticket_inventory, ticket)):
        raise ValueError("payment review booking records are incomplete")
    if _optional_text(registration, "status") != "pending_payment" or _optional_text(order, "status") != "payment_review":
        raise ValueError("payment review booking is no longer refundable in this state")
    amount_paise = _number(order, "participantPayablePaise", 0)
    payment_id = _optional_text(order, "paymentId")
    if amount_paise <= 0 or not payment_id:
        raise ValueError("payment review does not contain a refundable Cashfree payment")
    refund_id = f"review-refund-{order_id_safe(order)}"
    digest = hashlib.sha256(json.dumps([event_id, registration_id, refund_id, amount_paise, reason], separators=(",", ":")).encode("utf-8")).hexdigest()
    transaction = build_cancellation_transaction(CancellationTransactionInput(
        org_id=org_id,
        event_id=event_id,
        event_name=_optional_text(order, "eventName") or _optional_text(event, "name") or event_id,
        ticket_id=ticket_id,
        registration_id=registration_id,
        order_id=_text(order, "orderId"),
        command_id=uuid.uuid4().hex,
        outbox_id=uuid.uuid4().hex,
        notification_outbox_id=uuid.uuid4().hex,
        # The cancellation transaction uses caller_id for the participant
        # notification recipient as well as the cancellation actor. The
        # organizer/admin bypass is explicit, so preserve the participant
        # delivery target and record the actual admin separately below.
        caller_id=_optional_text(registration, "participantId") or actor,
        idempotency_key=f"admin-payment-review-{order_id_safe(order)}",
        payload_digest=digest,
        reason=reason,
        event_version=_number(event, "version", 0),
        registration_version=_number(registration, "version", 0),
        order_version=_number(order, "version", 0),
        event_inventory_version=_number(event_inventory, "version", 0),
        ticket_inventory_version=_number(ticket_inventory, "version", 0),
        registration_status="pending_payment",
        order_status="payment_review",
        payment_status="needs_review",
        participant_count=_number(registration, "participantCount", 1),
        refund_amount_paise=amount_paise,
        refund_status="requested",
        refund_id=refund_id,
        refund_idempotency_key=refund_id,
        refund_payload_digest=digest,
        payment_id=payment_id,
        participant_name=_optional_text(participant, "fullName") or "Participant",
        participant_email=_optional_text(participant, "email") or "",
        participant_phone=_optional_text(participant, "phone"),
        currency=_optional_text(order, "currency") or "INR",
        now_epoch=now,
        actor_is_organizer=True,
    ))
    for action in transaction.transact_items:
        operation = next((action.get(name) for name in ("Put", "Update", "Delete", "ConditionCheck") if isinstance(action.get(name), dict)), None)
        if isinstance(operation, dict) and operation.get("TableName") == "__CORE_TABLE_NAME__":
            operation["TableName"] = table
    client.transact_write_items(TransactItems=list(transaction.transact_items))
    client.update_item(
        TableName=table,
        Key=_typed_key(order_meta_key(org_id, _text(order, "orderId"))),
        UpdateExpression="SET paymentReviewResolution = :resolution, paymentReviewReason = :reason, paymentReviewResolvedBy = :actor, paymentReviewResolvedAtEpoch = :now, paymentReviewRefundId = :refund",
        ConditionExpression="#status = :cancelled AND #paymentStatus = :captured",
        ExpressionAttributeNames={"#status": "status", "#paymentStatus": "paymentStatus"},
        ExpressionAttributeValues={":resolution": {"S": "REFUND"}, ":reason": {"S": reason}, ":actor": {"S": actor}, ":now": {"N": str(now)}, ":refund": {"S": refund_id}, ":cancelled": {"S": "cancelled"}, ":captured": {"S": "captured"}},
    )


def order_id_safe(order: dict[str, Any]) -> str:
    value = _optional_text(order, "orderId")
    if not value or not re.fullmatch(r"[A-Za-z0-9._:-]{1,160}", value):
        raise ValueError("payment review order ID is invalid")
    return value


def _records(client: Any, table: str, limit: int = 5000) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    start_key = None
    while len(items) < limit:
        kwargs: dict[str, Any] = {"TableName": table, "Limit": min(1000, limit - len(items))}
        if start_key:
            kwargs["ExclusiveStartKey"] = start_key
        response = client.scan(**kwargs)
        page = response.get("Items") if isinstance(response, dict) else []
        items.extend(item for item in page if isinstance(item, dict))
        start_key = response.get("LastEvaluatedKey") if isinstance(response, dict) else None
        if not isinstance(start_key, dict) or not start_key:
            break
    return items[:limit]


def _event_delete_keys(
    records: list[dict[str, Any]], event_id: str, organization_id: str
) -> list[dict[str, str]]:
    """Select only records owned by one archived event for permanent deletion.

    The V2 table contains event records, registration/order aggregates, unique
    sentinels, waitlist records, and operational job intents in one table. This
    helper deliberately uses server-owned event/tenant fields and known key
    families instead of deleting every item whose text happens to mention the
    event ID.
    """

    event_pk = f"ORG#{organization_id}#EVENT#{event_id}"
    registration_prefix = f"ORG#{organization_id}#REG#"
    registration_ids: set[str] = set()
    order_ids: set[str] = set()
    ticket_ids: set[str] = set()
    for item in records:
        if _optional_text(item, "eventId") != event_id:
            continue
        entity_type = _optional_text(item, "entityType") or ""
        if entity_type in {"REGISTRATION", "REGISTRATION_LOOKUP", "PARTICIPANT_SNAPSHOT"}:
            registration_id = _optional_text(item, "registrationId")
            if registration_id:
                registration_ids.add(registration_id)
        if entity_type in {"ORDER", "MANUAL_REFUND_ORDER", "REFUND"}:
            order_id = _optional_text(item, "orderId")
            if order_id:
                order_ids.add(order_id)
        if entity_type in {"TICKET", "TICKET_INVENTORY", "ISSUED_TICKET", "TICKET_LOOKUP"}:
            ticket_id = _optional_text(item, "ticketId")
            if ticket_id:
                ticket_ids.add(ticket_id)

    keys: set[tuple[str, str]] = set()
    shared_order_partitions: set[str] = set()
    for item in records:
        pk = _optional_text(item, "PK")
        item_order_id = _optional_text(item, "orderId")
        item_event_id = _optional_text(item, "eventId")
        if pk and item_order_id and pk.startswith(f"ORG#{organization_id}#ORDER#") and item_event_id and item_event_id != event_id:
            shared_order_partitions.add(pk)
    for item in records:
        pk = _optional_text(item, "PK")
        sk = _optional_text(item, "SK")
        if not pk or not sk:
            continue
        entity_type = _optional_text(item, "entityType") or ""
        item_event_id = _optional_text(item, "eventId")
        item_registration_id = _optional_text(item, "registrationId")
        item_order_id = _optional_text(item, "orderId")
        item_ticket_id = _optional_text(item, "ticketId")
        registration_partition_id = (
            pk[len(registration_prefix):]
            if pk.startswith(registration_prefix)
            else None
        )
        registration_owned = registration_partition_id in registration_ids
        event_owned = item_event_id == event_id and pk not in shared_order_partitions
        key_owned = (
            pk == event_pk
            or pk in {f"UNIQUE#EVENT#{event_id}", f"PUBLIC#EVENT#{event_id}"}
            or pk.startswith(f"WAITLIST#EVENT#{event_id}")
            or pk.startswith(f"WAITLIST#ENTRY#") and event_owned
            or pk.startswith(f"WAITLIST#EMAIL#{event_id}#")
            or pk.startswith(f"WAITLIST#OFFER#") and event_owned
            or registration_owned
            or pk.startswith(f"UNIQUE#REGISTRATION#") and item_registration_id in registration_ids
            or pk.startswith("UNIQUE#REGISTRATION_REFERENCE#") and item_registration_id in registration_ids and _optional_text(item, "orgId") == organization_id
            or pk.startswith(f"ORG#{organization_id}#EVENT#{event_id}#")
            or pk.startswith("UNIQUE#TICKET#") and item_ticket_id in ticket_ids
            or pk.startswith("ADMIN#SETTLEMENT#") and event_owned
            or pk.startswith("ADMIN#SETTLEMENT_ADJUSTMENT#") and event_owned
        )
        if event_owned or key_owned:
            # Keep account-wide identity, security, and admin settings records;
            # all other event-owned records are safe to remove after the
            # archived-state guard in the handler.
            if entity_type not in {"USER", "USER_PROFILE", "ORGANIZATION", "ORGANIZATION_MEMBER", "SECURITY_EVENT", "REQUEST_LOG", "EVENT_DELETION"}:
                keys.add((pk, sk))
    return [{"PK": pk, "SK": sk} for pk, sk in sorted(keys)]


def _event_financial_blocker(records: list[dict[str, Any]], event_id: str) -> str | None:
    """Block deletion before touching any provider or accounting evidence."""
    for item in records:
        if _optional_text(item, "eventId") != event_id:
            continue
        entity_type = _optional_text(item, "entityType") or ""
        if entity_type == "ORDER" and _optional_text(item, "paymentStatus") != "free":
            return "payment_evidence"
        if entity_type in {"REFUND", "MANUAL_REFUND_ORDER", "PAYMENT", "PAYMENT_EVENT_RECEIPT", "PAYMENT_INTENT", "ADMIN_SETTLEMENT", "ADMIN_SETTLEMENT_ADJUSTMENT"}:
            return "refund_or_settlement_evidence"
        if entity_type == "JOB_INTENT":
            job_type = _optional_text(item, "jobType") or ""
            if job_type in {
                "CREATE_PAYMENT_SESSION",
                "RECONCILE_PAYMENT",
                "RECONCILE_PAYMENT_STATUS",
                "PROCESS_REFUND",
                "REQUEST_REFUND",
                "RECORD_MANUAL_REFUND",
            }:
                return "provider_work"
    return None


def _claim_event_deletion(
    client: Any,
    table: str,
    event_id: str,
    organization_id: str,
    event_name: str,
    existing: dict[str, Any] | None,
) -> None:
    """Claim a deletion with a marker that survives event-record removal."""

    now = int(time.time())
    marker_key = event_deletion_state_key(event_id)
    if existing is None:
        item = {
            **_typed_key(marker_key),
            "entityType": {"S": "EVENT_DELETION"},
            "eventId": {"S": event_id},
            "eventName": {"S": event_name},
            "organizationId": {"S": organization_id},
            "status": {"S": "in_progress"},
            "phase": {"S": "preflight"},
            "updatedAtEpoch": {"N": str(now)},
        }
        try:
            client.put_item(
                TableName=table,
                Item=item,
                ConditionExpression="attribute_not_exists(PK)",
            )
            return
        except Exception as error:
            if not _is_conditional_failure(error):
                raise
        existing = _get(client, table, marker_key)

    status = _optional_text(existing or {}, "status")
    if status == "completed":
        raise EventDeletionCompleted("the event has already been permanently deleted")
    if status == "in_progress":
        updated_at = _number(existing or {}, "updatedAtEpoch", 0)
        if updated_at > now - 300:
            raise EventDeletionInProgress("event deletion is already in progress; retry after it finishes")
        condition = "#status = :in_progress AND #updated = :updated"
        values = {
            ":in_progress": {"S": "in_progress"},
            ":updated": {"N": str(updated_at)},
        }
    elif status == "failed":
        condition = "#status = :failed"
        values = {":failed": {"S": "failed"}}
    else:
        raise ValueError("event deletion state is invalid")
    client.update_item(
        TableName=table,
        Key=_typed_key(marker_key),
        UpdateExpression="SET #status = :new_status, #phase = :phase, eventName = :event_name, organizationId = :organization_id, updatedAtEpoch = :now REMOVE failureCode",
        ConditionExpression=condition,
        ExpressionAttributeNames={"#status": "status", "#phase": "phase", "#updated": "updatedAtEpoch"},
        ExpressionAttributeValues={
            **values,
            ":new_status": {"S": "in_progress"},
            ":phase": {"S": "preflight"},
            ":event_name": {"S": event_name},
            ":organization_id": {"S": organization_id},
            ":now": {"N": str(now)},
        },
    )


def _mark_event_deletion_state(
    client: Any,
    table: str,
    event_id: str,
    organization_id: str,
    event_name: str,
    status: str,
    *,
    phase: str,
    reason: str | None = None,
    deleted_records: int | None = None,
    deleted_event_media_objects: int | None = None,
    deleted_ticket_objects: int | None = None,
) -> None:
    values: dict[str, dict[str, Any]] = {
        ":status": {"S": status},
        ":phase": {"S": phase},
        ":event_name": {"S": event_name},
        ":organization_id": {"S": organization_id},
        ":now": {"N": str(int(time.time()))},
    }
    assignments = [
        "#status = :status",
        "#phase = :phase",
        "eventName = :event_name",
        "organizationId = :organization_id",
        "updatedAtEpoch = :now",
    ]
    names = {"#status": "status", "#phase": "phase"}
    if reason:
        values[":reason"] = {"S": reason[:160]}
        assignments.append("failureCode = :reason")
    if deleted_records is not None:
        values[":deleted_records"] = {"N": str(deleted_records)}
        assignments.append("deletedRecords = :deleted_records")
    if deleted_event_media_objects is not None:
        values[":deleted_event_media"] = {"N": str(deleted_event_media_objects)}
        assignments.append("deletedEventMediaObjects = :deleted_event_media")
    if deleted_ticket_objects is not None:
        values[":deleted_ticket_objects"] = {"N": str(deleted_ticket_objects)}
        assignments.append("deletedTicketObjects = :deleted_ticket_objects")
    client.update_item(
        TableName=table,
        Key=_typed_key(event_deletion_state_key(event_id)),
        UpdateExpression="SET " + ", ".join(assignments),
        ExpressionAttributeNames=names,
        ExpressionAttributeValues=values,
        ConditionExpression="attribute_exists(PK)",
    )


def _cancel_event_jobs(client: Any, table: str, records: list[dict[str, Any]], event_id: str) -> None:
    """Cancel queued Core notification work before deleting its intent rows."""
    notification_queue = None
    for item in records:
        if _optional_text(item, "eventId") != event_id or _optional_text(item, "entityType") != "JOB_INTENT":
            continue
        job_type = _optional_text(item, "jobType") or ""
        if job_type in {"CREATE_PAYMENT_SESSION", "RECONCILE_PAYMENT", "PROCESS_REFUND"}:
            continue
        status = _optional_text(item, "status") or ""
        if status not in {"pending", "retry", "claimed", "queued", "dispatched"}:
            continue
        pk = _optional_text(item, "PK")
        sk = _optional_text(item, "SK")
        if not pk or not sk:
            continue
        try:
            if job_type == "SEND_NOTIFICATION":
                if notification_queue is None:
                    import boto3

                    notification_queue = boto3.client("sqs")
                _send_notification_cancellation(notification_queue, item, event_id)
            client.update_item(
                TableName=table,
                Key=_typed_key({"PK": pk, "SK": sk}),
                UpdateExpression="SET #status = :cancelled, cancellationReason = :reason, updatedAtEpoch = :now",
                ExpressionAttributeNames={"#status": "status"},
                ConditionExpression="#status IN (:pending, :retry, :claimed, :queued, :dispatched)",
                ExpressionAttributeValues={":cancelled": {"S": "cancelled"}, ":reason": {"S": "event_deletion"}, ":now": {"N": str(int(time.time()))}, ":pending": {"S": "pending"}, ":retry": {"S": "retry"}, ":claimed": {"S": "claimed"}, ":queued": {"S": "queued"}, ":dispatched": {"S": "dispatched"}},
            )
        except Exception as error:
            if not _is_conditional_failure(error):
                raise


def _send_notification_cancellation(queue: Any, item: dict[str, Any], event_id: str) -> None:
    """Leave a provider-side cancellation tombstone for queued dispatches."""

    channel = _optional_text(item, "notificationChannel")
    dedupe_key = _optional_text(item, "notificationDedupeKey")
    outbox_id = _optional_text(item, "outboxId")
    org_id = _optional_text(item, "orgId")
    if not channel or not dedupe_key or not outbox_id or not org_id:
        raise RuntimeError("notification intent is missing cancellation identity")
    job_id = "notif-" + hashlib.sha256(
        f"sportpass|{org_id}|{channel}|{dedupe_key}".encode("utf-8")
    ).hexdigest()
    reason = "event_deletion"
    payload_digest = hashlib.sha256(
        json.dumps({"job_id": job_id, "reason": reason}, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    now = int(time.time())
    envelope = {
        "schema_version": 1,
        "command_id": f"sportpass-notification-cancel-{outbox_id}",
        "product_id": "sportpass",
        "tenant_id": org_id,
        "correlation_id": _optional_text(item, "orderId") or event_id,
        "causation_id": outbox_id,
        "occurred_at_epoch": now,
        "idempotency_key": f"notification-cancel-{outbox_id}",
        "payload_digest": payload_digest,
    }
    queue.send_message(
        QueueUrl=_required_environment("NOTIFICATION_COMMAND_QUEUE_URL"),
        MessageBody=json.dumps(
            {
                "command_type": "CancelNotification",
                "envelope": envelope,
                "command": {"job_id": job_id, "reason": reason},
            },
            separators=(",", ":"),
        ),
    )


def _delete_versioned_s3_prefix(client: Any, bucket: str, prefix: str) -> int:
    """Delete every object version and delete marker under one event prefix."""
    deleted = 0
    paginator = client.get_paginator("list_object_versions")
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        objects = [
            {"Key": version["Key"], "VersionId": version["VersionId"]}
            for version in [*(page.get("Versions") or []), *(page.get("DeleteMarkers") or [])]
            if isinstance(version, dict) and isinstance(version.get("Key"), str) and isinstance(version.get("VersionId"), str)
        ]
        for start in range(0, len(objects), 1000):
            batch = objects[start:start + 1000]
            if not batch:
                continue
            response = client.delete_objects(Bucket=bucket, Delete={"Objects": batch, "Quiet": True})
            if isinstance(response, dict) and response.get("Errors"):
                raise RuntimeError("S3 returned partial event-media deletion errors")
            deleted += len(batch)
    return deleted


def _batch_delete(client: Any, table: str, keys: list[dict[str, str]]) -> None:
    """Delete a bounded set of DynamoDB records and retry unprocessed writes."""

    for start in range(0, len(keys), 25):
        pending = [
            {"DeleteRequest": {"Key": _typed_key(key)}}
            for key in keys[start:start + 25]
        ]
        attempts = 0
        while pending and attempts < 5:
            response = client.batch_write_item(RequestItems={table: pending})
            pending = response.get("UnprocessedItems", {}).get(table, []) if isinstance(response, dict) else []
            attempts += 1
        if pending:
            raise RuntimeError("DynamoDB did not finish deleting archived event records")


def _route(event: dict[str, Any]) -> str:
    route = event.get("routeKey")
    if isinstance(route, str) and route not in {"ANY /admin/{proxy+}", "GET /admin/{proxy+}"}:
        if route == "GET /admin/transactions/{kind}/{id}":
            return "GET /admin/transactions/detail"
        return route
    request_context = event.get("requestContext")
    http = request_context.get("http") if isinstance(request_context, dict) else None
    method = http.get("method") if isinstance(http, dict) else event.get("httpMethod")
    path = http.get("path") if isinstance(http, dict) else event.get("path")
    if method == "GET" and isinstance(path, str):
        if path == "/admin/dashboard": return "GET /admin/dashboard"
        if path == "/admin/organizers/overview": return "GET /admin/organizers/overview"
        if path.startswith("/admin/organizations/") and path.endswith("/events"): return "GET /admin/organizations/{organizationId}/events"
        if path == "/admin/events": return "GET /admin/events"
        if path == "/admin/transactions/options": return "GET /admin/transactions/options"
        if path == "/admin/transactions": return "GET /admin/transactions"
        if path.startswith("/admin/transactions/"): return "GET /admin/transactions/detail"
        if path == "/admin/paid-verifications": return "GET /admin/paid-verifications"
        if path == "/admin/credits/topups": return "GET /admin/credits/topups"
        if method == "GET" and path.startswith("/admin/"):
            return f"GET {path}"
    if method == "POST" and isinstance(path, str) and path.startswith("/admin/events/") and path.endswith("/feature-override"):
        return "POST /admin/events/{eventId}/feature-override"
    if method == "POST" and isinstance(path, str) and path.startswith("/admin/notifications/") and path.endswith("/retry"):
        return "POST /admin/notifications/{outboxId}/retry"
    if method == "POST" and isinstance(path, str) and path.startswith("/admin/notifications/") and path.endswith("/reconcile"):
        return "POST /admin/notifications/{outboxId}/reconcile"
    if isinstance(method, str) and isinstance(path, str) and path.startswith("/admin/"):
        return f"{method} {path}"
    raise ValueError("request route is not supported")


def _json_body(event: dict[str, Any]) -> dict[str, Any]:
    raw = event.get("body")
    if not isinstance(raw, str) or not raw:
        raise ValueError("request body is required")
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as error:
        raise ValueError("request body must be valid JSON") from error
    if not isinstance(value, dict):
        raise ValueError("request body must be an object")
    return value


def _get(client: Any, table: str, key: dict[str, str]) -> dict[str, Any] | None:
    response = client.get_item(TableName=table, Key=_typed_key(key), ConsistentRead=True)
    item = response.get("Item") if isinstance(response, dict) else None
    return item if isinstance(item, dict) else None


def _is_conditional_failure(error: Exception) -> bool:
    response = getattr(error, "response", None)
    return isinstance(response, dict) and response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"


def _typed_key(key: dict[str, str]) -> dict[str, dict[str, str]]:
    return {name: {"S": value} for name, value in key.items()}


def _bounded(value: Any, name: str, minimum: int, maximum: int) -> str:
    if not isinstance(value, str) or not minimum <= len(value.strip()) <= maximum:
        raise ValueError(f"{name} is invalid")
    return value.strip()


def _optional_bounded(value: Any, name: str, minimum: int, maximum: int) -> str | None:
    if value is None or value == "": return None
    return _bounded(value, name, minimum, maximum)


def _bounded_integer(value: Any, name: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValueError(f"{name} is invalid")
    return value


def _ddb_value(value: Any) -> dict[str, Any]:
    if isinstance(value, bool):
        return {"BOOL": value}
    if isinstance(value, int):
        return {"N": str(value)}
    return {"S": str(value)}


def _actor(event: dict[str, Any]) -> str:
    request_context = event.get("requestContext")
    authorizer = request_context.get("authorizer") if isinstance(request_context, dict) else None
    jwt = authorizer.get("jwt") if isinstance(authorizer, dict) else None
    claims = jwt.get("claims") if isinstance(jwt, dict) else None
    subject = claims.get("sub") if isinstance(claims, dict) else None
    return subject if isinstance(subject, str) and subject else "admin"


def _update_organization_compatibility(client: Any, table: str, organization_id: str, updates: dict[str, Any]) -> dict[str, Any]:
    profile = _get(client, table, organization_profile_key(organization_id))
    if not profile:
        raise ValueError("organization is not available")
    compatibility = _compatibility(profile)
    compatibility.update(updates)
    now = int(time.time())
    response = client.update_item(
        TableName=table,
        Key=_typed_key(organization_profile_key(organization_id)),
        UpdateExpression="SET compatibilityJson = :compatibility, updatedAtEpoch = :now",
        ExpressionAttributeValues={":compatibility": {"S": json.dumps(compatibility, separators=(",", ":"))}, ":now": {"N": str(now)}},
        ConditionExpression="attribute_exists(PK)",
        ReturnValues="ALL_NEW",
    )
    updated = response.get("Attributes") if isinstance(response, dict) else None
    return updated if isinstance(updated, dict) else profile


def _application_approval_update_action(organization_id: str, profile: dict[str, Any], table: str, compatibility: dict[str, Any]) -> dict[str, Any]:
    """Conditionally transition the application within membership transaction."""
    current = _compatibility(profile)
    current_status = current.get("applicationStatus", "pending")
    return {
        "Update": {
            "TableName": table,
            "Key": _typed_key(organization_profile_key(organization_id)),
            "UpdateExpression": "SET compatibilityJson = :compatibility, #status = :active, updatedAtEpoch = :now",
            "ConditionExpression": "#status = :pending AND compatibilityJson = :expected",
            "ExpressionAttributeNames": {"#status": "status"},
            "ExpressionAttributeValues": {
                ":compatibility": {"S": json.dumps(compatibility, separators=(",", ":"))},
                ":active": {"S": "active"},
                ":pending": {"S": _optional_text(profile, "status") or "pending"},
                ":expected": {"S": json.dumps(current, separators=(",", ":"))},
                ":now": {"N": str(int(time.time()))},
            },
        }
    }


def _application_is_approved(profile: dict[str, Any]) -> bool:
    return _optional_text(profile, "status") == "active" and _compatibility(profile).get("applicationStatus") == "approved"


def _application_decision_update_action(organization_id: str, profile: dict[str, Any], table: str, compatibility: dict[str, Any]) -> dict[str, Any]:
    """Conditionally transition a non-approval application decision."""

    current = _compatibility(profile)
    return {
        "Update": {
            "TableName": table,
            "Key": _typed_key(organization_profile_key(organization_id)),
            "UpdateExpression": "SET compatibilityJson = :compatibility, updatedAtEpoch = :now",
            "ConditionExpression": "#status = :pending AND compatibilityJson = :expected",
            "ExpressionAttributeNames": {"#status": "status"},
            "ExpressionAttributeValues": {
                ":compatibility": {"S": json.dumps(compatibility, separators=(",", ":"))},
                ":pending": {"S": _optional_text(profile, "status") or "pending"},
                ":expected": {"S": json.dumps(current, separators=(",", ":"))},
                ":now": {"N": str(int(time.time()))},
            },
        }
    }


def _application_notification_action(
    *,
    application_id: str,
    profile: dict[str, Any],
    status: str,
    reason: str | None,
    dedupe_key: str,
    table: str,
    now: int,
) -> dict[str, Any]:
    email = _optional_text(profile, "email") or ""
    compatibility = _compatibility(profile)
    recipient_ref = compatibility.get("applicationUserId") or application_id
    if not isinstance(recipient_ref, str) or not recipient_ref:
        recipient_ref = application_id
    template_id = {
        "approved": "organizer.application.approved",
        "rejected": "organizer.application.rejected",
        "changes_requested": "organizer.application.changes_requested",
    }[status]
    intent = build_application_notification_intent(
        application_id=application_id,
        recipient_ref=recipient_ref,
        email=email,
        template_id=template_id,
        variables={
            "applicant_name": _optional_text(profile, "responsiblePerson") or _optional_text(profile, "name") or "Organizer",
            "organization_name": _optional_text(profile, "name") or "Organization",
            "application_id": application_id,
            "reason": reason or "",
            "status_url": "https://sportpassindia.com/signup?type=organizer&status=1",
        },
        dedupe_key=dedupe_key,
        now_epoch=now,
    )
    intent["Put"]["TableName"] = table
    return intent


def _paid_verification_notification_action(
    *,
    organization_id: str,
    profile: dict[str, Any],
    recipient_ref: str,
    status: str,
    details: str,
    dedupe_key: str,
    table: str,
    now: int,
) -> dict[str, Any]:
    template_id = {
        "VERIFIED": "organizer.paid_verification.verified",
        "REJECTED": "organizer.paid_verification.rejected",
    }[status]
    intent = build_paid_verification_notification_intent(
        organization_id=organization_id,
        recipient_ref=recipient_ref,
        email=_optional_text(profile, "email") or "",
        template_id=template_id,
        variables={
            "applicant_name": _optional_text(profile, "responsiblePerson") or _optional_text(profile, "name") or "Organizer",
            "organization_name": _optional_text(profile, "name") or "Organization",
            "details": details,
            "setup_url": organizer_setup_url(),
        },
        dedupe_key=dedupe_key,
        now_epoch=now,
    )
    intent["Put"]["TableName"] = table
    return intent


def _paid_verification_review_update_action(
    organization_id: str,
    profile: dict[str, Any],
    table: str,
    updates: dict[str, Any],
) -> dict[str, Any]:
    names: dict[str, str] = {"#paidStatus": "paidVerificationStatus"}
    values: dict[str, dict[str, Any]] = {}
    assignments = []
    for index, (name, value) in enumerate(updates.items()):
        alias = f"#p{index}"
        token = f":p{index}"
        names[alias] = name
        values[token] = _ddb_value(value)
        assignments.append(f"{alias} = {token}")
    current_status = _optional_text(profile, "paidVerificationStatus")
    if current_status:
        condition = "attribute_exists(PK) AND #paidStatus = :expectedPaidStatus"
        values[":expectedPaidStatus"] = {"S": current_status}
    else:
        condition = "attribute_exists(PK) AND attribute_not_exists(#paidStatus)"
    return {
        "Update": {
            "TableName": table,
            "Key": _typed_key(organization_profile_key(organization_id)),
            "UpdateExpression": "SET " + ", ".join(assignments),
            "ConditionExpression": condition,
            "ExpressionAttributeNames": names,
            "ExpressionAttributeValues": values,
        }
    }


def _update_paid_verification_admin(client: Any, table: str, organization_id: str, updates: dict[str, Any]) -> dict[str, Any]:
    profile = _get(client, table, organization_profile_key(organization_id))
    if not profile:
        raise ValueError("organization is not available")
    names: dict[str, str] = {}
    values: dict[str, dict[str, Any]] = {}
    assignments = []
    for index, (name, value) in enumerate(updates.items()):
        alias = f"#p{index}"; token = f":p{index}"; names[alias] = name; values[token] = _ddb_value(value); assignments.append(f"{alias} = {token}")
    response = client.update_item(TableName=table, Key=_typed_key(organization_profile_key(organization_id)), UpdateExpression="SET " + ", ".join(assignments), ExpressionAttributeNames=names, ExpressionAttributeValues=values, ConditionExpression="attribute_exists(PK)", ReturnValues="ALL_NEW")
    updated = response.get("Attributes") if isinstance(response, dict) else None
    return updated if isinstance(updated, dict) else _get(client, table, organization_profile_key(organization_id)) or profile


def _admin_organization_view(item: dict[str, Any]) -> dict[str, Any]:
    compatibility = _compatibility(item)
    pricing = compatibility.get("platformPricing") if isinstance(compatibility.get("platformPricing"), dict) else {"mode": "DEFAULT", "percentageBasisPoints": 400, "minimumFeePaise": 2000, "maximumFeePaise": 6000, "fixedFeePaise": None}
    settings = compatibility.get("feeSettings") if isinstance(compatibility.get("feeSettings"), dict) else {"feeType": "none", "feeValuePaise": 0, "feePercentageBasisPoints": 0, "currency": "INR", "collectionStatus": "not_collected"}
    return {
        "organizationId": _text(item, "organizationId"),
        "organizationName": _optional_text(item, "name") or "Organization",
        "id": _text(item, "organizationId"),
        "name": _optional_text(item, "name") or "Organization",
        "status": _optional_text(item, "status") or "active",
        "email": _optional_text(item, "email"),
        "phone": _optional_text(item, "phone"),
        "responsiblePerson": _optional_text(item, "responsiblePerson") or compatibility.get("responsiblePerson"),
        "paidVerificationStatus": _optional_text(item, "paidVerificationStatus") or "NOT_SUBMITTED",
        "platformPricing": pricing,
        "feeType": settings.get("feeType", "none"),
        "feeValuePaise": settings.get("feeValuePaise", 0),
        "feePercentageBasisPoints": settings.get("feePercentageBasisPoints", 0),
        "currency": settings.get("currency", "INR"),
        "collectionStatus": settings.get("collectionStatus", "not_collected"),
    }


def _application_view(item: dict[str, Any], cognito: Any | None = None) -> dict[str, Any]:
    compatibility = _compatibility(item)
    documents = _stored_documents(item)
    first_document = documents[0] if documents else {}
    email = _optional_text(item, "email") or ""
    return {
        "id": _text(item, "organizationId"),
        "organizationName": _optional_text(item, "name") or "Organization",
        "applicantName": _optional_text(item, "responsiblePerson") or _optional_text(item, "name") or "Organizer",
        "email": _optional_text(item, "email") or "",
        "emailVerified": _cognito_email_verified(cognito, email) if cognito is not None else False,
        "phone": _optional_text(item, "phone"),
        "message": compatibility.get("applicationMessage"),
        "status": compatibility.get("applicationStatus", "approved"),
        "paymentDetails": compatibility.get("paymentDetails") if isinstance(compatibility.get("paymentDetails"), dict) else {},
        "hasIdProof": bool(compatibility.get("hasIdProof", False)) or bool(documents),
        "rejectionReason": compatibility.get("applicationRejectionReason"),
        "createdAt": _iso(_number(item, "createdAtEpoch", 0)),
        "organizationType": _optional_text(item, "organizationType"),
        "address": compatibility.get("address"),
        "city": _optional_text(item, "city"),
        "state": _optional_text(item, "state"),
        "pincode": compatibility.get("pincode"),
        "eventHistory": compatibility.get("eventHistory"),
        "discoverySource": compatibility.get("discoverySource"),
        "paymentPreference": compatibility.get("paymentPreference"),
        "idProofType": compatibility.get("idProofType") or first_document.get("documentType"),
        "idProofFilename": compatibility.get("idProofFilename") or first_document.get("filename"),
        "idProofUrl": None,
        "privacyPolicyAccepted": bool(compatibility.get("privacyPolicyAccepted", False)),
    }


def _cognito_email_verified(cognito: Any, email: str) -> bool:
    if not email:
        return False
    try:
        result = cognito.admin_get_user(
            UserPoolId=_required_environment("COGNITO_USER_POOL_ID"),
            Username=email,
        )
    except Exception as error:
        if _aws_error_code(error) in {"UserNotFoundException", "ResourceNotFoundException"}:
            return False
        raise
    attributes = result.get("UserAttributes", []) if isinstance(result, dict) else []
    return (
        result.get("UserStatus") == "CONFIRMED"
        and any(
            isinstance(attribute, dict)
            and attribute.get("Name") == "email_verified"
            and str(attribute.get("Value", "")).lower() == "true"
            for attribute in attributes
        )
    )


def _stored_documents(item: dict[str, Any]) -> list[dict[str, Any]]:
    raw = item.get("verificationDocuments")
    value = raw.get("S") if isinstance(raw, dict) else None
    if not isinstance(value, str) or not value:
        return []
    try:
        documents = json.loads(value)
    except json.JSONDecodeError:
        return []
    return [document for document in documents if isinstance(document, dict)] if isinstance(documents, list) else []


def _query(event: dict[str, Any]) -> dict[str, str]:
    raw = event.get("queryStringParameters")
    return {str(key): str(value) for key, value in raw.items() if value is not None} if isinstance(raw, dict) else {}


def _path_value(event: dict[str, Any], name: str) -> str:
    parameters = event.get("pathParameters")
    value = parameters.get(name) if isinstance(parameters, dict) else None
    if isinstance(value, str) and 1 <= len(value) <= 160:
        return value
    request_context = event.get("requestContext")
    http = request_context.get("http") if isinstance(request_context, dict) else None
    path = http.get("path") if isinstance(http, dict) else event.get("path")
    anchors = {
        "organizationId": ("organizations", "organizers"),
        "eventId": ("events",),
        "applicationId": ("organizer-applications",),
        "refundId": ("refunds",),
        "settlementId": ("settlements",),
        "outboxId": ("notifications",),
    }
    candidates = anchors.get(name, ())
    if isinstance(path, str) and candidates:
        parts = [part for part in path.split("/") if part]
        candidate = None
        for anchor in candidates:
            try:
                index = parts.index(anchor)
                candidate = parts[index + 1]
                break
            except (ValueError, IndexError):
                continue
        if isinstance(candidate, str) and 1 <= len(candidate) <= 160 and not candidate.startswith("{"):
            return candidate
    raise ValueError("request path is invalid")


def _required_environment(name: str) -> str:
    value = os.environ.get(name)
    if not value: raise RuntimeError(f"missing required environment setting: {name}")
    return value


def _aws_error_code(error: Exception) -> str:
    response = getattr(error, "response", None)
    if isinstance(response, dict):
        details = response.get("Error")
        if isinstance(details, dict) and isinstance(details.get("Code"), str):
            return details["Code"]
    return type(error).__name__


def _aws_error_message(error: Exception) -> str:
    response = getattr(error, "response", None)
    if isinstance(response, dict):
        details = response.get("Error")
        if isinstance(details, dict) and isinstance(details.get("Message"), str):
            return details["Message"][:400]
    return ""


def _text(item: dict[str, Any], name: str) -> str:
    value = item.get(name)
    if not isinstance(value, dict) or not isinstance(value.get("S"), str) or not value["S"]: return ""
    return value["S"]


def _optional_text(item: dict[str, Any], name: str) -> str | None:
    value = item.get(name)
    return value.get("S") if isinstance(value, dict) and isinstance(value.get("S"), str) and value["S"] else None


def _number(item: dict[str, Any], name: str, default: int) -> int:
    value = item.get(name)
    try: return int(value["N"])
    except (KeyError, TypeError, ValueError): return default


def _bool(item: dict[str, Any], name: str, default: bool) -> bool:
    value = item.get(name)
    return value.get("BOOL", default) if isinstance(value, dict) and isinstance(value.get("BOOL"), bool) else default


def _iso(epoch: int) -> str | None:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat() if epoch else None


def _int_query(query: dict[str, str], name: str, default: int) -> int:
    try: return int(query.get(name, default))
    except (TypeError, ValueError): return default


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


def _response(status_code: int, body: dict[str, Any], request_id: str) -> dict[str, Any]:
    return {"statusCode": status_code, "headers": {"content-type": "application/json", "cache-control": "private, no-store", "x-content-type-options": "nosniff", "x-request-id": request_id}, "body": json.dumps(body, separators=(",", ":"))}


def _request_id(event: dict[str, Any], context: Any) -> str:
    request_context = event.get("requestContext")
    if isinstance(request_context, dict) and isinstance(request_context.get("requestId"), str): return request_context["requestId"]
    request_id = getattr(context, "aws_request_id", None)
    return request_id if isinstance(request_id, str) else uuid.uuid4().hex
