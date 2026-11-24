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
