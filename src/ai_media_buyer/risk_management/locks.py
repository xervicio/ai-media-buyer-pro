"""Per-account execution locks stored in SQLite (survive process restarts,
expire after a TTL so a crashed run cannot block an account forever)."""
from __future__ import annotations

import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from ai_media_buyer.storage.db import log_event, tx


class LockBusy(RuntimeError):
    pass


def acquire(conn, account_key: str, ttl_minutes: int = 120, owner: str | None = None, now: datetime | None = None) -> str:
    owner = owner or uuid.uuid4().hex
    now = now or datetime.now(timezone.utc)
    key = f"account:{account_key}"
    with tx(conn):
        row = conn.execute("SELECT owner, expires_at FROM locks WHERE lock_key=?", (key,)).fetchone()
        if row and datetime.fromisoformat(row["expires_at"]) > now:
            raise LockBusy(f"{account_key} is locked by another run until {row['expires_at']}")
        conn.execute("INSERT OR REPLACE INTO locks(lock_key,owner,acquired_at,expires_at) VALUES (?,?,?,?)",
                     (key, owner, now.isoformat(), (now + timedelta(minutes=ttl_minutes)).isoformat()))
        log_event(conn, "lock_acquired", owner, account_key)
    return owner


def release(conn, account_key: str, owner: str) -> bool:
    with tx(conn):
        cur = conn.execute("DELETE FROM locks WHERE lock_key=? AND owner=?", (f"account:{account_key}", owner))
        return cur.rowcount == 1


def holder(conn, account_key: str):
    row = conn.execute("SELECT owner, expires_at FROM locks WHERE lock_key=?", (f"account:{account_key}",)).fetchone()
    return dict(row) if row else None


@contextmanager
def account_lock(conn, account_key: str, ttl_minutes: int = 120):
    owner = acquire(conn, account_key, ttl_minutes)
    try:
        yield owner
    finally:
        release(conn, account_key, owner)
