import asyncio
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
from collections import OrderedDict, deque
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError

from app.adapters import ADAPTERS
from app.models import AccountInput, BatchDeleteInput, BatchInput, ImportInput, LiveSourceInput, LiveSourceUpdate, LoginInput, SetupInput, SourceInput, SubscriptionInput, SubscriptionLinkInput, ToggleInput
from app.network import detection_error
from app import subscription_sync as sync
from app.models import SubscriptionSyncInput
from app.storage import Store
from app.subscriptions import monitor_links, read_subscription
from app.software import list_software, register_software, subscription_page
from app.tvbox import config_parts, edit_source_record, import_live_source, import_source, live_identity, preserve_source_name, published_site, relative_references, shared_spider_package, site_plugin_package, split_live_sources


STATIC = Path(__file__).parent / "static"
SOFTWARE_ICON_UPLOAD = re.compile(r"/api/software/[0-9]+/icon")


def password_hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1)


def has_business_data(store):
    with store.connect() as connection:
        for table in ("sources", "live_sources", "subscription_links", "subscription_sync", "subscription_import_previews", "subscription_sources", "publications", "tv_apps", "events"):
            if connection.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
                return True
    return False


def write_bootstrap_password(path, password):
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w") as handle:
        handle.write(password + "\n")
    os.chmod(path, 0o600)


def create_app(data_dir: str | None = None, admin_password: str | None = None):
    directory = Path(data_dir or os.environ.get("DATA_DIR", "data"))
    public_port = os.environ.get("TVBOX_PUBLIC_PORT", "").strip()
    if public_port and (not re.fullmatch(r"[0-9]{1,5}", public_port) or not 1 <= int(public_port) <= 65535):
        raise ValueError("TVBOX_PUBLIC_PORT must be empty or a port from 1 to 65535")
    secure_cookie = os.environ.get("COOKIE_SECURE", "false").lower() == "true"
    legacy_password_file = directory / "bootstrap-password"

    @asynccontextmanager
    async def lifespan(application):
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        application.state.store = Store(str(directory / "boxapi.sqlite3"))
        application.state.credentials = None
        application.state.setup_required = False
        application.state.legacy_bootstrap = False
        saved = application.state.store.setting("admin_credentials")
        configured_password = admin_password or os.environ.get("ADMIN_PASSWORD")
        if saved:
            username, salt_hex, hash_hex = json.loads(saved)
            application.state.credentials = (username, bytes.fromhex(salt_hex), bytes.fromhex(hash_hex))
        elif configured_password:
            if len(configured_password) < 12:
                raise RuntimeError("管理员密码至少需要 12 个字符")
            salt = secrets.token_bytes(16)
            application.state.credentials = ("admin", salt, password_hash(configured_password, salt))
        elif legacy_password_file.exists():
            password = legacy_password_file.read_text().strip()
            if len(password) < 12:
                raise RuntimeError("管理员密码至少需要 12 个字符")
            salt = secrets.token_bytes(16)
            application.state.credentials = ("admin", salt, password_hash(password, salt))
            application.state.legacy_bootstrap = True
        elif has_business_data(application.state.store):
            password = secrets.token_urlsafe(24)
            write_bootstrap_password(legacy_password_file, password)
            salt = secrets.token_bytes(16)
            application.state.credentials = ("admin", salt, password_hash(password, salt))
            application.state.legacy_bootstrap = True
        else:
            application.state.setup_required = True
        with application.state.store.connect() as connection:
            connection.execute("DELETE FROM sessions")
        application.state.attempts = OrderedDict()
        application.state.setup_lock = asyncio.Lock()
        application.state.login_slots = asyncio.Semaphore(2)
        application.state.check_slots = asyncio.Semaphore(4)
        application.state.subscription_wake = asyncio.Event()
        monitor = asyncio.create_task(monitor_links(application.state.store, application.state.check_slots, application.state.subscription_wake))
        try:
            yield
        finally:
            monitor.cancel()
            with suppress(asyncio.CancelledError):
                await monitor

    application = FastAPI(title="iBoxAPI · 源控制台", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @application.middleware("http")
    async def guard(request: Request, call_next):
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            if request.headers.get("X-BoxAPI") != "1":
                return JSONResponse({"detail": "缺少安全请求头"}, status_code=403)
            path = request.scope["path"].removeprefix(request.scope.get("root_path", ""))
            streamed_upload = (
                (request.method == "POST" and path in {"/api/software/apk", "/api/software/package"})
                or (request.method == "PUT" and SOFTWARE_ICON_UPLOAD.fullmatch(path))
            )
            if not streamed_upload:
                body = bytearray()
                async for chunk in request.stream():
                    if len(body) + len(chunk) > 2_000_000:
                        return JSONResponse({"detail": "请求超过 2 MB 限制"}, status_code=413)
                    body.extend(chunk)
                request._body = bytes(body)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        response.headers["Cache-Control"] = "no-store"
        return response

    @application.exception_handler(RequestValidationError)
    async def validation_error(request, error):
        return JSONResponse({"detail": "字段校验失败", "fields": [{"field": ".".join(str(part) for part in entry["loc"]), "message": entry["msg"]} for entry in error.errors()]}, status_code=422)

    def store(request: Request) -> Store:
        return request.app.state.store

    def authenticated(request: Request):
        token = request.cookies.get("boxapi_session", "")
        digest = hashlib.sha256(token.encode()).hexdigest()
        with store(request).connect() as connection:
            row = connection.execute("SELECT expires FROM sessions WHERE token=?", (digest,)).fetchone()
        if not row or row["expires"] <= time.time():
            raise HTTPException(401, "请先登录")

    def require_source(database, source_id):
        with database.connect() as connection:
            row = connection.execute("SELECT * FROM sources WHERE id=?", (source_id,)).fetchone()
        if not row:
            raise HTTPException(404, "影视源不存在")
        return database.source(row)

    api = APIRouter(prefix="/api", dependencies=[Depends(authenticated)])

    @application.get("/healthz")
    def health(request: Request):
        with store(request).connect() as connection:
            connection.execute("SELECT 1")
        return {"status": "ok"}

    def track_auth_attempt(request):
        state = request.app.state
        client = request.client.host if request.client else "unknown"
        attempts = state.attempts
        history = attempts.setdefault(client, deque())
        attempts.move_to_end(client)
        while len(attempts) > 1000:
            attempts.popitem(last=False)
        now = time.monotonic()
        while history and now - history[0] >= 300:
            history.popleft()
        if len(history) >= 10:
            raise HTTPException(429, "尝试过于频繁，请 5 分钟后重试")
        history.append(now)
        return history

    def start_session(response, database):
        token = secrets.token_urlsafe(32)
        with database.connect() as connection:
            connection.execute("DELETE FROM sessions WHERE expires <= ?", (time.time(),))
            connection.execute("INSERT INTO sessions VALUES (?, ?)", (hashlib.sha256(token.encode()).hexdigest(), time.time() + 43200))
        response.set_cookie("boxapi_session", token, httponly=True, secure=secure_cookie, samesite="strict", max_age=43200)

    @application.get("/auth/status")
    def auth_status(request: Request):
        state = request.app.state
        return {"setup_required": state.setup_required, "legacy_bootstrap": state.legacy_bootstrap}

    @application.post("/auth/setup")
    async def setup_admin(body: SetupInput, request: Request, response: Response):
        state = request.app.state
        if not state.setup_required or state.credentials is not None:
            raise HTTPException(409, "管理员账号已初始化，请登录")
        if body.password != body.confirm_password:
            raise HTTPException(400, "两次输入的密码不一致")
        history = track_auth_attempt(request)
        async with state.setup_lock:
            if not state.setup_required or state.credentials is not None:
                raise HTTPException(409, "管理员账号已初始化，请登录")
            salt = secrets.token_bytes(16)
            async with state.login_slots:
                derived = await asyncio.to_thread(password_hash, body.password, salt)
            database = store(request)
            serialized = json.dumps([body.username, salt.hex(), derived.hex()])
            with database.connect() as connection:
                cursor = connection.execute("UPDATE settings SET value=? WHERE key='admin_credentials' AND value=''", (serialized,))
                if cursor.rowcount != 1:
                    raise HTTPException(409, "管理员账号已初始化，请登录")
                database.event(connection, "初始化管理员", f"管理员账号 {body.username} 已创建")
            state.credentials = (body.username, salt, derived)
            state.setup_required = False
            history.clear()
            start_session(response, database)
        return {"ok": True}

    @application.post("/auth/login")
    async def login(body: LoginInput, request: Request, response: Response):
        state = request.app.state
        if state.setup_required or state.credentials is None:
            raise HTTPException(409, "请先初始化管理员账号")
        history = track_auth_attempt(request)
        credentials = state.credentials
        username, salt, expected = credentials
        async with state.login_slots:
            derived = await asyncio.to_thread(password_hash, body.password, salt)
        matches = hmac.compare_digest(derived, expected)
        if not matches or username != body.username or credentials is not state.credentials:
            raise HTTPException(401, "账号或密码不正确")
        history.clear()
        start_session(response, store(request))
        return {"ok": True}

    @api.get("/session")
    def session():
        return {"ok": True}

    @api.get("/account")
    def account(request: Request):
        return {"username": request.app.state.credentials[0]}

    @api.put("/account")
    async def update_account(body: AccountInput, request: Request, response: Response):
        state = request.app.state
        history = track_auth_attempt(request)
        credentials = state.credentials
        username, salt, expected = credentials
        async with state.login_slots:
            derived = await asyncio.to_thread(password_hash, body.current_password, salt)
            if not hmac.compare_digest(derived, expected):
                raise HTTPException(400, "当前密码不正确")
            if body.password is not None:
                salt = secrets.token_bytes(16)
                expected = await asyncio.to_thread(password_hash, body.password, salt)
        authenticated(request)
        if credentials is not state.credentials:
            raise HTTPException(409, "账号设置已更新，请重试")
        history.clear()
        if body.username == username and body.password is None:
            return {"changed": False}
        database = store(request)
        with database.connect() as connection:
            connection.execute("UPDATE settings SET value=? WHERE key='admin_credentials'", (json.dumps([body.username, salt.hex(), expected.hex()]),))
            connection.execute("DELETE FROM sessions")
            database.event(connection, "修改管理员凭据", "旧登录会话已失效")
        state.credentials = (body.username, salt, expected)
        state.legacy_bootstrap = False
        with suppress(OSError):
            legacy_password_file.unlink(missing_ok=True)
        response.delete_cookie("boxapi_session", secure=secure_cookie, httponly=True, samesite="strict")
        return {"changed": True}

    @api.post("/logout")
    def logout(request: Request, response: Response):
        digest = hashlib.sha256(request.cookies.get("boxapi_session", "").encode()).hexdigest()
        with store(request).connect() as connection:
            connection.execute("DELETE FROM sessions WHERE token=?", (digest,))
        response.delete_cookie("boxapi_session", secure=secure_cookie, httponly=True, samesite="strict")
        return {"ok": True}

    @api.get("/overview")
    def overview(request: Request):
        with store(request).connect() as connection:
            total = connection.execute("SELECT COUNT(*) FROM sources").fetchone()[0]
            enabled = connection.execute("SELECT COUNT(*) FROM sources WHERE json_extract(body, '$.enabled')=1").fetchone()[0]
            live_total, live_enabled = connection.execute("SELECT COUNT(*), COALESCE(SUM(enabled), 0) FROM live_sources").fetchone()
            link_total = connection.execute("SELECT COUNT(*) FROM subscription_links").fetchone()[0]
            groups = [row[0] for row in connection.execute("SELECT DISTINCT json_extract(body, '$.group') FROM sources ORDER BY 1")]
            events = [dict(row) for row in connection.execute("SELECT * FROM events ORDER BY id DESC LIMIT 15")]
        software_items = list_software(store(request), directory / "apk")
        software_total = len({(item["name"], item["platform"]) for item in software_items})
        return {"total": total, "enabled": enabled, "live_total": live_total, "live_enabled": live_enabled,
                "link_total": link_total, "software_total": software_total, "groups": groups, "events": events}

    @api.get("/sources")
    def sources(request: Request, q: str = Query(default="", max_length=100), group: str = Query(default="", max_length=60), page: int = Query(default=1, ge=1), size: int = Query(default=25, ge=1, le=100)):
        conditions = ["(instr(lower(json_extract(body, '$.name')), lower(?)) > 0 OR instr(lower(key), lower(?)) > 0)"]
        parameters = [q, q]
        if group:
            conditions.append("json_extract(body, '$.group')=?")
            parameters.append(group)
        where = " AND ".join(conditions)
        database = store(request)
        with database.connect() as connection:
            total = connection.execute(f"SELECT COUNT(*) FROM sources WHERE {where}", parameters).fetchone()[0]
            rows = connection.execute(f"SELECT * FROM sources WHERE {where} ORDER BY json_extract(body, '$.order'), id LIMIT ? OFFSET ?", [*parameters, size, (page - 1) * size]).fetchall()
        return {"items": [database.source(row) for row in rows], "total": total, "page": page, "size": size}

    @api.post("/sources", status_code=201)
    def add_source(body: SourceInput, request: Request):
        database = store(request)
        try:
            with database.connect() as connection:
                cursor = connection.execute("INSERT INTO sources(key, body) VALUES (?, ?)", (body.key, body.model_dump_json()))
                source_id = cursor.lastrowid
                database.event(connection, "新增源", body.name)
        except sqlite3.IntegrityError as error:
            raise HTTPException(409, "源标识已存在") from error
        return require_source(database, source_id)

    @api.put("/sources/{source_id}")
    def edit_source(source_id: int, body: SourceInput, request: Request):
        database = store(request)
        try:
            with database.connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute("SELECT body FROM sources WHERE id=?", (source_id,)).fetchone()
                if not row:
                    raise HTTPException(404, "影视源不存在")
                changes = edit_source_record(json.loads(row[0]), body.model_dump())
                connection.execute("UPDATE sources SET key=?, body=?, updated_at=CURRENT_TIMESTAMP, health='未检测' WHERE id=?", (body.key, json.dumps(changes, ensure_ascii=False), source_id))
                database.event(connection, "更新源", body.name)
        except sqlite3.IntegrityError as error:
            raise HTTPException(409, "源标识已存在") from error
        return require_source(database, source_id)

    @api.delete("/sources/{source_id}")
    def delete_source(source_id: int, request: Request):
        database = store(request)
        with database.connect() as connection:
            row = connection.execute("DELETE FROM sources WHERE id=? RETURNING json_extract(body, '$.name')", (source_id,)).fetchone()
            if row is None:
                raise HTTPException(404, "影视源不存在")
            database.event(connection, "删除源", row[0])
        return {"ok": True}

    @api.post("/sources/batch")
    def batch(body: BatchInput, request: Request):
        database = store(request)
        ids = list(dict.fromkeys(body.ids))
        placeholders = ",".join("?" for _ in ids)
        with database.connect() as connection:
            updated = connection.execute(
                f"UPDATE sources SET body=json_set(body, '$.enabled', json(?)), updated_at=CURRENT_TIMESTAMP WHERE id IN ({placeholders})",
                [json.dumps(body.enabled), *ids],
            ).rowcount
            if updated != len(ids):
                raise HTTPException(404, "部分源已不存在，请刷新后重试")
            database.event(connection, "批量启用" if body.enabled else "批量停用", f"{len(ids)} 个源")
        return {"updated": len(ids)}

    @api.post("/sources/batch-delete")
    def batch_delete(body: BatchDeleteInput, request: Request):
        database = store(request)
        ids = list(dict.fromkeys(body.ids))
        placeholders = ",".join("?" for _ in ids)
        with database.connect() as connection:
            deleted = connection.execute(f"DELETE FROM sources WHERE id IN ({placeholders})", ids).rowcount
            if deleted != len(ids):
                raise HTTPException(404, "部分源已不存在，本次未删除任何源，请刷新后重试")
            database.event(connection, "批量删除源", f"{deleted} 个源")
        return {"deleted": deleted}

    @api.post("/sources/{source_id}/check")
    async def check(source_id: int, request: Request):
        database = store(request)
        with database.connect() as connection:
            row = connection.execute("SELECT body FROM sources WHERE id=?", (source_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "影视源不存在")
        source = json.loads(row["body"])
        if source["type"] == 3:
            raise HTTPException(422, "插件源只发布配置，请在 TVBox 客户端验证")
        try:
            async with request.app.state.check_slots:
                result = await ADAPTERS[source["type"]].check(source)
        except Exception as error:
            result = detection_error(error)
        with database.connect() as connection:
            updated = connection.execute("UPDATE sources SET health=? WHERE id=? AND body=?", (result, source_id, row["body"]))
            if not updated.rowcount:
                raise HTTPException(409, "检测期间影视源已更改或删除，请刷新后重试")
            database.event(connection, "源检测", f"{source['name']} · {result}")
        return {"health": result, "playback_verified": False}

    @api.get("/live-sources")
    def live_sources(request: Request):
        with store(request).connect() as connection:
            return Store.live_sources(connection)

    @api.post("/live-sources", status_code=201)
    def add_live_source(body: LiveSourceInput, request: Request):
        entry = {"name": body.name, "type": 0, "url": body.url}
        database = store(request)
        with database.connect() as connection:
            cursor = connection.execute("INSERT INTO live_sources(body, enabled) VALUES (?, ?)", (json.dumps(entry, ensure_ascii=False), body.enabled))
            database.event(connection, "添加直播源", body.name)
        return {"id": cursor.lastrowid, "enabled": body.enabled, "entry": entry}

    @api.patch("/live-sources/{source_id}")
    def update_live_source(source_id: int, body: LiveSourceUpdate, request: Request):
        database = store(request)
        with database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT body, enabled FROM live_sources WHERE id=?", (source_id,)).fetchone()
            if row is None:
                raise HTTPException(404, "直播源不存在")
            entry = json.loads(row["body"])
            changes = body.model_dump(exclude_unset=True)
            enabled = changes.pop("enabled", bool(row["enabled"]))
            for field, value in changes.items():
                if value:
                    entry[field] = value
                else:
                    entry.pop(field, None)
            connection.execute("UPDATE live_sources SET body=?, enabled=? WHERE id=?", (json.dumps(entry, ensure_ascii=False), enabled, source_id))
            database.event(connection, "更新直播源", f"直播源 #{source_id}")
        return {"id": source_id, "enabled": enabled, "entry": entry}

    @api.delete("/live-sources/{source_id}")
    def delete_live_source(source_id: int, request: Request):
        database = store(request)
        with database.connect() as connection:
            if not connection.execute("DELETE FROM live_sources WHERE id=?", (source_id,)).rowcount:
                raise HTTPException(404, "直播源不存在")
            database.event(connection, "删除直播源", f"直播源 #{source_id}")
        return {"ok": True}

    @api.post("/import")
    def import_config(body: ImportInput, request: Request):
        database = store(request)
        link_id = None
        upstream = None
        if body.import_token is not None:
            with database.connect() as connection:
                saved = connection.execute('SELECT link_id, config, expires FROM subscription_import_previews WHERE token=?', (body.import_token,)).fetchone()
            if not body.apply or not saved or saved['expires'] <= time.time():
                raise HTTPException(409, "订阅导入预览已失效，请重新检查")
            link_id = saved['link_id']
            body = body.model_copy(update={'config': json.loads(saved['config'])})
        try:
            entries, globals_, single_feed = config_parts(body.config)
            spider = (globals_ or {}).get("spider") if single_feed else None
            live_entries, globals_, live_backup = split_live_sources(body.config, globals_, single_feed)
            if link_id is not None:
                upstream, _ = sync.upstream_items(body.config)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        selected = None if body.selected_indices is None else set(body.selected_indices)
        if selected and max(selected) > len(entries):
            raise HTTPException(422, "所选条目不在配置中，请重新检查导入内容")
        live_selected = None if body.selected_live_indices is None else set(body.selected_live_indices)
        if live_selected and max(live_selected) > len(live_entries):
            raise HTTPException(422, "所选直播源不在配置中，请重新检查导入内容")
        if not body.include_globals:
            globals_ = None
        validated, errors, seen = [], [], set()
        for index, entry in enumerate(entries, 1):
            if selected is not None and index not in selected:
                continue
            try:
                source = import_source(entry, index, single_feed, spider)
                if source["key"] in seen:
                    raise ValueError("导入文件中存在重复源标识")
                seen.add(source["key"])
                validated.append((index, source))
            except ValidationError:
                errors.append({"index": index, "message": "检查名称、key、源类型和 api；普通采集源须使用 HTTP(S)"})
            except ValueError as error:
                errors.append({"index": index, "message": str(error)})
        live_validated, live_errors = [], []
        for index, value in enumerate(live_entries, 1):
            if live_selected is not None and index not in live_selected:
                continue
            try:
                entry, enabled = import_live_source(value, live_backup)
                identity = live_identity(entry)
                live_validated.append((index, entry, enabled, identity))
            except ValueError as error:
                live_errors.append({"index": index, "message": str(error)})
        if body.apply:
            if errors or live_errors:
                raise HTTPException(422, "存在无效条目，未写入任何源；请先修正预览中的错误")
            if not validated and not live_validated and globals_ is None:
                raise HTTPException(422, "请至少选择一个影视源、直播源或全局配置")
        with database.connect() as connection:
            if body.apply:
                connection.execute("BEGIN IMMEDIATE")
            existing_rows = {row["key"]: row["body"] for row in connection.execute("SELECT key, body FROM sources")}
            existing = set(existing_rows)
            updated = sum(source["key"] in existing for _, source in validated)
            existing_live = {}
            if live_validated:
                for source in Store.live_sources(connection):
                    existing_live.setdefault(live_identity(source["entry"]), deque()).append(source)
            live_rows = [
                (index, entry, enabled, existing_live[identity].popleft() if existing_live.get(identity) else None)
                for index, entry, enabled, identity in live_validated
            ]
            live_updated = sum(original is not None for _, _, _, original in live_rows)
            existing_globals = json.loads(connection.execute("SELECT value FROM settings WHERE key='tvbox_globals'").fetchone()[0])
            if body.apply:
                if link_id is not None:
                    consumed = connection.execute('DELETE FROM subscription_import_previews WHERE link_id=? AND token=? AND expires>?',
                                                  (link_id, body.import_token, time.time())).rowcount
                    if not consumed:
                        raise HTTPException(409, "订阅导入预览已失效，请重新检查")
                    selected_keys = {'vod': [source['key'] for _, source in validated],
                                     'live': [sync.live_key(entry) for _, entry, _, _ in live_rows]}
                    if any(upstream[kind].get(key) is not None for kind, keys in selected_keys.items() for key in keys):
                        sync.start_tracking(connection, link_id, upstream, {
                            kind: [key for key in keys if upstream[kind].get(key) is not None] for kind, keys in selected_keys.items()})
                for _, source in validated:
                    key = source['key']
                    original_body = existing_rows.get(key)
                    if original_body is not None:
                        source = preserve_source_name(source, json.loads(original_body).get('name'))
                    local_id = connection.execute("INSERT INTO sources(key, body) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET body=excluded.body, updated_at=CURRENT_TIMESTAMP, health='未检测' RETURNING id", (key, json.dumps(source, ensure_ascii=False))).fetchone()[0]
                    fields = upstream['vod'].get(key) if upstream else None
                    if fields is not None:
                        sync.track(connection, link_id, 'vod', key, local_id, fields)
                    else:
                        sync.untrack(connection, 'vod', local_id)
                for _, entry, enabled, original in live_rows:
                    encoded = json.dumps(entry, ensure_ascii=False)
                    if original:
                        connection.execute("UPDATE live_sources SET body=?, enabled=? WHERE id=?", (encoded, enabled if live_backup else original["enabled"], original["id"]))
                        local_id = original['id']
                    else:
                        local_id = connection.execute("INSERT INTO live_sources(body, enabled) VALUES (?, ?)", (encoded, enabled)).lastrowid
                    key = sync.live_key(entry) if upstream else None
                    fields = upstream['live'].get(key) if upstream else None
                    if fields is not None:
                        sync.track(connection, link_id, 'live', key, local_id, fields)
                    else:
                        sync.untrack(connection, 'live', local_id)
                if globals_ is not None:
                    connection.execute("UPDATE settings SET value=? WHERE key='tvbox_globals'", (json.dumps(globals_, ensure_ascii=False),))
                database.event(connection, "导入配置", f"影视源：新增 {len(validated) - updated}，覆盖 {updated}；直播源：新增 {len(live_validated) - live_updated}，覆盖 {live_updated}")
        return {
            "created": len(validated) - updated, "updated": updated, "errors": errors, "applied": body.apply,
            "format": "tvbox" if single_feed else "backup",
            "global_fields": sorted(globals_) if globals_ is not None else None,
            "removed_global_fields": sorted(existing_globals.keys() - globals_.keys()) if globals_ is not None else [],
            "plugins": sum(source["type"] == 3 for _, source in validated),
            "bound_plugins": sum(source["type"] == 3 and bool(site_plugin_package(source.get("site", {}))) for _, source in validated),
            "unbound_csp_plugins": sum(source["type"] == 3 and source["api"].startswith("csp_") and not site_plugin_package(source.get("site", {})) for _, source in validated),
            "items": [] if body.apply else [
                {"index": index, "key": source["key"], "name": source["name"], "type": source["type"], "overwrite": source["key"] in existing}
                for index, source in validated
            ],
            "live_count": len(live_validated), "live_created": len(live_validated) - live_updated, "live_updated": live_updated,
            "live_errors": live_errors,
            "live_items": [] if body.apply else [
                {"index": index, "name": entry.get("name"), "url": entry.get("url"), "enabled": enabled if live_backup or not original else original["enabled"], "overwrite": original is not None}
                for index, entry, enabled, original in live_rows
            ],
            "relative_paths": relative_references(body.config),
            "note": "同标识的源会更新内容并保留现有名称，其他源会保留。只更新草稿，不会自动发布。",
        }

    @api.get("/subscription-links")
    def subscription_links(request: Request, ready: bool = False):
        with store(request).connect() as connection:
            if ready:
                rows = connection.execute("SELECT id, name, url FROM subscription_links WHERE status='ready' ORDER BY id DESC")
            else:
                rows = connection.execute("""SELECT links.*, (SELECT COUNT(*) FROM subscription_sources AS sources
                    WHERE sources.link_id=links.id) AS tracked_count FROM subscription_links AS links ORDER BY links.id DESC""")
            return [dict(row) for row in rows]

    @api.post("/subscription-links", status_code=201)
    async def add_subscription_link(body: SubscriptionLinkInput, request: Request):
        with store(request).connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if connection.execute("SELECT 1 FROM subscription_links WHERE url=?", (body.url,)).fetchone():
                raise HTTPException(409, "这个地址已在接口源库中")
            if connection.execute("SELECT COUNT(*) FROM subscription_links").fetchone()[0] >= 200:
                raise HTTPException(422, "接口源库最多保存 200 个地址")
            cursor = connection.execute("INSERT INTO subscription_links(name, url) VALUES (?, ?)", (body.name, body.url))
        request.app.state.subscription_wake.set()
        return {"id": cursor.lastrowid}

    @api.post("/subscription-links/{link_id}/check", status_code=202)
    async def queue_subscription_link(link_id: int, request: Request):
        with store(request).connect() as connection:
            if not connection.execute("UPDATE subscription_links SET status='pending', detail='', checked_at=NULL WHERE id=?", (link_id,)).rowcount:
                raise HTTPException(404, "接口地址不存在")
        request.app.state.subscription_wake.set()
        return {"ok": True}

    @api.delete("/subscription-links/{link_id}")
    def remove_subscription_link(link_id: int, request: Request):
        with store(request).connect() as connection:
            if not connection.execute("DELETE FROM subscription_links WHERE id=?", (link_id,)).rowcount:
                raise HTTPException(404, "接口地址不存在")
        return {"ok": True}

    @api.post("/import/subscription")
    async def preview_subscription(body: SubscriptionInput, request: Request):
        config = await fetch_import_subscription(body.url, request)
        result = await asyncio.to_thread(import_config, ImportInput(config=config), request)
        return {"config": config, "preview": result}

    async def fetch_import_subscription(url, request):
        async with request.app.state.check_slots:
            try:
                return await read_subscription(url)
            except Exception as error:
                message = detection_error(error).removeprefix("检测失败：")
                raise HTTPException(422, f"无法导入订阅：{message}") from error

    @api.post('/subscription-links/{link_id}/import-preview')
    async def preview_link_import(link_id: int, request: Request):
        database = store(request)
        with database.connect() as connection:
            url = sync.get_link(connection, link_id)['url']
        config = await fetch_import_subscription(url, request)
        result = await asyncio.to_thread(import_config, ImportInput(config=config), request)
        if result['format'] != 'tvbox':
            raise HTTPException(422, '接口地址未返回 TVBox 单仓配置')
        token = secrets.token_urlsafe(32)
        def save_preview():
            with database.connect() as connection:
                connection.execute('BEGIN IMMEDIATE')
                sync.get_link(connection, link_id)
                connection.execute('''INSERT INTO subscription_import_previews(link_id, token, config, expires) VALUES (?, ?, ?, ?)
                    ON CONFLICT(link_id) DO UPDATE SET token=excluded.token, config=excluded.config, expires=excluded.expires''',
                    (link_id, token, sync.encode(config), time.time() + sync.PREVIEW_SECONDS))
        await asyncio.to_thread(save_preview)
        return {'import_token': token, 'preview': result}

    @api.post('/subscription-links/{link_id}/sync-preview')
    async def preview_sync(link_id: int, request: Request):
        database = store(request)
        with database.connect() as connection:
            url = sync.get_link(connection, link_id)['url']
        config = await fetch_import_subscription(url, request)
        def build_preview():
            try:
                items, ignored = sync.upstream_items(config)
            except ValueError as error:
                raise HTTPException(422, str(error)) from error
            with database.connect() as connection:
                connection.execute('BEGIN IMMEDIATE')
                return sync.preview(connection, link_id, items, ignored)
        return await asyncio.to_thread(build_preview)

    @api.post('/subscription-links/{link_id}/sync-apply')
    def apply_sync(link_id: int, body: SubscriptionSyncInput, request: Request):
        return sync.apply(store(request), link_id, body.revision, body.selected)

    @api.get("/export")
    def export(request: Request):
        with store(request).connect() as connection:
            connection.execute("BEGIN")
            sources = [json.loads(row[0]) for row in connection.execute("SELECT body FROM sources ORDER BY id")]
            globals_ = json.loads(connection.execute("SELECT value FROM settings WHERE key='tvbox_globals'").fetchone()[0])
            lives = [{"entry": source["entry"], "enabled": source["enabled"]} for source in Store.live_sources(connection)]
        return JSONResponse({"version": 3, "sources": sources, "live_sources": lives, "tvbox": globals_}, headers={"Content-Disposition": 'attachment; filename="iBoxAPI-sources.json"'})

    def subscription_port(database):
        setting = database.setting("include_public_port")
        if setting == "":
            return public_port
        return (public_port or "8000") if setting == "1" else ""

    @api.get("/publication")
    def publication(request: Request):
        database = store(request)
        with database.connect() as connection:
            versions = []
            for row in connection.execute("SELECT * FROM publications ORDER BY id DESC LIMIT 30"):
                config = json.loads(row["body"])
                lives = config.get("lives")
                versions.append({"id": row["id"], "created_at": row["created_at"], "count": len(config["sites"]), "live_count": len(lives) if isinstance(lives, list) else 0})
        return {"active": int(database.setting("active_publication")), "path": f"/tvbox/{database.setting('token')}.json", "short_enabled": database.setting("short_feed") == "1", "versions": versions, "public_port": subscription_port(database), "available_public_port": public_port or "8000"}

    @api.post("/publication/short-address")
    def short_address(body: ToggleInput, request: Request):
        database = store(request)
        with database.connect() as connection:
            connection.execute("UPDATE settings SET value=? WHERE key='short_feed'", (str(int(body.enabled)),))
            database.event(connection, "开启公开短地址" if body.enabled else "关闭公开短地址", "私密订阅地址不变")
        return {"enabled": body.enabled}

    @api.post("/publication/public-port")
    def set_public_port(body: ToggleInput, request: Request):
        database = store(request)
        with database.connect() as connection:
            connection.execute("UPDATE settings SET value=? WHERE key='include_public_port'", (str(int(body.enabled)),))
        return {"public_port": subscription_port(database)}

    @api.post("/publication")
    def publish(request: Request):
        database = store(request)
        with database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            sources = [json.loads(row[0]) for row in connection.execute("SELECT body FROM sources WHERE json_extract(body, '$.enabled')=1 ORDER BY json_extract(body, '$.order'), id")]
            config = json.loads(connection.execute("SELECT value FROM settings WHERE key='tvbox_globals'").fetchone()[0])
            config["sites"] = [published_site(source) for source in sources]
            if not config.get("spider"):
                package = shared_spider_package(config["sites"])
                if package:
                    config["spider"] = package
            lives = [json.loads(row[0]) for row in connection.execute("SELECT body FROM live_sources WHERE enabled=1 ORDER BY id")]
            if lives:
                config["lives"] = lives
            cursor = connection.execute("INSERT INTO publications(body) VALUES (?)", (json.dumps(config, ensure_ascii=False),))
            version = cursor.lastrowid
            connection.execute("UPDATE settings SET value=? WHERE key='active_publication'", (str(version),))
            database.event(connection, "发布配置", f"版本 {version} · {len(sources)} 个影视源，{len(lives)} 组直播源")
            connection.execute("DELETE FROM publications WHERE id NOT IN (SELECT id FROM publications ORDER BY id DESC LIMIT 30)")
        return {"version": version, "count": len(config["sites"]), "live_count": len(lives)}

    @api.post("/publication/{version}/restore")
    def restore(version: int, request: Request):
        database = store(request)
        with database.connect() as connection:
            updated = connection.execute("UPDATE settings SET value=? WHERE key='active_publication' AND EXISTS (SELECT 1 FROM publications WHERE id=?)", (str(version), version))
            if not updated.rowcount:
                raise HTTPException(404, "配置版本不存在")
            database.event(connection, "回滚发布", f"版本 {version}；不改变源管理中的草稿")
        return {"ok": True}

    @api.post("/publication/rotate")
    def rotate(request: Request):
        database = store(request)
        with database.connect() as connection:
            connection.execute("UPDATE settings SET value=? WHERE key='token'", (secrets.token_urlsafe(32),))
            database.event(connection, "重置订阅地址", "旧地址已失效")
        return {"ok": True}

    @application.get("/tvbox/{token}.json")
    def feed(token: str, request: Request):
        database = store(request)
        if not hmac.compare_digest(token.encode(), database.setting("token").encode()):
            raise HTTPException(404, "配置不存在")
        return published_feed(database, request, f"/tvbox/{token}.json")

    def published_feed(database, request, feed_path="/"):
        with database.connect() as connection:
            row = connection.execute("SELECT id, body, created_at FROM publications WHERE id=(SELECT value FROM settings WHERE key='active_publication')").fetchone()
        if not row:
            raise HTTPException(404, "尚未发布配置")
        config = json.loads(row["body"])
        accept = request.headers.get("accept", "").lower()
        accepts_html = any(
            part.split(";", 1)[0].strip() == "text/html" and not any(
                param.strip() in ("q=0", "q=0.0", "q=0.00", "q=0.000") for param in part.split(";")[1:]
            ) for part in accept.split(",")
        )
        mode = request.headers.get("sec-fetch-mode")
        agent = request.headers.get("user-agent", "")
        browser_navigation = accepts_html and (
            mode == "navigate" or (mode is None and agent.startswith("Mozilla/5.0 ") and "Gecko" in agent)
        )
        if request.query_params.get("format") == "html" or (
            request.query_params.get("format") != "json" and browser_navigation
        ):
            response = subscription_page(database, row, config, feed_path, directory / "apk", subscription_port(database))
        else:
            response = JSONResponse(config)
        response.headers["Vary"] = "Accept, Sec-Fetch-Mode, User-Agent"
        return response

    register_software(application, api, directory, store)
    application.include_router(api)
    application.mount("/static", StaticFiles(directory=STATIC), name="static")

    @application.get("/admin")
    def admin_index():
        return FileResponse(STATIC / "index.html")

    @application.get("/")
    def index(request: Request):
        database = store(request)
        if database.setting("short_feed") == "1":
            return published_feed(database, request)
        return admin_index()

    return application


app = create_app()
