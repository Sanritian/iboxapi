import base64

import pytest

from app.tvbox import decode_subscription


@pytest.mark.parametrize('marker,html_first', [(None, False), (None, True), (b'wfjcmOLz', False), (b'QJKutbWW', False)])
def test_subscription_preview_and_publish(admin, monkeypatch, marker, html_first):
    payload = br'''{
      // A disabled site
      "sites": [{"key":"vod","name":"Plugin","type":3,"api":"csp_Test",
                 "ext":{"Cloud-drive":"tvfan/Cloud-drive.txt","label":"keep // this,]",},},],
      "spider":"https://example.com/spider.jpg;md5;abc",
      "lives":[{"name":"Live","type":0,"url":"https://example.com/live.m3u"}],
      /* keep the client overrides */
      "hosts":["foo.example=bar.example"],
    }'''
    body = b'\xff\xd8\xff\xd9' + marker + b'**' + base64.b64encode(payload) if marker else payload
    url = 'http://www.饭太硬.net/tv'

    requests = []

    async def fetch(address, *, headers=None):
        assert address == url
        requests.append(headers)
        if html_first and headers is None:
            return b'\xef\xbb\xbf <!-- navigation -->\n<!DOCTYPE HTML><html></html>', url
        return body, url

    monkeypatch.setattr('app.network._fetch_bytes', fetch)
    response = admin.post('/api/import/subscription', json={'url': url})
    assert response.status_code == 200
    assert requests == ([None, {'Accept': 'application/json', 'User-Agent': 'okhttp/3.12.13'}] if html_first else [None])
    parsed = response.json()
    assert parsed['preview']['created'] == parsed['preview']['plugins'] == parsed['preview']['live_count'] == 1
    assert parsed['preview']['bound_plugins'] == 1
    assert parsed['preview']['relative_paths'] is True
    assert not admin.get('/api/export').json()['sources']
    assert parsed['config']['sites'][0]['ext']['label'] == 'keep // this,]'
    assert admin.post('/api/import', json={'config': parsed['config'], 'apply': True}).status_code == 200
    assert admin.post('/api/publication').status_code == 200
    path = admin.get('/api/publication').json()['path']
    expected = parsed['config']
    expected['sites'][0]['jar'] = expected['spider']
    assert admin.get(path).json() == expected


def test_subscription_html_after_retry_returns_actionable_error(admin, monkeypatch):
    requests = []

    async def fetch(address, *, headers=None):
        requests.append(headers)
        return b'<html>Homepage</html>', address

    monkeypatch.setattr('app.network._fetch_bytes', fetch)
    response = admin.post('/api/import/subscription', json={'url': 'https://example.com/'})
    assert response.status_code == 422
    assert '订阅地址返回的是网页' in response.json()['detail']
    assert len(requests) == 2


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
    assert preview["global_fields"] == ["flags", "parses", "spider", "wallpaper"]
    assert not admin.get("/api/export").json()["sources"]
    assert admin.post("/api/import", json={"config": config, "apply": True}).status_code == 200
    assert admin.get(path).status_code == 404
    first = admin.post("/api/publication").json()["version"]
    config['sites'][0]['jar'] = config['spider']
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
    result = admin.post("/api/import", json={"config": {"sites": [], "flags": []}}).json()
    assert result["removed_global_fields"] == ["spider"]
    assert submit({"sites": [], "flags": []}).status_code == 200
    assert len(admin.get("/api/export").json()["sources"]) == 1
    assert admin.get("/api/export").json()["tvbox"] == {"flags": []}
    response = submit({"urls": [{"url": "https://example.com/box.json"}]})
    assert response.status_code == 422 and "子仓" in response.json()["detail"]


@pytest.mark.parametrize('is_backup', [False, True])
def test_import_only_selected_entries(admin, source_body, is_backup):
    endpoint = '/api/import'
    assert admin.post(endpoint, json={'config': {'sites': [source_body], 'spider': './old.jar'}, 'apply': True}).is_success
    entries = [{**source_body, 'name': '更新原有源'}, {'name': '无效'}, {**source_body, 'key': 'new'}]
    globals_ = {'spider': './new.jar', 'lives': []}
    config = {'sources': entries, 'tvbox': globals_} if is_backup else {'sites': entries, **globals_}
    preview = admin.post(endpoint, json={'config': config}).json()
    assert [(item['index'], item['overwrite']) for item in preview['items']] == [(1, True), (3, False)]
    assert [error['index'] for error in preview['errors']] == [2]
    select = {'config': config, 'apply': True, 'include_globals': False}
    for invalid in ([1, 2], [4], []):
        assert admin.post(endpoint, json={**select, 'selected_indices': invalid}).status_code == 422
    assert admin.get('/api/export').json()['sources'][0]['name'] == source_body['name']
    response = admin.post(endpoint, json={**select, 'selected_indices': [3]})
    assert response.is_success and response.json()['created'] == 1
    exported = admin.get('/api/export').json()
    assert {source['key']: source['name'] for source in exported['sources']} == {'demo': source_body['name'], 'new': source_body['name']}
    assert exported['tvbox'] == {'spider': './old.jar'}
    assert admin.post(endpoint, json={**select, 'selected_indices': [], 'include_globals': True}).is_success
    assert admin.get('/api/export').json()['tvbox'] == {'spider': './new.jar'}


def test_mix_plugin_packages_without_replacing_globals(admin):
    endpoint = '/api/import'
    first_package = 'https://example.com/first.jar;md5;aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'
    second_package = 'https://example.com/second.jar;md5;bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb'
    custom_package = 'https://example.com/custom.jar'
    plugin = {'name': 'Plugin', 'api': 'csp_SameClass', 'type': 3, 'ext': {'example': True}}
    first = {'spider': first_package, 'sites': [{**plugin, 'key': 'first'}]}
    second = {'spider': second_package, 'sites': [
        {**plugin, 'key': 'second'}, {**plugin, 'key': 'custom', 'jar': custom_package},
        {**plugin, 'key': 'script', 'api': 'https://example.com/test.js'},
    ]}
    assert admin.post(endpoint, json={'config': first, 'apply': True}).is_success
    response = admin.post(endpoint, json={'config': second, 'apply': True, 'include_globals': False, 'selected_indices': [1, 2, 3]})
    assert response.is_success and response.json()['bound_plugins'] == 2
    assert admin.post('/api/publication').is_success
    path = admin.get('/api/publication').json()['path']
    feed = admin.get(path).json()
    assert feed['spider'] == first_package
    assert {site['key']: site.get('jar') for site in feed['sites']} == {
        'first': first_package, 'second': second_package, 'custom': custom_package, 'script': None,
    }
    backup = admin.get('/api/export').json()
    assert admin.post(endpoint, json={'config': backup, 'apply': True}).is_success
    assert admin.post('/api/publication').is_success
    assert admin.get(path).json() == feed


@pytest.mark.parametrize('other_package', ['same', 'different', 'missing'])
def test_publish_plugin_sources_without_global_config(admin, other_package):
    package = 'https://example.com/shared.jar;md5;abc'
    plugin = {'name': 'Plugin', 'type': 3, 'api': 'csp_Test'}
    second = {**plugin, 'key': 'second'}
    if other_package != 'missing':
        second['jar'] = package if other_package == 'same' else 'https://example.com/other.jar'
    config = {'sites': [{**plugin, 'key': 'first', 'jar': package}, second]}
    assert admin.post('/api/import', json={'config': config, 'apply': True, 'include_globals': False}).is_success
    assert admin.post('/api/publication').is_success
    publication = admin.get('/api/publication').json()
    feed = admin.get(publication['path']).json()
    assert feed.get('spider') == (package if other_package == 'same' else None)
    assert feed['sites'] == config['sites']
    assert 'spider' not in admin.get('/api/export').json()['tvbox']
    assert admin.post('/api/publication/short-address', json={'enabled': True}).is_success
    assert admin.get('/').json() == feed


@pytest.mark.parametrize('is_backup', [False, True])
def test_import_keeps_existing_source_name(admin, source_body, is_backup):
    initial = {'sources': [source_body], 'tvbox': {}} if is_backup else {'sites': [source_body]}
    assert admin.post('/api/import', json={'config': initial, 'apply': True}).is_success
    changed = {**source_body, 'name': '上游改名', 'api': 'https://example.com/new'}
    if is_backup:
        changed['site'] = {**source_body, 'name': '上游改名', 'api': 'https://example.com/new'}
        config = {'sources': [changed], 'tvbox': {}}
    else:
        config = {'sites': [changed]}
    response = admin.post('/api/import', json={'config': config, 'apply': True})
    assert response.is_success and response.json()['updated'] == 1
    source = admin.get('/api/export').json()['sources'][0]
    assert source['name'] == source_body['name'] and source['api'] == changed['api']
    assert source['site']['name'] == source_body['name']
    assert admin.post('/api/publication').is_success
    feed = admin.get(admin.get('/api/publication').json()['path']).json()
    assert feed['sites'][0]['name'] == source_body['name']


def test_relative_packages_use_final_subscription_url(admin, monkeypatch):
    async def fetch(url):
        return (b'{"spider":"../main.jar;md5;abc","sites":[{"key":"one","name":"One","type":3,"api":"csp_One","jar":"./extra.jar;md5;def"}]}',
                'https://cdn.example.org/config/sub.json')

    monkeypatch.setattr('app.subscriptions.fetch_subscription', fetch)
    response = admin.post('/api/import/subscription', json={'url': 'https://example.com/tv'})
    assert response.is_success
    config = response.json()['config']
    assert config['spider'] == 'https://cdn.example.org/main.jar;md5;abc'
    assert config['sites'][0]['jar'] == 'https://cdn.example.org/config/extra.jar;md5;def'
