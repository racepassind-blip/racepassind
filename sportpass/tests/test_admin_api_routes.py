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
    )
    for route in expected_routes:
        assert route in serverless


def test_admin_membership_role_can_write_identity_memberships():
    serverless = (Path(__file__).parents[1] / "serverless.yml").read_text()
    policy = serverless.split("          - PolicyName: admin-organizer-membership", 1)[1].split(
        "          - PolicyName:", 1
    )[0]

    assert "- dynamodb:PutItem" in policy
