import json

from app.storage import Store


LIVE = {"name": "直播一组", "type": 0, "url": "https://example.com/live.m3u", "ua": "TVBox Player", "playerType": 1, "timeout": 12}


def test_live_only_selection_keeps_existing_sites_and_globals(admin, source_body):
    baseline = {"sites": [source_body], "lives": [LIVE], "spider": "./old.jar"}
    assert admin.post("/api/import", json={"config": baseline, "apply": True}).is_success
    first = admin.post("/api/publication").json()["version"]
    path = admin.get("/api/publication").json()["path"]
    original_feed = admin.get(path).json()
    second_live = {"name": "直播二组", "channels": [{"name": "频道", "urls": ["https://example.com/stream"]}]}
    incoming = {"sites": [{**source_body, "key": "another"}], "lives": [LIVE, None, second_live], "spider": "./new.jar"}
    preview = admin.post("/api/import", json={"config": incoming}).json()
    assert preview["global_fields"] == ["spider"]
    assert [(item["index"], item["overwrite"]) for item in preview["live_items"]] == [(1, True), (3, False)]
    assert [error["index"] for error in preview["live_errors"]] == [2]
    apply = {"config": incoming, "apply": True, "include_globals": False, "selected_indices": []}
    for selection in [[], [2, 3], [4]]:
        assert admin.post("/api/import", json={**apply, "selected_live_indices": selection}).status_code == 422
    assert len(admin.get("/api/live-sources").json()) == 1
    assert admin.post("/api/import", json={**apply, "selected_live_indices": [3]}).json()["live_created"] == 1
    assert admin.get(path).json() == original_feed
    assert admin.post("/api/publication").json()["live_count"] == 2
    assert admin.get(path).json() == {**original_feed, "lives": [LIVE, second_live]}
    assert admin.post(f"/api/publication/{first}/restore").is_success
    assert admin.get(path).json() == original_feed
    assert len(admin.get("/api/live-sources").json()) == 2


def test_live_crud_and_backup_round_trip(admin):
    endpoint = "/api/live-sources"
    assert admin.post(endpoint, json={"name": "坏地址", "url": "not-a-url"}).status_code == 422
    assert admin.post("/api/import", json={"config": {"lives": [LIVE]}, "apply": True, "include_globals": False}).is_success
    assert admin.get("/api/export").json()["tvbox"] == {"flags": [], "parses": []}
    imported = admin.get(endpoint).json()[0]
    assert admin.patch(f"{endpoint}/{imported['id']}", json={"name": "编辑直播", "enabled": False}).is_success
    added = admin.post(endpoint, json={"name": "自建直播", "url": "https://example.com/list.txt"})
    assert added.status_code == 201
    backup = admin.get("/api/export").json()
    assert backup["live_sources"][0] == {"enabled": False, "entry": {**LIVE, "name": "编辑直播"}}
    path = admin.get("/api/publication").json()["path"]
    assert admin.post("/api/publication").json()["live_count"] == 1
    assert admin.get(path).json()["lives"] == [added.json()["entry"]]
    for source in admin.get(endpoint).json():
        assert admin.delete(f"{endpoint}/{source['id']}").is_success
    assert admin.get(endpoint).json() == []
    assert admin.get(path).json()["lives"] == [added.json()["entry"]]
    assert admin.post("/api/publication").json()["live_count"] == 0
    assert not admin.get(path).json().get("lives")
    assert admin.post("/api/import", json={"config": backup, "apply": True}).is_success
    assert admin.get("/api/export").json() == backup


def test_live_patch_rejects_invalid_new_url_without_changing_other_fields(admin):
    endpoint = "/api/live-sources"
    original = {**LIVE, "url": "./relative.m3u"}
    assert admin.post("/api/import", json={"config": {"lives": [original]}, "apply": True}).is_success
    source_id = admin.get(endpoint).json()[0]["id"]
    target = f"{endpoint}/{source_id}"
    assert admin.patch(target, json={"url": "not-a-url", "enabled": False}).status_code == 422
    assert admin.get(endpoint).json() == [{"id": source_id, "enabled": True, "entry": original}]
    assert admin.patch(target, json={"enabled": False}).json()["entry"] == original
    assert admin.patch(target, json={"url": LIVE["url"]}).json()["entry"] == LIVE


def test_upgrade_migrates_old_live_draft_once_without_changing_publication(tmp_path):
    path = str(tmp_path / "boxapi.sqlite3")
    database = Store(path)
    draft = {"flags": ["original"], "lives": [LIVE]}
    snapshot = {"sites": [], "lives": [{**LIVE, "name": "旧版快照"}]}
    with database.connect() as connection:
        connection.execute("UPDATE settings SET value=? WHERE key='tvbox_globals'", (json.dumps(draft),))
        connection.execute("INSERT INTO publications(body) VALUES (?)", (json.dumps(snapshot),))
    Store(path)
    database = Store(path)
    assert json.loads(database.setting("tvbox_globals")) == {"flags": ["original"]}
    with database.connect() as connection:
        sources = Store.live_sources(connection)
        assert len(sources) == 1 and sources[0]["entry"] == LIVE and sources[0]["enabled"]
        assert json.loads(connection.execute("SELECT body FROM publications").fetchone()[0]) == snapshot


def test_legacy_backup_and_globals_replacement_keep_independent_live_library(admin):
    legacy = {"version": 2, "sources": [], "tvbox": {"spider": "./old.jar", "lives": [LIVE]}}
    assert admin.post("/api/import", json={"config": legacy, "apply": True}).is_success
    assert admin.post("/api/import", json={"config": {"sites": [], "spider": "./new.jar", "lives": []}, "apply": True}).is_success
    assert admin.get("/api/export").json()["tvbox"] == {"spider": "./new.jar"}
    assert [source["entry"] for source in admin.get("/api/live-sources").json()] == [LIVE]


def test_upgrade_replaces_active_grouped_publication_with_original_live_entries(tmp_path):
    path = str(tmp_path / "boxapi.sqlite3")
    database = Store(path)
    raw = {"sites": [], "lives": [LIVE]}
    merged = {"sites": [{"key": "snapshot"}], "flags": ["original"]}
    with database.connect() as connection:
        connection.execute("CREATE TABLE publication_live_playlists (publication_id INTEGER PRIMARY KEY REFERENCES publications(id) ON DELETE CASCADE, body TEXT, group_count INTEGER)")
        connection.execute("INSERT INTO settings VALUES ('group_live_by_source', '1')")
        connection.execute("INSERT INTO publications(id, body) VALUES (1, ?), (2, ?)", (json.dumps(raw), json.dumps(merged)))
        connection.execute("INSERT INTO publication_live_playlists VALUES (2, 'old playlist', 1)")
        connection.execute("UPDATE settings SET value='2' WHERE key='active_publication'")
        connection.execute("INSERT INTO live_sources(body, enabled) VALUES (?, 1), (?, 0)", (json.dumps(LIVE), json.dumps({**LIVE, "name": "停用源"})))
    token = database.setting("token")
    Store(path)
    Store(path)
    assert database.setting("token") == token
    assert database.setting("active_publication") == "3"
    with database.connect() as connection:
        assert [(row[0], json.loads(row[1])) for row in connection.execute("SELECT id, body FROM publications ORDER BY id")] == [(1, raw), (3, {**merged, "lives": [LIVE]})]
        assert len(Store.live_sources(connection)) == 2
        assert not connection.execute("SELECT 1 FROM settings WHERE key='group_live_by_source'").fetchone()
