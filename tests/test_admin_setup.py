import asyncio
import json

import httpx
from fastapi.testclient import TestClient

from app.main import create_app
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
