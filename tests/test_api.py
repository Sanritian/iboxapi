import json

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from tests.conftest import PASSWORD


def test_health_and_login(client):
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/api/sources").status_code == 401
    assert client.post("/auth/login", json={"password": "wrong-password"}).status_code == 401
    result = client.post("/auth/login", json={"password": PASSWORD})
    assert result.status_code == 200
    assert "HttpOnly" in result.headers["set-cookie"]
    assert "SameSite=strict" in result.headers["set-cookie"]
    assert client.get("/api/session").status_code == 200
    assert client.post("/api/logout").status_code == 200
    assert client.get("/api/session").status_code == 401


def test_csrf_and_security_headers(client):
    client.headers.pop("X-BoxAPI")
    assert client.post("/auth/login", json={"password": PASSWORD}).status_code == 403
    response = client.get("/")
    assert response.status_code == 200
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert response.headers["cache-control"] == "no-store"


def test_login_rate_limit(client):
    for attempt in range(10):
        assert client.post("/auth/login", json={"password": "not-the-password"}).status_code == 401
    assert client.post("/auth/login", json={"password": PASSWORD}).status_code == 429


def test_source_crud_search_and_batch(admin, source_body):
    created = admin.post("/api/sources", json=source_body)
    assert created.status_code == 201
    source_id = created.json()["id"]
    assert admin.post("/api/sources", json=source_body).status_code == 409
    assert admin.get("/api/sources", params={"q": "纪录", "group": "纪录片"}).json()["total"] == 1
    assert admin.get("/api/sources", params={"q": "%' OR 1=1 --"}).json()["total"] == 0
    assert admin.get("/api/sources?size=101").status_code == 422
    assert admin.post("/api/sources/batch", json={"ids": [source_id], "enabled": False}).status_code == 200
    assert admin.get("/api/overview").json()["enabled"] == 0
    assert admin.post("/api/sources/batch", json={"ids": [source_id, 999], "enabled": True}).status_code == 404
    assert admin.get("/api/overview").json()["enabled"] == 0
    source_body["name"] = "更新后的名字"
    assert admin.put(f"/api/sources/{source_id}", json=source_body).status_code == 200
    assert admin.delete(f"/api/sources/{source_id}").status_code == 200
    assert admin.get("/api/overview").json()["total"] == 0


def test_reject_bad_source_and_redact_validation(admin, source_body):
    for value in ["file:///etc/passwd", "http://user:secret@example.com", "https://example.com/#fragment", "https://example.com:bad/api"]:
        result = admin.post("/api/sources", json={**source_body, "api": value})
        assert result.status_code == 422
        assert "secret" not in result.text
    assert admin.post("/api/sources", json={**source_body, "type": 9}).status_code == 422


@pytest.mark.parametrize("source_id", [0, -1, True, "1", 2**63])
def test_batch_rejects_invalid_source_ids(admin, source_id):
    assert admin.post("/api/sources/batch", json={"ids": [source_id], "enabled": False}).status_code == 422


def test_import_preview_atomicity_and_export(admin, source_body):
    config = {"sites": [source_body, {**source_body, "key": "bad", "type": 9}]}
    preview = admin.post("/api/import", json={"config": config}).json()
    assert len(preview["errors"]) == 1
    assert admin.get("/api/overview").json()["total"] == 0
    assert admin.post("/api/import", json={"config": config, "apply": True}).status_code == 422
    assert admin.get("/api/overview").json()["total"] == 0
    config = {"sites": [source_body]}
    assert admin.post("/api/import", json={"config": config, "apply": True}).json()["created"] == 1
    assert admin.post("/api/import", json={"config": config}).json()["updated"] == 1
    exported = admin.get("/api/export").json()
    assert exported["sources"][0]["name"] == source_body["name"]
    assert "token" not in exported
    duplicate = {"sites": [source_body, source_body]}
    assert admin.post("/api/import", json={"config": duplicate, "apply": True}).status_code == 422


def test_publication_snapshot_rollback_and_token(admin, source_body):
    assert admin.get("/tvbox/invalid.json").status_code == 404
    path = admin.get("/api/publication").json()["path"]
    assert admin.get(path).status_code == 404
    source_id = admin.post("/api/sources", json=source_body).json()["id"]
    first = admin.post("/api/publication").json()["version"]
    first_feed = admin.get(path).json()
    assert first_feed["sites"][0]["api"] == source_body["api"]
    assert first_feed["sites"][0]["type"] == 1
    admin.delete(f"/api/sources/{source_id}")
    assert admin.get(path).json() == first_feed
    admin.post("/api/publication")
    assert admin.get(path).json()["sites"] == []
    assert admin.post(f"/api/publication/{first}/restore").status_code == 200
    assert admin.get(path).json() == first_feed
    assert admin.get("/api/overview").json()["total"] == 0
    admin.post("/api/publication/rotate")
    assert admin.get(path).status_code == 404
    assert admin.get(admin.get("/api/publication").json()["path"]).json() == first_feed


def test_short_feed_is_opt_in_and_preserves_private_subscription(admin, source_body):
    endpoint = "/api/publication/short-address"
    publication = admin.get("/api/publication").json()
    assert publication["short_enabled"] is False
    assert "text/html" in admin.get("/").headers["content-type"]
    assert admin.post(endpoint, json={"enabled": True}).is_success
    assert admin.get("/").status_code == 404
    assert admin.post("/api/sources", json=source_body).is_success
    assert admin.post("/api/publication").is_success
    expected = admin.get(publication["path"]).json()
    assert admin.post("/api/publication/rotate").is_success
    assert admin.get(publication["path"]).status_code == 404
    private = admin.get("/api/publication").json()["path"]
    cookie = admin.cookies.get("boxapi_session")
    admin.cookies.clear()
    assert admin.get("/").json() == admin.get(private).json() == expected
    assert "text/html" in admin.get("/admin").headers["content-type"]
    assert admin.get("/api/publication").status_code == 401
    assert admin.post(endpoint, json={"enabled": False}).status_code == 401
    admin.cookies.set("boxapi_session", cookie)
    assert admin.post(endpoint, json={"enabled": False}).is_success
    assert "text/html" in admin.get("/").headers["content-type"]
    assert admin.get(private).json() == expected


@pytest.mark.parametrize("port", ["", "8080"])
def test_publication_port_for_copied_addresses(tmp_path, monkeypatch, port):
    monkeypatch.setenv("TVBOX_PUBLIC_PORT", port)
    headers = {"X-BoxAPI": "1"}
    endpoint = "/api/publication/public-port"
    with TestClient(create_app(str(tmp_path), PASSWORD), headers=headers) as client:
        assert client.post(endpoint, json={"enabled": True}).status_code == 401
        assert client.post("/auth/login", json={"password": PASSWORD}).is_success
        assert client.post("/api/publication").is_success
        assert client.post("/api/publication/short-address", json={"enabled": True}).is_success
        publication = client.get("/api/publication").json()
        assert publication["public_port"] == port
        assert publication["available_public_port"] == (port or "8000")
        for enabled, expected in ((True, port or "8000"), (False, "")):
            assert client.post(endpoint, json={"enabled": enabled}).json()["public_port"] == expected
            assert client.get("/api/publication").json()["public_port"] == expected
            for path in ("/", publication["path"]):
                assert f'data-public-port="{expected}"' in client.get(path, params={"format": "html"}).text
                assert client.get(path).headers["content-type"] == "application/json"
    with TestClient(create_app(str(tmp_path), PASSWORD), headers=headers) as client:
        assert client.post("/auth/login", json={"password": PASSWORD}).is_success
        assert client.get("/api/publication").json()["public_port"] == ""


def test_admin_credentials_change_and_survive_restart(tmp_path):
    endpoint = "/api/account"
    updated = {"username": "新管理员", "current_password": PASSWORD, "password": "new-admin-password"}
    headers = {"X-BoxAPI": "1"}
    with TestClient(create_app(str(tmp_path), PASSWORD), headers=headers) as client:
        assert client.get(endpoint).status_code == 401
        assert client.put(endpoint, json=updated).status_code == 401
        assert client.post("/auth/login", json={"password": PASSWORD}).is_success
        first_cookie = client.cookies.get("boxapi_session")
        assert client.post("/auth/login", json={"username": "admin", "password": PASSWORD}).is_success
        assert client.get(endpoint).json() == {"username": "admin"}
        assert client.put(endpoint, json={**updated, "current_password": "incorrect"}).status_code == 400
        assert client.put(endpoint, json={**updated, "password": "too-short"}).status_code == 422
        assert client.put(endpoint, json=updated).json() == {"changed": True}
        assert client.get("/api/session").status_code == 401
        client.cookies.set("boxapi_session", first_cookie)
        assert client.get("/api/session").status_code == 401
        assert client.post("/auth/login", json={"password": PASSWORD}).status_code == 401
        stored = client.app.state.store.setting("admin_credentials")
        assert updated["password"] not in stored and PASSWORD not in stored
    with TestClient(create_app(str(tmp_path), PASSWORD), headers=headers) as client:
        assert client.post("/auth/login", json={"username": updated["username"], "password": updated["password"]}).is_success
        assert client.get(endpoint).json() == {"username": updated["username"]}
        assert client.put(endpoint, json={"username": "renamed", "current_password": updated["password"]}).json() == {"changed": True}
        assert client.post("/auth/login", json={"username": "renamed", "password": updated["password"]}).is_success


def test_batch_delete_rolls_back_missing_ids_and_preserves_publication(admin, source_body):
    first_id = admin.post('/api/sources', json=source_body).json()['id']
    second_id = admin.post('/api/sources', json={**source_body, 'key': 'second'}).json()['id']
    keep_id = admin.post('/api/sources', json={**source_body, 'key': 'keep'}).json()['id']
    assert admin.post('/api/publication').status_code == 200
    path = admin.get('/api/publication').json()['path']
    before = admin.get(path).json()
    endpoint = '/api/sources/batch-delete'

    assert admin.post(endpoint, json={'ids': []}).status_code == 422
    assert admin.post(endpoint, json={'ids': [first_id, 999]}).status_code == 404
    assert admin.get('/api/sources').json()['total'] == 3

    assert admin.post(endpoint, json={'ids': [first_id, second_id, first_id]}).json() == {'deleted': 2}
    assert [source['id'] for source in admin.get('/api/sources').json()['items']] == [keep_id]
    assert admin.get(path).json() == before
    assert admin.post('/api/publication').status_code == 200
    assert [site['key'] for site in admin.get(path).json()['sites']] == ['keep']


def test_local_ad_tools_removed_without_stripping_upstream_configuration(admin, source_body):
    source_id = admin.post("/api/sources", json=source_body).json()["id"]
    assert admin.get("/api/rules").status_code == 404
    assert admin.post("/api/rules", json={}).status_code == 404
    assert admin.put("/api/rules/1", json={}).status_code == 404
    assert admin.delete("/api/rules/1").status_code == 404
    assert admin.post("/api/preview", json={}).status_code == 404
    assert admin.post(f"/api/sources/{source_id}/ad-scan", json={}).status_code == 404
    assert "rules" not in admin.get("/api/overview").json()
    assert 'data-view="rules"' not in admin.get("/admin").text

    configuration = {"sites": [source_body], "ads": ["ads.example.com"]}
    assert admin.post("/api/import", json={"config": configuration, "apply": True}).is_success
    assert admin.post("/api/publication").is_success
    path = admin.get("/api/publication").json()["path"]
    assert admin.get(path).json()["ads"] == configuration["ads"]


def test_check_blocks_private_addresses(admin, source_body):
    created = admin.post("/api/sources", json={**source_body, "api": "http://127.0.0.1:1234/api"}).json()
    result = admin.post(f"/api/sources/{created['id']}/check")
    assert result.status_code == 200
    assert "不允许访问" in result.json()["health"]
    assert not result.json()["playback_verified"]


def test_check_reports_connection_reset(admin, source_body, monkeypatch):
    async def reset(source):
        raise ConnectionResetError(104, "Connection reset by peer")
    monkeypatch.setattr("app.main.ADAPTERS", {1: type("ResetAdapter", (), {"check": staticmethod(reset)})()})
    source_id = admin.post("/api/sources", json=source_body).json()["id"]
    response = admin.post(f"/api/sources/{source_id}/check")
    assert response.status_code == 200
    assert "连接被重置" in response.json()["health"]
    assert admin.get("/api/sources").json()["items"][0]["health"] == response.json()["health"]


def test_check_does_not_overwrite_edited_source_health(admin, source_body, monkeypatch):
    source_id = admin.post("/api/sources", json=source_body).json()["id"]
    updated = {**source_body, "api": "https://example.com/new-api"}

    async def check_old_endpoint(source):
        assert source["api"] == source_body["api"]
        with admin.app.state.store.connect() as connection:
            connection.execute("UPDATE sources SET body=? WHERE id=?", (json.dumps(updated), source_id))
        return "旧地址检测成功"

    monkeypatch.setattr("app.main.ADAPTERS", {1: type("Adapter", (), {"check": staticmethod(check_old_endpoint)})()})
    assert admin.post(f"/api/sources/{source_id}/check").status_code == 409
    item = admin.get("/api/sources").json()["items"][0]
    assert item["api"] == updated["api"]
    assert item["health"] == "未检测"


def test_large_input_is_rejected(admin):
    response = admin.post("/api/import", content=json.dumps({"config": {"payload": "x" * 2_000_001}}))
    assert response.status_code == 413


def test_bulk_pagination(admin, source_body):
    entries = [{**source_body, "key": f"source-{index}", "order": index, "name": f"源 {index}"} for index in range(120)]
    assert admin.post("/api/import", json={"config": {"sources": entries}, "apply": True}).status_code == 200
    result = admin.get("/api/sources?page=2&size=25").json()
    assert result["total"] == 120
    assert len(result["items"]) == 25
    assert result["items"][0]["key"] == "source-25"


def test_persistence_and_session_invalidation(tmp_path, source_body):
    with TestClient(create_app(str(tmp_path), PASSWORD)) as first:
        first.headers["X-BoxAPI"] = "1"
        first.post("/auth/login", json={"password": PASSWORD})
        first.post("/api/sources", json=source_body)
        first.post("/api/publication")
        path = first.get("/api/publication").json()["path"]
        cookie = first.cookies.get("boxapi_session")
    with TestClient(create_app(str(tmp_path), PASSWORD)) as second:
        second.cookies.set("boxapi_session", cookie)
        assert second.get("/api/session").status_code == 401
        assert second.get(path).json()["sites"][0]["key"] == "demo"


def test_five_thousand_source_import(admin, source_body):
    entries = [{**source_body, "key": f"bulk-{index}", "order": index} for index in range(5000)]
    response = admin.post("/api/import", json={"config": {"sources": entries}, "apply": True})
    assert response.status_code == 200
    assert response.json()["created"] == 5000
    last_page = admin.get("/api/sources?page=200&size=25").json()
    assert last_page["total"] == 5000
    assert last_page["items"][-1]["key"] == "bulk-4999"
