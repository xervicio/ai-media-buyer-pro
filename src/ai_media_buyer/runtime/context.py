"""Immutable execution context (V2 section 22).

Created once per workflow run under the account lock and persisted in
`run_contexts`. Every subordinate step (skills, agents, CLI calls, the
PreToolUse hook) loads it by run_id and cannot change it: the stored JSON is
hashed, and a context whose hash no longer matches is rejected. A dry-run
context blocks every write even when the account itself is autonomous;
emergency and missed-schedule restrictions travel with the context.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone

from ai_media_buyer.storage import settings

WORKFLOWS = ("weekly", "monitor", "audit", "testing", "scaling", "migration", "report", "manual", "dry_run", "retry")
ORIGINS = ("scheduled", "manual")
RESTRICTED_WORKFLOWS_READ_ONLY = ("audit", "report", "monitor")


@dataclass(frozen=True)
class ExecutionContext:
    run_id: str
    account_key: str
    workflow: str
    mode: str                      # effective mode: dry_run | supervised | autonomous
    origin: str                    # scheduled | manual
    authorization: str             # none | per_action | autonomy_grant:<id>
    emergency: bool
    kill_switch: bool
    missed_schedule: bool
    read_only: bool
    snapshot_max_age_hours: float
    lock_owner: str | None
    created_at: str
    restrictions: tuple = field(default_factory=tuple)

    def as_dict(self) -> dict:
        d = asdict(self)
        d["restrictions"] = list(self.restrictions)
        return d

    @property
    def writes_allowed(self) -> bool:
        return self.mode != "dry_run" and not self.read_only and not self.kill_switch


def _hash(d: dict) -> str:
    return hashlib.sha256(json.dumps(d, sort_keys=True).encode()).hexdigest()


def create(conn, account_key: str, workflow: str, origin: str = "manual", force_dry_run: bool = False,
           emergency: bool = False, missed_schedule: bool = False, lock_owner: str | None = None,
           snapshot_max_age_hours: float = 6.0, now: datetime | None = None) -> ExecutionContext:
    if workflow not in WORKFLOWS:
        raise ValueError(f"unknown workflow {workflow}")
    if origin not in ORIGINS:
        raise ValueError(f"unknown origin {origin}")
    now = now or datetime.now(timezone.utc)
    acct_mode = settings.account_mode(conn, account_key)
    mode = "dry_run" if (force_dry_run or workflow == "dry_run") else acct_mode
    restrictions = []
    if emergency:
        restrictions += ["no_scaling", "no_new_tests", "no_promotion"]
    if missed_schedule:
        # a late run never acts autonomously on stale assumptions
        if mode == "autonomous":
            mode = "supervised"
        restrictions.append("missed_schedule_supervised")
    read_only = workflow in RESTRICTED_WORKFLOWS_READ_ONLY
    if workflow == "monitor":
        perms = json.loads(settings.get(conn, "permissions", account_key) or "{}")
        if perms.get("allow_daily_migration") or perms.get("allow_daily_emergency"):
            read_only = False
            restrictions.append("daily_limited_to_migration_and_emergency")
    from ai_media_buyer.runtime import autonomy
    grant = autonomy.active_grant(conn, account_key)
    auth = f"autonomy_grant:{grant['id']}" if (grant and mode == "autonomous") else (
        "per_action" if mode != "dry_run" else "none")
    ctx = ExecutionContext(
        run_id=uuid.uuid4().hex[:16], account_key=account_key, workflow=workflow, mode=mode, origin=origin,
        authorization=auth, emergency=emergency, kill_switch=settings.kill_switch_active(conn, account_key),
        missed_schedule=missed_schedule, read_only=read_only, snapshot_max_age_hours=snapshot_max_age_hours,
        lock_owner=lock_owner, created_at=now.isoformat(), restrictions=tuple(restrictions))
    d = ctx.as_dict()
    conn.execute("INSERT INTO run_contexts(run_id,account_key,workflow,context_json,context_hash,status,created_at) "
                 "VALUES (?,?,?,?,?,?,?)", (ctx.run_id, account_key, workflow, json.dumps(d), _hash(d), "running",
                                            now.isoformat()))
    conn.commit()
    return ctx


def load(conn, run_id: str) -> ExecutionContext:
    row = conn.execute("SELECT * FROM run_contexts WHERE run_id=?", (run_id,)).fetchone()
    if not row:
        raise KeyError(f"no execution context {run_id}")
    d = json.loads(row["context_json"])
    if _hash(d) != row["context_hash"]:
        raise ValueError("execution context was modified; refusing to use it")
    if row["status"] != "running":
        raise ValueError(f"execution context {run_id} is {row['status']}")
    d["restrictions"] = tuple(d.get("restrictions") or ())
    return ExecutionContext(**d)


def finish(conn, run_id: str, status: str = "finished") -> None:
    conn.execute("UPDATE run_contexts SET status=?, finished_at=? WHERE run_id=?",
                 (status, datetime.now(timezone.utc).isoformat(), run_id))
    conn.commit()


def snapshot_is_fresh(captured_at: str | None, max_age_hours: float, now: datetime) -> bool:
    if not captured_at:
        return False
    try:
        t = datetime.fromisoformat(captured_at)
    except ValueError:
        return False
    return now - t <= timedelta(hours=max_age_hours)
