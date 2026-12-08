"""SQLite access with a fresh connection per request/operation.

Every call to ``connect()`` opens its own connection (WAL mode, foreign keys,
busy timeout) and closes it afterwards. No connection is ever shared between
threads or Streamlit reruns, which avoids the shared-connection concurrency
problem.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

from .config import get_settings

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL);

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    email TEXT NOT NULL UNIQUE COLLATE NOCASE,
    name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('OWNER','ADMIN','MARKETING_MANAGER','CONTENT_CREATOR','APPROVER')),
    password_hash TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1,
    failed_logins INTEGER NOT NULL DEFAULT 0,
    locked_until TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    user_id INTEGER REFERENCES users(id),
    action TEXT NOT NULL,
    entity TEXT,
    entity_id INTEGER,
    details TEXT
);

CREATE TABLE IF NOT EXISTS brand_profile (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    name TEXT NOT NULL,
    website TEXT,
    tagline TEXT,
    description TEXT,
    products TEXT NOT NULL DEFAULT '[]',
    audience TEXT,
    tone TEXT,
    colors TEXT NOT NULL DEFAULT '[]',
    logo_path TEXT,
    banned_words TEXT NOT NULL DEFAULT '[]',
    hashtags TEXT NOT NULL DEFAULT '[]',
    location TEXT,
    contact TEXT,
    source TEXT,
    reviewed INTEGER NOT NULL DEFAULT 0,
    updated_by INTEGER REFERENCES users(id),
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS brand_assets (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    path TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS festivals (
    id INTEGER PRIMARY KEY,
    date TEXT NOT NULL,
    name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'festival',
    region TEXT NOT NULL DEFAULT 'All India',
    UNIQUE (date, name)
);

CREATE TABLE IF NOT EXISTS content_plans (
    id INTEGER PRIMARY KEY,
    month TEXT NOT NULL,
    goals TEXT,
    summary TEXT,
    provider TEXT,
    created_by INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS content_items (
    id INTEGER PRIMARY KEY,
    plan_id INTEGER REFERENCES content_plans(id),
    date TEXT NOT NULL,
    platform TEXT NOT NULL,
    format TEXT NOT NULL CHECK (format IN ('image','reel','text')),
    theme TEXT,
    festival TEXT,
    idea TEXT,
    status TEXT NOT NULL DEFAULT 'planned' CHECK (status IN
        ('planned','draft','in_review','approved','skipped','scheduled','published','failed')),
    current_version_id INTEGER,
    approved_version_id INTEGER,
    created_by INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS content_versions (
    id INTEGER PRIMARY KEY,
    item_id INTEGER NOT NULL REFERENCES content_items(id),
    version_no INTEGER NOT NULL,
    caption TEXT NOT NULL,
    hashtags TEXT NOT NULL DEFAULT '[]',
    image_path TEXT,
    video_path TEXT,
    script TEXT,
    content_hash TEXT NOT NULL,
    provider TEXT,
    note TEXT,
    created_by INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL,
    UNIQUE (item_id, version_no)
);

-- Versions are append-only: an approved version can never change.
CREATE TRIGGER IF NOT EXISTS content_versions_no_update
BEFORE UPDATE ON content_versions
BEGIN SELECT RAISE(ABORT, 'content versions are immutable'); END;

CREATE TRIGGER IF NOT EXISTS content_versions_no_delete
BEFORE DELETE ON content_versions
BEGIN SELECT RAISE(ABORT, 'content versions are immutable'); END;

CREATE TABLE IF NOT EXISTS approvals (
    id INTEGER PRIMARY KEY,
    item_id INTEGER NOT NULL REFERENCES content_items(id),
    version_id INTEGER NOT NULL REFERENCES content_versions(id),
    content_hash TEXT NOT NULL,
    decision TEXT NOT NULL CHECK (decision IN ('approved','edited','skipped')),
    reviewer_id INTEGER NOT NULL REFERENCES users(id),
    comment TEXT,
    ts TEXT NOT NULL
);

CREATE TRIGGER IF NOT EXISTS audit_log_no_update
BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;

CREATE TABLE IF NOT EXISTS schedules (
    id INTEGER PRIMARY KEY,
    item_id INTEGER NOT NULL REFERENCES content_items(id),
    version_id INTEGER NOT NULL REFERENCES content_versions(id),
    platform TEXT NOT NULL,
    run_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN
        ('pending','ready','published','failed','cancelled')),
    created_by INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS publish_log (
    id INTEGER PRIMARY KEY,
    schedule_id INTEGER REFERENCES schedules(id),
    item_id INTEGER NOT NULL,
    version_id INTEGER NOT NULL,
    platform TEXT NOT NULL,
    mode TEXT NOT NULL,
    status TEXT NOT NULL,
    external_id TEXT,
    response TEXT,
    published_by INTEGER REFERENCES users(id),
    ts TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ad_campaigns (
    id INTEGER PRIMARY KEY,
    item_id INTEGER NOT NULL REFERENCES content_items(id),
    version_id INTEGER NOT NULL REFERENCES content_versions(id),
    name TEXT NOT NULL,
    objective TEXT NOT NULL,
    daily_budget_inr INTEGER NOT NULL,
    duration_days INTEGER NOT NULL DEFAULT 7,
    audience TEXT NOT NULL DEFAULT '{}',
    primary_text TEXT,
    headline TEXT,
    status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','paused','active','failed','stopped')),
    mode TEXT,
    meta_campaign_id TEXT,
    meta_adset_id TEXT,
    meta_creative_id TEXT,
    meta_ad_id TEXT,
    last_error TEXT,
    created_by INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL,
    activated_by INTEGER REFERENCES users(id),
    activated_at TEXT
);

CREATE TABLE IF NOT EXISTS leads (
    id INTEGER PRIMARY KEY,
    campaign_id INTEGER REFERENCES ad_campaigns(id),
    name TEXT,
    phone TEXT,
    message TEXT,
    source TEXT NOT NULL,
    simulated INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS metrics (
    id INTEGER PRIMARY KEY,
    entity_type TEXT NOT NULL CHECK (entity_type IN ('post','ad')),
    entity_id INTEGER NOT NULL,
    item_id INTEGER,
    platform TEXT NOT NULL,
    format TEXT,
    theme TEXT,
    date TEXT NOT NULL,
    reach INTEGER DEFAULT 0,
    impressions INTEGER DEFAULT 0,
    likes INTEGER DEFAULT 0,
    comments INTEGER DEFAULT 0,
    shares INTEGER DEFAULT 0,
    saves INTEGER DEFAULT 0,
    clicks INTEGER DEFAULT 0,
    leads INTEGER DEFAULT 0,
    spend_inr REAL DEFAULT 0,
    simulated INTEGER NOT NULL DEFAULT 0,
    fetched_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS owner_preferences (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    weight REAL NOT NULL DEFAULT 1,
    source_item INTEGER,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ai_usage (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    task TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT,
    ok INTEGER NOT NULL,
    latency_ms INTEGER,
    est_cost_usd REAL DEFAULT 0,
    error TEXT
);

CREATE TABLE IF NOT EXISTS chat_messages (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    role TEXT NOT NULL,
    text TEXT NOT NULL,
    intent TEXT,
    media TEXT,
    ts TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS oauth_tokens (
    platform TEXT PRIMARY KEY,
    token_enc TEXT NOT NULL,
    meta TEXT NOT NULL DEFAULT '{}',
    updated_by INTEGER REFERENCES users(id),
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_items_status ON content_items(status);
CREATE INDEX IF NOT EXISTS idx_items_date ON content_items(date);
CREATE INDEX IF NOT EXISTS idx_sched_status ON schedules(status, run_at);
CREATE INDEX IF NOT EXISTS idx_metrics_entity ON metrics(entity_type, entity_id);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    """Open a new connection, commit on success, roll back on error, always close."""
    settings = get_settings()
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(settings.db_path, timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 30000")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    finally:
        conn.close()


def init_db() -> None:
    settings = get_settings()
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(settings.db_path, timeout=30)
    try:
        conn.executescript(SCHEMA)
        row = conn.execute("SELECT version FROM schema_version").fetchone()
        if row is None:
            conn.execute("INSERT INTO schema_version (version) VALUES (?)", (SCHEMA_VERSION,))
        conn.commit()
    finally:
        conn.close()
    from .services import festivals  # local import to avoid a cycle

    festivals.ensure_seeded()


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def rows(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def one(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> dict[str, Any] | None:
    return row_to_dict(conn.execute(sql, params).fetchone())


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def loads(value: str | None, default: Any = None) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default
