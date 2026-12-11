from __future__ import annotations

import base64
import json
import sys
from types import SimpleNamespace

from backend.api import event as event_api
from backend.api.event import _addon_summary, _banner_upload, _route, _safe_error_metadata, handler
from backend.persistence.event_service import EventPublicView, PublicEventPage


def test_public_event_collection_route_is_distinct_from_event_detail_route():
    assert _route({"routeKey": "GET /events"}) == "GET /events"


def _public_view() -> EventPublicView:
    return EventPublicView(
        event_id="event-1",
        organization_id="org-1",
        name="Asha 5K",
        sport="running",
        starts_at_epoch=2_000,
        ends_at_epoch=4_000,
        registration_start_epoch=1_100,
        registration_end_epoch=1_900,
        registration_open=True,
        capacity=500,
        ticket_id="ticket-1",
        ticket_name="5K Entry",
        ticket_price_paise=50_000,
        sportpass_fee_paise=0,
        fee_bearer="participant",
        participant_payable_paise=50_000,
        currency="INR",
        status="published",
        version=3,
        confirmed_participants=12,
        compatibility={"description": "Public event description"},
    )


def test_public_event_detail_uses_cache_policy_and_etag(monkeypatch):
    monkeypatch.setenv("CORE_TABLE_NAME", "core-test")
    monkeypatch.setattr(event_api, "get_public_event", lambda *args, **kwargs: _public_view())
    monkeypatch.setattr("boto3.client", lambda *_args, **_kwargs: object())
    request = {
        "routeKey": "GET /events/{eventId}",
        "pathParameters": {"eventId": "event-1"},
        "requestContext": {"requestId": "request-1"},
    }

    first = handler(request, object())
    second = handler({**request, "headers": {"If-None-Match": first["headers"]["etag"]}}, object())

    assert first["statusCode"] == 200
    assert first["headers"]["cache-control"] == "public, max-age=30, s-maxage=60, stale-while-revalidate=30"
    assert second["statusCode"] == 304
    assert second["body"] == ""


def test_public_event_collection_uses_public_projection(monkeypatch):
    monkeypatch.setenv("CORE_TABLE_NAME", "core-test")
    monkeypatch.setattr(event_api, "list_public_events", lambda *args, **kwargs: PublicEventPage([_public_view()], None))
    monkeypatch.setattr("boto3.client", lambda *_args, **_kwargs: object())

    response = handler({"routeKey": "GET /events", "requestContext": {"requestId": "request-1"}}, object())

    assert response["statusCode"] == 200
    assert json.loads(response["body"])["events"][0]["eventId"] == "event-1"
    assert response["headers"]["cache-control"].startswith("public,")


def test_public_event_collection_rejects_unknown_query_parameters():
    response = handler(
        {
            "routeKey": "GET /events",
            "queryStringParameters": {"debug": "true"},
            "requestContext": {"requestId": "request-1"},
        },
        object(),
    )
    assert response["statusCode"] == 422
    assert json.loads(response["body"])["code"] == "invalid_request"


def test_non_slice_response_remains_private_no_store():
    response = handler({"routeKey": "GET /cashfree/availability", "requestContext": {"requestId": "request-1"}}, object())
    assert response["headers"]["cache-control"] == "private, no-store"


def test_public_event_board_routes_are_normalized():
    assert _route({"routeKey": "GET /events/{eventId}/announcements"}) == "GET /events/{eventId}/announcements"
    assert _route({"httpMethod": "GET", "path": "/events/event-1/start-list"}) == "GET /events/{eventId}/start-list"
    assert _route({"httpMethod": "GET", "path": "/events/event-1/categories/category-1/standings"}) == "GET /events/{eventId}/categories/{categoryId}/standings"


def test_organizer_tournament_routes_are_normalized():
    assert _route({"httpMethod": "GET", "path": "/organizer/events/event-1/courts"}) == "GET /organizer/events/{eventId}/courts"
    assert _route({"httpMethod": "POST", "path": "/organizer/events/event-1/matches/conflicts"}) == "POST /organizer/events/{eventId}/matches/conflicts"
    assert _route({"httpMethod": "PUT", "path": "/organizer/events/event-1/matches/match-1/result-approval"}) == "PUT /organizer/events/{eventId}/matches/{matchId}/result-approval"
    assert _route({"httpMethod": "GET", "path": "/organizer/events/event-1/matches/match-1/bouts"}) == "GET /organizer/events/{eventId}/matches/{matchId}/bouts"


def test_organizer_operations_routes_are_normalized():
    assert _route({"httpMethod": "GET", "path": "/organizer/events/event-1/allocations"}) == "GET /organizer/events/{eventId}/allocations"
    assert _route({"httpMethod": "GET", "path": "/organizer/events/event-1/allocations/reconciliation"}) == "GET /organizer/events/{eventId}/allocations/reconciliation"
    assert _route({"httpMethod": "GET", "path": "/organizer/events/event-1/allocations.csv"}) == "GET /organizer/events/{eventId}/allocations.csv"
    assert _route({"httpMethod": "POST", "path": "/organizer/events/event-1/allocations/auto-assign"}) == "POST /organizer/events/{eventId}/allocations/auto-assign"
    assert _route({"httpMethod": "POST", "path": "/organizer/events/event-1/allocations/unassign"}) == "POST /organizer/events/{eventId}/allocations/unassign"
    assert _route({"httpMethod": "POST", "path": "/organizer/events/event-1/allocations/bulk-unassign"}) == "POST /organizer/events/{eventId}/allocations/bulk-unassign"
    assert _route({"httpMethod": "PATCH", "path": "/organizer/events/event-1/allocations/registration-1"}) == "PATCH /organizer/events/{eventId}/allocations/{registrationId}"
    assert _route({"httpMethod": "POST", "path": "/organizer/events/event-1/race-results/publish"}) == "POST /organizer/events/{eventId}/race-results/publish"
    assert _route({"httpMethod": "GET", "path": "/organizer/events/event-1/start-list"}) == "GET /organizer/events/{eventId}/start-list"
    assert _route({"httpMethod": "PUT", "path": "/organizer/events/event-1/start-list"}) == "PUT /organizer/events/{eventId}/start-list"
    assert _route({"httpMethod": "POST", "path": "/organizer/events/event-1/start-list/publish"}) == "POST /organizer/events/{eventId}/start-list/publish"
    assert _route({"httpMethod": "GET", "path": "/organizer/events/event-1/start-list.csv"}) == "GET /organizer/events/{eventId}/start-list.csv"


def test_normalized_bib_snapshot_is_used_by_race_result_views():
    assert event_api._published_or_draft_bib(
        {},
        "registration-1",
        allocations={"items": {"registration-1": {"allocationNumber": 42, "status": "published"}}},
    ) == 42


def test_allocation_views_hide_stale_numbers_from_unassigned_records(monkeypatch):
    monkeypatch.setattr(event_api, "_race_registration_rows", lambda *args, **kwargs: [{
        "registrationId": "registration-1",
        "participantName": "Asha",
        "status": "confirmed",
        "checkInStatus": "not_checked_in",
        "registrationReference": "SP-AAAA-BBBB",
        "participantEmail": "asha@example.test",
        "participantPhone": None,
        "categoryName": "General",
        "ticketName": "Entry",
        "gender": None,
        "age": None,
        "createdAt": "2026-01-01T00:00:00+00:00",
    }])

    rows = event_api._allocation_views(
        object(),
        organization_id="org-1",
        event_id="event-1",
        compatibility={},
        allocations={"items": {"registration-1": {"allocationNumber": 12, "retiredNumber": 11, "status": "unassigned"}}},
    )

    assert rows[0]["allocation_number"] is None
    assert rows[0]["allocation_retired_number"] == 11
    assert rows[0]["allocation_status"] == "unassigned"


def test_bulk_unassign_clears_selected_numbers_atomically(monkeypatch):
    import types

    state = {
        "items": {
            "registration-1": {"allocationNumber": 12, "status": "published", "allocationVersion": 3},
            "registration-2": {"allocationNumber": 13, "status": "draft", "allocationVersion": 1},
        },
        "history": [],
        "plan": None,
    }
    raw_rows = [
        {"registrationId": "registration-1", "participantName": "Asha", "status": "confirmed", "checkInStatus": "not_checked_in", "registrationReference": "SP-AAAA-BBBB", "createdAt": "2026-01-01T00:00:00+00:00"},
        {"registrationId": "registration-2", "participantName": "Bala", "status": "confirmed", "checkInStatus": "not_checked_in", "registrationReference": "SP-CCCC-DDDD", "createdAt": "2026-01-02T00:00:00+00:00"},
    ]
    monkeypatch.setattr(event_api, "_authenticated", lambda event: types.SimpleNamespace(subject="organizer-1", roles={"organizer"}))
    monkeypatch.setattr(event_api, "_organizer_event_context", lambda *args, **kwargs: ("org-1", {}))
    monkeypatch.setattr(event_api, "_compatibility_from_item", lambda item: {})
    monkeypatch.setattr(event_api, "_normalized_operations_enabled", lambda item: False)
    monkeypatch.setattr(event_api, "_allocation_state", lambda compatibility: state)
    monkeypatch.setattr(event_api, "_race_registration_rows", lambda *args, **kwargs: raw_rows)
    monkeypatch.setattr(event_api, "_patch_event_compatibility", lambda *args, **kwargs: None)
    monkeypatch.setitem(sys.modules, "boto3", types.SimpleNamespace(client=lambda *args, **kwargs: object()))

    response = event_api.handler({
        "routeKey": "POST /organizer/events/{eventId}/allocations/unassign",
        "pathParameters": {"eventId": "event-1"},
        "body": json.dumps({
            "registration_ids": ["registration-1", "registration-2"],
            "expected_allocation_versions": {"registration-1": 3, "registration-2": 1},
        }),
        "requestContext": {"requestId": "request-1"},
    }, object())

    assert response["statusCode"] == 200
    assert json.loads(response["body"])["unassigned"] == 2
    assert state["items"]["registration-1"]["allocationNumber"] is None
    assert state["items"]["registration-2"]["allocationNumber"] is None
    assert [entry["old_number"] for entry in state["history"]] == [12, 13]


def test_manual_batch_does_not_reuse_a_retired_no_show_number(monkeypatch):
    import types

    state = {
        "items": {
            "registration-withdrawn": {"allocationNumber": None, "retiredNumber": 1, "status": "withdrawn"},
        },
        "history": [],
        "plan": None,
    }
    raw_rows = [
        {"registrationId": "registration-new", "participantName": "Tom", "status": "confirmed", "checkInStatus": "not_checked_in", "registrationReference": "SP-NEW1-TEST", "createdAt": "2026-01-01T00:00:00+00:00"},
    ]
    monkeypatch.setattr(event_api, "_authenticated", lambda event: types.SimpleNamespace(subject="organizer-1", roles={"organizer"}))
    monkeypatch.setattr(event_api, "_organizer_event_context", lambda *args, **kwargs: ("org-1", {}))
    monkeypatch.setattr(event_api, "_compatibility_from_item", lambda item: {})
    monkeypatch.setattr(event_api, "_normalized_operations_enabled", lambda item: False)
    monkeypatch.setattr(event_api, "_allocation_state", lambda compatibility: state)
    monkeypatch.setattr(event_api, "_race_registration_rows", lambda *args, **kwargs: raw_rows)
    monkeypatch.setattr(event_api, "_patch_event_compatibility", lambda *args, **kwargs: None)
    monkeypatch.setitem(sys.modules, "boto3", types.SimpleNamespace(client=lambda *args, **kwargs: object()))

    response = event_api.handler({
        "routeKey": "POST /organizer/events/{eventId}/allocations/batch",
        "pathParameters": {"eventId": "event-1"},
        "body": json.dumps({"assignments": [{"registration_id": "registration-new", "allocation_number": 1}]}),
        "requestContext": {"requestId": "request-1"},
    }, object())

    body = json.loads(response["body"])
    assert response["statusCode"] == 200
    assert body["assigned"] == 0
    assert body["skipped"] == 1
    assert body["errors"] == ["allocation number 1 is reserved from reuse"]
    assert "registration-new" not in state["items"]


def test_organizer_addon_guidance_route_is_normalized_and_truthful():
    assert _route({"httpMethod": "POST", "path": "/organizer/events/event-1/addons/ai-summary"}) == "POST /organizer/events/{eventId}/addons/ai-summary"
    result = _addon_summary({
        "confirmed_participants": 12,
        "addons": [{"name": "T-shirt", "total_quantity": 8, "registration_count": 7, "options": [{"name": "M", "count": 5}, {"name": "L", "count": 3}]}],
    })
    assert result["source"] == "local"
    assert "T-shirt: prepare 8 units for 7 registrations." in result["summary"]


def test_organizer_compatibility_routes_require_authentication():
    response = handler(
        {
            "routeKey": "GET /organizer/events/{eventId}/announcements",
            "pathParameters": {"eventId": "event-1"},
            "requestContext": {"requestId": "request-1"},
        },
        object(),
    )

    assert response["statusCode"] == 401


def test_private_organization_event_routes_require_authentication():
    response = handler(
        {
            "routeKey": "GET /organizations/{organizationId}/events",
            "pathParameters": {"organizationId": "org-1"},
            "requestContext": {"requestId": "request-1"},
        },
        object(),
    )

    assert response["statusCode"] == 401
    assert json.loads(response["body"])["code"] == "authentication_required"


def test_event_authorization_failures_do_not_masquerade_as_authentication_failures():
    response = event_api._domain_error(PermissionError("organization membership is required"), "request-1")

    assert response["statusCode"] == 403
    assert json.loads(response["body"]) == {
        "code": "access_denied",
        "message": "organization membership is required",
    }


def test_event_authentication_resolves_omitted_cognito_groups(monkeypatch):
    class CognitoGroups:
        def admin_list_groups_for_user(self, **kwargs):
            assert kwargs == {"UserPoolId": "pool-1", "Username": "admin@example.test"}
            return {"Groups": [{"GroupName": "admin"}]}

    monkeypatch.setenv("COGNITO_USER_POOL_ID", "pool-1")
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(
        client=lambda service: CognitoGroups() if service == "cognito-idp" else object(),
    ))
    auth = event_api._authenticated({
        "requestContext": {
            "authorizer": {
                "jwt": {"claims": {"sub": "admin-1", "email": "admin@example.test"}},
            },
        },
    })

    assert auth.has_role("admin")


def test_provider_error_metadata_includes_first_actionable_reason_without_payload():
    class ProviderError(Exception):
        operation_name = "TransactWriteItems"
        response = {
            "Error": {
                "Code": "AccessDeniedException",
                "Message": "not authorized to perform: dynamodb:TransactWriteItems",
            }
        }

    metadata = _safe_error_metadata(ProviderError())

    assert metadata == {
        "errorType": "ProviderError",
        "errorCode": "AccessDeniedException",
        "reason": "not authorized to perform: dynamodb:TransactWriteItems",
        "operation": "TransactWriteItems",
    }


def test_organizer_finance_routes_require_authentication():
    from backend.api.organizer import handler

    for route in (
        "GET /organizer/payments/overview",
        "GET /organizer/payments",
        "GET /organizer/payments/export",
        "GET /organizer/refunds",
    ):
        response = handler({"routeKey": route, "requestContext": {"requestId": "request-1"}}, object())
        assert response["statusCode"] == 401


def test_manual_organizer_registration_route_requires_authentication():
    from backend.api.organizer import _route as organizer_route, handler

    assert organizer_route({"httpMethod": "GET", "path": "/organizer/registrations/reg-1/refund"}) == "GET /organizer/registrations/{registrationId}/refund"
    assert organizer_route({"httpMethod": "POST", "path": "/organizer/events/event-1/registrations/manual"}) == "POST /organizer/events/{eventId}/registrations/manual"

    response = handler(
        {
            "httpMethod": "POST",
            "path": "/organizer/events/event-1/registrations/manual",
            "pathParameters": {"eventId": "event-1"},
            "requestContext": {"requestId": "request-1"},
        },
        object(),
    )
    assert response["statusCode"] == 401


def test_event_payload_rejects_client_controlled_pricing_policy_fields():
    event = {
        "routeKey": "POST /organizations/{organizationId}/events",
        "pathParameters": {"organizationId": "org-1"},
        "requestContext": {
            "requestId": "request-1",
            "authorizer": {"jwt": {"claims": {"sub": "user-1", "groups": ["organizer"]}}},
        },
        "headers": {"idempotency-key": "event-command-0001"},
        "body": json.dumps({
            "name": "Asha 5K",
            "sport": "running",
            "startsAtEpoch": 2000,
            "endsAtEpoch": 4000,
            "registrationStartEpoch": 1100,
            "registrationEndEpoch": 1900,
            "capacity": 500,
            "ticketName": "5K Entry",
            "ticketPricePaise": 50000,
            "sportpassFeePaise": 1,
        }),
    }

    response = handler(event, object())

    assert response["statusCode"] == 422
    assert json.loads(response["body"])["code"] == "invalid_request"


def test_banner_upload_accepts_base64_multipart_image():
    boundary = "banner-boundary"
    multipart = (
        f"--{boundary}\r\n"
        "Content-Disposition: form-data; name=\"file\"; filename=\"banner.png\"\r\n"
        "Content-Type: image/png\r\n\r\n"
    ).encode() + b"\x89PNG\r\n\x1a\n" + f"\r\n--{boundary}--\r\n".encode()

    content_type, extension, payload = _banner_upload({
        "headers": {"content-type": f"multipart/form-data; boundary={boundary}"},
        "body": base64.b64encode(multipart).decode(),
        "isBase64Encoded": True,
    })

    assert (content_type, extension) == ("image/png", "png")
    assert payload.startswith(b"\x89PNG\r\n\x1a\n")


def test_banner_upload_route_requires_authentication():
    response = handler(
        {
            "routeKey": "POST /organizer/events/{eventId}/banner",
            "pathParameters": {"eventId": "event-1"},
            "requestContext": {"requestId": "request-1"},
        },
        object(),
    )

    assert response["statusCode"] == 401


def test_safe_error_metadata_includes_runtime_reason():
    assert _safe_error_metadata(RuntimeError("missing required environment setting: EVENT_MEDIA_BUCKET")) == {
        "errorType": "RuntimeError",
        "reason": "missing required environment setting: EVENT_MEDIA_BUCKET",
    }


def test_compatibility_patch_scopes_expression_values_to_each_transaction_action(monkeypatch):
    class TransactionClient:
        def __init__(self, projection=None):
            self.projection = projection
            self.transaction = None

        def get_item(self, **_kwargs):
            return {"Item": self.projection} if self.projection is not None else {}

        def transact_write_items(self, **kwargs):
            self.transaction = kwargs["TransactItems"]

    monkeypatch.setenv("CORE_TABLE_NAME", "core-test")
    meta = {
        "version": {"N": "1"},
        "status": {"S": "draft"},
        "registrationOpen": {"BOOL": False},
        "compatibilityJson": {"S": "{}"},
    }
    client = TransactionClient()

    event_api._patch_event_compatibility(client, organization_id="org-1", event_id="event-1", meta=meta, updates={"bannerUrl": "https://example.test/banner"})

    assert set(client.transaction[0]["Update"]["ExpressionAttributeValues"]) == {
        ":status", ":registrationOpen", ":compatibility", ":now", ":currentVersion", ":nextVersion",
    }
    assert set(client.transaction[1]["Update"]["ExpressionAttributeValues"]) == {
        ":status", ":currentVersion", ":nextVersion",
    }

    published_client = TransactionClient({"status": {"S": "published"}})
    event_api._patch_event_compatibility(published_client, organization_id="org-1", event_id="event-1", meta=meta, updates={"bannerUrl": "https://example.test/banner"})

    assert set(published_client.transaction[2]["Update"]["ExpressionAttributeValues"]) == {
        ":status", ":registrationOpen", ":compatibility", ":nextVersion", ":published",
    }
