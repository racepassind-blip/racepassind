from __future__ import annotations

import json

from backend.api.event import _route, handler


def test_public_event_collection_route_is_distinct_from_event_detail_route():
    assert _route({"routeKey": "GET /events"}) == "GET /events"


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
