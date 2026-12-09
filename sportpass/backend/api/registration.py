"""Authenticated HTTP adapter for individual registration creation."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import time
import traceback
import uuid
from datetime import date
from typing import Any

from backend.domain.errors import DomainError, IdempotencyConflict, RegistrationUnavailable
from backend.api.auth import require_authenticated
from backend.persistence.registration_service import (
    BatchRegistrationEntry,
    ParticipantSnapshot,
    canonical_payload_digest,
    create_batch_registration,
    create_registration,
)
from backend.persistence.participant_registration_service import list_participant_registrations
from backend.persistence.keys import event_lookup_key, event_meta_key, order_meta_key, organization_profile_key, registration_lookup_key
from backend.persistence.cancellation_service import canonical_cancellation_digest, cancel_registration
from backend.persistence.registration_status_service import get_registration_status
from backend.persistence.waitlist_service import join_waitlist, resolve_offer
from backend.persistence.guest_registration_service import claim_guest_registration, get_guest_records, get_guest_status, guest_owner_id
from backend.persistence.payment_session_service import queue_payment_reconciliation, queue_payment_session_retry
from backend.secrets import ticket_signing_secret


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Create one account-owned registration and return its pending order."""

    request_id = _request_id(event, context)
    try:
        try:
            route = _route(event)
        except ValueError:
            # Preserve the API's authentication-first contract for malformed
            # requests that do not expose a routable public endpoint.
            require_authenticated(event)
            raise
        if route == "POST /waitlist":
            import boto3

            body = _json_body(event)
            allowed = {"event_id", "ticket_id", "name", "email"}
            if set(body) != allowed:
                raise ValueError("body must contain event_id, ticket_id, name, and email")
            result = join_waitlist(
                boto3.client("dynamodb"),
                table=_required_environment("CORE_TABLE_NAME"),
                event_id=_bounded_text(body.get("event_id"), "event_id", 1, 160),
                ticket_id=_bounded_text(body.get("ticket_id"), "ticket_id", 1, 160),
                name=_bounded_text(body.get("name"), "name", 2, 160),
                email=_bounded_text(body.get("email"), "email", 3, 320).lower(),
            )
            return _response(201, result, request_id)
        if route == "POST /waitlist/offer":
            import boto3

            body = _json_body(event)
            if set(body) != {"token"}:
                raise ValueError("body must contain only token")
            token = _bounded_text(body.get("token"), "token", 40, 200)
            return _response(200, resolve_offer(boto3.client("dynamodb"), table=_required_environment("CORE_TABLE_NAME"), token=token), request_id)

        if route == "POST /guest/events/{eventId}/registrations":
            import boto3

            body = _json_body(event)
            if "participants" not in body:
                raise ValueError("guest checkout requires an individual participant")
            if not isinstance(body.get("participants"), list) or len(body["participants"]) != 1:
                raise ValueError("guest checkout supports one participant")
            event_id = _path_value(event, "eventId")
            dynamodb = boto3.client("dynamodb")
            ticket_id, participant_snapshots, addons_subtotal_paise = _registration_group_payload(
                dynamodb,
                core_table_name=_required_environment("CORE_TABLE_NAME"),
                event_id=event_id,
                body=body,
            )
            idempotency_key = _header(event, "idempotency-key")
            result = create_registration(
                dynamodb,
                core_table_name=_required_environment("CORE_TABLE_NAME"),
                event_id=event_id,
                ticket_id=ticket_id,
                caller_id=guest_owner_id(idempotency_key),
                idempotency_key=idempotency_key,
                payload_digest=canonical_payload_digest(
                    event_id=event_id,
                    ticket_id=ticket_id,
                    participant=participant_snapshots[0],
                    participants=participant_snapshots,
                    addons_subtotal_paise=addons_subtotal_paise,
                ),
                participant=participant_snapshots[0],
                participants=participant_snapshots,
                addons_subtotal_paise=addons_subtotal_paise,
                owner_type="guest",
                guest_credential_secret=_required_environment("GUEST_CREDENTIAL_KEY").encode("utf-8"),
            )
            return _response(
                200 if result.reused_idempotent_result else 201,
                {
                    "registrationId": result.registration_id,
                    "registrationReference": result.registration_reference,
                    "orderId": result.order_id,
                    "status": result.status,
                    "paymentStatus": "free" if result.status == "confirmed" else "pending",
                    "participantPayablePaise": result.participant_payable_paise,
                    "currency": result.currency,
                    "confirmationToken": result.confirmation_token,
                    "claimCode": result.claim_code,
                },
                request_id,
            )

        if route == "POST /guest/events/{eventId}/registrations/batch":
            import boto3

            body = _json_body(event)
            event_id = _path_value(event, "eventId")
            client = boto3.client("dynamodb")
            entries, payload_digest = _batch_registration_payload(client, event_id=event_id, body=body)
            idempotency_key = _header(event, "idempotency-key")
            result = create_batch_registration(
                client,
                core_table_name=_required_environment("CORE_TABLE_NAME"),
                event_id=event_id,
                entries=entries,
                caller_id=guest_owner_id(idempotency_key),
                idempotency_key=idempotency_key,
                payload_digest=payload_digest,
                owner_type="guest",
                guest_credential_secret=_required_environment("GUEST_CREDENTIAL_KEY").encode("utf-8"),
            )
            return _response(200 if result.reused_idempotent_result else 201, _batch_registration_response(result), request_id)

        if route == "POST /guest/registrations/{registrationId}/status":
            import boto3

            body = _json_body(event)
            if set(body) != {"confirmationToken"}:
                raise ValueError("body must contain only confirmationToken")
            status = get_guest_status(
                boto3.client("dynamodb"),
                core_table_name=_required_environment("CORE_TABLE_NAME"),
                registration_id=_path_value(event, "registrationId"),
                confirmation_token=_bounded_text(body.get("confirmationToken"), "confirmationToken", 40, 200),
            )
            return _response(200, status, request_id)

        if route == "POST /guest/registrations/{registrationId}/resume":
            import boto3

            body = _json_body(event)
            if set(body) != {"confirmationToken"}:
                raise ValueError("body must contain only confirmationToken")
            client = boto3.client("dynamodb")
            table = _required_environment("CORE_TABLE_NAME")
            registration_id = _path_value(event, "registrationId")
            token = _bounded_text(body.get("confirmationToken"), "confirmationToken", 40, 200)
            lookup, _, _ = get_guest_records(
                client,
                core_table_name=table,
                registration_id=registration_id,
                confirmation_token=token,
            )
            guest_owner = _optional_text(lookup, "participantId")
            if guest_owner is None:
                raise RegistrationUnavailable("registration is not available")
            status = get_guest_status(
                client,
                core_table_name=table,
                registration_id=registration_id,
                confirmation_token=token,
            )
            if status.get("checkoutToken"):
                return _response(200, {**status, "retryState": "ready", "retryQueued": False}, request_id)
            retry = queue_payment_session_retry(
                client,
                core_table_name=table,
                registration_id=registration_id,
                owner_type="guest",
                owner_id=guest_owner,
            )
            if retry.get("retryState") == "terminal":
                raise RegistrationUnavailable("payment session cannot be resumed")
            status = get_guest_status(
                client, core_table_name=table, registration_id=registration_id, confirmation_token=token,
            )
            return _response(200, {**status, **retry}, request_id)

        if route == "POST /guest/registrations/{registrationId}/reconcile":
            import boto3

            body = _json_body(event)
            if set(body) != {"confirmationToken"}:
                raise ValueError("body must contain only confirmationToken")
            client = boto3.client("dynamodb")
            table = _required_environment("CORE_TABLE_NAME")
            registration_id = _path_value(event, "registrationId")
            token = _bounded_text(body.get("confirmationToken"), "confirmationToken", 40, 200)
            lookup, _, _ = get_guest_records(
                client,
                core_table_name=table,
                registration_id=registration_id,
                confirmation_token=token,
            )
            guest_owner = _optional_text(lookup, "participantId")
            if guest_owner is None:
                raise RegistrationUnavailable("registration is not available")
            reconcile = queue_payment_reconciliation(
                client,
                core_table_name=table,
                registration_id=registration_id,
                owner_type="guest",
                owner_id=guest_owner,
            )
            status = get_guest_status(
                client, core_table_name=table, registration_id=registration_id, confirmation_token=token,
            )
            return _response(200, {**status, **reconcile}, request_id)

        if route == "POST /guest/registrations/{registrationId}/ticket":
            import boto3

            body = _json_body(event)
            if set(body) != {"confirmationToken"}:
                raise ValueError("body must contain only confirmationToken")
            from backend.persistence.ticket_service import get_guest_ticket_access

            ticket = get_guest_ticket_access(
                boto3.client("dynamodb"),
                boto3.client("s3"),
                core_table_name=_required_environment("CORE_TABLE_NAME"),
                ticket_bucket=_required_environment("TICKETS_BUCKET"),
                registration_id=_path_value(event, "registrationId"),
                confirmation_token=_bounded_text(body.get("confirmationToken"), "confirmationToken", 40, 200),
                ticket_signing_secret=ticket_signing_secret(),
            )
            return _response(200, ticket, request_id)

        if route == "POST /public/tickets/{registrationId}/access":
            import boto3

            body = _json_body(event)
            if set(body) != {"accessToken"}:
                raise ValueError("body must contain only accessToken")
            from backend.persistence.public_ticket_access import get_public_ticket_access

            ticket = get_public_ticket_access(
                boto3.client("dynamodb"),
                boto3.client("s3"),
                core_table_name=_required_environment("CORE_TABLE_NAME"),
                ticket_bucket=_required_environment("TICKETS_BUCKET"),
                registration_id=_path_value(event, "registrationId"),
                access_token=_bounded_text(body.get("accessToken"), "accessToken", 40, 200),
                ticket_signing_secret=ticket_signing_secret(),
            )
            return _response(200, ticket, request_id)

        caller_id = require_authenticated(event).subject
        import boto3

        if route == "GET /participant/announcements":
            limit = _query_limit(event)
            items = _participant_announcements(
                boto3.client("dynamodb"),
                core_table_name=_required_environment("CORE_TABLE_NAME"),
                participant_id=caller_id,
                limit=limit,
            )
            return _response(200, {"items": items}, request_id)
        if route == "GET /registrations/me":
            registrations = list_participant_registrations(
                boto3.client("dynamodb"),
                core_table_name=_required_environment("CORE_TABLE_NAME"),
                participant_id=caller_id,
            )
            return _response(200, registrations, request_id)
        if route == "GET /registrations/{registrationId}/ticket":
            from backend.persistence.ticket_service import get_ticket_access

            ticket = get_ticket_access(
                boto3.client("dynamodb"),
                boto3.client("s3"),
                core_table_name=_required_environment("CORE_TABLE_NAME"),
                ticket_bucket=_required_environment("TICKETS_BUCKET"),
                caller_id=caller_id,
                registration_id=_path_value(event, "registrationId"),
                ticket_signing_secret=ticket_signing_secret(),
            )
            return _response(200, ticket, request_id)
        if route == "GET /registrations/{registrationId}":
            status = get_registration_status(
                boto3.client("dynamodb"),
                core_table_name=_required_environment("CORE_TABLE_NAME"),
                caller_id=caller_id,
                registration_id=_path_value(event, "registrationId"),
            )
            return _response(200, status, request_id)
        if route == "POST /registrations/{registrationId}/resume":
            status = get_registration_status(
                boto3.client("dynamodb"),
                core_table_name=_required_environment("CORE_TABLE_NAME"),
                caller_id=caller_id,
                registration_id=_path_value(event, "registrationId"),
            )
            token = status.get("checkoutToken")
            if not isinstance(token, str) or not token:
                retry = queue_payment_session_retry(
                    boto3.client("dynamodb"),
                    core_table_name=_required_environment("CORE_TABLE_NAME"),
                    registration_id=_path_value(event, "registrationId"),
                    owner_type="account",
                    owner_id=caller_id,
                )
                if retry.get("retryState") == "terminal":
                    raise RegistrationUnavailable("payment session cannot be resumed")
                status = get_registration_status(
                    boto3.client("dynamodb"),
                    core_table_name=_required_environment("CORE_TABLE_NAME"),
                    caller_id=caller_id,
                    registration_id=_path_value(event, "registrationId"),
                )
                return _response(200, {**status, **retry}, request_id)
            return _response(200, {**status, "confirmationToken": token, "v2RegistrationId": status["registrationId"]}, request_id)
        if route == "POST /registrations/{registrationId}/reconcile":
            status = get_registration_status(
                boto3.client("dynamodb"),
                core_table_name=_required_environment("CORE_TABLE_NAME"),
                caller_id=caller_id,
                registration_id=_path_value(event, "registrationId"),
            )
            reconcile = queue_payment_reconciliation(
                boto3.client("dynamodb"),
                core_table_name=_required_environment("CORE_TABLE_NAME"),
                registration_id=_path_value(event, "registrationId"),
                owner_type="account",
                owner_id=caller_id,
            )
            status = get_registration_status(
                boto3.client("dynamodb"),
                core_table_name=_required_environment("CORE_TABLE_NAME"),
                caller_id=caller_id,
                registration_id=_path_value(event, "registrationId"),
            )
            return _response(200, {**status, **reconcile}, request_id)
        if route == "POST /registrations/{registrationId}/refund-request":
            body = _json_body(event)
            if set(body) - {"refund_reason", "participant_comments"} or "refund_reason" not in body:
                raise ValueError("body must contain refund_reason and optional participant_comments")
            refund_reason = _bounded_text(body.get("refund_reason"), "refund_reason", 1, 160)
            comments = body.get("participant_comments")
            if comments is not None:
                comments = _bounded_text(comments, "participant_comments", 0, 1000)
            registration_id = _path_value(event, "registrationId")
            client = boto3.client("dynamodb")
            lookup = _get(client, _required_environment("CORE_TABLE_NAME"), registration_lookup_key(registration_id))
            event_id = _text(lookup, "eventId")
            reason = refund_reason if not comments else f"{refund_reason}: {comments}"
            idempotency_key = _header(event, "idempotency-key") if _has_header(event, "idempotency-key") else f"refund-request-{hashlib.sha256((registration_id + reason).encode('utf-8')).hexdigest()[:48]}"
            result = cancel_registration(
                client,
                core_table_name=_required_environment("CORE_TABLE_NAME"),
                event_id=event_id,
                registration_id=registration_id,
                caller_id=caller_id,
                idempotency_key=idempotency_key,
                payload_digest=canonical_cancellation_digest(event_id=event_id, registration_id=registration_id, reason=reason),
                reason=reason,
            )
            return _response(201, {"refund": _refund_view(result)}, request_id)
        if route == "POST /refunds/{refundId}/confirm-received":
            body = _json_body(event)
            if body:
                raise ValueError("body must be empty")
            refund_id = _bounded_text(_path_value(event, "refundId"), "refundId", 1, 160)
            client = boto3.client("dynamodb")
            table = _required_environment("CORE_TABLE_NAME")
            registration = next((item for item in list_participant_registrations(client, core_table_name=table, participant_id=caller_id) if isinstance(item.get("refund"), dict) and item["refund"].get("id") == refund_id), None)
            if registration is None:
                raise RegistrationUnavailable("refund is not available")
            registration_id = registration.get("id") if isinstance(registration.get("id"), str) else None
            if not registration_id:
                raise RegistrationUnavailable("refund is not available")
            lookup = _get(client, table, registration_lookup_key(registration_id))
            org_id = _text(lookup, "orgId")
            order_id = _text(lookup, "orderId")
            confirmed_at = int(time.time())
            client.update_item(
                TableName=table,
                Key={name: {"S": value} for name, value in order_meta_key(org_id, order_id).items()},
                UpdateExpression="SET refundConfirmedAtEpoch = :now",
                ConditionExpression="refundId = :refund AND refundStatus = :confirmed AND attribute_not_exists(refundConfirmedAtEpoch)",
                ExpressionAttributeValues={":now": {"N": str(confirmed_at)}, ":refund": {"S": refund_id}, ":confirmed": {"S": "confirmed"}},
            )
            return _response(200, {"id": refund_id, "status": "REFUNDED", "confirmedAt": _iso_timestamp(confirmed_at)}, request_id)
        if route == "POST /registrations/claim":
            body = _json_body(event)
            if set(body) != {"registration_reference", "claim_code"}:
                raise ValueError("body must contain registration_reference and claim_code")
            registration_id = _bounded_text(body.get("registration_reference"), "registration_reference", 1, 160)
            claim_code = _bounded_text(body.get("claim_code"), "claim_code", 8, 128)
            result = claim_guest_registration(
                boto3.client("dynamodb"),
                core_table_name=_required_environment("CORE_TABLE_NAME"),
                registration_id=registration_id,
                participant_id=caller_id,
                claim_code=claim_code,
            )
            registrations = list_participant_registrations(
                boto3.client("dynamodb"),
                core_table_name=_required_environment("CORE_TABLE_NAME"),
                participant_id=caller_id,
            )
            claimed = next((item for item in registrations if item.get("id") == result["registrationId"]), None)
            return _response(200, claimed or result, request_id)
        event_id = _path_value(event, "eventId")
        body = _json_body(event)
        dynamodb = boto3.client("dynamodb")
        if route == "POST /events/{eventId}/registrations/batch":
            entries, payload_digest = _batch_registration_payload(dynamodb, event_id=event_id, body=body)
            idempotency_key = _header(event, "idempotency-key")
            result = create_batch_registration(
                dynamodb,
                core_table_name=_required_environment("CORE_TABLE_NAME"),
                event_id=event_id,
                entries=entries,
                caller_id=caller_id,
                idempotency_key=idempotency_key,
                payload_digest=payload_digest,
            )
            return _response(200 if result.reused_idempotent_result else 201, _batch_registration_response(result), request_id)
        if "participants" in body:
            ticket_id, participant_snapshots, addons_subtotal_paise = _registration_group_payload(
                dynamodb,
                core_table_name=_required_environment("CORE_TABLE_NAME"),
                event_id=event_id,
                body=body,
            )
        else:
            ticket_id, participant = _registration_payload(body)
            participant_snapshots = (participant,)
            addons_subtotal_paise = 0
        idempotency_key = _header(event, "idempotency-key")
        payload_digest = canonical_payload_digest(
            event_id=event_id,
            ticket_id=ticket_id,
            participant=participant_snapshots[0],
            participants=participant_snapshots,
            addons_subtotal_paise=addons_subtotal_paise,
        )

        result = create_registration(
            dynamodb,
            core_table_name=_required_environment("CORE_TABLE_NAME"),
            event_id=event_id,
            ticket_id=ticket_id,
            caller_id=caller_id,
            idempotency_key=idempotency_key,
            payload_digest=payload_digest,
            participant=participant_snapshots[0],
            participants=participant_snapshots,
            addons_subtotal_paise=addons_subtotal_paise,
        )
        return _response(
            200 if result.reused_idempotent_result else 201,
            {
                "registrationId": result.registration_id,
                "registrationReference": result.registration_reference,
                "orderId": result.order_id,
                "status": result.status,
                "paymentStatus": "free" if result.status == "confirmed" else "pending",
                "participantPayablePaise": result.participant_payable_paise,
                "currency": result.currency,
            },
            request_id,
        )
    except (ValueError, DomainError, PermissionError) as error:
        return _domain_error(error, request_id)
    except Exception as error:  # pragma: no cover - provider/runtime boundary
        error_code = _provider_error_code(error)
        if type(error).__name__ == "TransactionCanceledException" or error_code == "TransactionCanceledException":
            return _response(
                409,
                {"code": "registration_changed", "message": "Availability changed; retry with the same idempotency key"},
                request_id,
            )
        # Do not return provider details or PII. CloudWatch logging can be
        # connected to structured collection later. The provider code is safe
        # diagnostic metadata; the provider message may contain request data
        # and is intentionally excluded.
        print(json.dumps(_provider_error_log(error, request_id, locals()), default=str))
        return _response(500, {"code": "internal_error", "message": "Unable to create registration"}, request_id)


def _registration_payload(body: dict[str, Any]) -> tuple[str, ParticipantSnapshot]:
    if set(body) != {"ticketId", "participant"}:
        raise ValueError("body must contain only ticketId and participant")
    ticket_id = _bounded_text(body.get("ticketId"), "ticketId", 1, 160)
    participant_data = body.get("participant")
    if not isinstance(participant_data, dict):
        raise ValueError("participant must be an object")
    allowed = {"fullName", "email", "phone", "dateOfBirth", "consentVersion"}
    if set(participant_data) - allowed:
        raise ValueError("participant contains unsupported fields")

    email = _bounded_text(participant_data.get("email"), "email", 3, 320).lower()
    date_of_birth = participant_data.get("dateOfBirth")
    if date_of_birth is not None:
        date_of_birth = _bounded_text(date_of_birth, "dateOfBirth", 10, 10)
        try:
            parsed_date = date.fromisoformat(date_of_birth)
        except ValueError as error:
            raise ValueError("dateOfBirth must use YYYY-MM-DD") from error
        if parsed_date > date.today():
            raise ValueError("dateOfBirth cannot be in the future")

    phone = _bounded_text(participant_data.get("phone"), "phone", 10, 10)
    if not phone.isdigit():
        raise ValueError("phone must contain 10 digits")
    return ticket_id, ParticipantSnapshot(
        full_name=_bounded_text(participant_data.get("fullName"), "fullName", 1, 120),
        email=email,
        phone=phone,
        date_of_birth=date_of_birth,
        consent_version=_bounded_text(
            participant_data.get("consentVersion"), "consentVersion", 1, 80
        ),
    )


def _registration_group_payload(
    client: Any,
    *,
    core_table_name: str,
    event_id: str,
    body: dict[str, Any],
) -> tuple[str, tuple[ParticipantSnapshot, ...], int]:
    """Validate the V1-shaped group payload while keeping V2 pricing canonical."""

    if set(body) - {"ticketId", "participants", "selections"} or "ticketId" not in body or "participants" not in body:
        raise ValueError("body must contain ticketId, participants, and optional selections")
    ticket_id = _bounded_text(body.get("ticketId"), "ticketId", 1, 160)
    raw_participants = body.get("participants")
    if not isinstance(raw_participants, list) or not 1 <= len(raw_participants) <= 10:
        raise ValueError("participants must contain between 1 and 10 entries")
    selections = body.get("selections", {})
    if not isinstance(selections, dict):
        raise ValueError("selections must be an object")
    event_lookup = _get(client, core_table_name, event_lookup_key(event_id))
    organization_id = _optional_text(event_lookup, "organizationId")
    event_item = _get(client, core_table_name, event_meta_key(organization_id, event_id)) if organization_id else None
    if not event_item:
        raise RegistrationUnavailable("event is not available")
    addons_subtotal_paise = _registration_addon_total(_compatibility(event_item), selections)
    snapshots: list[ParticipantSnapshot] = []
    primary_email: str | None = None
    primary_phone: str | None = None
    for index, raw_member in enumerate(raw_participants):
        if not isinstance(raw_member, dict) or not isinstance(raw_member.get("responses"), dict):
            raise ValueError("participants must contain a responses object")
        responses = dict(raw_member["responses"])
        full_name = _bounded_text(responses.get("full_name"), "full_name", 1, 120)
        email = _optional_bounded_text(responses.get("email"), "email", 3, 320)
        phone = _optional_bounded_text(responses.get("phone"), "phone", 10, 10)
        if index == 0:
            if email is None or phone is None or not phone.isdigit():
                raise ValueError("the primary participant requires a valid email and 10-digit phone")
            primary_email = email.lower()
            primary_phone = phone
        else:
            email = email or f"member-{hashlib.sha256(f'{event_id}:{index}:{full_name}'.encode('utf-8')).hexdigest()[:24]}@sportpass.invalid"
        if email is None or "@" not in email or any(character.isspace() for character in email):
            raise ValueError("email must be a valid address")
        date_of_birth = responses.get("date_of_birth")
        if date_of_birth is not None:
            date_of_birth = _bounded_text(date_of_birth, "date_of_birth", 10, 10)
            try:
                parsed_date = date.fromisoformat(date_of_birth)
            except ValueError as error:
                raise ValueError("date_of_birth must use YYYY-MM-DD") from error
            if parsed_date > date.today():
                raise ValueError("date_of_birth cannot be in the future")
        snapshots.append(ParticipantSnapshot(
            full_name=full_name,
            email=email.lower(),
            phone=phone,
            date_of_birth=date_of_birth,
            consent_version="sportpass-v1-ui",
            responses_json=json.dumps(responses, ensure_ascii=False, separators=(",", ":")),
            selections_json=json.dumps(selections if index == 0 else {}, ensure_ascii=False, separators=(",", ":")),
        ))
    if primary_email is None or primary_phone is None:
        raise ValueError("the primary participant requires contact details")
    return ticket_id, tuple(snapshots), addons_subtotal_paise


def _batch_registration_payload(
    client: Any,
    *,
    event_id: str,
    body: dict[str, Any],
) -> tuple[tuple[BatchRegistrationEntry, ...], str]:
    if set(body) != {"entries"} or not isinstance(body.get("entries"), list):
        raise ValueError("body must contain only entries")
    raw_entries = body["entries"]
    if not 1 <= len(raw_entries) <= 15:
        raise ValueError("entries must contain between 1 and 15 tickets")
    entries: list[BatchRegistrationEntry] = []
    ticket_counts: dict[str, int] = {}
    child_digests: list[str] = []
    for raw_entry in raw_entries:
        if not isinstance(raw_entry, dict):
            raise ValueError("entries must contain objects")
        ticket_id, snapshots, addons_subtotal = _registration_group_payload(
            client,
            core_table_name=_required_environment("CORE_TABLE_NAME"),
            event_id=event_id,
            body=raw_entry,
        )
        ticket_counts[ticket_id] = ticket_counts.get(ticket_id, 0) + 1
        entries.append(BatchRegistrationEntry(
            ticket_id=ticket_id,
            participant=snapshots[0],
            participants=snapshots,
            addons_subtotal_paise=addons_subtotal,
        ))
        child_digests.append(canonical_payload_digest(
            event_id=event_id,
            ticket_id=ticket_id,
            participant=snapshots[0],
            participants=snapshots,
            addons_subtotal_paise=addons_subtotal,
        ))

    # max_per_user is an organizer-owned ticket setting. It limits the number
    # of that ticket in this checkout; an absent setting leaves the bounded
    # platform maximum (15) in effect.
    event_lookup = _get(client, _required_environment("CORE_TABLE_NAME"), event_lookup_key(event_id))
    organization_id = _optional_text(event_lookup, "organizationId")
    event_item = _get(client, _required_environment("CORE_TABLE_NAME"), event_meta_key(organization_id, event_id)) if organization_id else None
    compatibility = _compatibility(event_item) if event_item else {}
    configured_limits: dict[str, int] = {}
    for category in compatibility.get("categories", []) if isinstance(compatibility.get("categories"), list) else []:
        if not isinstance(category, dict):
            continue
        tickets = category.get("tickets") if isinstance(category.get("tickets"), list) else []
        for ticket in tickets:
            if not isinstance(ticket, dict) or not isinstance(ticket.get("id"), str):
                continue
            raw_limit = ticket.get("max_per_user", ticket.get("maxPerUser"))
            if isinstance(raw_limit, int) and not isinstance(raw_limit, bool) and raw_limit >= 1:
                configured_limits[ticket["id"]] = raw_limit
    for ticket_id, quantity in ticket_counts.items():
        limit = configured_limits.get(ticket_id)
        if limit is not None and quantity > limit:
            raise ValueError(f"This entry allows a maximum of {limit} ticket(s) per checkout")

    payload_digest = hashlib.sha256(json.dumps([event_id, child_digests], separators=(",", ":")).encode("utf-8")).hexdigest()
    return tuple(entries), payload_digest


def _batch_registration_response(result: Any) -> dict[str, Any]:
    children = []
    for child in result.registrations:
        children.append({
            "registrationId": child.registration_id,
            "registrationReference": child.registration_reference,
            "orderId": child.order_id,
            "status": child.status,
            "paymentStatus": "free" if child.status == "confirmed" else "pending",
            "participantPayablePaise": child.participant_payable_paise,
            "currency": child.currency,
            "confirmationToken": child.confirmation_token,
            "claimCode": child.claim_code,
        })
    primary = result.registrations[0]
    payment_status = "free" if result.participant_payable_paise == 0 else "pending"
    return {
        "registrationId": primary.registration_id,
        "registrationReference": primary.registration_reference,
        "orderId": result.order_id,
        "status": primary.status,
        "paymentStatus": payment_status,
        "participantPayablePaise": result.participant_payable_paise,
        "currency": result.currency,
        "confirmationToken": primary.confirmation_token,
        "claimCode": primary.claim_code,
        "registrations": children,
    }


def _provider_error_code(error: BaseException) -> str | None:
    """Return an SDK error code without exposing provider error details."""

    response = getattr(error, "response", None)
    if not isinstance(response, dict):
        return None
    details = response.get("Error")
    if not isinstance(details, dict):
        return None
    code = details.get("Code")
    return code if isinstance(code, str) and code else None


def _provider_error_log(
    error: BaseException, request_id: str, local_values: dict[str, Any]
) -> dict[str, Any]:
    """Build a complete CloudWatch diagnostic without logging request secrets."""

    return {
        "event": "registration_unexpected_error",
        "requestId": request_id,
        "route": local_values.get("route"),
        "eventId": local_values.get("event_id"),
        "error": {
            "type": type(error).__name__,
            "code": _provider_error_code(error),
            "operation": getattr(error, "operation_name", None),
            "message": str(error),
            "response": _sanitize_log_value(getattr(error, "response", None)),
            "traceback": traceback.format_exc(),
        },
    }


_SENSITIVE_LOG_KEYS = {
    "authorization",
    "claimcode",
    "confirmationtoken",
    "guestcredentialkey",
    "password",
    "secret",
    "token",
}


def _sanitize_log_value(value: Any, key: str | None = None) -> Any:
    """Redact secret-shaped fields while retaining provider diagnostics."""

    if key is not None and key.replace("_", "").replace("-", "").lower() in _SENSITIVE_LOG_KEYS:
        return "[REDACTED]"
    if isinstance(value, dict):
        return {str(name): _sanitize_log_value(item, str(name)) for name, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize_log_value(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return repr(value)


def _registration_addon_total(compatibility: dict[str, Any], selections: dict[str, Any]) -> int:
    config = compatibility.get("addonConfig") if isinstance(compatibility.get("addonConfig"), dict) else {}
    addons = config.get("addons") if isinstance(config.get("addons"), list) else []
    known_ids = {item.get("id") for item in addons if isinstance(item, dict) and isinstance(item.get("id"), str)}
    if set(selections) - known_ids:
        raise ValueError("selections contains an unknown add-on")
    total = 0
    for addon in addons:
        if not isinstance(addon, dict) or addon.get("active", True) is False:
            continue
        addon_id = addon.get("id")
        price = addon.get("price_paise", 0)
        if not isinstance(price, int) or isinstance(price, bool) or price < 0:
            raise ValueError("add-on price is invalid")
        selection = selections.get(addon_id) if isinstance(addon_id, str) else None
        if addon.get("type") == "quantity":
            quantity = selection.get("qty") if isinstance(selection, dict) else 0
            if not isinstance(quantity, int) or isinstance(quantity, bool) or quantity < 0:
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


def _route(event: dict[str, Any]) -> str:
    route = event.get("routeKey")
    if isinstance(route, str):
        return route
    request_context = event.get("requestContext")
    http = request_context.get("http") if isinstance(request_context, dict) else None
    method = http.get("method") if isinstance(http, dict) else event.get("httpMethod")
    path = http.get("path") if isinstance(http, dict) else event.get("path")
    if method == "POST" and path == "/waitlist":
        return "POST /waitlist"
    if method == "POST" and path == "/waitlist/offer":
        return "POST /waitlist/offer"
    if method == "POST" and isinstance(path, str) and path.startswith("/guest/events/") and path.endswith("/registrations"):
        return "POST /guest/events/{eventId}/registrations"
    if method == "POST" and isinstance(path, str) and path.startswith("/guest/events/") and path.endswith("/registrations/batch"):
        return "POST /guest/events/{eventId}/registrations/batch"
    if method == "POST" and isinstance(path, str) and path.startswith("/guest/registrations/") and path.endswith("/status"):
        return "POST /guest/registrations/{registrationId}/status"
    if method == "POST" and isinstance(path, str) and path.startswith("/guest/registrations/") and path.endswith("/resume"):
        return "POST /guest/registrations/{registrationId}/resume"
    if method == "POST" and isinstance(path, str) and path.startswith("/guest/registrations/") and path.endswith("/reconcile"):
        return "POST /guest/registrations/{registrationId}/reconcile"
    if method == "POST" and isinstance(path, str) and path.startswith("/guest/registrations/") and path.endswith("/ticket"):
        return "POST /guest/registrations/{registrationId}/ticket"
    if method == "POST" and isinstance(path, str) and path.startswith("/public/tickets/") and path.endswith("/access"):
        return "POST /public/tickets/{registrationId}/access"
    if method == "GET" and path == "/participant/announcements":
        return "GET /participant/announcements"
    if method == "GET" and path == "/registrations/me":
        return "GET /registrations/me"
    if method == "GET" and isinstance(path, str) and path.startswith("/registrations/") and path.endswith("/ticket"):
        return "GET /registrations/{registrationId}/ticket"
    if method == "GET" and isinstance(path, str) and path.startswith("/registrations/"):
        return "GET /registrations/{registrationId}"
    if method == "POST" and isinstance(path, str) and path.startswith("/registrations/") and path.endswith("/resume"):
        return "POST /registrations/{registrationId}/resume"
    if method == "POST" and isinstance(path, str) and path.startswith("/registrations/") and path.endswith("/reconcile"):
        return "POST /registrations/{registrationId}/reconcile"
    if method == "POST" and isinstance(path, str) and path.startswith("/registrations/") and path.endswith("/refund-request"):
        return "POST /registrations/{registrationId}/refund-request"
    if method == "POST" and isinstance(path, str) and path.startswith("/refunds/") and path.endswith("/confirm-received"):
        return "POST /refunds/{refundId}/confirm-received"
    if method == "POST" and path == "/registrations/claim":
        return "POST /registrations/claim"
    if method == "POST" and isinstance(path, str) and path.startswith("/events/") and path.endswith("/registrations"):
        return "POST /events/{eventId}/registrations"
    if method == "POST" and isinstance(path, str) and path.startswith("/events/") and path.endswith("/registrations/batch"):
        return "POST /events/{eventId}/registrations/batch"
    raise ValueError("request route is not supported")


def _participant_announcements(client: Any, *, core_table_name: str, participant_id: str, limit: int) -> list[dict[str, Any]]:
    """Return published updates for events owned by the authenticated participant."""

    registrations = list_participant_registrations(
        client,
        core_table_name=core_table_name,
        participant_id=participant_id,
        limit=100,
    )
    event_ids = {
        registration.get("event", {}).get("id")
        for registration in registrations
        if registration.get("status") in {"confirmed", "checked_in"}
        and isinstance(registration.get("event"), dict)
        and isinstance(registration.get("event", {}).get("id"), str)
    }
    result: list[dict[str, Any]] = []
    for event_id in event_ids:
        lookup = _get(client, core_table_name, event_lookup_key(event_id))
        organization_id = _optional_text(lookup, "organizationId")
        if not organization_id:
            continue
        event_item = _get(client, core_table_name, event_meta_key(organization_id, event_id))
        if not event_item:
            continue
        compatibility = _compatibility(event_item)
        raw_announcements = compatibility.get("announcements")
        announcements = raw_announcements if isinstance(raw_announcements, list) else []
        location = compatibility.get("location") if isinstance(compatibility.get("location"), dict) else {}
        profile = _get(client, core_table_name, organization_profile_key(organization_id))
        organizer_name = _optional_text(profile, "name") or "Your event organizer"
        event_date = _iso_date(_number(event_item, "startsAtEpoch", 0))
        event_name = _optional_text(event_item, "name") or event_id
        for announcement in announcements:
            if not isinstance(announcement, dict) or announcement.get("status") != "PUBLISHED":
                continue
            announcement_id = announcement.get("id")
            if not isinstance(announcement_id, str):
                continue
            result.append({
                "event": {
                    "id": event_id,
                    "title": event_name,
                    "date": event_date,
                    "location": location.get("city") or location.get("name") or "India",
                    "organizer": organizer_name,
                },
                "announcement": {
                    "id": announcement_id,
                    "title": announcement.get("title") or "Event update",
                    "body": announcement.get("body") or "",
                    "publishedAt": announcement.get("publishedAt"),
                    "updatedAt": announcement.get("updatedAt"),
                    "isPinned": bool(announcement.get("isPinned", False)),
                },
            })
    result.sort(key=lambda item: (not item["announcement"]["isPinned"], item["announcement"].get("publishedAt") or ""), reverse=False)
    return result[:limit]


def _compatibility(item: dict[str, Any]) -> dict[str, Any]:
    raw = item.get("compatibilityJson")
    if not isinstance(raw, dict) or not isinstance(raw.get("S"), str):
        return {}
    try:
        parsed = json.loads(raw["S"])
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _get(client: Any, table_name: str, key: dict[str, str]) -> dict[str, Any] | None:
    response = client.get_item(TableName=table_name, Key={name: {"S": value} for name, value in key.items()}, ConsistentRead=True)
    item = response.get("Item") if isinstance(response, dict) else None
    return item if isinstance(item, dict) else None


def _text(item: dict[str, Any] | None, name: str) -> str:
    value = _optional_text(item, name)
    if value is None:
        raise RegistrationUnavailable(f"record is missing {name}")
    return value


def _optional_text(item: dict[str, Any] | None, name: str) -> str | None:
    if not isinstance(item, dict):
        return None
    value = item.get(name)
    return value.get("S") if isinstance(value, dict) and isinstance(value.get("S"), str) and value["S"] else None


def _has_header(event: dict[str, Any], name: str) -> bool:
    headers = event.get("headers")
    return isinstance(headers, dict) and any(isinstance(key, str) and key.lower() == name.lower() for key in headers)


def _refund_view(result: Any) -> dict[str, Any]:
    return {
        "id": result.refund_id,
        "registrationReference": result.registration_reference,
        "status": result.refund_status,
        "requestedRefundAmount": result.refund_amount_paise,
        "approvedRefundAmount": None,
        "refundUtr": None,
        "refundedAt": None,
        "confirmedAt": None,
    }


def _iso_timestamp(epoch: int) -> str:
    from datetime import datetime, timezone

    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat()


def _number(item: dict[str, Any], name: str, default: int | None = None) -> int:
    value = item.get(name)
    if value is None and default is not None:
        return default
    try:
        return int(value["N"])
    except (KeyError, TypeError, ValueError) as error:
        raise RegistrationUnavailable(f"record is missing {name}") from error


def _iso_date(epoch: int) -> str:
    from datetime import datetime, timezone

    return datetime.fromtimestamp(epoch, tz=timezone.utc).date().isoformat()


def _query_limit(event: dict[str, Any]) -> int:
    query = event.get("queryStringParameters")
    raw = query.get("limit") if isinstance(query, dict) else None
    try:
        limit = int(raw or 6)
    except (TypeError, ValueError) as error:
        raise ValueError("limit must be an integer") from error
    if not 1 <= limit <= 50:
        raise ValueError("limit must be between 1 and 50")
    return limit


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
        parsed = json.loads(raw_body)
    except json.JSONDecodeError as error:
        raise ValueError("request body must be valid JSON") from error
    if not isinstance(parsed, dict):
        raise ValueError("request body must be an object")
    return parsed


def _path_value(event: dict[str, Any], name: str) -> str:
    path_parameters = event.get("pathParameters")
    if not isinstance(path_parameters, dict):
        raise ValueError("event path is required")
    return _bounded_text(path_parameters.get(name), name, 1, 160)


def _header(event: dict[str, Any], name: str) -> str:
    headers = event.get("headers")
    if not isinstance(headers, dict):
        raise ValueError(f"{name} header is required")
    for key, value in headers.items():
        if isinstance(key, str) and key.lower() == name.lower():
            return _bounded_text(value, name, 16, 128)
    raise ValueError(f"{name} header is required")


def _bounded_text(value: Any, name: str, minimum: int, maximum: int) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    value = value.strip()
    if not minimum <= len(value) <= maximum:
        raise ValueError(f"{name} has an invalid length")
    return value


def _optional_bounded_text(value: Any, name: str, minimum: int, maximum: int) -> str | None:
    if value is None or value == "":
        return None
    return _bounded_text(value, name, minimum, maximum)


def _required_environment(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"missing required environment setting: {name}")
    return value


def _domain_error(error: Exception, request_id: str) -> dict[str, Any]:
    if isinstance(error, PermissionError):
        return _response(401, {"code": "authentication_required", "message": "Authentication required"}, request_id)
    if isinstance(error, IdempotencyConflict):
        return _response(409, {"code": "idempotency_conflict", "message": str(error)}, request_id)
    if isinstance(error, RegistrationUnavailable):
        return _response(409, {"code": "registration_unavailable", "message": str(error)}, request_id)
    return _response(422, {"code": "invalid_request", "message": str(error)}, request_id)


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
