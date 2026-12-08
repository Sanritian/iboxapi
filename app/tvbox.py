import base64
import binascii
import json
import re

from app.adapters import ADAPTERS
from app.models import SourceInput


CORE_FIELDS = ("key", "name", "type", "api", "searchable")
MANAGEMENT_FIELDS = {"enabled", "group", "order", "notes", "kind"}
JSON_STRING = r'"(?:\\[^\r\n]|[^"\\\r\n])*"'
JSON_COMMENT = re.compile(rf'({JSON_STRING})|//[^\r\n]*|/\*[\s\S]*?\*/')
JSON_TRAILING_COMMA = re.compile(rf'({JSON_STRING})|,(?=\s*[\]}}])')


def decode_subscription(body):
    if body.startswith(b'\xff\xd8'):
        _, end, trailer = body.rpartition(b'\xff\xd9')
        prefix = b'wfjcmOLz**'
        trailer = trailer.strip()
        if not end or not trailer.startswith(prefix):
            raise ValueError("图片不包含受支持的 TVBox 订阅配置")
        try:
            body = base64.b64decode(trailer[len(prefix):], validate=True)
        except binascii.Error as error:
            raise ValueError("订阅配置的 Base64 数据无效") from error
    try:
        text = body.decode('utf-8-sig')
        text = JSON_COMMENT.sub(lambda match: match[1] or ' ', text)
        text = JSON_TRAILING_COMMA.sub(lambda match: match[1] or '', text)
        config = json.loads(text)
    except (ValueError, RecursionError) as error:
        raise ValueError("订阅未返回有效的 TVBox JSON 配置") from error
    if not isinstance(config, dict):
        raise ValueError("订阅配置必须是 JSON 对象")
    return config


def config_parts(config):
    if "urls" in config:
        raise ValueError("这是多仓目录；请导入其中某个子仓的配置")
    if "sites" in config and "sources" in config:
        raise ValueError("不能同时包含 sites 和 sources")
    single_feed = "sites" in config
    entries = config.get("sites" if single_feed else "sources")
    if not isinstance(entries, list) or len(entries) > 5000:
        raise ValueError("配置必须包含最多 5000 项的 sources 或 sites 数组")
    globals_ = {key: value for key, value in config.items() if key != "sites"} if single_feed else config.get("tvbox")
    if globals_ is not None and (not isinstance(globals_, dict) or {"sites", "urls"}.intersection(globals_)):
        raise ValueError("全局配置必须是对象，不能包含 sites 或 urls")
    if not entries and globals_ is None:
        raise ValueError("源库备份没有可导入的内容")
    try:
        json.dumps(config, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (ValueError, OverflowError, RecursionError) as error:
        raise ValueError("配置包含无效的 JSON 数据") from error
    return entries, globals_, single_feed


def import_source(entry, index, single_feed):
    if not isinstance(entry, dict):
        raise ValueError("源必须是对象")
    if entry.get("kind", "vod") != "vod":
        raise ValueError("不支持旧版内置源")
    if type(entry.get("type", 1)) is not int or entry.get("type", 1) not in (0, 1, 3):
        raise ValueError("仅支持 type=0 XML、type=1 JSON 和 type=3 插件源")
    fields = {key: entry[key] for key in SourceInput.model_fields if key in entry}
    if single_feed:
        fields.setdefault("order", index - 1)
    source = SourceInput.model_validate(fields).model_dump()
    if single_feed:
        source["site"] = {key: value for key, value in entry.items() if key not in MANAGEMENT_FIELDS}
    elif "site" in entry:
        site = import_source(entry["site"], index, True)
        if any(site[field] != source[field] for field in CORE_FIELDS):
            raise ValueError("备份中的原始站点与源编辑字段不一致")
        source["site"] = site["site"]
    return source


def edit_source_record(original, changes):
    if "site" in original:
        site = original["site"].copy()
        for field in CORE_FIELDS:
            if changes[field] != original[field]:
                site[field] = int(changes[field]) if field == "searchable" else changes[field]
        changes["site"] = site
    return changes


def published_site(source):
    if "site" in source:
        return source["site"]
    if source["type"] == 3:
        return {field: int(source[field]) if field == "searchable" else source[field] for field in CORE_FIELDS}
    return ADAPTERS[source["type"]].config(source)


def relative_references(value):
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            cloud_drive = item.get('Cloud-drive')
            if isinstance(cloud_drive, str) and cloud_drive and ':' not in cloud_drive:
                return True
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
        elif isinstance(item, str) and item.startswith(("./", "../")):
            return True
    return False
