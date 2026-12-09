import json
import time


ENDPOINT = '/api/subscription-links'
ENCRYPTED_SUBSCRIPTION = (b'$#fixture-key#$' + bytes.fromhex(
    '7266b5c8ff5ceb371bfe954b6b7773ee06f126ef84eceeafff18bb0eb38b2a07d6'
    'e47fb50837315dafa285245a882ddc77f4a872d4219e9d961a2e9e197eacc2c444'
    '9f41ac4b2bfc0081c3b1db7c98ed08c6d554fcbc19feb374ad0d96d1f2dd'
) + b'fixture-iv123').hex().encode()


def wait_for_status(client, link_id, status):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        row = next(row for row in client.get(ENDPOINT).json() if row['id'] == link_id)
        if row['status'] == status:
            return row
        time.sleep(0.02)
    raise AssertionError(f'Expected {status}, got {row}')


def test_link_library_filters_and_recovers_without_importing(admin, monkeypatch, source_body):
    good_url = 'https://example.com/tv'
    retry_url = 'https://example.com/retry'
    page_url = 'https://example.com/page'
    config = {'sites': [source_body]}
    responses = {good_url: config, retry_url: None, page_url: {'urls': [{'url': good_url}]}}

    async def fetch(url):
        if responses[url] is None:
            raise TimeoutError()
        return json.dumps(responses[url]).encode(), url

    monkeypatch.setattr('app.subscriptions.fetch_subscription', fetch)
    good = admin.post(ENDPOINT, json={'name': '好用的接口', 'url': good_url}).json()['id']
    retry = admin.post(ENDPOINT, json={'url': retry_url}).json()['id']
    page = admin.post(ENDPOINT, json={'url': page_url}).json()['id']
    assert admin.post(ENDPOINT, json={'url': good_url}).status_code == 409
    assert wait_for_status(admin, good, 'ready')['checked_at']
    assert '超时' in wait_for_status(admin, retry, 'failed')['detail']
    assert '多仓' in wait_for_status(admin, page, 'failed')['detail']
    assert admin.get('/api/overview').json()['link_total'] == 3
    assert admin.get(f'{ENDPOINT}?ready=true').json() == [{'id': good, 'name': '好用的接口', 'url': good_url}]
    assert admin.get('/api/sources').json()['total'] == 0
    responses[retry_url] = config
    assert admin.post(f'{ENDPOINT}/{retry}/check').status_code == 202
    wait_for_status(admin, retry, 'ready')
    assert {row['id'] for row in admin.get(f'{ENDPOINT}?ready=true').json()} == {good, retry}

    responses[good_url] = None
    with admin.app.state.store.connect() as connection:
        connection.execute("UPDATE subscription_links SET checked_at=datetime('now','-7 hours') WHERE id=?", (good,))
    assert admin.post(f'{ENDPOINT}/{retry}/check').is_success
    wait_for_status(admin, good, 'failed')
    assert [row['id'] for row in admin.get(f'{ENDPOINT}?ready=true').json()] == [retry]
    assert admin.post('/api/import/subscription', json={'url': retry_url}).json()['preview']['created'] == 1
    assert admin.delete(f'{ENDPOINT}/{good}').is_success
    assert admin.get('/api/overview').json()['link_total'] == 2
    assert {row['id'] for row in admin.get(ENDPOINT).json()} == {page, retry}


def test_link_library_is_private_and_uses_public_network_guard(client):
    assert client.get(f'{ENDPOINT}?ready=true').status_code == 401
    assert client.post(ENDPOINT, json={'url': 'https://example.com'}).status_code == 401
    assert client.post('/auth/login', json={'password': 'test-password-for-boxapi'}).is_success
    assert client.post(ENDPOINT, json={'url': 'file:///tmp/list.json'}).status_code == 422
    link_id = client.post(ENDPOINT, json={'url': 'http://127.0.0.1/config'}).json()['id']
    assert '内网' in wait_for_status(client, link_id, 'failed')['detail']
    assert not client.get(f'{ENDPOINT}?ready=true').json()


def test_encrypted_subscription_preview_and_link_detection(admin, monkeypatch):
    url = 'https://example.com/tv'
    broken_url = 'https://example.com/broken'

    async def fetch(address, *, headers=None):
        if headers is None:
            return b'<!doctype html><html></html>', address
        if address == broken_url:
            return ENCRYPTED_SUBSCRIPTION[:-2], address
        return b'\xef\xbb\xbf' + ENCRYPTED_SUBSCRIPTION + b'\n', address

    monkeypatch.setattr('app.network._fetch_bytes', fetch)
    preview = admin.post('/api/import/subscription', json={'url': url})
    assert preview.is_success
    assert preview.json()['config']['sites'][0]['key'] == 'fixture'
    assert preview.json()['preview']['created'] == 1
    broken = admin.post('/api/import/subscription', json={'url': broken_url})
    assert broken.status_code == 422
    assert '加密订阅格式无效' in broken.json()['detail']
    ready_id = admin.post(ENDPOINT, json={'url': url}).json()['id']
    broken_id = admin.post(ENDPOINT, json={'url': broken_url}).json()['id']
    wait_for_status(admin, ready_id, 'ready')
    assert '加密订阅格式无效' in wait_for_status(admin, broken_id, 'failed')['detail']
    assert [result['id'] for result in admin.get(f'{ENDPOINT}?ready=true').json()] == [ready_id]
