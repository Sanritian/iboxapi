import asyncio
import hmac
import re
import tempfile
import uuid
from html import escape
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import BadZipFile, ZipFile

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel, Field

from app.lanzou import is_lanzou_share, parse_address, resolve_share
from app.package_icons import PACKAGE_TYPES, PLATFORMS, extract_package_icon, package_matches

MAX_APK = 128 * 1024 * 1024
APK_TYPE = "application/vnd.android.package-archive"
MAX_ICON = 8 * 1024 * 1024
MAX_CUSTOM_ICON = 2 * 1024 * 1024


class LanzouSettings(BaseModel):
    endpoint: str = Field(max_length=2048)


def normalize_custom_icon(data):
    from PIL import Image

    try:
        with Image.open(BytesIO(data), formats=("PNG", "JPEG", "WEBP")) as source:
            if max(source.size) > 2048:
                raise HTTPException(422, "图标宽高不能超过 2048 像素")
            icon = source.convert("RGBA")
            icon.thumbnail((256, 256))
            icon.info.clear()
            output = BytesIO()
            icon.save(output, format="PNG")
            return output.getvalue()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise HTTPException(422, "请选择有效的 PNG、JPG 或 WebP 图片") from None


class SoftwareDetails(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=300)
    variant: str = Field(default="", max_length=80)


class SoftwareInput(SoftwareDetails):
    url: str = Field(min_length=1, max_length=2048)
    platform: str = ""


class SoftwareUpdate(SoftwareDetails):
    url: str | None = Field(default=None, max_length=2048)
    platform: str | None = None


def link_platform(value):
    if value and value not in PLATFORMS:
        raise HTTPException(422, "请选择有效的软件平台")
    return value


def metadata(name, description, variant=""):
    if not name.strip() or len(name) > 100 or len(description) > 300:
        raise HTTPException(422, "名称必填且最多 100 字，说明最多 300 字")
    if len(variant) > 80 or any(ord(character) < 32 or ord(character) == 127 for character in variant):
        raise HTTPException(422, "版本名称最多 80 字且不能包含控制字符")
    return name.strip(), description.strip(), variant.strip()


def safe_package_filename(filename, extension):
    filename = filename.replace("\\", "/").rsplit("/", 1)[-1]
    filename = "".join(character for character in filename if ord(character) >= 32 and ord(character) != 127).strip()
    if not filename:
        filename = f"software.{extension}"
    if len(filename) > 255:
        suffix = Path(filename).suffix
        filename = filename[:255 - len(suffix)] + suffix
    return filename


def download_url(value):
    url = (value or "").strip()
    try:
        address = urlsplit(url)
        valid = address.scheme == "https" and address.hostname and address.username is None and address.password is None
    except ValueError:
        valid = False
    if not valid or any(character.isspace() or ord(character) < 32 or character == "\\" for character in url):
        raise HTTPException(422, "请输入有效的 HTTPS 下载地址")
    return url


def download_share(value):
    text = value.strip()
    match = re.fullmatch(r"(\S+)\s+(?:分享密码|访问密码|提取码|访问码|密码)\s*[:：]\s*([A-Za-z0-9]{1,32})", text)
    if match and is_lanzou_share(match[1]):
        return match[1], match[2]
    return download_url(text), None


def list_software(database, apk_directory):
    with database.connect() as connection:
        rows = connection.execute("SELECT id, name, description, variant, url, size, platform, apk_key, package_filename, custom_icon IS NOT NULL AS has_custom_icon FROM tv_apps ORDER BY id DESC")
        items = []
        for row in rows:
            item = dict(row)
            key = item.pop("apk_key")
            extension = key.rsplit(".", 1)[-1] if key else ""
            item["extension"] = extension
            item["platform"] = PACKAGE_TYPES.get(extension, item["platform"])
            item["has_custom_icon"] = bool(item["has_custom_icon"])
            item["has_icon"] = item["has_custom_icon"] or bool(key and (apk_directory / f"{key}.icon").is_file())
            items.append(item)
        return items


def group_software(items):
    groups = {}
    for item in items:
        groups.setdefault((item["name"], item["platform"]), []).append(item)
    return list(groups.values())


def software_icon(name, url):
    parsed = urlsplit(url)
    host, path = parsed.hostname, parsed.path.lower().rstrip('/')
    normalized_name = ' '.join(name.casefold().split())
    if (host in {'videolan.org', 'www.videolan.org'} and path == '/vlc/download-android.html'
            or normalized_name in {'vlc', 'vlc for android'}):
        return 'vlc'
    if (host == 'github.com' and (path == '/moneytoo/player' or path.startswith('/moneytoo/player/'))
            or normalized_name in {'just (video) player', 'just player'}):
        return 'just'
    return None


def image_mime(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    return None


def extract_apk_icon(path):
    try:
        from androguard.core.apk import APK

        with ZipFile(path) as archive:
            metadata = BytesIO()
            with ZipFile(metadata, "w") as package_files:
                for name, limit in (("AndroidManifest.xml", 2 * 1024 * 1024), ("resources.arsc", 16 * 1024 * 1024)):
                    with archive.open(name) as entry:
                        data = entry.read(limit + 1)
                    if len(data) > limit:
                        return None
                    package_files.writestr(name, data)
            package = APK(metadata.getvalue(), raw=True)
            icon_path = package.get_app_icon(max_dpi=640)
            if not icon_path or not icon_path.startswith("res/"):
                return None
            with archive.open(icon_path) as entry:
                data = entry.read(MAX_ICON + 1)
            return data if len(data) <= MAX_ICON and image_mime(data) else None
    except Exception:
        return None


def subscription_page(database, version, config, feed_path, apk_directory, public_port):
    cards = []
    resolver_enabled = bool(database.setting("lanzou_resolver"))
    software_items = list_software(database, apk_directory)
    software_groups = group_software(software_items)
    for group in software_groups:
        first = group[0]
        name = first["name"]
        variants = []
        for index, item in enumerate(group, start=1):
            extension = item["extension"]
            resolved = resolver_enabled and is_lanzou_share(item["url"])
            link = (f'{feed_path.rstrip("/")}/software/{item["id"]}.link' if resolved else
                    item["url"] or f'{feed_path.rstrip("/")}/software/{item["id"]}.{extension}')
            label = f'下载 · {item["size"] / 1024 / 1024:.1f} MB' if item["size"] else "下载"
            variant = item["variant"] or (Path(item["package_filename"]).stem if len(group) > 1 and item["package_filename"] else f"版本 {index}" if len(group) > 1 else "")
            icon = f'{feed_path.rstrip("/")}/software/{item["id"]}.icon' if item["has_icon"] else None
            if not icon and not item["size"]:
                preset = software_icon(name, item["url"])
                icon = f"/static/software-icons/{preset}.png" if preset else None
            variants.append({"item": item, "link": link, "label": label, "variant": variant, "icon": icon,
                             "kind": extension or "link", "target": bool(item["url"]) and not resolved})
        platforms = list(dict.fromkeys(entry["item"]["platform"] for entry in variants if entry["item"]["platform"]))
        initial = next((character.upper() for character in name if character.isalnum()), "↓")
        first_variant = variants[0]
        icon = first_variant["icon"]
        image = f'<img class="software-product-icon" src="{escape(icon)}" alt="" width="64" height="64" loading="lazy">' if icon else ''
        option_html = []
        for entry in variants:
            platform_label = PLATFORMS.get(entry["item"]["platform"], "外部下载")
            option_label = entry["variant"] or platform_label
            option_html.append(
                f'<option value="{entry["item"]["id"]}" data-platform="{escape(entry["item"]["platform"])}" '
                f'data-platform-label="{escape(platform_label)}" data-kind="{escape(entry["kind"])}" '
                f'data-href="{escape(entry["link"])}" data-label="{escape(entry["label"])}" '
                f'data-target="{str(entry["target"]).lower()}" data-icon="{escape(entry["icon"] or "")}">'
                f'{escape(option_label)}</option>'
            )
        options = "".join(option_html)
        kind_label = PLATFORMS.get(first_variant["item"]["platform"], "外部下载")
        description = next((entry["item"]["description"] for entry in variants if entry["item"]["description"]), "")
        description_html = f'<p>{escape(description)}</p>' if description else ""
        selector = (f'<select class="software-version" aria-label="{escape(name)} 版本">{options}</select>'
                    if len(variants) > 1 else f'<span class="software-version-single">{escape(first_variant["variant"])}</span>' if first_variant["variant"] else "")
        link_target = ' target="_blank"' if first_variant["target"] else ''
        platform_attr = f' data-platform="{escape(first_variant["item"]["platform"])}"' if first_variant["item"]["platform"] else ''
        platforms_attr = f' data-platforms="{escape(",".join(platforms))}"'
        cards.append(f'<article data-kind="{escape(first_variant["kind"])}"{platform_attr}{platforms_attr}><div class="software-card-top">'
                     f'<div class="software-icon" aria-hidden="true"><span>{escape(initial)}</span>{image}</div>'
                     f'<div class="software-card-meta"><span class="software-kind">{kind_label}</span>{selector}</div></div><div class="software-info">'
                     f'<h3>{escape(name)}</h3>{description_html}</div>'
                     f'<a class="secondary software-download" href="{escape(first_variant["link"])}"{link_target} rel="noreferrer">{first_variant["label"]}</a></article>')
    template = Path(__file__).with_name("subscription.html").read_text(encoding="utf-8")
    template = (template.replace("__VERSION__", str(version["id"]))
                .replace("__PUBLIC_PORT__", escape(public_port))
                .replace("__SITES__", str(len(config.get("sites") or [])))
                .replace("__SOFTWARE_COUNT__", str(len(software_groups))))
    return HTMLResponse(template.replace("__SOFTWARE__", "".join(cards) or '<p class="library-empty">暂时没有可下载的软件。</p>'))


def register_software(application, api, directory, store):
    apk_directory = directory / "apk"
    upload_lock = asyncio.Lock()

    @api.get("/software/settings/lanzou")
    def get_lanzou_settings(request: Request):
        return {"endpoint": store(request).setting("lanzou_resolver")}

    @api.put("/software/settings/lanzou")
    def save_lanzou_settings(request: Request, body: LanzouSettings):
        endpoint = body.endpoint.strip()
        address = parse_address(endpoint)
        if endpoint and (not address or address.scheme not in ("http", "https") or "?" in endpoint or "#" in endpoint):
            raise HTTPException(422, "请输入 HTTP 或 HTTPS 接口地址，不要附带参数或片段")
        with store(request).connect() as connection:
            connection.execute("UPDATE settings SET value=? WHERE key='lanzou_resolver'", (endpoint,))
        return {"endpoint": endpoint}

    def get_software(database, app_id):
        with database.connect() as connection:
            row = connection.execute("SELECT * FROM tv_apps WHERE id=?", (app_id,)).fetchone()
        if not row:
            raise HTTPException(404, "软件不存在")
        return row

    def get_package(row):
        if not row["apk_key"]:
            raise HTTPException(404, "这个软件只提供外部下载链接")
        path = apk_directory / row["apk_key"]
        if not path.is_file():
            raise HTTPException(404, "安装包不存在，请重新上传")
        return path

    def icon_response(row, cache_control):
        headers = {"Cache-Control": cache_control, "X-Content-Type-Options": "nosniff"}
        if row["custom_icon"] is not None:
            return Response(row["custom_icon"], media_type="image/png", headers=headers)
        if not row["apk_key"]:
            raise HTTPException(404, "图标不存在")
        path = apk_directory / f'{row["apk_key"]}.icon'
        if not path.is_file():
            raise HTTPException(404, "安装包未提供可识别的图片图标")
        with path.open("rb") as icon:
            mime = image_mime(icon.read(12))
        if not mime:
            raise HTTPException(404, "图标不存在")
        return FileResponse(path, media_type=mime, headers=headers)

    @api.get("/software")
    def software(request: Request):
        items = list_software(store(request), apk_directory)
        for item in items:
            preset = software_icon(item["name"], item["url"]) if not item["size"] else None
            item["icon_url"] = (
                f'/api/software/{item["id"]}/icon' if item.pop("has_icon") else
                f'/static/software-icons/{preset}.png' if preset else None
            )
        return {"items": items}

    @api.get("/software/{app_id}/icon")
    def admin_icon(app_id: int, request: Request):
        return icon_response(get_software(store(request), app_id), "private, no-store")

    def set_custom_icon(database, app_id, icon):
        with database.connect() as connection:
            cursor = connection.execute("UPDATE tv_apps SET custom_icon=? WHERE id=?", (icon, app_id))
            if not cursor.rowcount:
                raise HTTPException(404, "软件不存在")
        return {"ok": True}

    @api.put("/software/{app_id}/icon")
    async def upload_icon(app_id: int, request: Request):
        if request.headers.get("content-type") != "application/octet-stream":
            raise HTTPException(415, "请选择图标文件")
        data = bytearray()
        try:
            async with asyncio.timeout(30):
                async for chunk in request.stream():
                    if len(data) + len(chunk) > MAX_CUSTOM_ICON:
                        raise HTTPException(413, "图标最大支持 2 MiB")
                    data.extend(chunk)
        except TimeoutError:
            raise HTTPException(408, "图标上传超时，请重试") from None
        icon = await asyncio.to_thread(normalize_custom_icon, data)
        return set_custom_icon(store(request), app_id, icon)

    @api.delete("/software/{app_id}/icon")
    def remove_icon(app_id: int, request: Request):
        return set_custom_icon(store(request), app_id, None)

    @api.post("/software", status_code=201)
    def add_link(body: SoftwareInput, request: Request):
        name, description, variant = metadata(body.name, body.description, body.variant)
        url, password = download_share(body.url)
        database = store(request)
        with database.connect() as connection:
            cursor = connection.execute("INSERT INTO tv_apps(name, description, url, platform, variant, share_password) VALUES (?, ?, ?, ?, ?, ?)", (name, description, url, link_platform(body.platform), variant, password or ""))
            database.event(connection, "添加电视软件", name)
        return {"id": cursor.lastrowid}

    @api.put("/software/{app_id}")
    def update(app_id: int, body: SoftwareUpdate, request: Request):
        name, description, variant = metadata(body.name, body.description, body.variant)
        database = store(request)
        row = get_software(database, app_id)
        if row["apk_key"] and body.url is not None:
            raise HTTPException(422, "已上传的安装包不支持更改下载链接")
        url, password = (row["url"], None) if body.url is None else download_share(body.url)
        if password is None:
            password = row["share_password"] if url == row["url"] else ""
        platform = row["platform"] if row["apk_key"] or body.platform is None else link_platform(body.platform)
        with database.connect() as connection:
            cursor = connection.execute("UPDATE tv_apps SET name=?, description=?, variant=?, url=?, platform=?, share_password=? WHERE id=?", (name, description, variant, url, platform, password, app_id))
            if not cursor.rowcount:
                raise HTTPException(404, "软件不存在")
            database.event(connection, "编辑电视软件", name)
        return {"ok": True}

    @api.post("/software/apk", status_code=201)
    async def upload(request: Request, name: str, description: str = "", variant: str = ""):
        return await save_package(request, name, description, "apk", APK_TYPE, f"{name}.apk", variant)

    @api.post("/software/package", status_code=201)
    async def upload_package(request: Request, name: str, filename: str, description: str = "", variant: str = ""):
        extension = Path(filename).suffix.lower().removeprefix(".")
        if extension not in PACKAGE_TYPES:
            raise HTTPException(422, "不支持此安装包格式")
        return await save_package(request, name, description, extension, "application/octet-stream", filename, variant)

    async def save_package(request, name, description, extension, media_type, original_filename, variant=""):
        name, description, variant = metadata(name, description, variant)
        original_filename = safe_package_filename(original_filename, extension)
        if request.headers.get("content-type") != media_type:
            raise HTTPException(415, "请选择安装包文件")
        try:
            length = int(request.headers.get("content-length", "0"))
        except ValueError:
            raise HTTPException(400, "无效的文件长度")
        if length > MAX_APK:
            raise HTTPException(413, "安装包最大支持 128 MiB")
        if upload_lock.locked():
            raise HTTPException(409, "正在上传另一个安装包，请稍后重试")
        async with upload_lock:
            with store(request).connect() as connection:
                used = connection.execute("SELECT COALESCE(SUM(size), 0) FROM tv_apps").fetchone()[0]
            allowance = min(MAX_APK, 1024 * 1024 * 1024 - used)
            if allowance <= 0 or length > allowance:
                raise HTTPException(413, "软件库空间不足，请先删除不需要的软件（总上限 1 GiB）")
            apk_directory.mkdir(mode=0o700, exist_ok=True)
            size = 0
            key = f"{uuid.uuid4().hex}.{extension}"
            target = apk_directory / key
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(dir=apk_directory, delete=False) as output:
                    temporary = Path(output.name)
                    try:
                        async with asyncio.timeout(180):
                            async for chunk in request.stream():
                                size += len(chunk)
                                if size > MAX_APK:
                                    raise HTTPException(413, "安装包最大支持 128 MiB")
                                if size > allowance:
                                    raise HTTPException(413, "软件库空间不足，请先删除不需要的软件（总上限 1 GiB）")
                                output.write(chunk)
                    except TimeoutError:
                        raise HTTPException(408, "上传超时，请重试")
                try:
                    if extension == "apk":
                        with ZipFile(temporary) as archive:
                            if not archive.getinfo("AndroidManifest.xml").file_size:
                                raise BadZipFile
                    elif not package_matches(temporary, extension):
                        raise BadZipFile
                except (BadZipFile, KeyError, UnicodeError, ValueError):
                    raise HTTPException(422, "文件内容与安装包格式不符")
                if extension == "apk":
                    icon_data = await asyncio.to_thread(extract_apk_icon, temporary)
                else:
                    icon_data = await asyncio.to_thread(extract_package_icon, temporary, extension)
                temporary.replace(target)
                icon_target = apk_directory / f"{key}.icon"
                database = store(request)
                try:
                    if icon_data:
                        icon_target.write_bytes(icon_data)
                    with database.connect() as connection:
                        cursor = connection.execute("INSERT INTO tv_apps(name, description, url, apk_key, size, package_filename, variant) VALUES (?, ?, '', ?, ?, ?, ?)", (name, description, key, size, original_filename, variant))
                        database.event(connection, "上传电视软件", name)
                except Exception:
                    target.unlink(missing_ok=True)
                    icon_target.unlink(missing_ok=True)
                    raise
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
        return {"id": cursor.lastrowid}

    @api.delete("/software/{app_id}")
    async def delete(app_id: int, request: Request):
        database = store(request)
        row = get_software(database, app_id)
        with database.connect() as connection:
            connection.execute("DELETE FROM tv_apps WHERE id=?", (app_id,))
            database.event(connection, "删除电视软件", row["name"])
        if row["apk_key"]:
            (apk_directory / row["apk_key"]).unlink(missing_ok=True)
            (apk_directory / f'{row["apk_key"]}.icon').unlink(missing_ok=True)
        return {"ok": True}

    def download(app_id, database, extension):
        if extension not in PACKAGE_TYPES:
            raise HTTPException(404, "下载不存在")
        if database.setting("active_publication") == "0":
            raise HTTPException(404, "尚未发布配置")
        row = get_software(database, app_id)
        if not (row["apk_key"] or "").endswith(f".{extension}"):
            raise HTTPException(404, "下载不存在")
        suffix = "AppImage" if extension == "appimage" else extension
        filename = row["package_filename"] or f"iBoxAPI-{app_id}.{suffix}"
        return FileResponse(get_package(row), media_type=APK_TYPE if extension == "apk" else "application/octet-stream", filename=filename)

    async def resolve_download(app_id, database):
        if database.setting("active_publication") == "0":
            raise HTTPException(404, "尚未发布配置")
        row = get_software(database, app_id)
        endpoint = database.setting("lanzou_resolver")
        if not endpoint or not is_lanzou_share(row["url"]):
            raise HTTPException(404, "下载不存在")
        return RedirectResponse(await resolve_share(endpoint, row["url"], row["share_password"]), status_code=302)

    @application.get("/software/{app_id}.link")
    async def public_resolved_download(app_id: int, request: Request):
        database = store(request)
        if database.setting("short_feed") != "1":
            raise HTTPException(404, "下载不存在")
        return await resolve_download(app_id, database)

    @application.get("/tvbox/{token}.json/software/{app_id}.link")
    async def token_resolved_download(token: str, app_id: int, request: Request):
        database = store(request)
        if not hmac.compare_digest(token.encode(), database.setting("token").encode()):
            raise HTTPException(404, "下载不存在")
        return await resolve_download(app_id, database)

    @application.get("/software/{app_id}.{extension}")
    def public_download(app_id: int, extension: str, request: Request):
        database = store(request)
        if database.setting("short_feed") != "1":
            raise HTTPException(404, "下载不存在")
        return published_icon(app_id, database) if extension == "icon" else download(app_id, database, extension)

    @application.get("/tvbox/{token}.json/software/{app_id}.{extension}")
    def token_download(token: str, app_id: int, extension: str, request: Request):
        database = store(request)
        if not hmac.compare_digest(token.encode(), database.setting("token").encode()):
            raise HTTPException(404, "下载不存在")
        return published_icon(app_id, database) if extension == "icon" else download(app_id, database, extension)

    def published_icon(app_id, database):
        if database.setting("active_publication") == "0":
            raise HTTPException(404, "图标不存在")
        return icon_response(get_software(database, app_id), "no-cache")
