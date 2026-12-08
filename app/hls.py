import math
from urllib.parse import urljoin

from app.models import http_url


def preview(manifest: str, base_url: str, rule: dict) -> dict:
    headers, segments = parse_media(manifest, base_url)
    for segment in segments:
        segment['matches'] = [pattern for pattern in rule['patterns'] if pattern in segment['url']]
    total = sum(segment["duration"] for segment in segments)
    removed = sum(segment["duration"] for segment in segments if segment["matches"])
    ratio = removed / total
    safe = ratio <= rule["max_removed_ratio"] and any(not segment["matches"] for segment in segments)
    output = ["#EXTM3U", *headers]
    skipped = False
    for segment in segments:
        if safe and segment["matches"]:
            skipped = True
            continue
        tags = segment["tags"]
        if skipped and "#EXT-X-DISCONTINUITY" not in tags:
            output.append("#EXT-X-DISCONTINUITY")
        output.extend(tags)
        output.append(segment["url"])
        skipped = False
    output.append("#EXT-X-ENDLIST")
    return {"segments": [{key: value for key, value in segment.items() if key != "tags"} for segment in segments], "total_seconds": total, "matched_seconds": removed, "matched_count": sum(bool(segment["matches"]) for segment in segments), "removed_ratio": ratio, "safe": safe, "reason": "可导出预览结果；仍需实际播放器验证" if safe else "命中比例超过阈值或会删除全部内容，已保留原始分片", "manifest": "\n".join(output) + "\n", "automatic_playback_filtering": False}


def parse_media(manifest: str, base_url: str):
    lines = [line.strip() for line in manifest.lstrip("\ufeff").splitlines() if line.strip()]
    if not lines or lines[0] != "#EXTM3U":
        raise ValueError("不是有效的 M3U8 清单")
    allowed = {"#EXTM3U", "#EXT-X-VERSION", "#EXT-X-TARGETDURATION", "#EXT-X-MEDIA-SEQUENCE", "#EXT-X-PLAYLIST-TYPE", "#EXT-X-ENDLIST", "#EXT-X-DISCONTINUITY", "#EXTINF"}
    for line in lines:
        if line.startswith("#EXT") and line.split(":", 1)[0] not in allowed:
            raise ValueError("首版只支持未加密、无字节范围的简单点播媒体清单；主清单、密钥、初始化段或其他扩展标签不做处理")
    if lines[-1] != "#EXT-X-ENDLIST" or lines.count("#EXT-X-ENDLIST") != 1:
        raise ValueError("仅支持以 ENDLIST 结束的点播清单，不处理直播")
    target_lines = [line for line in lines if line.startswith("#EXT-X-TARGETDURATION:")]
    if len(target_lines) != 1:
        raise ValueError("清单必须具有唯一 TARGETDURATION")
    try:
        target = int(target_lines[0].split(":", 1)[1])
        if target <= 0:
            raise ValueError()
    except ValueError as error:
        raise ValueError("TARGETDURATION 无效") from error
    headers = []
    pending = []
    segments = []
    duration = None
    for line in lines:
        if line.startswith("#EXTINF:"):
            if duration is not None:
                raise ValueError("分片缺少地址")
            try:
                duration = float(line.split(":", 1)[1].split(",", 1)[0])
                if not math.isfinite(duration) or duration <= 0 or round(duration) > target:
                    raise ValueError()
            except ValueError as error:
                raise ValueError("分片时长无效或超过 TARGETDURATION") from error
            pending.append(line)
        elif line == "#EXT-X-DISCONTINUITY":
            pending.append(line)
        elif line.startswith("#"):
            if line in ("#EXTM3U", "#EXT-X-ENDLIST"):
                continue
            if line.startswith("#EXT"):
                if segments or duration is not None:
                    raise ValueError("不支持位于分片之间的全局标签")
                headers.append(line)
        else:
            if duration is None:
                raise ValueError("分片地址缺少 EXTINF")
            absolute = http_url(urljoin(base_url, line))
            segments.append({"index": len(segments) + 1, "url": absolute, "duration": duration, "tags": pending[:]})
            pending = []
            duration = None
    if not segments or pending or duration is not None:
        raise ValueError("清单为空或末尾分片不完整")
    return headers, segments
