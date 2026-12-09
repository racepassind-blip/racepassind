from pathlib import Path


def test_v2_communication_routes_are_explicitly_registered():
    serverless = (Path(__file__).parents[1] / "serverless.yml").read_text()

    expected_routes = (
        "method: GET\n          path: /admin/communication",
        "method: GET\n          path: /admin/communication/provider-credentials",
        "method: PUT\n          path: /admin/communication",
        "method: PUT\n          path: /admin/communication/provider-credentials",
        "method: POST\n          path: /admin/communication/test-email",
        "method: POST\n          path: /admin/communication/test-whatsapp",
        "method: GET\n          path: /admin/notifications/unknown",
        "method: POST\n          path: /admin/notifications/{outboxId}/retry",
        "method: POST\n          path: /admin/notifications/{outboxId}/reconcile",
    )
    for route in expected_routes:
        assert route in serverless


def test_admin_membership_role_can_write_identity_memberships():
    serverless = (Path(__file__).parents[1] / "serverless.yml").read_text()
    policy = serverless.split("          - PolicyName: admin-organizer-membership", 1)[1].split(
        "          - PolicyName:", 1
    )[0]

    assert "- dynamodb:PutItem" in policy


def test_event_api_role_can_resolve_cognito_groups_when_gateway_omits_them():
    serverless = (Path(__file__).parents[1] / "serverless.yml").read_text()
    event_role = serverless.split("    EventApiRole:", 1)[1].split("    CheckInApiRole:", 1)[0]

    assert "PolicyName: event-cognito-groups" in event_role
    assert "- cognito-idp:AdminListGroupsForUser" in event_role


def test_event_api_role_can_batch_read_participant_snapshots():
    serverless = (Path(__file__).parents[1] / "serverless.yml").read_text()
    event_role = serverless.split("    EventApiRole:", 1)[1].split("    CheckInApiRole:", 1)[0]
    batch_read = event_role.split("- dynamodb:BatchGetItem", 1)[1].split("- PolicyName:", 1)[0]

    assert "Fn::GetAtt:" in batch_read
    assert "- CoreTable" in batch_read


def test_roster_roles_can_query_identity_memberships():
    serverless = (Path(__file__).parents[1] / "serverless.yml").read_text()

    event_role = serverless.split("    EventApiRole:", 1)[1].split("    CheckInApiRole:", 1)[0]
    event_identity = event_role.split("          - PolicyName: event-identity-access", 1)[1].split(
        "          - PolicyName:", 1
    )[0]
    organizer_role = serverless.split("    OrganizerRegistrationApiRole:", 1)[1].split(
        "    ProfileApiRole:", 1
    )[0]
    organizer_identity = organizer_role.split("          - PolicyName: organizer-roster-identity-read", 1)[1].split(
        "          - PolicyName:", 1
    )[0]

    assert "- dynamodb:GetItem" in event_identity
    assert "- dynamodb:Query" in event_identity
    assert "- dynamodb:GetItem" in organizer_identity
    assert "- dynamodb:Query" in organizer_identity


def test_organizer_roster_role_can_resolve_cognito_groups_when_gateway_omits_them():
    serverless = (Path(__file__).parents[1] / "serverless.yml").read_text()
    organizer_role = serverless.split("    OrganizerRegistrationApiRole:", 1)[1].split(
        "    ProfileApiRole:", 1
    )[0]

    assert "PolicyName: organizer-roster-cognito-groups" in organizer_role
    assert "- cognito-idp:AdminListGroupsForUser" in organizer_role


def test_organizer_roster_role_can_query_event_index():
    serverless = (Path(__file__).parents[1] / "serverless.yml").read_text()
    organizer_role = serverless.split("    OrganizerRegistrationApiRole:", 1)[1].split(
        "    ProfileApiRole:", 1
    )[0]
    core_read = organizer_role.split("          - PolicyName: organizer-roster-core-read", 1)[1].split(
        "          - PolicyName:", 1
    )[0]

    assert "- dynamodb:Query" in core_read
    assert "/index/OwnerIndex" in core_read
    assert "/index/EventIndex" in core_read


def test_organizer_notification_role_can_write_notification_intents():
    serverless = (Path(__file__).parents[1] / "serverless.yml").read_text()
    organizer_role = serverless.split("    OrganizerRegistrationApiRole:", 1)[1].split(
        "    ProfileApiRole:", 1
    )[0]
    notification_policy = organizer_role.split("          - PolicyName: organizer-notification-intents", 1)[1].split(
        "          - PolicyName:", 1
    )[0]

    assert "- dynamodb:GetItem" in notification_policy
    assert "- dynamodb:PutItem" in notification_policy
    assert "- dynamodb:TransactWriteItems" in notification_policy
    assert "- CoreTable" in notification_policy
