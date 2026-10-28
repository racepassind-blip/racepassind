from unittest.mock import Mock, patch

import pytest

from app.services.cashfree_gateway import CashfreeGateway, ProviderUnavailable


@pytest.mark.parametrize("status", [401, 403, 429, 500])
def test_http_failure_keeps_diagnostic_status(status):
    gateway = object.__new__(CashfreeGateway)
    gateway.account, gateway.secret = "test-account", "test-secret"
    gateway.base_url, gateway.environment = "https://sandbox.cashfree.com", "sandbox"
    response = Mock(status_code=status)
    with patch("app.services.cashfree_gateway.httpx.Client") as client:
        client.return_value.__enter__.return_value.request.return_value = response
        with pytest.raises(ProviderUnavailable, match=f"Cashfree request failed \\({status}\\)"):
            gateway._request("GET", "/pg/orders/test")
    response.json.assert_not_called()
