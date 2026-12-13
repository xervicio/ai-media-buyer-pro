"""Schedule heartbeats: last start / last success per schedule and account,
and missed-run detection. A schedule is only reported as configured when a
heartbeat from it has actually been received (never claimed from config)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from ai_media_buyer.scheduling.schedule import SCHEDULES, next_run

WORKFLOW_SCHEDULE = {"weekly": "ai-media-buyer-weekly", "monitor": "ai-media-buyer-health-monitor"}
GRACE_HOURS = {"ai-media-buyer-weekly": 6, "ai-media-buyer-health-monitor": 3}


def _sched(workflow_or_name: str) -> str | None:
    return WORKFLOW_SCHEDULE.get(workflow_or_name) or (workflow_or_name if workflow_or_name in SCHEDULES else None)


def beat(conn, account_key: str | None, workflow: str, status: str, run_id: str | None = None,
         now: datetime | None = None, detail: str = "") -> None:
    name = _sched(workflow)
    if not name:
        return
    now = now or datetime.now(timezone.utc)
    conn.execute("INSERT INTO schedule_heartbeats(schedule_name,account_key,at,status,run_id,detail) VALUES (?,?,?,?,?,?)",
                 (name, account_key, now.isoformat(), status, run_id, detail[:500]))
    conn.commit()


def _last(conn, name, account_key, status=None):
    q = "SELECT at FROM schedule_heartbeats WHERE schedule_name=? AND (account_key=? OR account_key IS NULL)"
    args = [name, account_key]
    if status:
        q += " AND status=?"
        args.append(status)
    row = conn.execute(q + " ORDER BY at DESC LIMIT 1", args).fetchone()
    return row["at"] if row else None


def previous_slot(name: str, now: datetime) -> datetime:
    period = timedelta(days=7) if "weekly" in name else timedelta(days=1)
    return next_run(name, now) - period


def is_late(conn, account_key: str, workflow: str, now: datetime) -> bool:
    """True when this scheduled run starts after its slot's grace period."""
    name = _sched(workflow)
    if not name:
        return False
    slot = previous_slot(name, now)
    return now - slot > timedelta(hours=GRACE_HOURS[name])


def status(conn, account_key: str | None, now: datetime | None = None) -> list[dict]:
    now = now or datetime.now(timezone.utc)
    out = []
    for name in SCHEDULES:
        last_start = _last(conn, name, account_key, "started")
        last_ok = _last(conn, name, account_key, "succeeded")
        slot = previous_slot(name, now)
        due_passed = now - slot > timedelta(hours=GRACE_HOURS.get(name, 6))
        missed = due_passed and (not last_start or datetime.fromisoformat(last_start) < slot)
        out.append({"schedule": name, "previous_slot_utc": slot.astimezone(timezone.utc).isoformat(),
                    "next_run_utc": next_run(name, now).astimezone(timezone.utc).isoformat(),
                    "last_started": last_start, "last_succeeded": last_ok,
                    "verified": last_start is not None,
                    "missed_previous_slot": bool(missed) if last_start else None,
                    "note": None if last_start else "no heartbeat ever received: schedule NOT verified as configured"})
    return out
