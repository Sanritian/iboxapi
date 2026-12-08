import asyncio

import pytest

from app.ad_scan import inspect_manifest, scan_playlist
from app.hls import preview
from app.network import fetch_manifest


MANIFEST = '#EXTM3U\n#EXT-X-TARGETDURATION:6\n#EXTINF:6,\nparts/clip.ts\n#EXT-X-ENDLIST\n'
MASTER = '#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio",NAME="Audio",URI="audio.m3u8"\n#EXT-X-STREAM-INF:BANDWIDTH=2000,AUDIO="audio"\nchild/media\n#EXT-X-STREAM-INF:BANDWIDTH=4000\nother.m3u8\n'
COMPLEX_MEDIA = '''#EXTM3U
#EXT-X-TARGETDURATION:6
#EXT-X-KEY:METHOD=AES-128,URI="key-only.example"
#EXT-X-MAP:URI="init-only.mp4"
#EXTINF:6,
#EXT-X-BYTERANGE:1000@0
parts/clip.m4s
#EXT-X-VENDOR-TAG:example
#EXTINF:4,
#EXT-X-BYTERANGE:1000
parts/clip.m4s
#EXT-X-ENDLIST
'''


def test_scan_counts_markers_and_absolute_address_matches():
    manifest = MANIFEST.replace('#EXTINF', '#EXT-X-CUE-OUT:6\n#EXT-X-DATERANGE:ID="break",SCTE35-OUT=0xFC\n#EXTINF')
    result = inspect_manifest(manifest, 'https://example.com/ads/index.m3u8', ['/ads/'])
    assert result == {'status': 'clues', 'marker_count': 2, 'matched_count': 1, 'matched_seconds': 6, 'segment_count': 1}


def test_discontinuity_and_ordinary_date_range_are_not_clues():
    manifest = MANIFEST.replace('#EXTINF', '#EXT-X-DISCONTINUITY\n#EXT-X-DATERANGE:ID="label,SCTE35-OUT=0xFA",X-META="ordinary"\n#EXTINF')
    assert inspect_manifest(manifest, 'https://example.com/index.m3u8', [])['status'] == 'no_clues'


@pytest.mark.parametrize(('manifest', 'message'), [
    ('#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=2000\nvariant.m3u8', '主清单'),
    (MANIFEST.replace('#EXT-X-ENDLIST\n', ''), 'ENDLIST'),
    (COMPLEX_MEDIA.replace('parts/clip.m4s', '{$path}/clip.m4s'), '变量'),
    (COMPLEX_MEDIA.replace('#EXTINF:6,\n', ''), '缺少 EXTINF'),
    ('#EXT-X-VENDOR-TAG:example\n' + MANIFEST, '不是有效'),
])
def test_unsupported_manifests_do_not_report_clean(manifest, message):
    with pytest.raises(ValueError, match=message):
        inspect_manifest(manifest, 'https://example.com/index.m3u8', [])


def test_complex_media_is_scannable_but_not_exportable():
    base_url = 'https://example.com/media/index.m3u8'
    assert inspect_manifest(COMPLEX_MEDIA, base_url, ['/media/parts/']) == {
        'status': 'clues', 'marker_count': 0, 'matched_count': 2, 'matched_seconds': 10, 'segment_count': 2,
    }
    assert inspect_manifest(COMPLEX_MEDIA, base_url, ['key-only', 'init-only'])['status'] == 'no_clues'
    with pytest.raises(ValueError, match='未加密'):
        preview(COMPLEX_MEDIA, base_url, {'patterns': ['/media/parts/'], 'max_removed_ratio': 0.2})


def test_duration_exceeding_target_is_scannable_but_not_exportable():
    manifest = MANIFEST.replace('#EXTINF:6,', '#EXTINF:10.25,')
    base_url = 'https://example.com/index.m3u8'
    assert inspect_manifest(manifest, base_url, ['clip.ts'])['matched_seconds'] == 10.25
    with pytest.raises(ValueError, match='超过 TARGETDURATION'):
        preview(manifest, base_url, {'patterns': ['clip.ts'], 'max_removed_ratio': 0.2})


@pytest.mark.parametrize('duration', ['0', '-1', 'NaN', 'inf', 'invalid', ''])
def test_invalid_matched_duration_does_not_hide_clues(duration):
    manifest = MANIFEST.replace('#EXTINF:6,', f'#EXT-X-CUE-OUT:6\n#EXTINF:{duration},')
    result = inspect_manifest(manifest, 'https://example.com/index.m3u8', ['clip.ts'])
    assert result == {'status': 'clues', 'marker_count': 1, 'matched_count': 1, 'matched_seconds': None, 'segment_count': 1}


def test_ad_scan_serializes_unavailable_time(admin, source_body, monkeypatch):
    source_id = admin.post('/api/sources', json=source_body).json()['id']

    async def fetch(url):
        return MANIFEST.replace('#EXTINF:6,', '#EXTINF:1e308,').replace(
            '#EXT-X-ENDLIST', '#EXTINF:1e308,\nparts/clip.ts\n#EXT-X-ENDLIST'
        ), url

    monkeypatch.setattr('app.ad_scan.fetch_manifest', fetch)
    admin.post('/api/rules', json={'source_id': source_id, 'name': '关联', 'patterns': ['clip.ts']})
    response = admin.post(f'/api/sources/{source_id}/ad-scan', json={'playlist_url': 'https://example.com/index.m3u8'})
    assert response.status_code == 200
    sample = response.json()['samples'][0]
    assert sample['matched_count'] == 2 and sample['matched_seconds'] is None


def test_scan_fetches_only_one_variant_and_resolves_redirected_urls(monkeypatch):
    requests = []

    async def fetch(url):
        requests.append(url)
        if len(requests) == 1:
            return MASTER, 'https://redirect.example/hls/master.m3u8'
        return COMPLEX_MEDIA, 'https://cdn.example/ads/media'

    monkeypatch.setattr('app.ad_scan.fetch_manifest', fetch)
    result = asyncio.run(scan_playlist('https://example.com/master.m3u8', ['/ads/parts/'], '测试'))
    assert result['status'] == 'clues'
    assert result['matched_count'] == 2
    assert requests == ['https://example.com/master.m3u8', 'https://redirect.example/hls/child/media']


@pytest.mark.parametrize(('master', 'count', 'reason'), [
    (MASTER, 2, '只展开一层'),
    (MASTER.replace('child/media', '/master.m3u8'), 1, '指回自身'),
    (MASTER.replace('child/media', ''), 1, '缺少媒体子清单地址'),
    (MASTER.replace('child/media', '#EXTINF:6,\nclip.ts'), 1, '同时包含'),
    ('#EXTM3U\n#EXT-X-I-FRAME-STREAM-INF:BANDWIDTH=2000,URI="iframe.m3u8"\n', 1, '没有可抽查'),
])
def test_scan_does_not_follow_nested_or_unusable_variants(monkeypatch, master, count, reason):
    requests = []

    async def fetch(url):
        requests.append(url)
        return master, url

    monkeypatch.setattr('app.ad_scan.fetch_manifest', fetch)
    result = asyncio.run(scan_playlist('https://example.com/master.m3u8', [], '测试'))
    assert result['status'] == 'unavailable'
    assert reason in result['reason']
    assert len(requests) == count


def test_scan_variant_uses_existing_network_checks(monkeypatch):
    master_url = 'https://example.com/master.m3u8'

    async def fetch(url):
        if url == master_url:
            return MASTER.replace('child/media', 'http://127.0.0.1/child.m3u8'), url
        return await fetch_manifest(url)

    monkeypatch.setattr('app.ad_scan.fetch_manifest', fetch)
    result = asyncio.run(scan_playlist(master_url, [], '测试'))
    assert result['status'] == 'unavailable'
    assert '不允许访问内网' in result['reason']


@pytest.mark.parametrize(('source_type', 'detail_action'), [(0, 'videolist'), (1, 'detail')])
def test_auto_scan_uses_two_titles_and_one_playlist_per_title(admin, source_body, monkeypatch, source_type, detail_action):
    source_id = admin.post('/api/sources', json={**source_body, 'type': source_type}).json()['id']
    other_id = admin.post('/api/sources', json={**source_body, 'key': 'other'}).json()['id']
    admin.post('/api/rules', json={'source_id': source_id, 'name': '关联', 'patterns': ['/ads/']})
    admin.post('/api/rules', json={'source_id': other_id, 'name': '无关', 'patterns': ['clip.ts']})
    requests = []

    async def content(self, source, parameters):
        requests.append(parameters)
        if parameters['ac'] == 'list':
            return {'list': [{'vod_id': number, 'vod_name': f'Sample {number}'} for number in [1, 1, 2, 3]]}
        return {'list': [
            {'vod_id': number, 'vod_play_from': '解析线路$$$直连', 'vod_play_url':
             f'第1集$https://example.com/player$$$第1集$https://cdn.example.com/{number}.m3u8#第2集$https://cdn.example.com/skip.m3u8'}
            for number in [2, 1, 3]
        ]}

    async def fetch(url):
        requests.append(url)
        return MANIFEST, 'https://cdn.example.com/ads/index.m3u8' if url.endswith('/1.m3u8') else url

    monkeypatch.setattr('app.adapters.JsonVodAdapter.content', content)
    monkeypatch.setattr('app.adapters.XmlVodAdapter.content', content)
    monkeypatch.setattr('app.ad_scan.fetch_manifest', fetch)
    response = admin.post(f'/api/sources/{source_id}/ad-scan', json={})
    assert response.status_code == 200
    result = response.json()
    assert result['status'] == 'clues' and result['pattern_count'] == 1
    assert [sample['status'] for sample in result['samples']] == ['clues', 'no_clues']
    assert all(sample['episode'] == '第1集' and sample['route'] == '直连' for sample in result['samples'])
    assert requests == [{'ac': 'list', 'pg': 1}, {'ac': detail_action, 'ids': '1,2'}, 'https://cdn.example.com/1.m3u8', 'https://cdn.example.com/2.m3u8']
    assert 'cdn.example' not in response.text


def test_plugin_requires_a_url_and_reports_upstream_failure(admin, source_body, monkeypatch):
    source_id = admin.post('/api/sources', json={**source_body, 'type': 3}).json()['id']
    path = f'/api/sources/{source_id}/ad-scan'
    assert admin.post(path, json={}).status_code == 422

    async def fetch(url):
        assert url == 'https://cdn.example.com/media'
        raise TimeoutError

    monkeypatch.setattr('app.ad_scan.fetch_manifest', fetch)
    result = admin.post(path, json={'playlist_url': 'https://cdn.example.com/media'}).json()
    assert result['status'] == 'unavailable'
    assert '超时' in result['samples'][0]['reason']


def test_scan_requires_authentication_and_rejects_busy_workers(client, source_body):
    from tests.conftest import PASSWORD

    assert client.post('/api/sources/1/ad-scan', json={}).status_code == 401
    client.post('/auth/login', json={'password': PASSWORD})
    source_id = client.post('/api/sources', json=source_body).json()['id']
    client.app.state.ad_scan_slots = asyncio.Semaphore(0)
    assert client.post(f'/api/sources/{source_id}/ad-scan', json={}).status_code == 429
