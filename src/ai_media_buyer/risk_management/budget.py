"""Budget exposure and persistent reservations (V2 section 18).

Planning exposure, not a hard spend cap: platforms may overdeliver on a
single day (Meta up to ~75% above a daily budget, within the weekly
average), so weekly exposure is checked with an overdelivery factor.

Exposure = sum over ACTIVE spending entities of their daily budget, where a
CBO campaign counts once at campaign level and its ad sets are not counted,
and an ABO campaign counts its ad sets. On top: every held reservation and
every committed reservation newer than the snapshot (approved launches
whose effect the snapshot cannot show yet).
Any missing number fails closed.
"""
from __future__ import annotations

import json
import math
import uuid
from datetime import datetime, timezone

from ai_media_buyer.storage.db import log_event, tx

# Conservative per-currency daily minimums used only when the platform did
# not report one; the platform's own reported minimum always wins.
DEFAULT_MIN_DAILY = {"meta": 1.0, "tiktok": 20.0}
OVERDELIVERY_FACTOR = {"meta": 1.75, "tiktok": 1.25}
CURRENCY_RE = "^[A-Z]{3}$"


class BudgetError(Exception):
    pass


def _finite(v, what) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise BudgetError(f"{what} unavailable or not a finite number")
    if v < 0:
        raise BudgetError(f"{what} is negative")
    return float(v)


def snapshot_exposure(snapshot: dict) -> dict:
    """Daily exposure from a platform snapshot without double counting CBO."""
    campaigns = snapshot.get("campaigns")
    if campaigns is None:
        raise BudgetError("snapshot has no campaigns list; exposure unknown")
    ad_sets = snapshot.get("ad_sets") or []
    total, parts = 0.0, []
    cbo_ids = set()
    for c in campaigns:
        if str(c.get("status", "ACTIVE")).upper() not in ("ACTIVE", "ENABLE", "CAMPAIGN_STATUS_ENABLE"):
            continue
        if c.get("budget_type") == "CBO" or c.get("cbo"):
            cbo_ids.add(str(c["campaign_id"]))
            amt = _finite(c.get("daily_budget"), f"campaign {c.get('campaign_id')} daily_budget")
            total += amt
            parts.append(("campaign", str(c["campaign_id"]), amt))
    active_campaigns = {str(c["campaign_id"]) for c in campaigns
                        if str(c.get("status", "ACTIVE")).upper() in ("ACTIVE", "ENABLE", "CAMPAIGN_STATUS_ENABLE")}
    for s in ad_sets:
        cid = str(s.get("campaign_id"))
        if cid in cbo_ids or cid not in active_campaigns:
            continue
        if str(s.get("status", "ACTIVE")).upper() not in ("ACTIVE", "ENABLE", "ADGROUP_STATUS_DELIVERY_OK"):
            continue
        amt = _finite(s.get("daily_budget"), f"ad set {s.get('ad_set_id')} daily_budget")
        total += amt
        parts.append(("ad_set", str(s.get("ad_set_id")), amt))
    if not ad_sets and not cbo_ids and snapshot.get("account_total_daily_budget") is not None:
        total = _finite(snapshot["account_total_daily_budget"], "account_total_daily_budget")
        parts.append(("account", "reported", total))
    return {"daily": round(total, 2), "parts": parts}


def reserved(conn, account_key: str, since_iso: str | None = None, exclude_action: str | None = None) -> float:
    q = ("SELECT COALESCE(SUM(daily_amount),0) FROM budget_reservations WHERE account_key=? AND "
         "(status='held' OR (status='committed' AND (? IS NULL OR updated_at > ?)))")
    args = [account_key, since_iso, since_iso]
    if exclude_action:
        q += " AND action_id != ?"
        args.append(exclude_action)
    return float(conn.execute(q, args).fetchone()[0] or 0.0)


def check(conn, account: dict, snapshot: dict | None, spend: dict, rules: dict | None = None,
          snapshot_at: str | None = None, exclude_action: str | None = None) -> tuple[bool, list[str], dict]:
    """Would adding `spend['daily']` keep the account within its limits?"""
    cfg = account["config"]
    bl = cfg.get("budget_limits") or {}
    platform = account["platform"]
    reasons: list[str] = []
    try:
        add = float(spend.get("daily") or 0.0)
        if not math.isfinite(add):
            raise BudgetError("proposed spend is not finite")
        max_total = _finite(bl.get("max_total_daily_budget"), "max_total_daily_budget")
        per_entity = _finite(bl.get("max_daily_budget_per_entity"), "max_daily_budget_per_entity")
        cur = cfg.get("currency")
        import re as _re
        if not isinstance(cur, str) or not _re.match(CURRENCY_RE, cur):
            raise BudgetError("account currency invalid")
        if add <= 0:
            return True, [], {"added": add}
        if snapshot is None:
            raise BudgetError("no platform snapshot; current exposure unknown")
        exp = snapshot_exposure(snapshot)
    except BudgetError as ex:
        return False, [f"budget check failed closed: {ex}"], {}
    res = reserved(conn, account["account_key"], snapshot_at, exclude_action)
    projected = exp["daily"] + res + add
    info = {"current": exp["daily"], "reserved": round(res, 2), "added": round(add, 2),
            "projected_daily": round(projected, 2), "max_total_daily_budget": max_total}
    if spend.get("new_entity_budget") is not None and spend["new_entity_budget"] > per_entity + 1e-9:
        reasons.append(f"entity budget {spend['new_entity_budget']} exceeds per-entity limit {per_entity}")
    mins = cfg.get("platform_min_daily_budget") or DEFAULT_MIN_DAILY.get(platform, 1.0)
    if spend.get("new_entity_budget") is not None and 0 < spend["new_entity_budget"] < mins:
        reasons.append(f"entity budget {spend['new_entity_budget']} below platform minimum {mins}")
    if projected > max_total + 1e-9:
        reasons.append(f"projected daily exposure {projected:.2f} (current {exp['daily']:.2f} + reserved {res:.2f} "
                       f"+ this {add:.2f}) exceeds max_total_daily_budget {max_total:.2f}")
    weekly = bl.get("max_weekly_spend")
    if weekly is not None:
        try:
            weekly = _finite(weekly, "max_weekly_spend")
        except BudgetError as ex:
            reasons.append(str(ex))
        else:
            od = OVERDELIVERY_FACTOR.get(platform, 1.5)
            # weekly planning: 7 days of projected daily, overdelivery-adjusted on one day
            wk = projected * 7 + projected * (od - 1)
            info["projected_weekly_with_overdelivery"] = round(wk, 2)
            if wk > weekly + 1e-9:
                reasons.append(f"projected weekly exposure {wk:.2f} (incl. {od}x single-day overdelivery) exceeds "
                               f"max_weekly_spend {weekly:.2f}")
    for k, lim_key in (("testing", "testing_daily_budget"), ("scaling", "scaling_daily_budget")):
        if spend.get("pool") == k and bl.get(lim_key) is not None:
            pool_now = float(spend.get("pool_current") or 0.0)
            if pool_now + add > float(bl[lim_key]) + 1e-9:
                reasons.append(f"{k} pool {pool_now + add:.2f} would exceed {lim_key} {bl[lim_key]}")
    return not reasons, reasons, info


def hold(conn, account_key: str, action_id: str, run_id: str | None, amount: float) -> str:
    if not math.isfinite(amount) or amount < 0:
        raise BudgetError("reservation amount must be finite and non-negative")
    rid = uuid.uuid4().hex[:16]
    ts = datetime.now(timezone.utc).isoformat()
    with tx(conn):
        conn.execute("INSERT INTO budget_reservations(reservation_id,account_key,action_id,run_id,daily_amount,status,"
                     "created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)",
                     (rid, account_key, action_id, run_id, round(amount, 2), "held", ts, ts))
        log_event(conn, "budget_reserved", json.dumps({"action": action_id, "amount": amount}), account_key)
    return rid


def settle(conn, action_id: str, status: str) -> int:
    """commit (action verified) or release (failed/blocked/expired/simulated)."""
    if status not in ("committed", "released"):
        raise ValueError(status)
    ts = datetime.now(timezone.utc).isoformat()
    cur = conn.execute("UPDATE budget_reservations SET status=?, updated_at=? WHERE action_id=? AND status='held'",
                       (status, ts, action_id))
    conn.commit()
    return cur.rowcount


def listing(conn, account_key: str) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT * FROM budget_reservations WHERE account_key=? ORDER BY created_at DESC LIMIT 200", (account_key,))]
