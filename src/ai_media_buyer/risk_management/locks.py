"""Per-account execution locks stored in SQLite.

v2: locks carry the run_id of the immutable execution context, the current
workflow stage and a heartbeat.  A lock is held for the WHOLE workflow
(retrieval -> analysis -> planning -> approval -> download -> upload ->
publish -> budget -> verification -> report), not only the decision engine.
A lock whose heartbeat stopped (crashed run) expires after its TTL and can be
recovered; recovery marks the old run's unverified actions for reconciliation
instead of silently retrying them.
"""
from __future__ import annotations

import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from ai_media_buyer.storage.db import log_event, tx

STAGES = ("retrieval", "analysis", "planning", "approval", "download", "upload",
          "publish", "budget", "verification", "report")


class LockBusy(RuntimeError):
    pass


class LockLost(RuntimeError):
    pass


def _now(now):
    return now or datetime.now(timezone.utc)


def _key(account_key):
    return f"account:{account_key}"


def acquire(conn, account_key: str, ttl_minutes: int = 120, owner: str | None = None,
            now: datetime | None = None, run_id: str | None = None, stage: str = "retrieval") -> str:
    owner = owner or uuid.uuid4().hex
    now = _now(now)
    key = _key(account_key)
    with tx(conn):
        row = conn.execute("SELECT owner, expires_at, run_id FROM locks WHERE lock_key=?", (key,)).fetchone()
        if row and datetime.fromisoformat(row["expires_at"]) > now and row["owner"] != owner:
            raise LockBusy(f"{account_key} is locked by another run until {row['expires_at']}")
        if row and row["owner"] != owner:
            # expired lock from a crashed run: recover safely
            log_event(conn, "lock_recovered", {"previous_owner": row["owner"], "previous_run": row["run_id"]}, account_key)
            if row["run_id"]:
                conn.execute("UPDATE actions SET status='needs_reconcile' WHERE account_key=? AND run_id=? "
                             "AND status IN ('dispatched')", (account_key, row["run_id"]))
        conn.execute("INSERT OR REPLACE INTO locks(lock_key,owner,acquired_at,expires_at,heartbeat_at,stage,run_id) "
                     "VALUES (?,?,?,?,?,?,?)",
                     (key, owner, now.isoformat(), (now + timedelta(minutes=ttl_minutes)).isoformat(),
                      now.isoformat(), stage, run_id))
        log_event(conn, "lock_acquired", {"owner": owner, "run_id": run_id}, account_key)
    return owner


def heartbeat(conn, account_key: str, owner: str, stage: str | None = None, ttl_minutes: int = 120,
              now: datetime | None = None) -> dict:
    now = _now(now)
    if stage is not None and stage not in STAGES:
        raise ValueError(f"unknown stage {stage}")
    with tx(conn):
        row = conn.execute("SELECT owner, expires_at FROM locks WHERE lock_key=?", (_key(account_key),)).fetchone()
        if not row or row["owner"] != owner or datetime.fromisoformat(row["expires_at"]) <= now:
            raise LockLost(f"lock for {account_key} is not held by {owner}")
        exp = (now + timedelta(minutes=ttl_minutes)).isoformat()
        conn.execute("UPDATE locks SET heartbeat_at=?, expires_at=?, stage=COALESCE(?, stage) WHERE lock_key=?",
                     (now.isoformat(), exp, stage, _key(account_key)))
    return {"account": account_key, "owner": owner, "expires_at": exp, "stage": stage}


def release(conn, account_key: str, owner: str) -> bool:
    with tx(conn):
        cur = conn.execute("DELETE FROM locks WHERE lock_key=? AND owner=?", (_key(account_key), owner))
        return cur.rowcount == 1


def holder(conn, account_key: str):
    row = conn.execute("SELECT owner, expires_at, heartbeat_at, stage, run_id FROM locks WHERE lock_key=?",
                       (_key(account_key),)).fetchone()
    return dict(row) if row else None


def live_holder(conn, account_key: str, now: datetime | None = None):
    h = holder(conn, account_key)
    if h and datetime.fromisoformat(h["expires_at"]) > _now(now):
        return h
    return None


@contextmanager
def account_lock(conn, account_key: str, ttl_minutes: int = 120, run_id: str | None = None):
    owner = acquire(conn, account_key, ttl_minutes, run_id=run_id)
    try:
        yield owner
    finally:
        release(conn, account_key, owner)
