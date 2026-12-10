"""Normalize connector responses into the snapshot shape the engine uses.

Snapshot (one per account per run):
{
  "account_key": "meta:123", "captured_at": ISO8601,
  "account_total_daily_budget": number|null,
  "ads": [{
     "ad_id", "ad_set_id", "campaign_id", "campaign_budget_type": "ABO"|"CBO"|null,
     "status", "effective_status", "learning_stage": "LEARNING"|"SUCCESS"|"FAIL"|null,
     "creative_platform_asset_ids": [...],
     "timestamps": {created_time, last_significant_edit_time, parent_learning_reset_time,
                    first_delivery_time, delivery_restart_time},
     "daily": [{date, spend, impressions, clicks, results, revenue}],
     "data_quality": "ok"|"invalid"
  }],
  "ad_sets": [{"ad_set_id", "campaign_id", "daily_budget", "learning_stage", "last_budget_change_time"}],
  "campaigns": [{"campaign_id", "budget_type", "daily_budget", "objective"}]
}
Field mappings below are tolerant: response shapes must be confirmed against
live connector output during the account-specific dry run.
"""
from __future__ import annotations

from ai_media_buyer.analytics.metrics import validate_daily_row

META_RESULT_ACTIONS = {
    "purchase": ("offsite_conversion.fb_pixel_purchase", "purchase", "omni_purchase"),
    "lead": ("lead", "offsite_conversion.fb_pixel_lead", "onsite_conversion.lead_grouped"),
    "messaging": ("onsite_conversion.messaging_conversation_started_7d",),
    "traffic": ("landing_page_view",),
    "app_install": ("mobile_app_install", "app_install"),
}


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _action_value(actions, keys):
    if not isinstance(actions, list):
        return 0.0
    for k in keys:
        for a in actions:
            if isinstance(a, dict) and a.get("action_type") == k:
                return _num(a.get("value")) or 0.0
    return 0.0


def meta_daily_row(insight: dict, objective: str) -> dict:
    keys = META_RESULT_ACTIONS.get(objective, ())
    row = {
        "date": str(insight.get("date_start", ""))[:10],
        "spend": _num(insight.get("spend")),
        "impressions": int(_num(insight.get("impressions")) or 0),
        "clicks": int(_num(insight.get("clicks")) or 0),
        "results": _action_value(insight.get("actions"), keys),
        "revenue": _action_value(insight.get("action_values"), keys) if objective == "purchase" else 0.0,
    }
    return row


def tiktok_daily_row(record: dict, objective: str) -> dict:
    d = record.get("dimensions", {}) or {}
    m = record.get("metrics", {}) or {}
    res_key = {"purchase": "complete_payment", "lead": "form", "messaging": "conversion",
               "traffic": "clicks", "app_install": "app_install"}.get(objective, "conversion")
    return {
        "date": str(d.get("stat_time_day", ""))[:10],
        "spend": _num(m.get("spend")),
        "impressions": int(_num(m.get("impressions")) or 0),
        "clicks": int(_num(m.get("clicks")) or 0),
        "results": _num(m.get(res_key)) or 0.0,
        "revenue": _num(m.get("complete_payment_value")) or _num(m.get("total_purchase_value")) or 0.0,
    }


def mark_quality(ad: dict) -> dict:
    """Flag the ad's data invalid if any daily row fails validation or has a
    missing spend value: invalid data can never justify a pause."""
    rows = ad.get("daily", [])
    bad = any(validate_daily_row(r) or r.get("spend") is None for r in rows)
    ad["data_quality"] = "invalid" if bad else ad.get("data_quality", "ok")
    return ad
