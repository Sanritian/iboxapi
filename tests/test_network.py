import asyncio
import errno
import socket
from types import SimpleNamespace

import aiohttp
import pytest

from app.network import PublicResolver, check_address, detection_error, fetch_json, fetch_manifest


@pytest.mark.parametrize("address", ["127.0.0.1", "10.0.0.1", "192.168.1.1", "172.16.0.1", "169.254.169.254", "0.0.0.0", "224.0.0.1", "::1", "fc00::1", "fe80::1", "::ffff:127.0.0.1"])
def test_private_addresses_are_blocked(address):
    with pytest.raises(ValueError):
        check_address(address)


def test_public_address_allowed():
    check_address("8.8.8.8")
    check_address("2606:4700:4700::1111")


def test_dns_results_are_validated_before_connection(monkeypatch):
    async def run():
        async def records(*args, **kwargs):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80))]
        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", records)
        with pytest.raises(ValueError):
            await PublicResolver().resolve("attacker.example", 80)
    asyncio.run(run())


@pytest.mark.parametrize("status", [200, 403])
def test_fetch_uses_application_identity_and_explains_forbidden(monkeypatch, status):
    class Content:
        async def iter_chunked(self, size):
            yield b'{"list": []}'

    class Response:
        headers = {}
        content = Content()

        async def __aenter__(self):
            self.status = status
            return self

        async def __aexit__(self, *args):
            return None

    class Session:
        def __init__(self, **kwargs):
            self.connector = kwargs["connector"]
            assert kwargs["trust_env"] is False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            await self.connector.close()

        def get(self, url, **kwargs):
            assert kwargs["headers"]["User-Agent"] == "iBoxAPI/0.1 (Source health check)"
            assert kwargs["allow_redirects"] is False
            return Response()

    monkeypatch.setattr("app.network.aiohttp.ClientSession", Session)
    if status == 200:
        assert asyncio.run(fetch_json("https://example.com/api")) == {"list": []}
    else:
        with pytest.raises(ValueError, match="403.*WAF"):
            asyncio.run(fetch_json("https://example.com/api"))


@pytest.mark.parametrize(("error", "expected"), [
    (ConnectionResetError(errno.ECONNRESET, "reset"), "连接被重置"),
    (aiohttp.ClientConnectorError(SimpleNamespace(), ConnectionResetError(errno.ECONNRESET, "reset")), "连接被重置"),
    (aiohttp.ClientOSError(errno.ECONNRESET, "reset"), "连接被重置"),
    (ConnectionRefusedError(errno.ECONNREFUSED, "refused"), "连接被拒绝"),
    (socket.gaierror(-2, "name not known"), "DNS 解析失败"),
    (TimeoutError(), "请求超时"),
    (aiohttp.ServerDisconnectedError(), "提前断开"),
    (RuntimeError("https://secret.example/?token=PRIVATE"), "响应处理异常"),
])
def test_detection_error_classifies_without_exposing_sensitive_details(error, expected):
    message = detection_error(error)
    assert expected in message
    assert "PRIVATE" not in message


@pytest.mark.parametrize('mode', ['private_redirect', 'oversized', 'redirect_loop'])
def test_fetch_bounds_and_redirect_ssrf(monkeypatch, mode):
    requests = []

    class Content:
        async def iter_chunked(self, size):
            yield b'x' * 2_000_001

    class Response:
        status = 200 if mode == 'oversized' else 302
        headers = {'Location': 'http://127.0.0.1/api' if mode == 'private_redirect' else 'https://example.com/again'}
        content = Content()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

    class Session:
        def __init__(self, **kwargs):
            self.connector = kwargs['connector']

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            await self.connector.close()

        def get(self, url, **kwargs):
            requests.append(url)
            return Response()

    monkeypatch.setattr('app.network.aiohttp.ClientSession', Session)
    expected = {'private_redirect': '不允许访问', 'oversized': '2 MB', 'redirect_loop': '重定向次数过多'}
    with pytest.raises(ValueError, match=expected[mode]):
        asyncio.run(fetch_json('https://example.com/api'))
    assert len(requests) == (4 if mode == 'redirect_loop' else 1)


@pytest.mark.parametrize('kind', ['valid', 'oversized', 'not_playlist', 'blocked_redirect'])
def test_manifest_fetch_checks_redirects_and_stops_reading_at_limits(monkeypatch, kind):
    requested = []
    chunks = []
    prefix = b'\xef\xbb\xbf#EXTM3U\r\n'

    class Content:
        async def iter_chunked(self, size):
            assert size == 4096
            data = b'not a playlist' if kind == 'not_playlist' else prefix
            for chunk in [data, *([b'a' * size] * 100 if kind != 'valid' else [])]:
                chunks.append(len(chunk))
                yield chunk

    class Session:
        def __init__(self, **kwargs):
            self.connector = kwargs['connector']

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            await self.connector.close()

        def get(self, url, **kwargs):
            requested.append(url)
            assert kwargs['allow_redirects'] is False
            return Response(len(requested) == 1)

    class Response:
        def __init__(self, redirect):
            self.status = 302 if redirect else 200
            self.headers = {'Location': 'http://127.0.0.1/list' if kind == 'blocked_redirect' else '/new/media'}
            self.content = Content()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

    monkeypatch.setattr('app.network.aiohttp.ClientSession', Session)
    if kind == 'valid':
        assert asyncio.run(fetch_manifest('https://example.com/old')) == ('#EXTM3U\r\n', 'https://example.com/new/media')
    else:
        match = {'oversized': '256 KiB', 'not_playlist': '未返回 M3U8', 'blocked_redirect': '不允许访问'}
        with pytest.raises(ValueError, match=match[kind]):
            asyncio.run(fetch_manifest('https://example.com/old'))
    assert len(chunks) == {'valid': 1, 'oversized': 65, 'not_playlist': 1, 'blocked_redirect': 0}[kind]
    assert len(requested) == (1 if kind == 'blocked_redirect' else 2)
