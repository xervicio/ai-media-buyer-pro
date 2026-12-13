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
    (3, "v2_discovery_lifecycle_reservations", """
    ALTER TABLE creatives ADD COLUMN lifecycle TEXT;
    ALTER TABLE creatives ADD COLUMN revision INTEGER NOT NULL DEFAULT 1;
    ALTER TABLE creatives ADD COLUMN supersedes_uid TEXT;
    ALTER TABLE creatives ADD COLUMN duplicate_of_uid TEXT;
    ALTER TABLE creatives ADD COLUMN mime_type TEXT;
    ALTER TABLE creatives ADD COLUMN size_bytes INTEGER;
    ALTER TABLE creatives ADD COLUMN width INTEGER;
    ALTER TABLE creatives ADD COLUMN height INTEGER;
    ALTER TABLE creatives ADD COLUMN duration_s REAL;
    ALTER TABLE creatives ADD COLUMN video_fingerprint TEXT;
    ALTER TABLE creatives ADD COLUMN drive_modified_time TEXT;
    ALTER TABLE creatives ADD COLUMN drive_md5 TEXT;
    ALTER TABLE creatives ADD COLUMN platform_asset_id TEXT;
    ALTER TABLE creatives ADD COLUMN upload_token TEXT;
    ALTER TABLE creatives ADD COLUMN draft_ad_id TEXT;
    ALTER TABLE creatives ADD COLUMN published_ad_id TEXT;
    ALTER TABLE creatives ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE creatives ADD COLUMN last_error TEXT;
    ALTER TABLE creatives ADD COLUMN source TEXT NOT NULL DEFAULT 'drive';
    CREATE TABLE creative_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        creative_uid TEXT NOT NULL,
        account_key TEXT NOT NULL,
        at TEXT NOT NULL,
        from_state TEXT,
        to_state TEXT NOT NULL,
        run_id TEXT,
        detail TEXT
    );
    CREATE TABLE discovered_accounts (
        platform TEXT NOT NULL,
        account_id TEXT NOT NULL,
        name TEXT,
        currency TEXT,
        timezone TEXT,
        account_status TEXT,
        business_name TEXT,
        campaign_count INTEGER,
        capabilities_json TEXT,
        discovered_at TEXT NOT NULL,
        PRIMARY KEY(platform, account_id)
    );
    CREATE TABLE campaign_registry (
        account_key TEXT NOT NULL,
        campaign_id TEXT NOT NULL,
        name TEXT,
        role TEXT NOT NULL,
        proposed_role TEXT,
        confidence TEXT,
        managed INTEGER NOT NULL DEFAULT 0,
        confirmed_by TEXT,
        budget_type TEXT,
        objective TEXT,
        status TEXT,
        evidence_json TEXT,
        fingerprint TEXT,
        discovered_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        removed_at TEXT,
        PRIMARY KEY(account_key, campaign_id)
    );
    CREATE TABLE capability_registry (
        scope TEXT NOT NULL,
        operation TEXT NOT NULL,
        tool_name TEXT,
        state TEXT NOT NULL,
        schema_hash TEXT,
        detail TEXT,
        verified_at TEXT NOT NULL,
        PRIMARY KEY(scope, operation)
    );
    CREATE TABLE budget_reservations (
        reservation_id TEXT PRIMARY KEY,
        account_key TEXT NOT NULL,
        action_id TEXT NOT NULL,
        run_id TEXT,
        daily_amount REAL NOT NULL,
        status TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE INDEX idx_resv_acct ON budget_reservations(account_key, status);
    CREATE TABLE run_contexts (
        run_id TEXT PRIMARY KEY,
        account_key TEXT NOT NULL,
        workflow TEXT NOT NULL,
        context_json TEXT NOT NULL,
        context_hash TEXT NOT NULL,
        status TEXT NOT NULL,
        created_at TEXT NOT NULL,
        finished_at TEXT
    );
    CREATE TABLE schedule_heartbeats (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        schedule_name TEXT NOT NULL,
        account_key TEXT,
        at TEXT NOT NULL,
        status TEXT NOT NULL,
        run_id TEXT,
        detail TEXT
    );
    CREATE TABLE autonomy_grants (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        account_key TEXT NOT NULL,
        grant_json TEXT NOT NULL,
        config_hash TEXT NOT NULL,
        granted_by TEXT NOT NULL,
        granted_at TEXT NOT NULL,
        revoked_at TEXT,
        revoke_reason TEXT
    );
    ALTER TABLE locks ADD COLUMN heartbeat_at TEXT;
    ALTER TABLE locks ADD COLUMN stage TEXT;
    ALTER TABLE locks ADD COLUMN run_id TEXT;
    ALTER TABLE actions ADD COLUMN run_id TEXT;
    ALTER TABLE actions ADD COLUMN config_hash TEXT;
    ALTER TABLE actions ADD COLUMN snapshot_id INTEGER;
    ALTER TABLE actions ADD COLUMN revalidated_at TEXT;
    ALTER TABLE actions ADD COLUMN verified_at TEXT;
    ALTER TABLE actions ADD COLUMN spend_delta REAL;
    ALTER TABLE migration_registry ADD COLUMN original_campaign_id TEXT;
    ALTER TABLE migration_registry ADD COLUMN original_ad_set_id TEXT;
    ALTER TABLE migration_registry ADD COLUMN destination_campaign_id TEXT;
    ALTER TABLE migration_registry ADD COLUMN duplication_method TEXT;
    ALTER TABLE migration_registry ADD COLUMN first_delivery_at TEXT;
    ALTER TABLE migration_registry ADD COLUMN latest_edit_at TEXT;
    ALTER TABLE migration_registry ADD COLUMN original_paused_at TEXT;
    ALTER TABLE migration_registry ADD COLUMN rollback_status TEXT;
    ALTER TABLE migration_registry ADD COLUMN failure_count INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE migration_registry ADD COLUMN last_failure TEXT;
    ALTER TABLE migration_registry ADD COLUMN conditions_json TEXT;
    ALTER TABLE migration_registry ADD COLUMN post_migration_json TEXT
    """),
    (4, "v2_migration_failures", """
    CREATE TABLE IF NOT EXISTS migration_failures (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        account_key TEXT NOT NULL,
        original_ad_id TEXT,
        action_id TEXT,
        failed_at TEXT NOT NULL,
        detail TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_migfail_acct ON migration_failures(account_key, original_ad_id)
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
    newly = migrate(conn)
    if 3 in newly:
        _backfill_v2(conn)
    return conn


_V1_LIFECYCLE = {"registered": "REGISTERED", "testing": "TESTING", "tested": "TESTED",
                 "quarantined": "QUARANTINED", "rejected": "FAILED_PERMANENT"}


def _backfill_v2(conn: sqlite3.Connection) -> None:
    """Carry v1 data into the v2 model without losing anything:
    creative status -> lifecycle, v1 `structure` IDs -> confirmed campaign
    registry entries (they were explicitly configured by the user)."""
    import json

    conn.execute("BEGIN IMMEDIATE")
    try:
        for old, new in _V1_LIFECYCLE.items():
            conn.execute("UPDATE creatives SET lifecycle=? WHERE lifecycle IS NULL AND status=?", (new, old))
        conn.execute("UPDATE creatives SET lifecycle='REGISTERED' WHERE lifecycle IS NULL")
        ts = now_iso()
        for row in conn.execute("SELECT account_key, config_json FROM accounts").fetchall():
            st = json.loads(row[1]).get("structure", {})
            for role, ids in (("ABO_TESTING", st.get("testing_campaign_ids", [])),
                              ("CBO_SCALING", st.get("scaling_campaign_ids", []))):
                for cid in ids:
                    conn.execute(
                        "INSERT OR IGNORE INTO campaign_registry(account_key,campaign_id,role,proposed_role,confidence,"
                        "managed,confirmed_by,evidence_json,discovered_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (row[0], str(cid), role, role, "user_configured", 1, "v1-config",
                         json.dumps(["configured explicitly in v1 account structure"]), ts, ts))
        conn.execute("UPDATE migration_registry SET duplication_method='duplicate' WHERE duplication_method IS NULL")
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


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
