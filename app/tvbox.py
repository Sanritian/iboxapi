import base64
import binascii
import json
import re
from urllib.parse import urljoin

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from app.adapters import ADAPTERS
from app.models import SourceInput


CORE_FIELDS = ("key", "name", "type", "api", "searchable")
MANAGEMENT_FIELDS = {"enabled", "group", "order", "notes", "kind"}
JSON_STRING = r'"(?:\\[^\r\n]|[^"\\\r\n])*"'
JSON_COMMENT = re.compile(rf'({JSON_STRING})|//[^\r\n]*|/\*[\s\S]*?\*/')
JSON_TRAILING_COMMA = re.compile(rf'({JSON_STRING})|,(?=\s*[\]}}])')


def decode_cbc_subscription(envelope):
    try:
        data = binascii.unhexlify(envelope)
        key, separator, payload = data[2:].partition(b'#$')
        ciphertext, iv = payload[:-13], payload[-13:]
        if not separator or not 1 <= len(key) <= 16 or not ciphertext or len(ciphertext) % 16:
            raise ValueError
        decryptor = Cipher(algorithms.AES(key.ljust(16, b'0')), modes.CBC(iv.ljust(16, b'0'))).decryptor()
        unpadder = padding.PKCS7(128).unpadder()
        return unpadder.update(decryptor.update(ciphertext) + decryptor.finalize()) + unpadder.finalize()
    except ValueError as error:
        raise ValueError("TVBox 加密订阅格式无效或解码失败") from error


def decode_subscription(body):
    if body.startswith(b'\xff\xd8'):
        _, end, trailer = body.rpartition(b'\xff\xd9')
        marker, separator, payload = trailer.strip().partition(b'**')
        if not end or not separator or not re.fullmatch(rb'[A-Za-z0-9]{8}', marker):
            raise ValueError("图片不包含受支持的 TVBox 订阅配置")
        try:
            body = base64.b64decode(payload, validate=True)
        except binascii.Error as error:
            raise ValueError("订阅配置的 Base64 数据无效") from error
    envelope = body.removeprefix(b'\xef\xbb\xbf').strip()
    if envelope.startswith(b'2423'):
        body = decode_cbc_subscription(envelope)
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
    single_feed = "sites" in config or ("lives" in config and "sources" not in config)
    entries = config.get("sites", []) if single_feed else config.get("sources")
    if not isinstance(entries, list) or len(entries) > 5000:
        raise ValueError("配置必须包含最多 5000 项的 sources 或 sites 数组")
    globals_ = {key: value for key, value in config.items() if key != "sites"} if single_feed else config.get("tvbox")
    if globals_ is not None and (not isinstance(globals_, dict) or {"sites", "urls"}.intersection(globals_)):
        raise ValueError("全局配置必须是对象，不能包含 sites 或 urls")
    if not entries and globals_ is None and "live_sources" not in config:
        raise ValueError("源库备份没有可导入的内容")
    try:
        json.dumps(config, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (ValueError, OverflowError, RecursionError) as error:
        raise ValueError("配置包含无效的 JSON 数据") from error
    return entries, globals_, single_feed


def split_live_sources(config, globals_, single_feed):
    if single_feed or "live_sources" not in config:
        entries = (globals_ or {}).get("lives", [])
        management = False
    else:
        if "lives" in (globals_ or {}):
            raise ValueError("备份不能同时包含 live_sources 和 tvbox.lives")
        entries = config["live_sources"]
        management = True
    if not isinstance(entries, list) or len(entries) > 5000:
        raise ValueError("直播源必须是最多 5000 项的数组")
    other = {key: value for key, value in globals_.items() if key != "lives"} if globals_ is not None else None
    if globals_ and other == {}:
        other = None
    return entries, other, management


def import_live_source(value, management):
    if management:
        if not isinstance(value, dict) or type(value.get("enabled")) is not bool:
            raise ValueError("备份直播源必须包含条目和启用状态")
        entry, enabled = value.get("entry"), value["enabled"]
    else:
        entry, enabled = value, True
    if not isinstance(entry, dict):
        raise ValueError("直播源必须是对象")
    return entry, enabled


def live_identity(entry):
    fields = [entry.get(key) for key in ("name", "url", "type")]
    return json.dumps(fields if isinstance(fields[1], str) and fields[1] else entry, sort_keys=True, ensure_ascii=False)


def subscription_package_urls(config, effective_url):
    def resolve(value):
        if not isinstance(value, str) or not value.strip():
            return value
        address, separator, checksum = value.strip().partition(';md5;')
        return urljoin(effective_url, address) + separator + checksum

    if "spider" in config:
        config["spider"] = resolve(config["spider"])
    if isinstance(config.get("sites"), list):
        for entry in config["sites"]:
            if isinstance(entry, dict) and "jar" in entry:
                entry["jar"] = resolve(entry["jar"])
    return config


def site_plugin_package(site):
    package = site.get("jar")
    return package.strip() if isinstance(package, str) else ""


def shared_spider_package(sites):
    packages = {
        site_plugin_package(site) for site in sites
        if site.get("type") == 3 and str(site.get("api", "")).startswith("csp_")
    }
    return next(iter(packages)) if len(packages) == 1 else ""


def import_source(entry, index, single_feed, spider=None):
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
        if source["type"] == 3 and source["api"].startswith("csp_") and not site_plugin_package(entry) and isinstance(spider, str) and spider.strip():
            source["site"]["jar"] = spider.strip()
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


def preserve_source_name(source, name):
    if not isinstance(name, str) or not name:
        return source
    source = {**source, "name": name}
    if isinstance(source.get("site"), dict):
        source["site"] = {**source["site"], "name": name}
    return source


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
