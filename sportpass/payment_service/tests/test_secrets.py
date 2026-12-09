import sys
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError

from payment_service import secrets
from payment_service.handlers import command
from payment_service.payment_domain.providers import ProviderPermanentError, ProviderTemporaryError


@pytest.fixture(autouse=True)
def clear_secret_cache():
    secrets._secret_document.cache_clear()
    yield
    secrets._secret_document.cache_clear()


def _install(monkeypatch, *, result=None, error=None):
    def read(**kwargs):
        if error:
            raise error
        return result
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=lambda name: SimpleNamespace(get_secret_value=read)))
    monkeypatch.setenv("CASHFREE_SECRET_NAME", "test-secret")
    monkeypatch.setenv("PAYMENT_PROVIDER", "cashfree")


@pytest.mark.parametrize("code", ["ResourceNotFoundException", "AccessDeniedException", "DecryptionFailure", "InvalidRequestException", "InvalidParameterException"])
def test_configuration_errors_are_permanent_and_sanitized(monkeypatch, code):
    _install(monkeypatch, error=ClientError({"Error": {"Code": code, "Message": "private details"}}, "GetSecretValue"))
    with pytest.raises(ProviderPermanentError) as caught:
        command._provider()
    assert caught.value.code == "provider_configuration"
    assert "private details" not in str(caught.value)


@pytest.mark.parametrize("result", [{}, {"SecretString": "invalid JSON"}, {"SecretString": "[]"}, {"SecretString": '{"key": 1}'}])
def test_malformed_secret_is_permanent(monkeypatch, result):
    _install(monkeypatch, result=result)
    with pytest.raises(ProviderPermanentError):
        command._provider()


@pytest.mark.parametrize("error", [EndpointConnectionError(endpoint_url="https://secrets.example"), ClientError({"Error": {"Code": "ThrottlingException"}}, "GetSecretValue"), ClientError({"Error": {"Code": "InternalServiceError"}}, "GetSecretValue")])
def test_transient_secret_errors_remain_retryable(monkeypatch, error):
    _install(monkeypatch, error=error)
    with pytest.raises(ProviderTemporaryError):
        command._provider()
