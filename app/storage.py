import json
import secrets
import sqlite3
from contextlib import contextmanager
from pathlib import Path


class Store:
    def __init__(self, path: str):
        self.path = path
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as connection:
            connection.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS sources (
                    id INTEGER PRIMARY KEY, key TEXT UNIQUE NOT NULL,
                    body TEXT NOT NULL, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    health TEXT NOT NULL DEFAULT '未检测'
                );
                CREATE TABLE IF NOT EXISTS live_sources (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, body TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1
                );
                CREATE TABLE IF NOT EXISTS subscription_links (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, url TEXT UNIQUE NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending', detail TEXT NOT NULL DEFAULT '', checked_at TEXT
                );
                CREATE TABLE IF NOT EXISTS subscription_sync (
                    link_id INTEGER PRIMARY KEY REFERENCES subscription_links(id) ON DELETE CASCADE,
                    known TEXT NOT NULL, preview TEXT, revision TEXT, expires REAL
                );
                CREATE TABLE IF NOT EXISTS subscription_import_previews (
                    link_id INTEGER PRIMARY KEY REFERENCES subscription_links(id) ON DELETE CASCADE,
                    token TEXT UNIQUE NOT NULL, config TEXT NOT NULL, expires REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS subscription_sources (
                    link_id INTEGER NOT NULL REFERENCES subscription_links(id) ON DELETE CASCADE,
                    kind TEXT NOT NULL CHECK(kind IN ('vod', 'live')), upstream_key TEXT NOT NULL,
                    source_id INTEGER UNIQUE REFERENCES sources(id) ON DELETE CASCADE,
                    live_id INTEGER UNIQUE REFERENCES live_sources(id) ON DELETE CASCADE,
                    baseline TEXT NOT NULL,
                    PRIMARY KEY(link_id, kind, upstream_key),
                    CHECK((kind='vod' AND source_id IS NOT NULL AND live_id IS NULL)
                        OR (kind='live' AND live_id IS NOT NULL AND source_id IS NULL))
                );
                CREATE TABLE IF NOT EXISTS publications (
                    id INTEGER PRIMARY KEY, body TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS tv_apps (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
                    description TEXT NOT NULL, url TEXT NOT NULL,
                    apk_key TEXT, size INTEGER NOT NULL DEFAULT 0,
                    platform TEXT NOT NULL DEFAULT '', custom_icon BLOB,
                    package_filename TEXT NOT NULL DEFAULT '', variant TEXT NOT NULL DEFAULT '',
                    share_password TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS sessions (token TEXT PRIMARY KEY, expires REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY, action TEXT NOT NULL,
                    detail TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE INDEX IF NOT EXISTS sources_group ON sources(json_extract(body, '$.group'));
                CREATE INDEX IF NOT EXISTS sources_order ON sources(json_extract(body, '$.order'), id);
            """)
            connection.execute("INSERT OR IGNORE INTO settings VALUES ('token', ?)", (secrets.token_urlsafe(32),))
            connection.execute("INSERT OR IGNORE INTO settings VALUES ('active_publication', '0')")
            connection.execute("INSERT OR IGNORE INTO settings VALUES ('short_feed', '0')")
            connection.execute("INSERT OR IGNORE INTO settings VALUES ('include_public_port', '')")
            connection.execute("INSERT OR IGNORE INTO settings VALUES ('lanzou_resolver', '')")
            connection.execute("INSERT OR IGNORE INTO settings VALUES ('admin_credentials', '')")
            connection.execute("INSERT OR IGNORE INTO settings VALUES ('tvbox_globals', ?)", ('{"parses":[],"flags":[]}',))
            self.migrate_live_sources(connection)
            software_columns = {row[1] for row in connection.execute('PRAGMA table_info(tv_apps)')}
            if 'platform' not in software_columns:
                connection.execute("ALTER TABLE tv_apps ADD COLUMN platform TEXT NOT NULL DEFAULT ''")
            if 'custom_icon' not in software_columns:
                connection.execute('ALTER TABLE tv_apps ADD COLUMN custom_icon BLOB')
            if 'package_filename' not in software_columns:
                connection.execute("ALTER TABLE tv_apps ADD COLUMN package_filename TEXT NOT NULL DEFAULT ''")
            if 'variant' not in software_columns:
                connection.execute("ALTER TABLE tv_apps ADD COLUMN variant TEXT NOT NULL DEFAULT ''")
            if 'share_password' not in software_columns:
                connection.execute("ALTER TABLE tv_apps ADD COLUMN share_password TEXT NOT NULL DEFAULT ''")
            self.remove_legacy_catalog(connection)
            self.remove_legacy_automation(connection)
            self.remove_grouped_live_publications(connection)

    @staticmethod
    def remove_grouped_live_publications(connection):
        connection.execute("DELETE FROM settings WHERE key='group_live_by_source'")
        if not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='publication_live_playlists'").fetchone():
            return
        active = connection.execute("""
            SELECT publications.body FROM publications
            JOIN publication_live_playlists ON publication_id=publications.id
            WHERE publications.id=(SELECT value FROM settings WHERE key='active_publication')
        """).fetchone()
        if active:
            config = json.loads(active["body"])
            lives = [json.loads(row[0]) for row in connection.execute("SELECT body FROM live_sources WHERE enabled=1 ORDER BY id")]
            if lives:
                config["lives"] = lives
            else:
                config.pop("lives", None)
            version = connection.execute("INSERT INTO publications(body) VALUES (?)", (json.dumps(config, ensure_ascii=False),)).lastrowid
            connection.execute("UPDATE settings SET value=? WHERE key='active_publication'", (str(version),))
            Store.event(connection, "恢复原样直播发布", f"版本 {version} · {len(lives)} 组直播源")
        connection.execute("DELETE FROM publications WHERE id IN (SELECT publication_id FROM publication_live_playlists)")
        connection.execute("DROP TABLE publication_live_playlists")

    @staticmethod
    def migrate_live_sources(connection):
        row = connection.execute("SELECT value FROM settings WHERE key='tvbox_globals'").fetchone()
        globals_ = json.loads(row[0])
        if "lives" not in globals_:
            return
        lives = globals_.pop("lives")
        if isinstance(lives, list):
            connection.executemany("INSERT INTO live_sources(body) VALUES (?)", (
                (json.dumps(entry, ensure_ascii=False),) for entry in lives if isinstance(entry, dict)
            ))
        connection.execute("UPDATE settings SET value=? WHERE key='tvbox_globals'", (json.dumps(globals_, ensure_ascii=False),))

    @staticmethod
    def live_sources(connection):
        return [
            {"id": row["id"], "enabled": bool(row["enabled"]), "entry": json.loads(row["body"])}
            for row in connection.execute("SELECT id, body, enabled FROM live_sources ORDER BY id")
        ]

    @staticmethod
    def remove_legacy_automation(connection):
        for table in ('candidate_origins', 'candidates', 'visits', 'tasks', 'source_exclusions'):
            connection.execute(f'DROP TABLE IF EXISTS {table}')
        connection.execute("DELETE FROM settings WHERE key='automation'")
        columns = {row['name'] for row in connection.execute('PRAGMA table_info(sources)')}
        for column in ('failures', 'checked_at', 'last_success', 'quarantine', 'recoverable'):
            if column in columns:
                connection.execute(f'ALTER TABLE sources DROP COLUMN {column}')

    @staticmethod
    def remove_legacy_catalog(connection):
        connection.execute("DROP TABLE IF EXISTS recommendation_bindings")
        connection.execute("DROP TABLE IF EXISTS recommendations")
        connection.execute("DROP TABLE IF EXISTS publication_catalogs")
        connection.execute("DROP TABLE IF EXISTS catalog_fetch_cache")
        connection.execute("DELETE FROM sources WHERE json_extract(body, '$.kind')='douban'")
        connection.execute("UPDATE sources SET body=json_remove(body, '$.kind') WHERE json_extract(body, '$.kind')='vod'")
        connection.execute("DELETE FROM settings WHERE key IN ('douban', 'douban_source_initialized')")
        for row in connection.execute("SELECT id, body FROM publications").fetchall():
            config = json.loads(row["body"])
            sites = config.get("sites", [])
            retained = [site for site in sites if not (
                site.get("kind") == "douban"
                or str(site.get("api", "")).startswith("boxapi:douban:")
                or (site.get("key") in {"boxapi_recommendations", "boxapi_douban", "boxapi_douban_home"} and site.get("api") == "")
            )]
            if retained != sites:
                config["sites"] = retained
                connection.execute("UPDATE publications SET body=? WHERE id=?", (json.dumps(config, ensure_ascii=False), row["id"]))

    @contextmanager
    def connect(self):
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def setting(self, key: str) -> str:
        with self.connect() as connection:
            return connection.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()[0]

    @staticmethod
    def event(connection, action: str, detail: str):
        connection.execute("INSERT INTO events(action, detail) VALUES (?, ?)", (action, detail))
        connection.execute("DELETE FROM events WHERE id NOT IN (SELECT id FROM events ORDER BY id DESC LIMIT 1000)")

    @staticmethod
    def source(row):
        return {**json.loads(row["body"]), "id": row["id"], "updated_at": row["updated_at"], "health": row["health"]}
