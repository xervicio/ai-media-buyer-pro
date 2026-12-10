"""Normalize connector responses into the snapshot shape the engine uses.

Snapshot (one per account per run):
{
  "account_key": "meta:123", "captured_at": ISO8601,
  "account_total_daily_budget": number|null, "tracking_healthy": true|false|null,
  "ads": [{
     "ad_id", "ad_set_id", "campaign_id", "campaign_budget_type": "ABO"|"CBO"|null,
     "status", "effective_status", "creative_platform_asset_ids": [...],
     "timestamps": {created_time, last_significant_edit_time, parent_learning_reset_time,
                    parent_campaign_change_time, ad_group_change_time,
                    first_delivery_time, delivery_restart_time},
     "daily": [{date, spend, impressions, clicks, results, revenue, metric_states}],
  }],
  "ad_sets": [...], "campaigns": [...], "campaign_daily": {cid: [rows]}, "account_daily": [rows]
}

Missing data is never turned into zero. `results`/`revenue` are None unless
the platform reported a value; `metric_states` says why (see
analytics/metric_state.py). Meta purchase-type actions overlap
(`omni_purchase` includes `purchase` includes the pixel purchase), so exactly
ONE action type is used per objective, by priority, and the SAME type is used
for revenue (`action_values`).

Do not map Meta `updated_time` (changes on any sync/status/delivery update)
to `last_significant_edit_time`; only change-history events that alter
creative, targeting, optimization, bidding or budget count as edits.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from ai_media_buyer.analytics import metric_state as ms
from ai_media_buyer.analytics.metrics import validate_daily_row
from ai_media_buyer.util import finite_number, get_tz

META_RESULT_ACTIONS = {
    "purchase": ("omni_purchase", "purchase", "offsite_conversion.fb_pixel_purchase"),
    "lead": ("lead", "onsite_conversion.lead_grouped", "offsite_conversion.fb_pixel_lead"),
    "messaging": ("onsite_conversion.messaging_conversation_started_7d",),
    "traffic": ("landing_page_view",),
    "app_install": ("mobile_app_install", "app_install"),
}
TIKTOK_RESULT_METRIC = {"purchase": "complete_payment", "lead": "form", "messaging": "conversion",
                        "traffic": "clicks", "app_install": "app_install"}
TIKTOK_REVENUE_METRIC = "complete_payment_value"   # the same event family as complete_payment


def _num(v):
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if finite_number(f) else None


def _day_state(date: str, tz_name: str | None, now: datetime | None, maturity_hours: float) -> str:
    if not now or not date:
        return ms.OK
    tz = get_tz(tz_name)
    try:
        day_end = datetime.fromisoformat(date).replace(tzinfo=tz) + timedelta(days=1)
    except ValueError:
        return ms.INVALID
    if now < day_end:
        return ms.INCOMPLETE_DAY
    if now < day_end + timedelta(hours=maturity_hours):
        return ms.DELAYED_ATTRIBUTION
    return ms.OK


def _pick_action(actions, keys):
    """(action_type, value, state). Uses the first priority key present."""
    if actions is None:
        return None, None, ms.MISSING
    if not isinstance(actions, list):
        return None, None, ms.INVALID
    present = {a.get("action_type"): a.get("value") for a in actions if isinstance(a, dict)}
    for k in keys:
        if k in present:
            v = _num(present[k])
            if present[k] is None:
                return k, None, ms.NULL
            return (k, v, ms.OK) if v is not None and v >= 0 else (k, None, ms.INVALID)
    return None, 0.0, ms.CONFIRMED_ZERO


def meta_daily_row(insight: dict, objective: str, *, tz_name: str | None = None, now: datetime | None = None,
                   maturity_hours: float = 24) -> dict:
    date = str(insight.get("date_start", ""))[:10]
    states = {}
    keys = META_RESULT_ACTIONS.get(objective)
    spend = _num(insight.get("spend"))
    if insight.get("error"):
        return {"date": date, "spend": spend, "impressions": None, "clicks": None, "results": None, "revenue": None,
                "metric_states": {"results": ms.REPORTING_ERROR, "revenue": ms.REPORTING_ERROR}}
    if objective == "awareness":
        results, rstate, key = None, ms.OK, None
    elif keys is None:
        results, rstate, key = None, ms.UNSUPPORTED, None
    else:
        key, results, rstate = _pick_action(insight.get("actions"), keys)
        if rstate == ms.MISSING and not spend:
            rstate, results = ms.CONFIRMED_ZERO, 0.0   # no spend and no actions key: nothing happened
    revenue, vstate = 0.0, ms.OK
    if objective == "purchase":
        if rstate == ms.CONFIRMED_ZERO:
            revenue, vstate = 0.0, ms.CONFIRMED_ZERO
        elif key is None:
            revenue, vstate = None, rstate
        else:
            _, revenue, vstate = _pick_action(insight.get("action_values"), (key,))
            if vstate == ms.CONFIRMED_ZERO and results:
                revenue, vstate = None, ms.MISSING   # purchases without a value: value not reported
    day = _day_state(date, tz_name, now, maturity_hours)
    if day != ms.OK and rstate in ms.USABLE:
        rstate = day
        vstate = day if vstate in ms.USABLE else vstate
    states = {"results": rstate, "revenue": vstate}
    return {"date": date, "spend": spend, "impressions": int(_num(insight.get("impressions")) or 0),
            "clicks": int(_num(insight.get("clicks")) or 0), "results": results, "revenue": revenue,
            "result_action_type": key, "metric_states": states}


def tiktok_daily_row(record: dict, objective: str, *, tz_name: str | None = None, now: datetime | None = None,
                     maturity_hours: float = 24) -> dict:
    d = record.get("dimensions", {}) or {}
    m = record.get("metrics", {}) or {}
    date = str(d.get("stat_time_day", ""))[:10]
    metric = TIKTOK_RESULT_METRIC.get(objective)
    spend = _num(m.get("spend"))
    if metric is None and objective != "awareness":
        rstate, results = ms.UNSUPPORTED, None
    elif objective == "awareness":
        rstate, results = ms.OK, None
    elif metric not in m:
        rstate, results = (ms.CONFIRMED_ZERO, 0.0) if not spend else (ms.MISSING, None)
    elif m.get(metric) is None:
        rstate, results = ms.NULL, None
    else:
        results = _num(m.get(metric))
        rstate = ms.OK if results is not None and results >= 0 else ms.INVALID
    revenue, vstate = 0.0, ms.OK
    if objective == "purchase":
        if TIKTOK_REVENUE_METRIC in m and m[TIKTOK_REVENUE_METRIC] is not None:
            revenue = _num(m[TIKTOK_REVENUE_METRIC])
            vstate = ms.OK if revenue is not None and revenue >= 0 else ms.INVALID
        elif rstate == ms.CONFIRMED_ZERO or results == 0:
            revenue, vstate = 0.0, ms.CONFIRMED_ZERO
        else:
            revenue, vstate = None, ms.MISSING
    day = _day_state(date, tz_name, now, maturity_hours)
    if day != ms.OK and rstate in ms.USABLE:
        rstate = day
        vstate = day if vstate in ms.USABLE else vstate
    return {"date": date, "spend": spend, "impressions": int(_num(m.get("impressions")) or 0),
            "clicks": int(_num(m.get("clicks")) or 0), "results": results, "revenue": revenue,
            "metric_states": {"results": rstate, "revenue": vstate}}


def mark_quality(ad: dict) -> dict:
    """Flag the ad's data invalid/unavailable: a row that fails validation,
    has no spend value, or has a non-usable conversion state (other than an
    incomplete or attribution-immature day, which are excluded later) can
    never justify a pause or a promotion."""
    rows = ad.get("daily", [])
    bad = any(validate_daily_row(r) or r.get("spend") is None for r in rows)
    unavailable = [r["date"] for r in rows
                   if ms.row_state(r) not in (ms.OK, ms.INCOMPLETE_DAY, ms.DELAYED_ATTRIBUTION)]
    if bad:
        ad["data_quality"] = "invalid"
    elif unavailable:
        ad["data_quality"] = "unavailable"
        ad["unavailable_days"] = unavailable
    else:
        ad["data_quality"] = ad.get("data_quality", "ok")
    return ad


def mature_rows(rows: list[dict]) -> list[dict]:
    """Drop the current (incomplete) day and attribution-immature days."""
    return [r for r in rows if ms.row_state(r) not in (ms.INCOMPLETE_DAY, ms.DELAYED_ATTRIBUTION)]
