import plistlib
import random
from io import BytesIO
from zipfile import ZipFile

import pytest

from app.lanzou import is_lanzou_share
from app.software import APK_TYPE, MAX_CUSTOM_ICON, safe_package_filename
from tests.conftest import PASSWORD


BROWSER = {"Accept": "text/html,application/xhtml+xml,*/*;q=0.8", "Sec-Fetch-Mode": "navigate"}


def publish(admin, source_body):
    assert admin.post("/api/sources", json=source_body).is_success
    assert admin.post("/api/publication").is_success
    return admin.get("/api/publication").json()["path"]


@pytest.mark.parametrize("url, expected", [
    ("https://example.lanzouq.com/a?x=1&y=2", True),
    ("https://lanzouq.com.example.org/a", False),
    ("https://lanzouq.com:444/a", False),
    ("https://example.org/a", False),
])
def test_lanzou_share_detection(url, expected):
    assert is_lanzou_share(url) is expected


@pytest.mark.parametrize("password", ["", "aB08"])
def test_lanzou_download_resolution(client, admin, source_body, monkeypatch, password):
    settings = "/api/software/settings/lanzou"
    endpoint = "http://lanzouapi/"
    share = "https://example.lanzouq.com/abc?first=1&second=2"
    ordinary = "https://example.com/app.apk"
    direct = "https://cdn.example.com/app.apk?sig=a%2Bb"
    calls = []

    async def resolve(configured_endpoint, saved_share, saved_password):
        calls.append((configured_endpoint, saved_share, saved_password))
        return direct

    monkeypatch.setattr("app.software.resolve_share", resolve)
    private = publish(admin, source_body)
    entered_share = f"{share} 密码:{password}" if password else share
    response = admin.post("/api/software", json={"name": "蓝奏下载", "url": entered_share})
    assert response.status_code == 201, response.text
    item = response.json()["id"]
    assert admin.put(f"/api/software/{item}", json={"name": "蓝奏下载", "url": share}).is_success
    item_data = admin.get("/api/software").json()["items"][0]
    assert item_data["url"] == share and "share_password" not in item_data
    admin.post("/api/software", json={"name": "普通下载", "url": ordinary}).raise_for_status()
    assert share.replace("&", "&amp;") in admin.get(f"{private}?format=html").text
    assert admin.put(settings, json={"endpoint": endpoint + "?url="}).status_code == 422
    assert admin.put(settings, json={"endpoint": endpoint}).json() == {"endpoint": endpoint}

    private_link = f"{private}/software/{item}.link"
    public_link = f"/software/{item}.link"
    page = admin.get(f"{private}?format=html").text
    assert private_link in page and ordinary in page and endpoint not in page
    if password:
        assert password not in page
    assert not calls
    assert admin.get(public_link, follow_redirects=False).status_code == 404
    assert admin.get(f"/tvbox/invalid.json/software/{item}.link", follow_redirects=False).status_code == 404
    assert not calls

    assert admin.post("/api/publication/short-address", json={"enabled": True}).is_success
    for link in (private_link, public_link):
        response = admin.get(link, follow_redirects=False)
        assert response.status_code == 302
        assert response.headers["location"] == direct
        assert response.headers["cache-control"] == "no-store"
    assert calls == [(endpoint, share, password), (endpoint, share, password)]

    assert admin.put(settings, json={"endpoint": ""}).is_success
    assert admin.get(private_link, follow_redirects=False).status_code == 404
    client.cookies.clear()
    assert client.get(settings).status_code == 401
    assert client.put(settings, json={"endpoint": endpoint}).status_code == 401


def upload(client):
    file = BytesIO()
    with ZipFile(file, "w") as archive:
        archive.writestr("AndroidManifest.xml", b"manifest")
    content = file.getvalue()
    result = client.post("/api/software/apk?name=Test", content=content, headers={"Content-Type": APK_TYPE})
    assert result.status_code == 201, result.text
    return result.json()["id"], content


def test_subscription_distinguishes_browser_navigation_from_tvbox(admin, source_body):
    private = publish(admin, source_body)
    assert 'id="subscription-title"' not in admin.get("/", headers=BROWSER).text
    assert admin.post("/api/publication/short-address", json={"enabled": True}).is_success
    expected = admin.get(private).json()
    for path in (private, "/"):
        response = admin.get(f"{path}?format=html", headers=BROWSER)
        assert response.headers["content-type"].startswith("text/html")
        assert response.headers["vary"] == "Accept, Sec-Fetch-Mode, User-Agent"
        assert "复制订阅地址" in response.text
        assert source_body["api"] not in response.text
        browser_response = admin.get(path, headers=BROWSER)
        assert browser_response.headers["content-type"].startswith("text/html")
        http_browser = {
            "Accept": BROWSER["Accept"],
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        }
        assert admin.get(path, headers=http_browser).headers["content-type"].startswith("text/html")
        for headers in (
            {"Accept": "text/html", "User-Agent": "okhttp/3.12.13"},
            {**http_browser, "Accept": "*/*"},
            {**http_browser, "Sec-Fetch-Mode": "cors"},
        ):
            response = admin.get(path, headers=headers)
            assert response.headers["content-type"] == "application/json"
            assert response.json() == expected
        assert admin.get(f"{path}?format=json", headers=BROWSER).json() == expected
        assert admin.get(f"{path}?format=json", headers=http_browser).json() == expected
    assert admin.get("/tvbox/wrong.json?format=html", headers=BROWSER).status_code == 404


def test_public_page_uses_media_subscription_title_and_hides_live_count(admin, source_body):
    private = publish(admin, source_body)
    response = admin.get(f"{private}?format=html", headers=BROWSER)
    assert "媒体信息订阅" in response.text
    assert "个人媒体信息订阅" not in response.text
    assert "电视订阅" not in response.text
    assert "直播组" not in response.text
    assert "当前发布" in response.text
    assert "影视源" in response.text
    assert "软件数" in response.text
    assert '<div class="feed-publication-count"><span>软件数</span><strong>0</strong></div>' in response.text


def test_public_page_subscription_address_uses_http(admin, source_body):
    feed = publish(admin, source_body)
    response = admin.get(f"{feed}?format=html", headers=BROWSER)
    assert response.headers["content-type"].startswith("text/html")
    script = admin.get("/static/subscription.js").text
    assert "feed.protocol = 'http:';" in script
    assert "address.value = feed.href;" in script


def test_public_software_cards_use_local_icons_and_initials(admin, source_body):
    feed = publish(admin, source_body)
    for name, url in (
        ("电视播放器", "https://www.videolan.org/vlc/download-android.html"),
        ("Just Player", "https://example.com/just"),
        ("自定义软件", "https://example.com/custom"),
    ):
        assert admin.post("/api/software", json={"name": name, "url": url}).is_success

    admin.cookies.clear()
    page = admin.get(f"{feed}?format=html", headers=BROWSER).text
    assert page.count('<article data-kind="link" data-platforms="">') == 3
    for icon in ("vlc", "just"):
        path = f"/static/software-icons/{icon}.png"
        assert f'src="{path}"' in page
        assert admin.get(path).headers["content-type"] == "image/png"
    assert '<div class="software-icon" aria-hidden="true"><span>自</span></div>' in page


def test_apk_icon_is_extracted_served_and_removed_with_apk(admin, source_body, monkeypatch):
    feed = publish(admin, source_body)
    icon_data = b"\x89PNG\r\n\x1a\nexample-icon"
    monkeypatch.setattr("app.software.extract_apk_icon", lambda path: icon_data)
    app_id, _ = upload(admin)
    icon_path = f"{feed}/software/{app_id}.icon"
    admin_icon = f"/api/software/{app_id}/icon"
    assert admin.get("/api/software").json()["items"][0]["icon_url"] == admin_icon
    assert admin.get(admin_icon).content == icon_data
    response = admin.get(icon_path)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("image/png")
    assert response.content == icon_data
    page = admin.get(f"{feed}?format=html", headers=BROWSER).text
    assert f'src="{icon_path}"' in page

    admin.cookies.clear()
    assert admin.get(admin_icon).status_code == 401
    assert admin.get(icon_path).content == icon_data
    assert admin.post("/auth/login", json={"password": PASSWORD}).is_success
    assert admin.delete(f"/api/software/{app_id}").is_success
    assert admin.get(icon_path).status_code == 404


def test_apk_icon_extraction_reads_declared_raster_resource(tmp_path, monkeypatch):
    from app.software import extract_apk_icon

    icon_data = b"\x89PNG\r\n\x1a\nexample-icon"

    class ParsedAPK:
        def __init__(self, data, raw):
            assert raw is True
            with ZipFile(BytesIO(data)) as archive:
                assert archive.namelist() == ["AndroidManifest.xml", "resources.arsc"]

        def get_app_icon(self, max_dpi):
            assert max_dpi == 640
            return "res/mipmap-xxxhdpi/ic_launcher.png"

    monkeypatch.setattr("androguard.core.apk.APK", ParsedAPK)
    path = tmp_path / "app.apk"
    with ZipFile(path, "w") as archive:
        archive.writestr("AndroidManifest.xml", b"manifest")
        archive.writestr("resources.arsc", b"resources")
        archive.writestr("res/mipmap-xxxhdpi/ic_launcher.png", icon_data)

    assert extract_apk_icon(path) == icon_data


def test_software_download_visibility_and_permissions(admin, source_body):
    private = publish(admin, source_body)
    assert admin.get("/api/overview").json()["software_total"] == 0
    app_id, data = upload(admin)
    relative = f"/software/{app_id}.apk"
    assert admin.post("/api/software", json={"name": "<script>alert(1)</script>", "url": "https://example.com/?a=1&b=2"}).is_success
    assert admin.post("/api/software", json={"name": "Bad", "url": "javascript:alert(1)"}).status_code == 422
    assert admin.get("/api/overview").json()["software_total"] == 2
    response = admin.get(f"{private}?format=html", headers=BROWSER)
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in response.text
    assert f'{private}{relative}' in response.text
    admin.cookies.clear()
    assert admin.get(relative).status_code == 404
    assert admin.get(f"/tvbox/wrong.json{relative}").status_code == 404
    assert admin.get(private + relative).content == data
    assert admin.get("/api/software").status_code == 401
    assert admin.post("/api/software/apk?name=Test", content=data, headers={"Content-Type": APK_TYPE}).status_code == 401
    assert admin.delete(f"/api/software/{app_id}").status_code == 401
    assert admin.post("/auth/login", json={"password": PASSWORD}).is_success
    assert admin.post("/api/publication/short-address", json={"enabled": True}).is_success
    assert admin.get(relative).content == data
    assert admin.post("/api/publication/rotate").is_success
    assert admin.get(private + relative).status_code == 404
    assert admin.delete(f"/api/software/{app_id}").is_success
    assert admin.get("/api/overview").json()["software_total"] == 1
    assert admin.get(relative).status_code == 404


def test_upload_validation(admin):
    assert admin.post("/api/software/apk?name=Test", content=b"text", headers={"Content-Type": APK_TYPE}).status_code == 422
    assert admin.post("/api/software/apk?name=Test", content=b"text", headers={"Content-Type": APK_TYPE, "Content-Length": str(129 * 1048576)}).status_code == 413


def test_edit_software_keeps_apk_and_updates_public_page(admin, source_body):
    feed = publish(admin, source_body)
    apk_id, data = upload(admin)
    link_id = admin.post("/api/software", json={"name": "Old link", "url": "https://example.com/old"}).json()["id"]
    apk = f"/api/software/{apk_id}"
    link = f"/api/software/{link_id}"
    details = {"name": "  新名称  ", "description": "<b>更新说明</b>"}
    assert admin.put(apk, json={**details, "url": "https://example.com"}).status_code == 422
    assert admin.put(link, json={**details, "url": "javascript:alert(1)"}).status_code == 422
    assert admin.put(apk, json=details).is_success
    assert admin.put(link, json={"name": "保留下载地址"}).is_success
    links = [item for item in admin.get("/api/software").json()["items"] if item["id"] == link_id]
    assert links[0]["url"] == "https://example.com/old"
    assert admin.put(link, json={"name": "新外链", "url": "https://example.com/new"}).is_success
    assert admin.put("/api/software/9999", json=details).status_code == 404
    admin.cookies.clear()
    assert admin.put(apk, json=details).status_code == 401
    page = admin.get(f"{feed}?format=html", headers=BROWSER).text
    assert '<article data-kind="apk" data-platform="android" data-platforms="android">' in page
    assert '<article data-kind="link" data-platforms="">' in page
    assert '<h3>新名称</h3>' in page
    assert '&lt;b&gt;更新说明&lt;/b&gt;' in page
    assert 'href="https://example.com/new"' in page
    assert 'https://example.com/old' not in page
    assert '<div class="feed-publication-count"><span>软件数</span><strong>2</strong></div>' in page
    assert admin.get(f"{feed}/software/{apk_id}.apk").content == data


def test_software_card_groups_uploaded_and_external_link_variants(admin, source_body):
    feed = publish(admin, source_body)
    apk_id, _ = upload(admin)
    assert admin.put(f"/api/software/{apk_id}", json={
        "name": "Test", "description": "播放器", "variant": "32 位版",
    }).is_success
    external = admin.post("/api/software", json={
        "name": "Test", "description": "播放器", "variant": "海信专版",
        "url": "https://downloads.example.com/hisense.apk", "platform": "android",
    })
    assert external.status_code == 201, external.text

    page = admin.get(f"{feed}?format=html", headers=BROWSER).text
    assert page.count('<article data-kind=') == 1
    assert 'aria-label="Test 版本"' in page
    assert '>32 位版</option>' in page
    assert '>海信专版</option>' in page
    assert '32 位版 · Android' not in page
    assert '海信专版 · Android' not in page
    assert page.index('class="software-icon"') < page.index('class="software-card-meta"') < page.index('class="software-kind"') < page.index('class="software-version"')
    assert 'data-href="https://downloads.example.com/hisense.apk"' in page
    assert 'data-target="true"' in page
    assert f'data-platforms="android"' in page


def test_same_software_on_different_platforms_has_separate_cards(admin, source_body):
    feed = publish(admin, source_body)
    android = admin.post("/api/software", json={
        "name": "Cross-platform app", "variant": "Android edition",
        "url": "https://downloads.example.com/app-android", "platform": "android",
    })
    windows = admin.post("/api/software", json={
        "name": "Cross-platform app", "variant": "Windows edition",
        "url": "https://downloads.example.com/app-windows", "platform": "windows",
    })
    assert android.status_code == windows.status_code == 201

    page = admin.get(f"{feed}?format=html", headers=BROWSER).text
    cards = [card for card in page.split('<article data-kind=') if 'Cross-platform app' in card]
    assert len(cards) == 2
    assert any('data-platform="android"' in card and 'Android edition' in card for card in cards)
    assert any('data-platform="windows"' in card and 'Windows edition' in card for card in cards)
    assert admin.get("/api/overview").json()["software_total"] == 2


def test_platform_packages_use_correct_download_and_icon(admin, source_body):
    from PIL import Image

    feed = publish(admin, source_body)
    png = BytesIO()
    Image.new("RGBA", (32, 32), "teal").save(png, "PNG")
    ipa = BytesIO()
    with ZipFile(ipa, "w") as archive:
        archive.writestr("Payload/Demo.app/Info.plist", plistlib.dumps({"CFBundleIconFiles": ["DemoIcon"]}))
        archive.writestr("Payload/Demo.app/DemoIcon@2x.png", png.getvalue())

    def add_package(extension, payload):
        response = admin.post("/api/software/package", params={"name": extension, "filename": f"Demo.{extension}"},
                              content=payload, headers={"Content-Type": "application/octet-stream"})
        assert response.status_code == 201, response.text
        return response.json()["id"]

    dmg = b"koly" + bytes(508)
    mac_id = add_package("dmg", dmg)
    ios_id = add_package("ipa", ipa.getvalue())
    add_package("AppImage", b"\x7fELF\x02\x01\x01\0AI\x02" + bytes(100))
    add_package("msi", bytes.fromhex("D0CF11E0A1B11AE1") + bytes(100))
    link = admin.post("/api/software", json={"name": "Mac link", "url": "https://example.com/mac", "platform": "macos"})
    assert link.is_success
    page = admin.get(f"{feed}?format=html", headers=BROWSER).text
    assert '<button type="button" data-kind="link"' not in page
    assert 'href="https://example.com/mac" target="_blank" rel="noreferrer">下载</a>' in page
    assert f'href="{feed}/software/{mac_id}.dmg" rel="noreferrer">下载' in page
    for extension, platform in (("dmg", "macos"), ("ipa", "ios"), ("msi", "windows"), ("appimage", "linux"), ("link", "macos")):
        assert f'data-kind="{extension}" data-platform="{platform}"' in page

    download = admin.get(f"{feed}/software/{mac_id}.dmg")
    assert download.content == dmg and 'filename="Demo.dmg"' in download.headers["content-disposition"]
    assert admin.get(f"{feed}/software/{mac_id}.apk").status_code == 404
    assert admin.get(f"/software/{mac_id}.dmg").status_code == 404
    assert admin.get(f"{feed}/software/{mac_id}.icon").status_code == 404
    assert f'{feed}/software/{mac_id}.icon' not in page
    assert f'{feed}/software/{ios_id}.icon' in page
    items = {item["id"]: item for item in admin.get("/api/software").json()["items"]}
    assert items[mac_id]["icon_url"] is None
    icon = admin.get(f"{feed}/software/{ios_id}.icon")
    assert icon.status_code == 200 and icon.headers["content-type"] == "image/png"
    assert admin.post("/api/publication/short-address", json={"enabled": True}).is_success
    assert admin.get(f"/software/{mac_id}.dmg").content == dmg


def test_package_filename_sanitizes_paths_and_preserves_unicode():
    assert safe_package_filename("C:\\Users\\Public\\播放器 1.2.apk", "apk") == "播放器 1.2.apk"
    assert safe_package_filename("../Demo.dmg", "dmg") == "Demo.dmg"
    assert safe_package_filename("\n\x00", "ipa") == "software.ipa"


def test_custom_icon_for_link_and_package(admin, source_body, monkeypatch):
    from PIL import Image

    feed = publish(admin, source_body)
    auto_icon = b"\x89PNG\r\n\x1a\nexample-icon"
    monkeypatch.setattr("app.software.extract_apk_icon", lambda path: auto_icon)
    package_id, _ = upload(admin)
    link_id = admin.post("/api/software", json={"name": "Demo", "url": "https://example.com/"}).json()["id"]
    headers = {"Content-Type": "application/octet-stream"}
    for app_id in (link_id, package_id):
        icon_api = f"/api/software/{app_id}/icon"
        icon_path = f"{feed}/software/{app_id}.icon"
        for color in ("teal", "purple"):
            image = BytesIO()
            Image.new("RGB", (512, 256), color).save(image, "JPEG")
            assert admin.put(icon_api, content=image.getvalue(), headers=headers).is_success
            response = admin.get(icon_path)
            assert response.status_code == 200 and response.headers["content-type"] == "image/png"
            with Image.open(BytesIO(response.content)) as result:
                assert result.size == (256, 128)
                assert result.getpixel((0, 0)) == Image.open(BytesIO(image.getvalue())).convert("RGBA").getpixel((0, 0))
            assert admin.get(icon_api).content == response.content
            assert f'src="{icon_path}"' in admin.get(f"{feed}?format=html", headers=BROWSER).text
        assert admin.put(icon_api, content=b"<svg/>", headers=headers).status_code == 422
        assert admin.put(icon_api, content=bytes(2 * 1048576 + 1), headers=headers).status_code == 413
        assert admin.get(icon_path).content == response.content
        assert admin.delete(icon_api).is_success
        restored = admin.get(icon_path)
        if app_id == package_id:
            assert restored.content == auto_icon
        else:
            assert restored.status_code == 404
            assert f'src="{icon_path}"' not in admin.get(f"{feed}?format=html", headers=BROWSER).text
    admin.cookies.clear()
    assert admin.put(f"/api/software/{link_id}/icon", content=b"", headers=headers).status_code == 401
    assert admin.delete(f"/api/software/{link_id}/icon").status_code == 401


def test_custom_icon_accepts_valid_image_above_generic_request_limit(admin):
    from PIL import Image

    app_id = admin.post("/api/software", json={"name": "Player", "url": "https://example.com/player"}).json()["id"]
    output = BytesIO()
    image = Image.frombytes("RGB", (820, 820), random.Random(0).randbytes(820 * 820 * 3))
    image.save(output, format="PNG", compress_level=0)
    assert 2_000_000 < output.tell() <= MAX_CUSTOM_ICON
    path = f"/api/software/{app_id}/icon"
    assert admin.put(path, content=output.getvalue(), headers={"Content-Type": "application/octet-stream"}).status_code == 200
    with Image.open(BytesIO(admin.get(path).content)) as icon:
        assert icon.size == (256, 256)


def test_rejects_unsupported_or_mismatched_packages(admin):
    for filename in ("app.html", "app.dmg", "app.ipa"):
        response = admin.post("/api/software/package", params={"name": "Demo", "filename": filename},
                              content=b"not an installer", headers={"Content-Type": "application/octet-stream"})
        assert response.status_code == 422


def test_no_tv_connection_or_install_routes(admin):
    app_id, _ = upload(admin)
    assert admin.get("/api/software").json().keys() == {"items"}
    assert admin.post("/api/software/tv/connect").status_code == 404
    assert admin.post(f"/api/software/{app_id}/install").status_code == 404
