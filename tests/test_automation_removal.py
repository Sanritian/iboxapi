import json

from app.storage import Store


def test_removed_automation_routes_and_ui(admin):
    for path in ('/api/automation', '/content/old-token/1'):
        assert admin.get(path).status_code == 404
    for path in ('/api/automation/discovery/run', '/api/automation/health/run', '/api/candidates/1/approve', '/api/candidates/1/reject', '/api/sources/1/recover'):
        assert admin.post(path).status_code == 404
    assert admin.put('/api/automation', json={'filtering': True}).status_code == 404
    assert not hasattr(admin.app.state, 'automation')
    assert '自动化与过滤' not in admin.get('/').text
    assert '/api/automation' not in admin.get('/static/app.js').text
    assert 'automation-view' not in admin.get('/static/style.css').text


def test_migration_removes_automation_without_losing_sources(tmp_path, source_body):
    source_body = {**source_body, 'enabled': True, 'type': 1}
    path = str(tmp_path / 'upgrade.db')
    database = Store(path)
    token = database.setting('token')
    disabled = {**source_body, 'key': 'disabled', 'enabled': False, 'type': 0}
    publication = {'sites': [source_body, disabled], 'parses': [], 'flags': []}
    with database.connect() as connection:
        for name, definition in {
            'failures': 'INTEGER NOT NULL DEFAULT 0',
            'checked_at': 'TEXT',
            'last_success': 'TEXT',
            'quarantine': "TEXT NOT NULL DEFAULT ''",
            'recoverable': 'INTEGER NOT NULL DEFAULT 0',
        }.items():
            connection.execute(f'ALTER TABLE sources ADD COLUMN {name} {definition}')
        connection.execute('INSERT INTO sources(id,key,body,quarantine,failures) VALUES (1,?,?,?,?)', (source_body['key'], json.dumps(source_body), 'health', 3))
        connection.execute('INSERT INTO sources(id,key,body,quarantine) VALUES (2,?,?,?)', (disabled['key'], json.dumps(disabled), 'adult'))
        connection.execute("CREATE TABLE rules (id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE, body TEXT NOT NULL)")
        connection.execute("INSERT INTO rules(id,source_id,body) VALUES (1,1,'{}')")
        connection.execute('INSERT INTO publications(id,body) VALUES (1,?)', (json.dumps(publication),))
        connection.execute("UPDATE settings SET value='1' WHERE key='active_publication'")
        connection.execute("INSERT INTO settings VALUES ('automation', ?)", (json.dumps({'filtering': True, 'discovery_enabled': True, 'health_enabled': True}),))
        connection.execute('CREATE TABLE candidates(id INTEGER PRIMARY KEY, api TEXT)')
        connection.execute('CREATE TABLE candidate_origins(candidate_id INTEGER REFERENCES candidates(id), origin TEXT)')
        connection.execute("INSERT INTO candidates VALUES (1,'https://example.com/api')")
        connection.execute("INSERT INTO candidate_origins VALUES (1,'example.com')")
        for table in ('visits', 'tasks', 'source_exclusions'):
            connection.execute(f'CREATE TABLE {table}(value TEXT)')
            connection.execute(f"INSERT INTO {table} VALUES ('legacy')")

    for attempt in range(2):
        database = Store(path)
        assert database.setting('token') == token
        assert database.setting('active_publication') == '1'
        with database.connect() as connection:
            tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            assert not tables.intersection({'candidates', 'candidate_origins', 'visits', 'tasks', 'source_exclusions'})
            columns = {row['name'] for row in connection.execute('PRAGMA table_info(sources)')}
            assert not columns.intersection({'quarantine', 'failures', 'recoverable', 'checked_at', 'last_success'})
            assert connection.execute("SELECT 1 FROM settings WHERE key='automation'").fetchone() is None
            sources = [database.source(row) for row in connection.execute('SELECT * FROM sources ORDER BY id')]
            assert sources[0]['id'] == 1 and sources[0]['enabled']
            assert sources[1]['id'] == 2 and not sources[1]['enabled'] and sources[1]['type'] == 0
            assert json.loads(connection.execute('SELECT body FROM sources WHERE id=1').fetchone()[0]) == source_body
            assert connection.execute('SELECT source_id FROM rules').fetchone()[0] == 1
            assert json.loads(connection.execute('SELECT body FROM publications').fetchone()[0]) == publication
            assert not connection.execute('PRAGMA foreign_key_check').fetchall()


def test_manual_check_does_not_quarantine_or_change_publication(admin, source_body, monkeypatch):
    async def failed(source):
        raise TimeoutError()

    monkeypatch.setattr('app.main.ADAPTERS', {1: type('Adapter', (), {'check': staticmethod(failed)})()})
    source_id = admin.post('/api/sources', json=source_body).json()['id']
    for attempt in range(4):
        response = admin.post(f'/api/sources/{source_id}/check')
        assert response.status_code == 200
        assert '超时' in response.json()['health']
        assert not response.json()['playback_verified']
    source = admin.get('/api/sources').json()['items'][0]
    assert source['enabled']
    assert 'quarantine' not in source and 'failures' not in source


def test_published_feed_keeps_original_upstream(admin, source_body):
    admin.post('/api/sources', json=source_body)
    version = admin.post('/api/publication').json()['version']
    path = admin.get('/api/publication').json()['path']
    site = admin.get(path).json()['sites'][0]
    assert site['api'] == source_body['api'] and site['type'] == 1
    assert admin.post(f'/api/publication/{version}/restore').status_code == 200
    assert admin.get(path).json()['sites'][0] == site
