"""Workflow run lifecycle: one immutable execution context + one account lock
held for the WHOLE workflow (retrieval .. report).

    ctx = run.start(conn, key, "weekly", origin="scheduled")
    run.stage(conn, ctx, "download")      # heartbeat + stage
    ...
    run.finish(conn, ctx)                 # releases the lock

Before a new run may write, unverified actions from earlier runs must be
reconciled (`amb action reconcile`); `start` reports them.
"""
from __future__ import annotations

from datetime import datetime, timezone

from ai_media_buyer.campaign_management import actions as act
from ai_media_buyer.risk_management import locks
from ai_media_buyer.runtime import context as ctxmod
from ai_media_buyer.scheduling import heartbeat as hb


def start(conn, account_key: str, workflow: str, origin: str = "manual", force_dry_run: bool = False,
          emergency: bool = False, ttl_minutes: int = 120, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    missed = False
    if origin == "scheduled":
        missed = hb.is_late(conn, account_key, workflow, now)
    owner_tmp = locks.acquire(conn, account_key, ttl_minutes, now=now, stage="retrieval")
    try:
        ctx = ctxmod.create(conn, account_key, workflow, origin=origin, force_dry_run=force_dry_run,
                            emergency=emergency, missed_schedule=missed, lock_owner=owner_tmp, now=now)
    except Exception:
        locks.release(conn, account_key, owner_tmp)
        raise
    conn.execute("UPDATE locks SET run_id=? WHERE lock_key=? AND owner=?",
                 (ctx.run_id, f"account:{account_key}", owner_tmp))
    conn.commit()
    if origin == "scheduled":
        hb.beat(conn, account_key, workflow, "started", ctx.run_id, now)
    pending = act.unreconciled(conn, account_key)
    return {"context": ctx.as_dict(), "lock_owner": owner_tmp, "unreconciled_actions": [p["action_id"] for p in pending],
            "writes_allowed": ctx.writes_allowed and not pending}


def stage(conn, run_id: str, stage_name: str, ttl_minutes: int = 120, now: datetime | None = None) -> dict:
    ctx = ctxmod.load(conn, run_id)
    return locks.heartbeat(conn, ctx.account_key, ctx.lock_owner, stage=stage_name, ttl_minutes=ttl_minutes, now=now)


def finish(conn, run_id: str, status: str = "finished", now: datetime | None = None) -> dict:
    ctx = ctxmod.load(conn, run_id)
    released = locks.release(conn, ctx.account_key, ctx.lock_owner)
    ctxmod.finish(conn, run_id, status)
    if ctx.origin == "scheduled":
        hb.beat(conn, ctx.account_key, ctx.workflow, "succeeded" if status == "finished" else "failed", run_id, now)
    return {"run_id": run_id, "status": status, "lock_released": released}
