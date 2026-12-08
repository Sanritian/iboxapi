import re
from xml.etree import ElementTree
from urllib.parse import unquote_plus, urlencode, urlsplit, urlunsplit

from app.network import fetch_bytes, fetch_json


def content_url(url, parameters):
    parsed = urlsplit(configuration_api(url))
    query = [part for part in parsed.query.split('&') if part and unquote_plus(part.partition('=')[0]) not in parameters]
    query.append(urlencode(parameters))
    return urlunsplit(parsed._replace(query='&'.join(filter(None, query))))


def validate_payload(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get('list'), list):
        raise ValueError('未识别到采集接口的 list 数组')
    for item in payload['list']:
        if not isinstance(item, dict) or not isinstance(item.get('vod_id'), (str, int)) or not str(item.get('vod_id', '')).strip() or not isinstance(item.get('vod_name'), str) or not item['vod_name'].strip():
            raise ValueError('采集条目缺少 ID 或标题')
    if 'class' in payload and (not isinstance(payload['class'], list) or any(not isinstance(item, dict) or not item.get('type_name') or 'type_id' not in item for item in payload['class'])):
        raise ValueError('分类结构无效')
    return payload


def parse_xml(body):
    if len(body) > 2_000_000:
        raise ValueError('XML 超过大小限制')
    try:
        encoding = re.search(br'encoding=[\"\']([^\"\']+)', body[:200])
        text = body.decode(encoding.group(1).decode('ascii') if encoding else 'utf-8-sig')
        if '<!DOCTYPE' in text.upper() or '<!ENTITY' in text.upper():
            raise ValueError('XML 不允许 DTD 或实体声明')
        root = ElementTree.fromstring(text)
    except (UnicodeError, LookupError, ElementTree.ParseError) as error:
        raise ValueError('XML 格式或编码不受支持') from error
    listing = root.find('list')
    if root.tag != 'rss' or listing is None:
        raise ValueError('XML 缺少 rss/list 采集结构')
    pending = [(root, 0)]
    count = 0
    while pending:
        node, depth = pending.pop()
        count += 1
        if depth > 32 or count > 20000:
            raise ValueError('XML 深度或节点数超过解析限制')
        pending.extend((child, depth + 1) for child in node)
    result = {'list': [], 'class': []}
    for key in ('page', 'pagecount', 'pagesize', 'recordcount'):
        if key in listing.attrib:
            result[{'pagesize': 'limit', 'recordcount': 'total'}.get(key, key)] = listing.attrib[key]
    mapping = {'id': 'vod_id', 'name': 'vod_name', 'tid': 'type_id', 'type': 'type_name', 'pic': 'vod_pic', 'des': 'vod_content', 'note': 'vod_remarks', 'year': 'vod_year', 'area': 'vod_area', 'actor': 'vod_actor', 'director': 'vod_director', 'lang': 'vod_lang', 'last': 'vod_time'}
    for video in listing.findall('video'):
        item = {target: video.findtext(origin, '') for origin, target in mapping.items()}
        tracks = video.findall('./dl/dd')
        item['vod_play_from'] = '$$$'.join(track.get('flag', '') for track in tracks)
        item['vod_play_url'] = '$$$'.join(track.text or '' for track in tracks)
        result['list'].append(item)
    if any(child.tag != 'video' for child in listing):
        raise ValueError('XML 列表包含不支持的条目结构')
    result['class'] = [{'type_id': item.get('id', ''), 'type_name': item.text or ''} for item in root.findall('./class/ty')]
    return validate_payload(result)


def configuration_api(url: str) -> str:
    parsed = urlsplit(url)
    parameters = []
    for parameter in parsed.query.split("&"):
        key, separator, value = parameter.partition("=")
        if unquote_plus(key) == "ac" and unquote_plus(value) in {"list", "detail", "videolist"}:
            continue
        parameters.append(parameter)
    return urlunsplit(parsed._replace(query="&".join(parameters)))


class JsonVodAdapter:
    type = 1
    label = "JSON 采集接口"

    async def check(self, source: dict) -> str:
        payload = await fetch_json(source["api"])
        validate_payload(payload)
        return "接口可用"

    async def content(self, source, parameters):
        return validate_payload(await fetch_json(content_url(source['api'], parameters)))

    def config(self, source: dict) -> dict:
        return {"key": source["key"], "name": source["name"], "type": self.type, "api": configuration_api(source["api"]), "searchable": int(source["searchable"]), "quickSearch": int(source["searchable"]), "filterable": 0}


class XmlVodAdapter(JsonVodAdapter):
    type = 0
    label = 'XML 采集接口'

    async def content(self, source, parameters):
        return parse_xml(await fetch_bytes(content_url(source['api'], parameters)))

    async def check(self, source):
        await self.content(source, {})
        return '接口可用'


ADAPTERS = {0: XmlVodAdapter(), 1: JsonVodAdapter()}
