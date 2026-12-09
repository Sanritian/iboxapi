import asyncio
import errno
import ipaddress
import json
import re
import socket
from urllib.parse import urljoin, urlsplit

import aiohttp
from aiohttp.abc import AbstractResolver

from app.models import http_url


REQUEST_HEADERS = {"Accept": "application/json", "User-Agent": "iBoxAPI/0.1 (Source health check)"}
TVBOX_HEADERS = {**REQUEST_HEADERS, "User-Agent": "okhttp/3.12.13"}
HTML_START = re.compile(rb'\s*(?:<!--[\s\S]*?-->\s*)*(?:<!doctype\s+html\b|<(?:html|head|body)\b)', re.I)


class UpstreamHTTPError(ValueError):
    def __init__(self, status, rate_limited=False):
        self.status = status
        self.rate_limited = rate_limited or status == 429
        message = f'上游 HTTP 状态：{status}'
        if self.rate_limited:
            message += '（请求限流或公开 API 额度耗尽，请稍后重试）'
        elif status == 403:
            message += '（请求被拒绝，可能涉及 WAF、请求头、IP 或访问权限限制）'
        super().__init__(message)


def detection_error(error: Exception) -> str:
    if isinstance(error, aiohttp.ClientConnectorCertificateError):
        return "检测失败：HTTPS 证书校验失败；请检查源证书和系统时间"
    if isinstance(error, aiohttp.ClientSSLError):
        return "检测失败：TLS 握手失败；请检查上游 HTTPS 服务"
    if isinstance(error, (aiohttp.ClientConnectorDNSError, socket.gaierror)):
        return "检测失败：DNS 解析失败，无法解析源域名"
    if isinstance(error, TimeoutError):
        return "检测失败：请求超时，上游未在限定时间内完成响应"
    underlying = error.os_error if isinstance(error, aiohttp.ClientConnectorError) else error
    if isinstance(underlying, ConnectionResetError) or getattr(underlying, "errno", None) == errno.ECONNRESET:
        return "检测失败：连接被重置（Connection reset by peer）；可能是上游或网络路径中断，不能据此判定源永久失效"
    if isinstance(underlying, ConnectionRefusedError) or getattr(underlying, "errno", None) == errno.ECONNREFUSED:
        return "检测失败：连接被拒绝，请检查源服务及端口"
    if isinstance(error, aiohttp.ServerDisconnectedError):
        return "检测失败：上游提前断开连接，未完成响应"
    if isinstance(error, ValueError):
        return str(error)
    if isinstance(error, (aiohttp.ClientConnectionError, OSError)):
        return "检测失败：无法建立或维持上游连接，请检查网络及源服务"
    return "检测失败：响应处理异常，未能完成接口验证"


def check_address(address: str):
    parsed = ipaddress.ip_address(address.split("%")[0])
    mapped = isinstance(parsed, ipaddress.IPv6Address) and parsed.ipv4_mapped is not None
    if not parsed.is_global or parsed.is_multicast or mapped:
        raise ValueError("出于安全考虑，不允许访问内网、回环或保留地址")


class PublicResolver(AbstractResolver):
    async def resolve(self, host, port=0, family=socket.AF_INET):
        records = await asyncio.get_running_loop().getaddrinfo(host, port, family=family, type=socket.SOCK_STREAM)
        results = []
        for record in records:
            address = record[4][0]
            check_address(address)
            results.append({"hostname": host, "host": address, "port": port, "family": record[0], "proto": 0, "flags": socket.AI_NUMERICHOST})
        return results

    async def close(self):
        return None


async def fetch_bytes(url: str):
    async with asyncio.timeout(20):
        body, _ = await _fetch_bytes(url)
        return body


async def fetch_subscription(url: str):
    async with asyncio.timeout(20):
        body, effective_url = await _fetch_bytes(url)
        if HTML_START.match(body[:4096].removeprefix(b'\xef\xbb\xbf')):
            body, effective_url = await _fetch_bytes(url, headers=TVBOX_HEADERS)
            if HTML_START.match(body[:4096].removeprefix(b'\xef\xbb\xbf')):
                raise ValueError("订阅地址返回的是网页，不是 TVBox 配置；请检查地址或下载 JSON 后导入")
        return body, effective_url


async def fetch_manifest(url: str):
    async with asyncio.timeout(8):
        body, effective_url = await _fetch_bytes(url, manifest=True)
    try:
        return body.decode('utf-8-sig'), effective_url
    except UnicodeDecodeError as error:
        raise ValueError('M3U8 清单不是有效的 UTF-8') from error


async def _fetch_bytes(url: str, *, manifest=False, headers=None):
    limit = 256 * 1024 if manifest else 2_000_000
    if headers is None:
        headers = {**REQUEST_HEADERS, 'Accept': 'application/vnd.apple.mpegurl, application/x-mpegURL, text/plain, */*'} if manifest else REQUEST_HEADERS
    connector = aiohttp.TCPConnector(resolver=PublicResolver(), use_dns_cache=False, limit=4)
    async with aiohttp.ClientSession(connector=connector, timeout=aiohttp.ClientTimeout(total=12, connect=4), trust_env=False, cookie_jar=aiohttp.DummyCookieJar()) as session:
        for attempt in range(4):
            http_url(url)
            hostname = urlsplit(url).hostname
            try:
                literal = ipaddress.ip_address(hostname)
            except ValueError:
                literal = None
            if literal is not None:
                check_address(str(literal))
            async with session.get(url, allow_redirects=False, headers=headers) as response:
                if response.status in (301, 302, 303, 307, 308):
                    if "Location" not in response.headers:
                        raise ValueError("上游重定向缺少地址")
                    url = urljoin(url, response.headers["Location"])
                    continue
                if response.status != 200:
                    raise UpstreamHTTPError(response.status, rate_limited=response.headers.get('X-RateLimit-Remaining') == '0')
                body = bytearray()
                async for chunk in response.content.iter_chunked(4096 if manifest else 32768):
                    body.extend(chunk)
                    if manifest and len(body) >= 11 and body[:12].removeprefix(b'\xef\xbb\xbf').split(b'\n', 1)[0].rstrip(b'\r') != b'#EXTM3U':
                        raise ValueError('上游未返回 M3U8 清单')
                    if len(body) > limit:
                        raise ValueError('清单超过 256 KiB 限制' if manifest else '上游响应超过 2 MB 限制')
                return bytes(body), url
        raise ValueError("上游重定向次数过多")


async def fetch_json(url: str):
    try:
        return json.loads(await fetch_bytes(url))
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ValueError("上游未返回有效 JSON") from error
