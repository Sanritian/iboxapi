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
                CREATE TABLE IF NOT EXISTS rules (
                    id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
                    body TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS publications (
                    id INTEGER PRIMARY KEY, body TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS sessions (token TEXT PRIMARY KEY, expires REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY, action TEXT NOT NULL,
                    detail TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE INDEX IF NOT EXISTS sources_group ON sources(json_extract(body, '$.group'));
                CREATE INDEX IF NOT EXISTS sources_order ON sources(json_extract(body, '$.order'), id);
                CREATE INDEX IF NOT EXISTS rules_source ON rules(source_id);
            """)
            connection.execute("INSERT OR IGNORE INTO settings VALUES ('token', ?)", (secrets.token_urlsafe(32),))
            connection.execute("INSERT OR IGNORE INTO settings VALUES ('active_publication', '0')")
            connection.execute("INSERT OR IGNORE INTO settings VALUES ('tvbox_globals', ?)", ('{"parses":[],"flags":[]}',))
            self.remove_legacy_catalog(connection)
            self.remove_legacy_automation(connection)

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
