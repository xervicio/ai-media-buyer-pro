"""Schedule definitions and timezone math (default Asia/Manila, UTC+8, no DST)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from ai_media_buyer.util import get_tz

SCHEDULES = {
    "ai-media-buyer-weekly": {
        "description": "Weekly optimization cycle, every Saturday 00:00 Asia/Manila (midnight right after Friday ends).",
        "local_cron": "0 0 * * 6", "timezone": "Asia/Manila", "weekday": 5, "hour": 0, "minute": 0,
        "prompt": "/ai-media-buyer-pro:media-buyer weekly",
        "writes": True,
    },
    "ai-media-buyer-health-monitor": {
        "description": "Daily read-only health monitor, 09:00 Asia/Manila.",
        "local_cron": "0 9 * * *", "timezone": "Asia/Manila", "weekday": None, "hour": 9, "minute": 0,
        "prompt": "/ai-media-buyer-pro:media-buyer monitor",
        "writes": False,
    },
}


def next_run(name: str, now: datetime) -> datetime:
    s = SCHEDULES[name]
    tz = get_tz(s["timezone"])
    local = now.astimezone(tz)
    cand = local.replace(hour=s["hour"], minute=s["minute"], second=0, microsecond=0)
    if s["weekday"] is None:
        if cand <= local:
            cand += timedelta(days=1)
    else:
        days = (s["weekday"] - local.weekday()) % 7
        cand += timedelta(days=days)
        if cand <= local:
            cand += timedelta(days=7)
    return cand


def utc_cron(name: str) -> str:
    """Equivalent UTC cron for schedulers that only accept UTC."""
    s = SCHEDULES[name]
    ref = next_run(name, datetime(2026, 1, 1, tzinfo=timezone.utc)).astimezone(timezone.utc)
    dow = "*" if s["weekday"] is None else str((ref.weekday() + 1) % 7)
    return f"{ref.minute} {ref.hour} * * {dow}"


def to_local(dt: datetime, tz_name: str = "Asia/Manila") -> datetime:
    if dt.tzinfo is None:
        raise ValueError("naive datetime")
    return dt.astimezone(get_tz(tz_name))
