import asyncio
import math
import re
from urllib.parse import urljoin, urlsplit

import aiohttp

from app.adapters import ADAPTERS
from app.models import http_url
from app.network import detection_error, fetch_manifest


ATTRIBUTE = re.compile(r'(?:^|,)([A-Z0-9-]+)=("[^"]*"|[^,"]*)')
UPSTREAM_ERRORS = (ValueError, TimeoutError, aiohttp.ClientError, OSError, RecursionError)
MASTER_TAGS = {'#EXT-X-STREAM-INF', '#EXT-X-I-FRAME-STREAM-INF', '#EXT-X-MEDIA'}


def first_variant(manifest, base_url):
    lines = [line.strip() for line in manifest.lstrip('\ufeff').splitlines() if line.strip()]
    tags = [line.partition(':')[0] for line in lines]
    if not MASTER_TAGS.intersection(tags):
        return None
    if not lines or lines[0] != '#EXTM3U':
        raise ValueError('不是有效的 M3U8 清单')
    if {'#EXTINF', '#EXT-X-TARGETDURATION', '#EXT-X-ENDLIST'}.intersection(tags):
        raise ValueError('清单同时包含主清单和媒体清单标签')
    if '#EXT-X-STREAM-INF' not in tags:
        raise ValueError('主清单没有可抽查的普通媒体子清单')
    index = tags.index('#EXT-X-STREAM-INF')
    if index + 1 == len(lines) or lines[index + 1].startswith('#'):
        raise ValueError('主清单的首个变体缺少媒体子清单地址')
    reference = lines[index + 1]
    if '{$' in reference:
        raise ValueError('暂不支持含变量的媒体子清单地址')
    url = http_url(urljoin(base_url, reference))
    if len(url) > 2048:
        raise ValueError('媒体子清单地址超过长度限制')
    return url


def inspect_manifest(manifest, base_url, patterns):
    lines = [line.strip() for line in manifest.lstrip('\ufeff').splitlines() if line.strip()]
    if not lines or lines[0] != '#EXTM3U':
        raise ValueError('不是有效的 M3U8 清单')
    if any(line.partition(':')[0] in MASTER_TAGS for line in lines):
        raise ValueError('只展开一层主清单，所选清单不是媒体子清单')
    if lines.count('#EXT-X-ENDLIST') != 1:
        raise ValueError('仅支持带有唯一 ENDLIST 的点播清单，不处理直播')
    has_segment_info = False
    duration = None
    segment_count = 0
    marker_count = 0
    matched_count = 0
    matched_seconds = 0.0
    for line in lines[1:]:
        tag, _, value = line.partition(':')
        if tag == '#EXTINF':
            if has_segment_info:
                raise ValueError('分片缺少地址')
            has_segment_info = True
            try:
                duration = float(value.partition(',')[0])
            except ValueError:
                duration = None
            if duration is not None and (not math.isfinite(duration) or duration <= 0):
                duration = None
        elif tag == '#EXT-X-DATERANGE':
            marker_count += any(key == 'SCTE35-OUT' and re.fullmatch(r'0[xX][a-fA-F0-9]+', data) is not None for key, data in ATTRIBUTE.findall(value))
        elif tag == '#EXT-X-CUE-OUT':
            marker_count += 1
        elif not line.startswith('#'):
            if not has_segment_info:
                raise ValueError('分片地址缺少 EXTINF')
            if '{$' in line:
                raise ValueError('暂不支持含变量的分片地址')
            url = http_url(urljoin(base_url, line))
            segment_count += 1
            has_segment_info = False
            if any(pattern in url for pattern in patterns):
                matched_count += 1
                matched_seconds = matched_seconds + duration if matched_seconds is not None and duration is not None else None
    if has_segment_info:
        raise ValueError('末尾分片缺少地址')
    if not segment_count:
        raise ValueError('清单没有可抽查的分片')
    return {
        'status': 'clues' if marker_count or matched_count else 'no_clues',
        'marker_count': marker_count,
        'matched_count': matched_count,
        'matched_seconds': matched_seconds if matched_seconds is not None and math.isfinite(matched_seconds) else None,
        'segment_count': segment_count,
    }


def pick_episode(item):
    playback = item.get('vod_play_url')
    if not isinstance(playback, str):
        return None
    names = item.get('vod_play_from')
    names = names.split('$$$') if isinstance(names, str) else []
    for index, line in enumerate(playback.split('$$$')):
        for entry in line.split('#'):
            entry = entry.strip()
            episode, url = '', entry
            if not entry.startswith(('http://', 'https://')) and '$' in entry:
                episode, url = (part.strip() for part in entry.split('$', 1))
            try:
                if len(url) > 2048 or not urlsplit(http_url(url)).path.lower().endswith('.m3u8'):
                    continue
            except ValueError:
                continue
            route = names[index].strip()[:80] if index < len(names) else ''
            return episode[:80], route or f'线路 {index + 1}', url
    return None


def unavailable(title, reason, **labels):
    return {'title': title, **labels, 'status': 'unavailable', 'reason': reason}


async def scan_playlist(url, patterns, title, **labels):
    try:
        manifest, effective_url = await fetch_manifest(url)
        variant_url = first_variant(manifest, effective_url)
        if variant_url is not None:
            if variant_url in (url, effective_url):
                raise ValueError('主清单的子清单地址指回自身')
            manifest, effective_url = await fetch_manifest(variant_url)
        return {'title': title, **labels, **inspect_manifest(manifest, effective_url, patterns)}
    except UPSTREAM_ERRORS as error:
        return unavailable(title, detection_error(error), **labels)


async def scan_source(source, playlist_url, patterns):
    samples = []
    try:
        async with asyncio.timeout(30):
            if playlist_url:
                samples.append(await scan_playlist(playlist_url, patterns, '手动提供的清单'))
            else:
                await scan_catalog(source, patterns, samples)
    except TimeoutError:
        samples.append(unavailable('抽查未完成', '总耗时达到 30 秒上限'))
    statuses = {sample['status'] for sample in samples}
    status = 'clues' if 'clues' in statuses else 'unavailable' if 'unavailable' in statuses else 'no_clues'
    return {'status': status, 'samples': samples, 'pattern_count': len(patterns)}


async def scan_catalog(source, patterns, samples):
    adapter = ADAPTERS[source['type']]
    selected = {}
    details = {}
    detail_error = '未取得可直接读取的 M3U8 地址（不调用第三方解析）'
    try:
        listing = (await adapter.content(source, {'ac': 'list', 'pg': 1}))['list']
    except UPSTREAM_ERRORS as error:
        samples.append(unavailable('采集接口', detection_error(error)))
        return
    for item in listing:
        selected.setdefault(str(item['vod_id']), item)
        if len(selected) == 2:
            break
    if not selected:
        samples.append(unavailable('采集接口', '首页没有可抽查的影片'))
        return
    try:
        if not all(pick_episode(item) for item in selected.values()):
            action = 'videolist' if source['type'] == 0 else 'detail'
            ids = ','.join(selected)
            if len(ids) > 512:
                raise ValueError('样本影片 ID 超过长度限制')
            payload = await adapter.content(source, {'ac': action, 'ids': ids})
            details = {str(item['vod_id']): item for item in payload['list'] if str(item['vod_id']) in selected}
    except UPSTREAM_ERRORS as error:
        detail_error = detection_error(error)

    seen_urls = set()
    for video_id, item in selected.items():
        title = item['vod_name'][:120]
        episode = pick_episode(item) or pick_episode(details.get(video_id, {}))
        if not episode:
            samples.append(unavailable(title, detail_error))
            continue
        episode_name, route, url = episode
        if url in seen_urls:
            continue
        seen_urls.add(url)
        samples.append(await scan_playlist(url, patterns, title, episode=episode_name, route=route))
