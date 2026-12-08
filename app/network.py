import asyncio
import errno
import ipaddress
import json
import socket
from urllib.parse import urljoin, urlsplit

import aiohttp
from aiohttp.abc import AbstractResolver

from app.models import http_url


REQUEST_HEADERS = {"Accept": "application/json", "User-Agent": "BoxAPI/0.1 (Source health check)"}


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


async def fetch_json(url: str):
    connector = aiohttp.TCPConnector(resolver=PublicResolver(), use_dns_cache=False, limit=4)
    async with aiohttp.ClientSession(connector=connector, timeout=aiohttp.ClientTimeout(total=12), trust_env=False, cookie_jar=aiohttp.DummyCookieJar()) as session:
        for attempt in range(4):
            http_url(url)
            hostname = urlsplit(url).hostname
            try:
                literal = ipaddress.ip_address(hostname)
            except ValueError:
                literal = None
            if literal is not None:
                check_address(str(literal))
            async with session.get(url, allow_redirects=False, headers=REQUEST_HEADERS) as response:
                if response.status in (301, 302, 303, 307, 308):
                    if "Location" not in response.headers:
                        raise ValueError("上游重定向缺少地址")
                    url = urljoin(url, response.headers["Location"])
                    continue
                if response.status != 200:
                    if response.status == 403:
                        raise ValueError("上游 HTTP 状态：403（请求被拒绝，可能涉及 WAF、请求头、IP 或访问权限限制）")
                    raise ValueError(f"上游 HTTP 状态：{response.status}")
                body = bytearray()
                async for chunk in response.content.iter_chunked(32768):
                    body.extend(chunk)
                    if len(body) > 2_000_000:
                        raise ValueError("上游响应超过 2 MB 限制")
                try:
                    return json.loads(body)
                except (ValueError, UnicodeDecodeError) as error:
                    raise ValueError("上游未返回有效 JSON") from error
        raise ValueError("上游重定向次数过多")
