import json
from urllib.parse import urlsplit

import aiohttp
from fastapi import HTTPException


SHARE_DOMAINS = frozenset({
    "lanzou.com", "lanzoub.com", "lanzouf.com", "lanzoui.com", "lanzouo.com", "lanzoup.com",
    "lanzouq.com", "lanzous.com", "lanzout.com", "lanzouv.com", "lanzouw.com", "lanzoux.com",
    "lanzouy.com", "lanzn.com",
})


def parse_address(value):
    if not isinstance(value, str) or not value or any(
        character.isspace() or ord(character) < 32 or character == "\\" for character in value
    ):
        return None
    try:
        address = urlsplit(value)
        if address.hostname and address.username is None and address.password is None and address.port != 0:
            return address
    except ValueError:
        pass
    return None


def is_lanzou_share(value):
    address = parse_address(value)
    return bool(address and address.scheme == "https" and address.port in (None, 443)
                and address.path not in ("", "/")
                and any(address.hostname == domain or address.hostname.endswith("." + domain) for domain in SHARE_DOMAINS))


async def resolve_share(endpoint, share_url, password=""):
    timeout = aiohttp.ClientTimeout(total=60, connect=4)
    params = {"url": share_url}
    if password:
        params["pwd"] = password
    try:
        async with aiohttp.ClientSession(timeout=timeout, trust_env=False) as session:
            async with session.get(endpoint, params=params, allow_redirects=False) as response:
                if response.status != 200:
                    raise HTTPException(502, "蓝奏云解析接口暂不可用，请稍后重试")
                body = bytearray()
                async for chunk in response.content.iter_chunked(8192):
                    body.extend(chunk)
                    if len(body) > 65536:
                        raise HTTPException(502, "蓝奏云解析接口返回异常")
                result = json.loads(body)
    except TimeoutError:
        raise HTTPException(504, "蓝奏云解析超时，请稍后重试") from None
    except (aiohttp.ClientError, ValueError):
        raise HTTPException(502, "无法读取蓝奏云解析结果，请稍后重试") from None

    if not isinstance(result, dict) or result.get("code") != 200:
        raise HTTPException(502, "蓝奏云分享解析失败，请核对分享链接和提取码")
    direct = result.get("downUrl")
    address = parse_address(direct)
    if not address or address.scheme != "https":
        raise HTTPException(502, "蓝奏云解析接口未返回有效的 HTTPS 下载直链")
    return direct
