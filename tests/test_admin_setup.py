import asyncio
import json
import stat
import time
from collections import deque

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.storage import Store
from tests.conftest import PASSWORD


NEW_PASSWORD = "first-run-password"


def setup_payload(username="admin", password=NEW_PASSWORD, confirm_password=None):
    return {
        "username": username,
        "password": password,
        "confirm_password": password if confirm_password is None else confirm_password,
    }


def test_fresh_deployment_requires_page_setup(tmp_path):
    headers = {"X-BoxAPI": "1"}
    with TestClient(create_app(str(tmp_path)), headers=headers) as client:
        assert client.get("/auth/status").json() == {"setup_required": True, "legacy_bootstrap": False}
        page = client.get("/admin")
        assert page.status_code == 200
        assert 'id="setup-form"' in page.text
        assert "bootstrap-password" not in page.text
        assert client.get("/").status_code == 200
        assert not (tmp_path / "bootstrap-password").exists()
        assert client.post("/auth/login", json={"username": "admin", "password": NEW_PASSWORD}).status_code == 409
        assert client.get("/api/session").status_code == 401
        assert client.get("/api/account").status_code == 401
    with TestClient(create_app(str(tmp_path))) as raw_client:
        assert raw_client.post("/auth/setup", json=setup_payload()).status_code == 403


def test_setup_validates_password_username_and_confirmation(tmp_path):
    headers = {"X-BoxAPI": "1"}
    with TestClient(create_app(str(tmp_path)), headers=headers) as client:
        rejected = [
            (setup_payload(password="too-short"), 422),
            (setup_payload(password="x" * 1025), 422),
            (setup_payload(username="a" * 65), 422),
            (setup_payload(username="bad name"), 422),
            (setup_payload(username=""), 422),
            (setup_payload(confirm_password="different-password"), 400),
            (setup_payload(password="x" * 12, confirm_password="y" * 1025), 422),
            (setup_payload(confirm_password="short"), 422),
            ({"username": "admin", "password": NEW_PASSWORD}, 422),
        ]
        for payload, expected in rejected:
            response = client.post("/auth/setup", json=payload)
            assert response.status_code == expected, (payload, response.text)
        assert client.get("/auth/status").json()["setup_required"] is True
        assert client.app.state.store.setting("admin_credentials") == ""


def test_setup_saves_credentials_auto_logs_in_and_survives_restart(tmp_path):
    headers = {"X-BoxAPI": "1"}
    username = "owner"
    with TestClient(create_app(str(tmp_path)), headers=headers) as client:
        result = client.post("/auth/setup", json=setup_payload(username))
        assert result.status_code == 200
        assert result.json() == {"ok": True}
        assert "HttpOnly" in result.headers["set-cookie"]
        assert "SameSite=strict" in result.headers["set-cookie"]
        assert client.get("/api/session").status_code == 200
        assert client.get("/api/account").json() == {"username": username}
        stored = client.app.state.store.setting("admin_credentials")
        saved = json.loads(stored)
        assert saved[0] == username
        assert len(bytes.fromhex(saved[1])) == 16
        assert len(bytes.fromhex(saved[2])) == 64
        assert NEW_PASSWORD not in stored and "first-run" not in stored
        assert client.post("/auth/setup", json=setup_payload("other", "another-password-x")).status_code == 409
        assert client.post("/api/logout").status_code == 200
        assert client.post("/auth/login", json={"username": username, "password": NEW_PASSWORD}).status_code == 200
    with TestClient(create_app(str(tmp_path)), headers=headers) as client:
        assert client.get("/auth/status").json() == {"setup_required": False, "legacy_bootstrap": False}
        assert client.post("/auth/setup", json=setup_payload("other", "another-password-x")).status_code == 409
        assert client.post("/auth/login", json={"username": username, "password": "wrong-password-xx"}).status_code == 401
        assert client.post("/auth/login", json={"username": username, "password": NEW_PASSWORD}).status_code == 200
        assert client.get("/api/account").json() == {"username": username}
    with TestClient(create_app(str(tmp_path), "another-admin-password"), headers=headers) as client:
        assert client.get("/auth/status").json()["setup_required"] is False
        assert client.post("/auth/login", json={"password": "another-admin-password"}).status_code == 401
        assert client.post("/auth/login", json={"username": username, "password": NEW_PASSWORD}).status_code == 200


def test_admin_password_parameter_skips_setup(tmp_path):
    headers = {"X-BoxAPI": "1"}
    with TestClient(create_app(str(tmp_path), PASSWORD), headers=headers) as client:
        assert client.get("/auth/status").json() == {"setup_required": False, "legacy_bootstrap": False}
        assert client.post("/auth/setup", json=setup_payload()).status_code == 409
        assert client.post("/auth/login", json={"password": PASSWORD}).status_code == 200
        assert client.app.state.store.setting("admin_credentials") == ""


def test_admin_password_environment_skips_setup(tmp_path, monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD", PASSWORD)
    headers = {"X-BoxAPI": "1"}
    with TestClient(create_app(str(tmp_path)), headers=headers) as client:
        assert client.get("/auth/status").json() == {"setup_required": False, "legacy_bootstrap": False}
        assert client.post("/auth/setup", json=setup_payload()).status_code == 409
        assert client.post("/auth/login", json={"password": PASSWORD}).status_code == 200


def test_legacy_bootstrap_password_remains_login_without_setup(tmp_path):
    headers = {"X-BoxAPI": "1"}
    legacy_password = "legacy-bootstrap-password"
    (tmp_path / "bootstrap-password").write_text(legacy_password + "\n")
    with TestClient(create_app(str(tmp_path)), headers=headers) as client:
        assert client.get("/auth/status").json() == {"setup_required": False, "legacy_bootstrap": True}
        assert client.post("/auth/setup", json=setup_payload()).status_code == 409
        assert client.post("/auth/login", json={"password": "wrong-password-123"}).status_code == 401
        assert client.post("/auth/login", json={"password": legacy_password}).status_code == 200
        updated = client.put("/api/account", json={"username": "admin", "current_password": legacy_password, "password": "new-admin-password"})
        assert updated.json() == {"changed": True}
        assert client.get("/auth/status").json() == {"setup_required": False, "legacy_bootstrap": False}
        assert not (tmp_path / "bootstrap-password").exists()
        assert client.post("/auth/login", json={"password": "new-admin-password"}).status_code == 200
    with TestClient(create_app(str(tmp_path)), headers=headers) as client:
        assert client.get("/auth/status").json() == {"setup_required": False, "legacy_bootstrap": False}
        assert client.post("/auth/setup", json=setup_payload()).status_code == 409
        assert client.post("/auth/login", json={"password": legacy_password}).status_code == 401
        assert client.post("/auth/login", json={"password": "new-admin-password"}).status_code == 200


def test_concurrent_setup_only_succeeds_once(tmp_path):
    async def scenario():
        app = create_app(str(tmp_path))
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test", headers={"X-BoxAPI": "1"}) as client:
                bodies = [setup_payload(f"admin-{index}", f"concurrent-password-{index}") for index in range(2)]
                responses = await asyncio.gather(*(client.post("/auth/setup", json=body) for body in bodies))
                return [response.status_code for response in responses], bodies

    statuses, bodies = asyncio.run(scenario())
    assert sorted(statuses) == [200, 409]
    headers = {"X-BoxAPI": "1"}
    with TestClient(create_app(str(tmp_path)), headers=headers) as client:
        assert client.get("/auth/status").json()["setup_required"] is False
        matches = [
            body for body in bodies
            if client.post("/auth/login", json={"username": body["username"], "password": body["password"]}).status_code == 200
        ]
        assert len(matches) == 1


def test_admin_password_takes_priority_over_legacy_bootstrap_file(tmp_path, monkeypatch):
    headers = {"X-BoxAPI": "1"}
    legacy_password = "legacy-bootstrap-password"
    (tmp_path / "bootstrap-password").write_text(legacy_password + "\n")
    with TestClient(create_app(str(tmp_path), PASSWORD), headers=headers) as client:
        assert client.get("/auth/status").json() == {"setup_required": False, "legacy_bootstrap": False}
        assert client.post("/auth/login", json={"password": legacy_password}).status_code == 401
        assert client.post("/auth/login", json={"password": PASSWORD}).status_code == 200
    monkeypatch.setenv("ADMIN_PASSWORD", PASSWORD)
    with TestClient(create_app(str(tmp_path)), headers=headers) as client:
        assert client.get("/auth/status").json() == {"setup_required": False, "legacy_bootstrap": False}
        assert client.post("/auth/login", json={"password": legacy_password}).status_code == 401
        assert client.post("/auth/login", json={"password": PASSWORD}).status_code == 200


def test_short_admin_password_configuration_fails_on_startup(tmp_path, monkeypatch):
    with pytest.raises(RuntimeError):
        with TestClient(create_app(str(tmp_path / "param"), "short-pass")):
            pass
    monkeypatch.setenv("ADMIN_PASSWORD", "short-pass")
    with pytest.raises(RuntimeError):
        with TestClient(create_app(str(tmp_path / "env"))):
            pass
    monkeypatch.delenv("ADMIN_PASSWORD")
    legacy_dir = tmp_path / "legacy"
    legacy_dir.mkdir()
    (legacy_dir / "bootstrap-password").write_text("short-pass\n")
    with pytest.raises(RuntimeError):
        with TestClient(create_app(str(legacy_dir))):
            pass


def test_setup_mismatched_confirmation_does_not_count_attempts(tmp_path):
    headers = {"X-BoxAPI": "1"}
    with TestClient(create_app(str(tmp_path)), headers=headers) as client:
        for _ in range(12):
            assert client.post("/auth/setup", json=setup_payload(confirm_password="different-password")).status_code == 400
        assert client.post("/auth/setup", json=setup_payload()).status_code == 200
        assert len(client.app.state.attempts.get("testclient", ())) == 0


def test_setup_rate_limit_triggers_429_and_success_clears_attempts(tmp_path):
    headers = {"X-BoxAPI": "1"}
    with TestClient(create_app(str(tmp_path / "limited")), headers=headers) as client:
        client.app.state.attempts["testclient"] = deque([time.monotonic()] * 10)
        assert client.post("/auth/setup", json=setup_payload()).status_code == 429
        assert client.get("/auth/status").json()["setup_required"] is True
    with TestClient(create_app(str(tmp_path / "cleared")), headers=headers) as client:
        history = deque([time.monotonic()] * 9)
        client.app.state.attempts["testclient"] = history
        assert client.post("/auth/setup", json=setup_payload()).status_code == 200
        assert len(history) == 0


def test_concurrent_setup_from_two_app_instances_only_succeeds_once(tmp_path):
    async def scenario():
        app_a = create_app(str(tmp_path))
        app_b = create_app(str(tmp_path))
        headers = {"X-BoxAPI": "1"}
        async with app_a.router.lifespan_context(app_a):
            async with app_b.router.lifespan_context(app_b):
                transport_a = httpx.ASGITransport(app=app_a)
                transport_b = httpx.ASGITransport(app=app_b)
                async with httpx.AsyncClient(transport=transport_a, base_url="http://test", headers=headers) as client_a, httpx.AsyncClient(transport=transport_b, base_url="http://test", headers=headers) as client_b:
                    bodies = [setup_payload("owner-a", "concurrent-password-a"), setup_payload("owner-b", "concurrent-password-b")]
                    responses = await asyncio.gather(
                        client_a.post("/auth/setup", json=bodies[0]),
                        client_b.post("/auth/setup", json=bodies[1]),
                    )
                    return [response.status_code for response in responses], bodies

    statuses, bodies = asyncio.run(scenario())
    assert sorted(statuses) == [200, 409]
    headers = {"X-BoxAPI": "1"}
    with TestClient(create_app(str(tmp_path)), headers=headers) as client:
        assert client.get("/auth/status").json() == {"setup_required": False, "legacy_bootstrap": False}
        matches = [
            body for body in bodies
            if client.post("/auth/login", json={"username": body["username"], "password": body["password"]}).status_code == 200
        ]
        assert len(matches) == 1


def test_existing_business_data_without_credentials_fails_closed(tmp_path, monkeypatch):
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    headers = {"X-BoxAPI": "1"}
    store = Store(str(tmp_path / "boxapi.sqlite3"))
    with store.connect() as connection:
        connection.execute(
            "INSERT INTO sources(key, body) VALUES (?, ?)",
            ("legacy-source", json.dumps({"key": "legacy-source", "name": "旧源", "api": "https://example.com/api", "group": "默认分组", "enabled": True, "searchable": True, "order": 0, "notes": "", "type": 1}, ensure_ascii=False)),
        )
    with TestClient(create_app(str(tmp_path)), headers=headers) as client:
        assert client.get("/auth/status").json() == {"setup_required": False, "legacy_bootstrap": True}
        password_file = tmp_path / "bootstrap-password"
        assert password_file.exists()
        assert stat.S_IMODE(password_file.stat().st_mode) == 0o600
        password = password_file.read_text().strip()
        assert len(password) >= 12
        assert client.post("/auth/setup", json=setup_payload()).status_code == 409
        assert client.post("/auth/login", json={"password": "wrong-password-123"}).status_code == 401
        assert client.post("/auth/login", json={"password": password}).status_code == 200


def test_empty_directory_still_requires_setup_without_bootstrap_file(tmp_path, monkeypatch):
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    headers = {"X-BoxAPI": "1"}
    with TestClient(create_app(str(tmp_path)), headers=headers) as client:
        assert client.get("/auth/status").json() == {"setup_required": True, "legacy_bootstrap": False}
        assert not (tmp_path / "bootstrap-password").exists()
        assert client.post("/auth/setup", json=setup_payload()).status_code == 200
