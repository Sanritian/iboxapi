from io import BytesIO
from zipfile import ZipFile

from app.software import APK_TYPE
from tests.conftest import PASSWORD


BROWSER = {"Accept": "text/html,application/xhtml+xml,*/*;q=0.8", "Sec-Fetch-Mode": "navigate"}


def publish(admin, source_body):
    assert admin.post("/api/sources", json=source_body).is_success
    assert admin.post("/api/publication").is_success
    return admin.get("/api/publication").json()["path"]


def upload(client):
    file = BytesIO()
    with ZipFile(file, "w") as archive:
        archive.writestr("AndroidManifest.xml", b"manifest")
    content = file.getvalue()
    result = client.post("/api/software/apk?name=Test", content=content, headers={"Content-Type": APK_TYPE})
    assert result.status_code == 201, result.text
    return result.json()["id"], content


def test_subscription_content_negotiation(admin, source_body):
    private = publish(admin, source_body)
    assert 'id="subscription-title"' not in admin.get("/", headers=BROWSER).text
    assert admin.post("/api/publication/short-address", json={"enabled": True}).is_success
    expected = admin.get(private).json()
    for path in (private, "/"):
        response = admin.get(path, headers=BROWSER)
        assert response.headers["content-type"].startswith("text/html")
        assert response.headers["vary"] == "Accept, Sec-Fetch-Mode"
        assert "复制订阅地址" in response.text
        assert source_body["api"] not in response.text
        assert admin.get(path, headers={**BROWSER, "Sec-Fetch-Mode": "cors"}).json() == expected
        assert admin.get(path, headers={"Accept": "application/json"}).json() == expected
        assert admin.get(f"{path}?format=json", headers=BROWSER).json() == expected
    assert admin.get("/tvbox/wrong.json?format=html", headers=BROWSER).status_code == 404


def test_public_page_uses_media_subscription_title_and_hides_live_count(admin, source_body):
    private = publish(admin, source_body)
    response = admin.get(private, headers=BROWSER)
    assert "媒体信息订阅" in response.text
    assert "个人媒体信息订阅" not in response.text
    assert "电视订阅" not in response.text
    assert "直播组" not in response.text
    assert "当前发布" in response.text
    assert "影视源" in response.text
    assert "软件数" in response.text
    assert '<div class="feed-publication-count"><span>软件数</span><strong>0</strong></div>' in response.text


def test_software_download_visibility_and_permissions(admin, source_body):
    private = publish(admin, source_body)
    assert admin.get("/api/overview").json()["software_total"] == 0
    app_id, data = upload(admin)
    relative = f"/software/{app_id}.apk"
    assert admin.post("/api/software", json={"name": "<script>alert(1)</script>", "url": "https://example.com/?a=1&b=2"}).is_success
    assert admin.post("/api/software", json={"name": "Bad", "url": "javascript:alert(1)"}).status_code == 422
    assert admin.get("/api/overview").json()["software_total"] == 2
    response = admin.get(private, headers=BROWSER)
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
    assert admin.put(link, json={"name": "新外链", "url": "https://example.com/new"}).is_success
    assert admin.put("/api/software/9999", json=details).status_code == 404
    admin.cookies.clear()
    assert admin.put(apk, json=details).status_code == 401
    page = admin.get(feed, headers=BROWSER).text
    assert '<article data-kind="apk">' in page
    assert '<article data-kind="link">' in page
    assert '<h3>新名称</h3>' in page
    assert '&lt;b&gt;更新说明&lt;/b&gt;' in page
    assert 'href="https://example.com/new"' in page
    assert 'https://example.com/old' not in page
    assert '<div class="feed-publication-count"><span>软件数</span><strong>2</strong></div>' in page
    assert admin.get(f"{feed}/software/{apk_id}.apk").content == data


def test_no_tv_connection_or_install_routes(admin):
    app_id, _ = upload(admin)
    assert admin.get("/api/software").json().keys() == {"items"}
    assert admin.post("/api/software/tv/connect").status_code == 404
    assert admin.post(f"/api/software/{app_id}/install").status_code == 404
