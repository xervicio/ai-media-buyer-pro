"""Seven-day observation eligibility.

evaluation_start   = MAX(created, last_significant_edit, parent_learning_reset,
                         first_delivery, delivery_restart)
minimum_eligible_at = evaluation_start + observation_hours (default 168h)

If the ad's creation time or its first-delivery time is unknown, or any
timestamp provided is unparseable, the result is DATE_UNVERIFIED and no
performance-based promotion or pause is allowed.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from ai_media_buyer.util import iso, parse_ts

TS_FIELDS = ("created_time", "last_significant_edit_time", "parent_learning_reset_time",
             "first_delivery_time", "delivery_restart_time")
REQUIRED_TS = ("created_time", "first_delivery_time")


@dataclass
class Eligibility:
    verified: bool
    evaluation_start: datetime | None
    minimum_eligible_at: datetime | None
    eligible: bool
    hours_remaining: float | None
    reasons: list

    def as_dict(self):
        return {
            "verified": self.verified, "evaluation_start": iso(self.evaluation_start),
            "minimum_eligible_at": iso(self.minimum_eligible_at), "eligible": self.eligible,
            "hours_remaining": self.hours_remaining, "reasons": self.reasons,
        }


def compute(timestamps: dict, now: datetime, observation_hours: int = 168) -> Eligibility:
    reasons = []
    parsed = {}
    for f in TS_FIELDS:
        raw = timestamps.get(f)
        if raw in (None, ""):
            continue
        dt = parse_ts(raw)
        if dt is None:
            reasons.append(f"{f} unparseable or missing timezone")
        else:
            parsed[f] = dt
    for f in REQUIRED_TS:
        if f not in parsed and not any(r.startswith(f) for r in reasons):
            reasons.append(f"{f} unknown")
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    future = [f for f, dt in parsed.items() if dt > now + timedelta(minutes=5)]
    for f in future:
        reasons.append(f"{f} is in the future")
    if reasons:
        return Eligibility(False, None, None, False, None, reasons)
    start = max(parsed.values())
    eligible_at = start + timedelta(hours=observation_hours)
    remaining = (eligible_at - now).total_seconds() / 3600
    return Eligibility(True, start, eligible_at, remaining <= 0, round(max(remaining, 0), 2), [])


def rows_since(rows: list[dict], start: datetime, tz) -> list[dict]:
    """Daily rows on/after the evaluation start date (in the account timezone).
    Data from before a learning reset or significant edit is excluded."""
    local = start.astimezone(tz)
    start_day = local.date().isoformat()
    at_midnight = (local.hour, local.minute, local.second) == (0, 0, 0)
    # A partial first day mixes pre-reset and post-reset delivery, so it is
    # excluded unless the evaluation start falls exactly on local midnight.
    return [r for r in rows if r.get("date", "") > start_day or (at_midnight and r.get("date") == start_day)]
