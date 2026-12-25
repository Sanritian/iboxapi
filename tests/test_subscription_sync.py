import json

import pytest


@pytest.fixture
def upstream(admin, monkeypatch, source_body):
    config = {'sites': [source_body, {**source_body, 'key': 'unselected'}],
              'lives': [{'name': '直播', 'url': 'https://example.com/old.m3u'}]}
    fetches = []

    async def fetch(url):
        fetches.append(url)
        if config.get('offline'):
            raise TimeoutError
        return json.dumps(config).encode(), url

    monkeypatch.setattr('app.subscriptions.fetch_subscription', fetch)
    link_id = admin.post('/api/subscription-links', json={'url': 'https://example.com/tv'}).json()['id']
    return f'/api/subscription-links/{link_id}', config, fetches


def tracked_import(admin, path, *, live=True):
    response = admin.post(f'{path}/import-preview')
    assert response.is_success, response.text
    token = response.json()['import_token']
    body = {'config': {'sites': []}, 'apply': True, 'import_token': token,
            'selected_indices': [1], 'selected_live_indices': [1] if live else [], 'include_globals': False}
    assert admin.post('/api/import', json=body).is_success
    assert admin.post('/api/import', json=body).status_code == 409


def preview(admin, path):
    response = admin.post(f'{path}/sync-preview')
    assert response.is_success, response.text
    return response.json()


def apply(admin, path, diff, selected):
    return admin.post(f'{path}/sync-apply', json={'revision': diff['revision'], 'selected': selected})


def test_sync_three_way_merge_and_explicit_new_sources(admin, upstream, source_body):
    path, config, fetches = upstream
    assert not preview(admin, path)['tracking']
    tracked_import(admin, path)
    assert preview(admin, path)['changes'] == []
    admin.post('/api/publication')
    feed = admin.get('/api/publication').json()['path']
    published = admin.get(feed).json()
    source_id = admin.get('/api/sources').json()['items'][0]['id']
    edited = {**source_body, 'api': 'https://example.com/local', 'name': '本地改名', 'notes': '保留', 'enabled': False}
    assert admin.put(f'/api/sources/{source_id}', json=edited).is_success
    config['sites'][0] = {**source_body, 'api': 'https://example.com/upstream', 'playerType': 2}
    config['sites'].append({**source_body, 'key': 'new'})
    config['lives'][0]['url'] = 'https://example.com/new.m3u'
    diff = preview(admin, path)
    changes = {(item['kind'], item['status']): item for item in diff['changes']}
    assert len(changes) == 3
    vod = changes['vod', 'modified']
    assert vod['conflict']
    api = next(field for field in vod['fields'] if field['field'] == 'api')
    assert api == {'field': 'api', 'conflict': True, 'before': source_body['api'], 'local': edited['api'], 'upstream': config['sites'][0]['api']}
    live = changes['live', 'modified']
    assert not live['conflict']
    calls = len(fetches)
    assert apply(admin, path, diff, [vod['id'], live['id']]).json() == {'applied': 2}
    assert len(fetches) == calls
    assert admin.get(feed).json() == published
    draft = admin.get('/api/sources').json()['items'][0]
    assert {field: draft[field] for field in ('name', 'notes', 'enabled')} == {field: edited[field] for field in ('name', 'notes', 'enabled')}
    assert draft['api'] == config['sites'][0]['api'] and draft['site']['playerType'] == 2
    assert admin.get('/api/live-sources').json()[0]['entry'] == config['lives'][0]
    next_diff = preview(admin, path)
    assert [(item['status'], item['key']) for item in next_diff['changes']] == [('new', 'new')]
    assert apply(admin, path, next_diff, [1]).is_success
    assert preview(admin, path)['changes'] == []
    assert admin.get('/api/subscription-links').json()[0]['tracked_count'] == 3


def test_sync_rejects_stale_previews_and_never_deletes_removed_sources(admin, upstream, source_body):
    path, config, _ = upstream
    tracked_import(admin, path)
    config['sites'][0] = {**source_body, 'name': '上游改名'}
    stale = preview(admin, path)
    item = admin.get('/api/sources').json()['items'][0]
    assert admin.put(f"/api/sources/{item['id']}", json={**source_body, 'name': '本地改名'}).is_success
    assert apply(admin, path, stale, [1]).status_code == 409
    config['sites'] = []
    config['lives'] = []
    diff = preview(admin, path)
    assert {(item['kind'], item['status'], item['blocked']) for item in diff['changes']} == {('vod', 'removed', True), ('live', 'removed', True)}
    assert apply(admin, path, diff, [1]).status_code == 422
    config['offline'] = True
    assert admin.post(f'{path}/sync-preview').status_code == 422
    assert admin.delete(path).is_success
    assert admin.get('/api/sources').json()['items'][0]['name'] == '本地改名'
    assert len(admin.get('/api/live-sources').json()) == 1


def test_sync_ignores_ambiguous_and_invalid_entries(admin, upstream, source_body):
    path, config, _ = upstream
    tracked_import(admin, path, live=False)
    config['sites'] = [{**source_body, 'type': 99}, {**source_body, 'key': 'duplicate'}, {**source_body, 'key': 'duplicate'}]
    diff = preview(admin, path)
    assert diff['ignored'] == 3
    assert diff['changes'] == []


def test_sync_preserves_existing_name_when_upstream_renames(admin, upstream, source_body):
    path, config, _ = upstream
    tracked_import(admin, path, live=False)
    config['sites'][0] = {**source_body, 'name': '上游改名', 'api': 'https://example.com/upstream'}
    diff = preview(admin, path)
    assert len(diff['changes']) == 1
    change = diff['changes'][0]
    assert {field['field'] for field in change['fields']} == {'name', 'api'}
    assert apply(admin, path, diff, [change['id']]).is_success
    draft = admin.get('/api/sources').json()['items'][0]
    assert draft['name'] == source_body['name']
    assert draft['api'] == 'https://example.com/upstream'
    assert preview(admin, path)['changes'] == []


def test_sync_disallows_merges_that_make_the_draft_invalid(admin, upstream, source_body):
    path, config, _ = upstream
    config['sites'][0] = {**source_body, 'type': 3, 'api': 'csp_Old'}
    tracked_import(admin, path, live=False)
    item = admin.get('/api/sources').json()['items'][0]
    assert admin.put(f"/api/sources/{item['id']}", json=source_body).is_success
    config['sites'][0]['api'] = 'csp_New'
    diff = preview(admin, path)
    assert diff['changes'][0]['blocked']
    assert apply(admin, path, diff, [1]).status_code == 422
