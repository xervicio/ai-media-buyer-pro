"""SQLite persistence.

State lives in a runtime directory OUTSIDE the plugin install cache and the
git repository, so plugin updates never touch it:
  $AMB_HOME (if set) else ~/.ai-media-buyer-pro/
Schema changes are additive, numbered migrations; applied ones are recorded
in schema_migrations and never re-run.
"""
from __future__ import annotations

import os
import shutil
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

MIGRATIONS: list[tuple[int, str, str]] = [
    (1, "initial", """
    CREATE TABLE accounts (
        account_key TEXT PRIMARY KEY,           -- platform:account_id
        platform TEXT NOT NULL,
        account_id TEXT NOT NULL,
        display_name TEXT,
        config_json TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'active',  -- active|suspended
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE(platform, account_id)
    );
    CREATE TABLE settings (
        scope TEXT NOT NULL,                    -- 'global' or account_key
        key TEXT NOT NULL,
        value TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY(scope, key)
    );
    CREATE TABLE creatives (
        creative_uid TEXT PRIMARY KEY,
        account_key TEXT NOT NULL REFERENCES accounts(account_key),
        drive_file_id TEXT,
        drive_folder_id TEXT,
        sha256 TEXT,
        phash TEXT,
        file_name TEXT,
        status TEXT NOT NULL,                   -- registered|testing|tested|quarantined|rejected
        classification TEXT,
        first_tested_at TEXT,
        flags TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE INDEX idx_creatives_acct_sha ON creatives(account_key, sha256);
    CREATE INDEX idx_creatives_acct_file ON creatives(account_key, drive_file_id);
    CREATE TABLE creative_platform_assets (
        account_key TEXT NOT NULL,
        platform_asset_id TEXT NOT NULL,
        creative_uid TEXT NOT NULL REFERENCES creatives(creative_uid),
        PRIMARY KEY(account_key, platform_asset_id)
    );
    CREATE TABLE ad_state (
        account_key TEXT NOT NULL,
        ad_id TEXT NOT NULL,
        creative_uid TEXT,
        classification TEXT,
        migration_state TEXT,
        migrated_ad_id TEXT,
        updated_at TEXT NOT NULL,
        PRIMARY KEY(account_key, ad_id)
    );
    CREATE TABLE actions (
        action_id TEXT PRIMARY KEY,
        idempotency_key TEXT NOT NULL UNIQUE,
        account_key TEXT NOT NULL,
        cycle_id TEXT,
        action_type TEXT NOT NULL,
        target_id TEXT,
        tool_name TEXT,
        match_json TEXT,
        params_json TEXT,
        reason TEXT,
        status TEXT NOT NULL,       -- planned|blocked|approved|dispatched|executed|failed|simulated|expired
        block_reasons TEXT,
        requires_separate_auth INTEGER NOT NULL DEFAULT 0,
        approved_by TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        expires_at TEXT,
        result_json TEXT
    );
    CREATE INDEX idx_actions_acct ON actions(account_key, status);
    CREATE TABLE budget_changes (
        account_key TEXT NOT NULL,
        entity_id TEXT NOT NULL,
        old_budget REAL,
        new_budget REAL,
        changed_at TEXT NOT NULL,
        action_id TEXT
    );
    CREATE TABLE migration_pauses (
        account_key TEXT NOT NULL,
        ad_id TEXT NOT NULL,
        paused_at TEXT NOT NULL,
        action_id TEXT
    );
    CREATE TABLE locks (
        lock_key TEXT PRIMARY KEY,
        owner TEXT NOT NULL,
        acquired_at TEXT NOT NULL,
        expires_at TEXT NOT NULL
    );
    CREATE TABLE run_log (
        run_id TEXT PRIMARY KEY,
        account_key TEXT,
        kind TEXT NOT NULL,
        mode TEXT NOT NULL,
        started_at TEXT NOT NULL,
        finished_at TEXT,
        status TEXT NOT NULL,
        summary TEXT
    );
    CREATE TABLE event_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        at TEXT NOT NULL,
        account_key TEXT,
        level TEXT NOT NULL,
        event TEXT NOT NULL,
        detail TEXT
    );
    """),
    (2, "incidents_snapshots_migrations", """
    CREATE TABLE incidents (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        account_key TEXT NOT NULL,
        detected_at TEXT NOT NULL,
        severity TEXT NOT NULL,
        kind TEXT NOT NULL,
        detail TEXT,
        resolved_at TEXT
    );
    CREATE TABLE performance_snapshots (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        account_key TEXT NOT NULL,
        run_id TEXT,
        captured_at TEXT NOT NULL,
        sha256 TEXT NOT NULL,
        snapshot_json TEXT NOT NULL
    );
    CREATE TABLE migration_registry (
        account_key TEXT NOT NULL,
        original_ad_id TEXT NOT NULL,
        duplicated_ad_id TEXT,
        destination_ad_set_id TEXT,
        duplicated_at TEXT,
        status TEXT NOT NULL,
        last_evaluation_json TEXT,
        updated_at TEXT NOT NULL,
        PRIMARY KEY(account_key, original_ad_id)
    );
    ALTER TABLE ad_state ADD COLUMN last_verdict_json TEXT
    """),
]


def runtime_dir() -> Path:
    base = os.environ.get("AMB_HOME")
    p = Path(base).expanduser() if base else Path.home() / ".ai-media-buyer-pro"
    p.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(p, 0o700)
    except OSError:
        pass
    return p


def db_path() -> Path:
    return runtime_dir() / "state.sqlite3"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def connect(path: Path | str | None = None) -> sqlite3.Connection:
    path = Path(path) if path else db_path()
    conn = sqlite3.connect(str(path), timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    migrate(conn)
    return conn


def migrate(conn: sqlite3.Connection, migrations=None) -> list[int]:
    migrations = migrations if migrations is not None else MIGRATIONS
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, name TEXT, applied_at TEXT)"
    )
    applied = {r[0] for r in conn.execute("SELECT version FROM schema_migrations")}
    newly = []
    for version, name, sql in sorted(migrations):
        if version in applied:
            continue
        conn.execute("BEGIN IMMEDIATE")
        try:
            for stmt in [s.strip() for s in sql.split(";") if s.strip()]:
                conn.execute(stmt)
            conn.execute(
                "INSERT INTO schema_migrations(version,name,applied_at) VALUES (?,?,?)",
                (version, name, now_iso()),
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        newly.append(version)
    return newly


@contextmanager
def tx(conn: sqlite3.Connection):
    """Write transaction that takes the database write lock up front."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def log_event(conn, event: str, detail: str = "", account_key: str | None = None, level: str = "info"):
    from ai_media_buyer.util import redact

    conn.execute(
        "INSERT INTO event_log(at,account_key,level,event,detail) VALUES (?,?,?,?,?)",
        (now_iso(), account_key, level, event, redact(detail)[:4000]),
    )


def backup(conn: sqlite3.Connection, dest: Path | str | None = None) -> Path:
    dest_dir = runtime_dir() / "backups"
    dest_dir.mkdir(exist_ok=True)
    dest = Path(dest) if dest else dest_dir / f"state-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.sqlite3"
    target = sqlite3.connect(str(dest))
    with target:
        conn.backup(target)
    target.close()
    try:
        os.chmod(dest, 0o600)
    except OSError:
        pass
    return dest


def restore(src: Path | str, dest: Path | str | None = None) -> Path:
    """Restore a backup file. The current database is first copied aside."""
    src = Path(src)
    check = sqlite3.connect(str(src))
    try:
        ok = check.execute("PRAGMA integrity_check").fetchone()[0]
        tables = {r[0] for r in check.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        check.close()
    if ok != "ok" or "accounts" not in tables or "schema_migrations" not in tables:
        raise ValueError("backup failed integrity/shape check; nothing restored")
    dest = Path(dest) if dest else db_path()
    if dest.exists():
        shutil.copy2(dest, dest.with_suffix(".pre-restore.sqlite3"))
    for suffix in ("-wal", "-shm"):
        side = Path(str(dest) + suffix)
        if side.exists():
            side.unlink()
    shutil.copy2(src, dest)
    return dest
