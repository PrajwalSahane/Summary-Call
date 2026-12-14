"""Forwarded client addresses are trusted only from a configured proxy."""
import hmac

import pytest
from fastapi import Request

import main
from accounting.client_ip import resolve_client_ip
from settings import get_settings


def _networks():
    return get_settings().trusted_proxy_networks


def test_spoofed_forwarded_header_from_an_untrusted_peer_is_ignored():
    address = resolve_client_ip(
        '198.51.100.20', '203.0.113.8', '203.0.113.9',
        networks=_networks(), hops=1, trust_cf=True,
    )
    assert address == '198.51.100.20'


def test_trusted_chain_uses_the_rightmost_untrusted_address():
    # Caddy (172.18.0.5) appended the Cloudflare edge after the visitor.
    address = resolve_client_ip(
        '172.18.0.5', '203.0.113.8, 104.16.0.1', '',
        networks=_networks(), hops=1, trust_cf=False,
    )
    assert address == '203.0.113.8'
    # Zero extra hops keeps the address the nearest proxy added.
    nearest = resolve_client_ip(
        '10.0.0.4', '203.0.113.8, 104.16.0.1', '',
        networks=_networks(), hops=0, trust_cf=False,
    )
    assert nearest == '104.16.0.1'


def test_cloudflare_visitor_header_is_used_only_from_a_trusted_peer():
    trusted = resolve_client_ip(
        '127.0.0.1', '1.2.3.4', '203.0.113.50',
        networks=_networks(), hops=0, trust_cf=True,
    )
    assert trusted == '203.0.113.50'
    untrusted = resolve_client_ip(
        '198.51.100.20', '1.2.3.4', '203.0.113.50',
        networks=_networks(), hops=0, trust_cf=True,
    )
    assert untrusted == '198.51.100.20'
    listed = resolve_client_ip(
        '172.18.0.5', '203.0.113.8', '203.0.113.50, 1.1.1.1',
        networks=_networks(), hops=1, trust_cf=True,
    )
    assert listed == '203.0.113.8'


def test_proxy_cidr_must_be_a_network(monkeypatch):
    monkeypatch.setenv('TRUSTED_PROXY_CIDRS', 'not-a-cidr')
    with pytest.raises(RuntimeError, match='TRUSTED_PROXY_CIDRS'):
        get_settings()


def _request(peer, headers):
    scope = {
        'type': 'http', 'asgi': {'version': '3.0'}, 'http_version': '1.1',
        'method': 'POST', 'scheme': 'https', 'path': '/api/auth/login',
        'raw_path': b'/api/auth/login', 'query_string': b'',
        'headers': [(name.lower().encode(), value.encode()) for name, value in headers.items()],
        'client': (peer, 443), 'server': ('app', 8000),
    }
    return Request(scope)


@pytest.mark.asyncio
async def test_auth_rate_limit_uses_the_resolved_visitor(monkeypatch):
    monkeypatch.setenv('TRUSTED_PROXY_HOPS', '1')
    monkeypatch.setenv('TRUST_CF_CONNECTING_IP', 'false')
    messages = []
    original = hmac.new

    def spy(key, msg=None, digestmod=''):
        messages.append(msg)
        return original(key, msg, digestmod)

    async def allow(_identity, _window):
        return 1

    monkeypatch.setattr(main.hmac, 'new', spy)
    monkeypatch.setattr(main.database, 'consume_auth_attempt', allow)
    await main._limit_auth(_request('198.51.100.20', {'x-forwarded-for': '203.0.113.8'}))
    await main._limit_auth(_request('172.18.0.5', {'x-forwarded-for': '203.0.113.8, 104.16.0.1'}))
    assert messages[0].endswith(b'ip:198.51.100.20')
    assert messages[1].endswith(b'ip:203.0.113.8')
