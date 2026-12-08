import pytest

from app.adapters import parse_xml


XML = '''<?xml version="1.0" encoding="GB2312"?><rss><class><ty id="1">纪录片</ty></class><list page="1" pagecount="2" recordcount="9"><video><id>7</id><name><![CDATA[地球 & 海洋]]></name><tid>1</tid><type>纪录片</type><des><![CDATA[自然生态]]></des><dl><dd flag="线路">正片$https://example.com/v.m3u8</dd></dl></video></list></rss>'''.encode('gb2312')


def test_xml_cdata_encoding_and_fields():
    payload = parse_xml(XML)
    assert payload['list'][0]['vod_name'] == '地球 & 海洋'
    assert payload['list'][0]['vod_play_from'] == '线路'
    assert payload['total'] == '9'
    assert payload['class'][0]['type_name'] == '纪录片'


@pytest.mark.parametrize('body', [b'<html/>', b'<rss/>', b'<rss><list><video><name>x</name></video></list></rss>', b'<!DOCTYPE rss [<!ENTITY a "x">]><rss><list/></rss>', b'<rss><list><item/></list></rss>', b'<?xml version="1.0" encoding="BOGUS"?><rss/>', b'<rss>'])
def test_xml_rejects_unsupported_and_entities(body):
    with pytest.raises(ValueError):
        parse_xml(body)


def test_empty_xml_valid():
    assert parse_xml(b'<rss><list/></rss>')['list'] == []


def test_xml_import_export_publication_and_manual_check(admin, source_body, monkeypatch):
    source = {**source_body, 'type': 0}
    assert admin.post('/api/import', json={'config': {'sites': [source]}, 'apply': True}).json()['created'] == 1
    assert admin.get('/api/export').json()['sources'][0]['type'] == 0
    admin.post('/api/publication')
    path = admin.get('/api/publication').json()['path']
    site = admin.get(path).json()['sites'][0]
    assert site['type'] == 0 and site['api'] == source_body['api']

    async def fetch(url):
        return XML

    monkeypatch.setattr('app.adapters.fetch_bytes', fetch)
    source_id = admin.get('/api/sources').json()['items'][0]['id']
    result = admin.post(f'/api/sources/{source_id}/check').json()
    assert result == {'health': '接口可用', 'playback_verified': False}
