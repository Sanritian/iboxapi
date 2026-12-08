import base64

import pytest

from app.tvbox import decode_subscription


@pytest.mark.parametrize('wrapped', [False, True])
def test_subscription_preview_and_publish(admin, monkeypatch, wrapped):
    payload = br'''{
      // A disabled site
      "sites": [{"key":"vod","name":"Plugin","type":3,"api":"csp_Test",
                 "ext":{"Cloud-drive":"tvfan/Cloud-drive.txt","label":"keep // this,]",},},],
      "spider":"https://example.com/spider.jpg;md5;abc",
      "lives":[{"name":"Live","type":0,"url":"https://example.com/live.m3u"}],
      /* keep the client overrides */
      "hosts":["foo.example=bar.example"],
    }'''
    body = b'\xff\xd8\xff\xd9wfjcmOLz**' + base64.b64encode(payload) if wrapped else payload
    url = 'http://www.饭太硬.net/tv'

    async def fetch(address):
        assert address == url
        return body

    monkeypatch.setattr('app.main.fetch_bytes', fetch)
    response = admin.post('/api/import/subscription', json={'url': url})
    assert response.status_code == 200
    parsed = response.json()
    assert parsed['preview']['created'] == parsed['preview']['plugins'] == parsed['preview']['live_count'] == 1
    assert parsed['preview']['relative_paths'] is True
    assert not admin.get('/api/export').json()['sources']
    assert parsed['config']['sites'][0]['ext']['label'] == 'keep // this,]'
    assert admin.post('/api/import', json={'config': parsed['config'], 'apply': True}).status_code == 200
    assert admin.post('/api/publication').status_code == 200
    path = admin.get('/api/publication').json()['path']
    assert admin.get(path).json() == parsed['config']


def test_subscription_fetch_requires_admin_and_blocks_loopback(client, admin):
    assert admin.post('/api/import/subscription', json={'url': 'http://127.0.0.1/tv'}).status_code == 422
    admin.post('/api/logout')
    assert client.post('/api/import/subscription', json={'url': 'https://example.com/tv'}).status_code == 401


@pytest.mark.parametrize('body', [b'\xff\xd8\xff\xd9', b'\xff\xd8\xff\xd9wfjcmOLz**?', b'[]', b'<html>'])
def test_subscription_rejects_invalid_payload(body):
    with pytest.raises(ValueError):
        decode_subscription(body)


def test_single_feed_round_trip_edit_and_rollback(admin):
    config = {
        "sites": [
            {"key": "文档", "name": "插件源", "type": 3, "api": "csp_Test", "ext": {"list": [1, True]}, "quickSearch": 0, "searchable": 1},
            {"key": "json", "name": "JSON", "type": 1, "api": "https://example.com/api", "filterable": 1},
            {"key": "xml", "name": "XML", "type": 0, "api": "https://example.com/xml"},
        ],
        "spider": "./plugins/example.jar",
        "parses": [{"name": "Example", "url": "https://example.com/parse"}],
        "flags": ["example"],
        "lives": [{"name": "Example", "url": "https://example.com/list.m3u"}],
        "wallpaper": "https://example.com/paper.png",
    }
    path = admin.get("/api/publication").json()["path"]
    preview = admin.post("/api/import", json={"config": config}).json()
    assert preview["created"] == 3 and preview["plugins"] == 1
    assert preview["relative_paths"] is True
    assert preview["global_fields"] == ["flags", "lives", "parses", "spider", "wallpaper"]
    assert not admin.get("/api/export").json()["sources"]
    assert admin.post("/api/import", json={"config": config, "apply": True}).status_code == 200
    assert admin.get(path).status_code == 404
    first = admin.post("/api/publication").json()["version"]
    assert admin.get(path).json() == config

    plugin = admin.get("/api/sources").json()["items"][0]
    source_id = plugin["id"]
    assert admin.post(f"/api/sources/{source_id}/check").status_code == 422
    changes = {"key": "文档", "name": "已编辑", "type": 3, "api": "csp_Test", "searchable": False}
    assert admin.put(f"/api/sources/{source_id}", json=changes).status_code == 200
    assert admin.get(path).json() == config
    assert admin.post("/api/publication").status_code == 200
    edited = admin.get(path).json()
    assert edited["sites"][0] == {**config["sites"][0], "name": "已编辑", "searchable": 0}
    assert {**edited, "sites": config["sites"]} == config

    backup = admin.get("/api/export").json()
    assert admin.delete(f"/api/sources/{source_id}").status_code == 200
    assert admin.post("/api/import", json={"config": backup, "apply": True}).status_code == 200
    assert admin.post("/api/publication").status_code == 200
    assert admin.get(path).json() == edited
    assert admin.post(f"/api/publication/{first}/restore").status_code == 200
    assert admin.get(path).json() == config
    assert admin.get("/api/sources").json()["items"][0]["name"] == "已编辑"


def test_import_globals_replace_only_for_full_config_and_remain_atomic(admin, source_body):
    submit = lambda config: admin.post("/api/import", json={"config": config, "apply": True})
    assert submit({"sites": [], "spider": "https://example.com/spider.jar"}).status_code == 200
    assert submit({"sources": [source_body]}).status_code == 200
    assert submit({"sites": [{"name": "broken"}]}).status_code == 422
    assert admin.get("/api/export").json()["tvbox"] == {"spider": "https://example.com/spider.jar"}
    result = admin.post("/api/import", json={"config": {"sites": [], "lives": []}}).json()
    assert result["removed_global_fields"] == ["spider"]
    assert submit({"sites": [], "lives": []}).status_code == 200
    assert len(admin.get("/api/export").json()["sources"]) == 1
    assert admin.get("/api/export").json()["tvbox"] == {"lives": []}
    response = submit({"urls": [{"url": "https://example.com/box.json"}]})
    assert response.status_code == 422 and "子仓" in response.json()["detail"]
