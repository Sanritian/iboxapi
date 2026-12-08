import pytest

from app.hls import preview


BASE = "https://media.example.com/film/index.m3u8"
RULE = {"patterns": ["/ads/"], "max_removed_ratio": 0.2}


def manifest(parts, extra=""):
    return "#EXTM3U\n#EXT-X-TARGETDURATION:10\n" + extra + "\n".join(f"#EXTINF:{duration},\n{url}" for duration, url in parts) + "\n#EXT-X-ENDLIST\n"


def test_filter_resolves_paths_and_preserves_discontinuity():
    result = preview(manifest([(10, "main.ts"), (2, "ads/spot.ts"), (10, "end.ts")]), BASE, RULE)
    assert result["safe"]
    assert result["matched_count"] == 1
    assert result["matched_seconds"] == 2
    assert "https://media.example.com/film/main.ts" in result["manifest"]
    assert "#EXT-X-DISCONTINUITY\n#EXTINF:10," in result["manifest"]
    assert "/ads/" not in result["manifest"]


def test_discontinuity_is_not_ad_evidence():
    text = manifest([(10, "main.ts"), (1, "short.ts")]).replace("#EXTINF:1", "#EXT-X-DISCONTINUITY\n#EXTINF:1")
    result = preview(text, BASE, RULE)
    assert result["matched_count"] == 0
    assert "short.ts" in result["manifest"]


def test_safety_threshold_returns_original_segments():
    result = preview(manifest([(10, "main.ts"), (10, "ads/spot.ts")]), BASE, RULE)
    assert not result["safe"]
    assert "/ads/spot.ts" in result["manifest"]


def test_all_ads_never_removes_everything():
    result = preview(manifest([(2, "ads/spot.ts")]), BASE, {**RULE, "max_removed_ratio": 1})
    assert not result["safe"]


@pytest.mark.parametrize("tag", ['#EXT-X-KEY:METHOD=AES-128,URI="key"\n', '#EXT-X-MAP:URI="init.mp4"\n', '#EXT-X-BYTERANGE:100@0\n', '#EXT-X-STREAM-INF:BANDWIDTH=1000\n', '#EXT-X-MEDIA:TYPE=AUDIO\n', '#EXT-X-PROGRAM-DATE-TIME:2026-01-01T00:00:00Z\n'])
def test_rejects_unsupported_formats(tag):
    with pytest.raises(ValueError, match="首版只支持"):
        preview(manifest([(10, "main.ts")], tag), BASE, RULE)


@pytest.mark.parametrize("duration", ["nan", "inf", "-1", "0", "20", "bad"])
def test_rejects_bad_durations(duration):
    with pytest.raises(ValueError, match="时长"):
        preview(manifest([(duration, "main.ts")]), BASE, RULE)


def test_live_and_incomplete_rejected():
    text = manifest([(10, "main.ts")])
    with pytest.raises(ValueError, match="点播"):
        preview(text.replace("#EXT-X-ENDLIST", ""), BASE, RULE)
    with pytest.raises(ValueError, match="不完整"):
        preview(text.replace("main.ts\n", ""), BASE, RULE)


def test_rejects_non_http_segment():
    with pytest.raises(ValueError):
        preview(manifest([(10, "file:///etc/passwd")]), BASE, RULE)
