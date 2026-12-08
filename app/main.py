import asyncio
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
from collections import OrderedDict, deque
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError

from app.adapters import ADAPTERS
from app.ad_scan import scan_source
from app.hls import preview
from app.models import AdScanInput, BatchInput, ImportInput, LoginInput, PreviewInput, RuleInput, SourceInput, SubscriptionInput
from app.network import detection_error, fetch_bytes
from app.storage import Store
from app.tvbox import config_parts, decode_subscription, edit_source_record, import_source, published_site, relative_references


STATIC = Path(__file__).parent / "static"


def create_app(data_dir: str | None = None, admin_password: str | None = None):
    directory = Path(data_dir or os.environ.get("DATA_DIR", "data"))
    secure_cookie = os.environ.get("COOKIE_SECURE", "false").lower() == "true"

    @asynccontextmanager
    async def lifespan(application):
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        password = admin_password or os.environ.get("ADMIN_PASSWORD")
        if not password:
            password_file = directory / "bootstrap-password"
            if not password_file.exists():
                descriptor = os.open(password_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(descriptor, "w") as output:
                    output.write(secrets.token_urlsafe(24))
            password = password_file.read_text().strip()
        if len(password) < 12:
            raise RuntimeError("管理员密码至少需要 12 个字符")
        salt = secrets.token_bytes(16)
        application.state.password_salt = salt
        application.state.password_hash = hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1)
        application.state.store = Store(str(directory / "boxapi.sqlite3"))
        with application.state.store.connect() as connection:
            connection.execute("DELETE FROM sessions")
        application.state.attempts = OrderedDict()
        application.state.login_slots = asyncio.Semaphore(2)
        application.state.check_slots = asyncio.Semaphore(4)
        application.state.ad_scan_slots = asyncio.Semaphore(2)
        yield

    application = FastAPI(title="BoxAPI · 源控制台", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @application.middleware("http")
    async def guard(request: Request, call_next):
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            if request.headers.get("X-BoxAPI") != "1":
                return JSONResponse({"detail": "缺少安全请求头"}, status_code=403)
            body = bytearray()
            async for chunk in request.stream():
                body.extend(chunk)
                if len(body) > 2_000_000:
                    return JSONResponse({"detail": "请求超过 2 MB 限制"}, status_code=413)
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

    @application.post("/auth/login")
    async def login(body: LoginInput, request: Request, response: Response):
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
        async with state.login_slots:
            derived = await asyncio.to_thread(hashlib.scrypt, body.password.encode(), salt=state.password_salt, n=16384, r=8, p=1)
        if not hmac.compare_digest(derived, state.password_hash):
            raise HTTPException(401, "密码不正确")
        token = secrets.token_urlsafe(32)
        database = store(request)
        with database.connect() as connection:
            connection.execute("DELETE FROM sessions WHERE expires <= ?", (time.time(),))
            connection.execute("INSERT INTO sessions VALUES (?, ?)", (hashlib.sha256(token.encode()).hexdigest(), time.time() + 43200))
        response.set_cookie("boxapi_session", token, httponly=True, secure=secure_cookie, samesite="strict", max_age=43200)
        return {"ok": True}

    @api.get("/session")
    def session():
        return {"ok": True}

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
            rules = connection.execute("SELECT COUNT(*) FROM rules").fetchone()[0]
            groups = [row[0] for row in connection.execute("SELECT DISTINCT json_extract(body, '$.group') FROM sources ORDER BY 1")]
            events = [dict(row) for row in connection.execute("SELECT * FROM events ORDER BY id DESC LIMIT 15")]
        return {"total": total, "enabled": enabled, "rules": rules, "groups": groups, "events": events}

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
        source = require_source(database, source_id)
        with database.connect() as connection:
            connection.execute("DELETE FROM sources WHERE id=?", (source_id,))
            database.event(connection, "删除源", source["name"])
        return {"ok": True}

    @api.post("/sources/batch")
    def batch(body: BatchInput, request: Request):
        database = store(request)
        ids = list(dict.fromkeys(body.ids))
        placeholders = ",".join("?" for source_id in ids)
        with database.connect() as connection:
            rows = connection.execute(f"SELECT * FROM sources WHERE id IN ({placeholders})", ids).fetchall()
            if len(rows) != len(ids):
                raise HTTPException(404, "部分源已不存在，请刷新后重试")
            for row in rows:
                source = json.loads(row["body"])
                source["enabled"] = body.enabled
                connection.execute("UPDATE sources SET body=?, updated_at=CURRENT_TIMESTAMP WHERE id=?", (json.dumps(source, ensure_ascii=False), row["id"]))
            database.event(connection, "批量启用" if body.enabled else "批量停用", f"{len(ids)} 个源")
        return {"updated": len(ids)}

    @api.post("/sources/{source_id}/check")
    async def check(source_id: int, request: Request):
        database = store(request)
        source = require_source(database, source_id)
        if source["type"] == 3:
            raise HTTPException(422, "插件源只发布配置，请在 TVBox 客户端验证")
        try:
            async with request.app.state.check_slots:
                result = await ADAPTERS[source["type"]].check(source)
        except Exception as error:
            result = detection_error(error)
        with database.connect() as connection:
            connection.execute("UPDATE sources SET health=? WHERE id=?", (result, source_id))
            database.event(connection, "源检测", f"{source['name']} · {result}")
        return {"health": result, "playback_verified": False}

    @api.post('/sources/{source_id}/ad-scan')
    async def ad_scan(source_id: int, body: AdScanInput, request: Request):
        database = store(request)
        source = require_source(database, source_id)
        if source['type'] == 3 and not body.playlist_url:
            raise HTTPException(422, '插件源需提供 TVBox 播放时取得的点播 M3U8 地址')
        slots = request.app.state.ad_scan_slots
        if slots.locked():
            raise HTTPException(429, '已有两项广告抽查正在运行，请稍后重试')
        async with slots:
            with database.connect() as connection:
                rows = connection.execute('SELECT body FROM rules WHERE source_id=? ORDER BY id LIMIT 11', (source_id,)).fetchall()
            if len(rows) > 10:
                raise HTTPException(422, '一次最多匹配此源的 10 条规则；请精简规则，或在规则页逐条分析')
            patterns = list(dict.fromkeys(pattern for row in rows for pattern in json.loads(row[0])['patterns']))
            return await scan_source(source, body.playlist_url, patterns)

    @api.post("/import")
    def import_config(body: ImportInput, request: Request):
        try:
            entries, globals_, single_feed = config_parts(body.config)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        validated, errors, seen = [], [], set()
        for index, entry in enumerate(entries, 1):
            try:
                source = import_source(entry, index, single_feed)
                if source["key"] in seen:
                    raise ValueError("导入文件中存在重复源标识")
                seen.add(source["key"])
                validated.append(source)
            except ValidationError:
                errors.append({"index": index, "message": "检查名称、key、源类型和 api；普通采集源须使用 HTTP(S)"})
            except ValueError as error:
                errors.append({"index": index, "message": str(error)})
        database = store(request)
        with database.connect() as connection:
            if body.apply:
                connection.execute("BEGIN IMMEDIATE")
            existing = {row[0] for row in connection.execute("SELECT key FROM sources")}
            updated = sum(source["key"] in existing for source in validated)
            existing_globals = json.loads(connection.execute("SELECT value FROM settings WHERE key='tvbox_globals'").fetchone()[0])
            if body.apply:
                if errors:
                    raise HTTPException(422, "存在无效条目，未写入任何源；请先修正预览中的错误")
                for source in validated:
                    connection.execute("INSERT INTO sources(key, body) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET body=excluded.body, updated_at=CURRENT_TIMESTAMP, health='未检测'", (source["key"], json.dumps(source, ensure_ascii=False)))
                if globals_ is not None:
                    connection.execute("UPDATE settings SET value=? WHERE key='tvbox_globals'", (json.dumps(globals_, ensure_ascii=False),))
                database.event(connection, "导入配置", f"新增 {len(validated) - updated}，覆盖 {updated}")
        return {
            "created": len(validated) - updated, "updated": updated, "errors": errors, "applied": body.apply,
            "format": "tvbox" if single_feed else "backup",
            "global_fields": sorted(globals_) if globals_ is not None else None,
            "removed_global_fields": sorted(existing_globals.keys() - globals_.keys()) if globals_ is not None else [],
            "plugins": sum(source["type"] == 3 for source in validated),
            "live_count": len(globals_["lives"]) if globals_ and isinstance(globals_.get("lives"), list) else 0,
            "relative_paths": relative_references(body.config),
            "note": "同标识的源会覆盖，其他源会保留。只更新草稿，不会自动发布。",
        }

    @api.post("/import/subscription")
    async def preview_subscription(body: SubscriptionInput, request: Request):
        async with request.app.state.check_slots:
            try:
                config = await asyncio.to_thread(decode_subscription, await fetch_bytes(body.url))
            except Exception as error:
                message = detection_error(error).removeprefix("检测失败：")
                raise HTTPException(422, f"无法导入订阅：{message}") from error
        result = await asyncio.to_thread(import_config, ImportInput(config=config), request)
        return {"config": config, "preview": result}

    @api.get("/export")
    def export(request: Request):
        with store(request).connect() as connection:
            connection.execute("BEGIN")
            sources = [json.loads(row[0]) for row in connection.execute("SELECT body FROM sources ORDER BY id")]
            globals_ = json.loads(connection.execute("SELECT value FROM settings WHERE key='tvbox_globals'").fetchone()[0])
        return JSONResponse({"version": 2, "sources": sources, "tvbox": globals_}, headers={"Content-Disposition": 'attachment; filename="boxapi-sources.json"'})

    @api.get("/publication")
    def publication(request: Request):
        database = store(request)
        with database.connect() as connection:
            versions = [{"id": row["id"], "created_at": row["created_at"], "count": len(json.loads(row["body"])["sites"])} for row in connection.execute("SELECT * FROM publications ORDER BY id DESC LIMIT 30")]
        return {"active": int(database.setting("active_publication")), "path": f"/tvbox/{database.setting('token')}.json", "versions": versions}

    @api.post("/publication")
    def publish(request: Request):
        database = store(request)
        with database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            sources = [json.loads(row[0]) for row in connection.execute("SELECT body FROM sources WHERE json_extract(body, '$.enabled')=1 ORDER BY json_extract(body, '$.order'), id")]
            config = json.loads(connection.execute("SELECT value FROM settings WHERE key='tvbox_globals'").fetchone()[0])
            config["sites"] = [published_site(source) for source in sources]
            cursor = connection.execute("INSERT INTO publications(body) VALUES (?)", (json.dumps(config, ensure_ascii=False),))
            version = cursor.lastrowid
            connection.execute("UPDATE settings SET value=? WHERE key='active_publication'", (str(version),))
            database.event(connection, "发布配置", f"版本 {version} · {len(sources)} 个源")
            connection.execute("DELETE FROM publications WHERE id NOT IN (SELECT id FROM publications ORDER BY id DESC LIMIT 30)")
        return {"version": version, "count": len(config["sites"])}

    @api.post("/publication/{version}/restore")
    def restore(version: int, request: Request):
        database = store(request)
        with database.connect() as connection:
            if not connection.execute("SELECT 1 FROM publications WHERE id=?", (version,)).fetchone():
                raise HTTPException(404, "配置版本不存在")
            connection.execute("UPDATE settings SET value=? WHERE key='active_publication'", (str(version),))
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
        version = database.setting("active_publication")
        with database.connect() as connection:
            row = connection.execute("SELECT body FROM publications WHERE id=?", (version,)).fetchone()
        if not row:
            raise HTTPException(404, "尚未发布配置")
        return JSONResponse(json.loads(row[0]))

    @api.get("/rules")
    def rules(request: Request):
        with store(request).connect() as connection:
            return [{**json.loads(row["body"]), "id": row["id"], "source_name": json.loads(row["source_body"])["name"]} for row in connection.execute("SELECT rules.*, sources.body AS source_body FROM rules JOIN sources ON sources.id=rules.source_id ORDER BY rules.id DESC")]

    @api.post("/rules", status_code=201)
    def add_rule(body: RuleInput, request: Request):
        database = store(request)
        require_source(database, body.source_id)
        with database.connect() as connection:
            cursor = connection.execute("INSERT INTO rules(source_id, body) VALUES (?, ?)", (body.source_id, body.model_dump_json()))
            database.event(connection, "新增预览规则", body.name)
        return {**body.model_dump(), "id": cursor.lastrowid}

    @api.delete("/rules/{rule_id}")
    def delete_rule(rule_id: int, request: Request):
        database = store(request)
        with database.connect() as connection:
            if not connection.execute("DELETE FROM rules WHERE id=?", (rule_id,)).rowcount:
                raise HTTPException(404, "规则不存在")
            database.event(connection, "删除预览规则", f"规则 {rule_id}")
        return {"ok": True}

    @api.put("/rules/{rule_id}")
    def edit_rule(rule_id: int, body: RuleInput, request: Request):
        database = store(request)
        require_source(database, body.source_id)
        with database.connect() as connection:
            cursor = connection.execute("UPDATE rules SET source_id=?, body=? WHERE id=?", (body.source_id, body.model_dump_json(), rule_id))
            if not cursor.rowcount:
                raise HTTPException(404, "规则不存在")
            database.event(connection, "更新预览规则", body.name)
        return {**body.model_dump(), "id": rule_id}

    @api.post("/preview")
    def preview_manifest(body: PreviewInput, request: Request):
        database = store(request)
        with database.connect() as connection:
            row = connection.execute("SELECT body FROM rules WHERE id=?", (body.rule_id,)).fetchone()
        if not row:
            raise HTTPException(404, "规则不存在")
        try:
            result = preview(body.manifest, body.base_url, json.loads(row[0]))
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        with database.connect() as connection:
            database.event(connection, "广告预览", f"规则 {body.rule_id} · 命中 {result['matched_count']} 个分片 · {'允许导出' if result['safe'] else '触发保护'}")
        return result

    application.include_router(api)
    application.mount("/static", StaticFiles(directory=STATIC), name="static")

    @application.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    return application


app = create_app()
