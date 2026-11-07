"""Exercise the deployed ASGI wrapper, not only the IP helper."""
import asyncio
import json
import shlex
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from starlette.requests import Request
from uvicorn import Config

from app.api.deps import get_client_ip


@pytest.mark.parametrize('peer,networks,header,expected', [
    ('127.0.0.1', (), '198.51.100.9', '127.0.0.1'),
    ('192.0.2.8', ('192.0.2.0/24',), '198.51.100.9', '198.51.100.9'),
    ('203.0.113.8', ('192.0.2.0/24',), '198.51.100.9', '203.0.113.8'),
    ('192.0.2.8', ('192.0.2.0/24',), 'invalid', 'unknown'),
    ('192.0.2.8', ('192.0.2.0/24',), '198.51.100.9, 198.51.100.10', 'unknown'),
    ('2001:db8::8', ('2001:db8::/32',), '2001:db8:1::9', '2001:db8:1::9'),
])
def test_container_preserves_peer_before_application_trust(peer, networks, header, expected):
    dockerfile = (Path(__file__).resolve().parents[1] / 'Dockerfile').read_text()
    command = json.loads(next(line[4:] for line in dockerfile.splitlines() if line.startswith('CMD ')))
    arguments = shlex.split(command[-1])
    observed = []

    async def endpoint(scope, receive, send):
        observed.append(get_client_ip(Request(scope)))

    config = Config(endpoint, proxy_headers='--no-proxy-headers' not in arguments,
                    forwarded_allow_ips='*', lifespan='off', log_config=None)
    config.load()
    scope = {'type': 'http', 'method': 'GET', 'path': '/health', 'scheme': 'http',
             'query_string': b'', 'client': (peer, 1234),
             'headers': [(b'x-forwarded-for', b'192.0.2.99'),
                         (b'cf-connecting-ip', header.encode())]}
    settings = SimpleNamespace(is_production=True, trusted_proxy_cidrs=networks)
    with patch('app.api.deps.get_settings', return_value=settings):
        asyncio.run(config.loaded_app(scope, None, None))
    assert observed == [expected]


def test_production_slash_redirect_stays_https_without_forwarded_headers():
    from dataclasses import replace
    from fastapi.testclient import TestClient
    import main

    with patch.object(main, 'settings', replace(main.settings, environment='production')):
        client = TestClient(main.app, base_url='http://api.example.test')
        response = client.get('/health/', follow_redirects=False,
                              headers={'X-Forwarded-Proto': 'http'})
    assert response.status_code == 307
    assert response.headers['location'] == 'https://api.example.test/health'
