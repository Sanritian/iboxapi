import json

from app.storage import Store


def test_fresh_install_has_no_builtin_source_or_catalog_routes(admin):
    assert admin.get('/api/sources').json()['total'] == 0
    for path in ('/api/douban', '/douban/token/1', '/static/douban.js'):
        assert admin.get(path).status_code == 404
    assert 'douban' not in admin.get('/').text


def test_upgrade_removes_catalog_only_and_is_repeatable(tmp_path, source_body):
    path = str(tmp_path / 'upgrade.sqlite3')
    store = Store(path)
    token = store.setting('token')
    ordinary = {**source_body, 'kind': 'vod', 'key': 'boxapi_douban', 'name': '豆瓣同名普通源'}
    with store.connect() as connection:
        connection.execute('INSERT INTO sources(id,key,body) VALUES (1,?,?)', (ordinary['key'], json.dumps(ordinary)))
        connection.execute('INSERT INTO sources(id,key,body) VALUES (2,?,?)', ('custom_home', json.dumps({**source_body, 'key': 'custom_home', 'kind': 'douban'})))
        connection.execute("CREATE TABLE rules (id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE, body TEXT NOT NULL)")
        connection.execute("INSERT INTO rules VALUES (1,1,'{}')")
        connection.execute("INSERT INTO rules VALUES (2,2,'{}')")
        connection.execute("INSERT INTO settings VALUES ('douban','{}')")
        connection.execute("INSERT INTO settings VALUES ('douban_source_initialized','1')")
        connection.execute('CREATE TABLE recommendations(id INTEGER PRIMARY KEY)')
        connection.execute('CREATE TABLE recommendation_bindings(recommendation_id INTEGER REFERENCES recommendations(id))')
        connection.execute('INSERT INTO recommendations VALUES (1)')
        connection.execute('INSERT INTO recommendation_bindings VALUES (1)')
        connection.execute('CREATE TABLE publication_catalogs(body TEXT)')
        connection.execute('CREATE TABLE catalog_fetch_cache(body TEXT)')
        config = {'sites': [source_body, {'key': 'custom_home', 'api': 'boxapi:douban:tencent'}, {'key': 'boxapi_recommendations', 'api': ''}, {'key': 'boxapi_douban', 'api': source_body['api']}], 'parses': [], 'flags': []}
        connection.execute('INSERT INTO publications(id,body) VALUES (1,?)', (json.dumps(config),))
        connection.execute("UPDATE settings SET value='1' WHERE key='active_publication'")
    for _ in range(2):
        store = Store(path)
        assert store.setting('token') == token
        assert store.setting('active_publication') == '1'
        with store.connect() as connection:
            sources = connection.execute('SELECT body FROM sources').fetchall()
            assert len(sources) == 1
            assert json.loads(sources[0][0]) == {key: value for key, value in ordinary.items() if key != 'kind'}
            assert [row[0] for row in connection.execute('SELECT id FROM rules')] == [1]
            assert not connection.execute("SELECT key FROM settings WHERE key LIKE 'douban%'").fetchall()
            tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            assert not tables & {'recommendations', 'recommendation_bindings', 'publication_catalogs', 'catalog_fetch_cache'}
            assert json.loads(connection.execute('SELECT body FROM publications').fetchone()[0])['sites'] == [config['sites'][0], config['sites'][3]]


def test_legacy_catalog_import_rejected_but_ordinary_export_supported(admin, source_body):
    response = admin.post('/api/import', json={'config': {'sources': [{**source_body, 'kind': 'douban'}]}, 'apply': True})
    assert response.status_code == 422
    response = admin.post('/api/import', json={'config': {'sources': [{**source_body, 'kind': 'vod'}]}, 'apply': True})
    assert response.status_code == 200
    assert 'kind' not in admin.get('/api/export').json()['sources'][0]
