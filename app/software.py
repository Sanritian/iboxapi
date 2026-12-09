import asyncio
import hmac
import os
import tempfile
import uuid
from html import escape
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import BadZipFile, ZipFile

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field


MAX_APK = 128 * 1024 * 1024
APK_TYPE = "application/vnd.android.package-archive"


class SoftwareDetails(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=300)


class SoftwareInput(SoftwareDetails):
    url: str = Field(min_length=1, max_length=2048)


class SoftwareUpdate(SoftwareDetails):
    url: str | None = Field(default=None, max_length=2048)


def metadata(name, description):
    if not name.strip() or len(name) > 100 or len(description) > 300:
        raise HTTPException(422, "名称必填且最多 100 字，说明最多 300 字")
    return name.strip(), description.strip()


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


def list_software(database):
    with database.connect() as connection:
        rows = connection.execute("SELECT id, name, description, url, size FROM tv_apps ORDER BY id DESC")
        return [dict(row) for row in rows]


def subscription_page(database, version, config, feed_path):
    cards = []
    software_items = list_software(database)
    for item in software_items:
        link = item["url"] or f'{feed_path.rstrip("/")}/software/{item["id"]}.apk'
        label = f'下载 APK · {item["size"] / 1024 / 1024:.1f} MB' if item["size"] else "打开下载页 ↗"
        kind, kind_label = ("apk", "APK 安装包") if item["size"] else ("link", "外部下载")
        description = f'<p>{escape(item["description"])}</p>' if item["description"] else ""
        cards.append(f'<article data-kind="{kind}"><div class="software-info"><span class="software-kind">{kind_label}</span>'
                     f'<h3>{escape(item["name"])}</h3>{description}</div>'
                     f'<a class="secondary" href="{escape(link)}" rel="noreferrer">{label}</a></article>')
    template = Path(__file__).with_name("subscription.html").read_text(encoding="utf-8")
    template = (template.replace("__VERSION__", str(version["id"]))
                .replace("__SITES__", str(len(config.get("sites") or [])))
                .replace("__SOFTWARE_COUNT__", str(len(software_items))))
    return HTMLResponse(template.replace("__SOFTWARE__", "".join(cards) or '<p class="library-empty">暂时没有可下载的软件。</p>'))


def register_software(application, api, directory, store):
    apk_directory = directory / "apk"
    upload_lock = asyncio.Lock()

    def get_software(database, app_id):
        with database.connect() as connection:
            row = connection.execute("SELECT * FROM tv_apps WHERE id=?", (app_id,)).fetchone()
        if not row:
            raise HTTPException(404, "软件不存在")
        return row

    def get_apk(row):
        if not row["apk_key"]:
            raise HTTPException(404, "这个软件只提供外部下载链接")
        path = apk_directory / row["apk_key"]
        if not path.is_file():
            raise HTTPException(404, "APK 文件不存在，请重新上传")
        return path

    @api.get("/software")
    def software(request: Request):
        return {"items": list_software(store(request))}

    @api.post("/software", status_code=201)
    def add_link(body: SoftwareInput, request: Request):
        name, description = metadata(body.name, body.description)
        url = download_url(body.url)
        database = store(request)
        with database.connect() as connection:
            cursor = connection.execute("INSERT INTO tv_apps(name, description, url) VALUES (?, ?, ?)", (name, description, url))
            database.event(connection, "添加电视软件", name)
        return {"id": cursor.lastrowid}

    @api.put("/software/{app_id}")
    def update(app_id: int, body: SoftwareUpdate, request: Request):
        name, description = metadata(body.name, body.description)
        database = store(request)
        row = get_software(database, app_id)
        if row["apk_key"] and body.url is not None:
            raise HTTPException(422, "已上传的 APK 不支持更改下载链接")
        url = "" if row["apk_key"] else download_url(body.url)
        with database.connect() as connection:
            cursor = connection.execute("UPDATE tv_apps SET name=?, description=?, url=? WHERE id=?", (name, description, url, app_id))
            if not cursor.rowcount:
                raise HTTPException(404, "软件不存在")
            database.event(connection, "编辑电视软件", name)
        return {"ok": True}

    @api.post("/software/apk", status_code=201)
    async def upload(request: Request, name: str, description: str = ""):
        name, description = metadata(name, description)
        if request.headers.get("content-type") != APK_TYPE:
            raise HTTPException(415, "请选择 APK 文件")
        try:
            length = int(request.headers.get("content-length", "0"))
        except ValueError:
            raise HTTPException(400, "无效的文件长度")
        if length > MAX_APK:
            raise HTTPException(413, "APK 最大支持 128 MiB")
        if upload_lock.locked():
            raise HTTPException(409, "正在上传另一个 APK，请稍后重试")
        async with upload_lock:
            with store(request).connect() as connection:
                used = connection.execute("SELECT COALESCE(SUM(size), 0) FROM tv_apps").fetchone()[0]
            allowance = min(MAX_APK, 1024 * 1024 * 1024 - used)
            if allowance <= 0 or length > allowance:
                raise HTTPException(413, "APK 库空间不足，请先删除不需要的软件（总上限 1 GiB）")
            apk_directory.mkdir(mode=0o700, exist_ok=True)
            size = 0
            key = uuid.uuid4().hex + ".apk"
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
                                    raise HTTPException(413, "APK 最大支持 128 MiB")
                                if size > allowance:
                                    raise HTTPException(413, "APK 库空间不足，请先删除不需要的软件（总上限 1 GiB）")
                                output.write(chunk)
                    except TimeoutError:
                        raise HTTPException(408, "上传超时，请重试")
                try:
                    with ZipFile(temporary) as archive:
                        if not archive.getinfo("AndroidManifest.xml").file_size:
                            raise BadZipFile
                except (BadZipFile, KeyError, UnicodeError, ValueError):
                    raise HTTPException(422, "文件不是有效的单个 APK")
                temporary.replace(target)
                database = store(request)
                try:
                    with database.connect() as connection:
                        cursor = connection.execute("INSERT INTO tv_apps(name, description, url, apk_key, size) VALUES (?, ?, '', ?, ?)", (name, description, key, size))
                        database.event(connection, "上传电视软件", name)
                except Exception:
                    target.unlink(missing_ok=True)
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
        return {"ok": True}

    def download(app_id, database):
        if database.setting("active_publication") == "0":
            raise HTTPException(404, "尚未发布配置")
        return FileResponse(get_apk(get_software(database, app_id)), media_type=APK_TYPE, filename=f"iBoxAPI-{app_id}.apk")

    @application.get("/software/{app_id}.apk")
    def public_download(app_id: int, request: Request):
        database = store(request)
        if database.setting("short_feed") != "1":
            raise HTTPException(404, "下载不存在")
        return download(app_id, database)

    @application.get("/tvbox/{token}.json/software/{app_id}.apk")
    def token_download(token: str, app_id: int, request: Request):
        database = store(request)
        if not hmac.compare_digest(token.encode(), database.setting("token").encode()):
            raise HTTPException(404, "下载不存在")
        return download(app_id, database)
