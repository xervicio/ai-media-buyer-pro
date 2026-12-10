"""Winner migration (ABO testing -> CBO scaling).

Stage A - duplicate a validated winner into the designated CBO scaling ad set.
Stage B - pause the ORIGINAL ABO winner. Requires ALL nine conditions of the
          spec plus the one-pause-per-48h rate limit. Any FAIL or
          INSUFFICIENT_DATA keeps the original active.
Every condition reports PASS, FAIL or INSUFFICIENT_DATA.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from ai_media_buyer.analytics import eligibility as elig
from ai_media_buyer.analytics.metrics import DataQualityError, aggregate, safe_div
from ai_media_buyer.constants import WINNER_CLASSES

PASS, FAIL, INSUFF = "PASS", "FAIL", "INSUFFICIENT_DATA"


def overall(conds: dict) -> str:
    vals = set(conds.values())
    return FAIL if FAIL in vals else INSUFF if INSUFF in vals else PASS


def stage_a(conn, account_key: str, account_cfg: dict, ad: dict, verdict, scaling_campaign: dict | None,
            cbo_asset_ids: set | None = None, rules: dict | None = None) -> dict:
    structure = account_cfg.get("structure", {})
    protected = set(map(str, structure.get("protected_entity_ids", [])))
    conds = {}
    conds["A1_validated_winner"] = PASS if verdict.classification in WINNER_CLASSES else FAIL
    conds["A2_seven_day_eligible"] = (PASS if verdict.eligibility.get("eligible") else
                                      INSUFF if not verdict.eligibility.get("verified") else FAIL)
    bt = ad.get("campaign_budget_type")
    conds["A3_source_is_abo_testing"] = PASS if bt == "ABO" else INSUFF if bt is None else FAIL
    if not scaling_campaign:
        conds["A4_compatible_cbo_destination"] = INSUFF
    else:
        ok = (str(scaling_campaign.get("campaign_id")) in set(map(str, structure.get("scaling_campaign_ids", [])))
              and scaling_campaign.get("budget_type") == "CBO"
              and scaling_campaign.get("objective_match", True)
              and bool(scaling_campaign.get("destination_ad_set_id")))
        conds["A4_compatible_cbo_destination"] = PASS if ok else FAIL
    row = conn.execute("SELECT status FROM migration_registry WHERE account_key=? AND original_ad_id=?",
                       (account_key, str(ad["ad_id"]))).fetchone()
    conds["A5_not_previously_duplicated"] = PASS if not row else FAIL
    assets = set(map(str, ad.get("creative_platform_asset_ids") or []))
    if cbo_asset_ids is None or not assets:
        conds["A6_creative_not_already_in_cbo"] = INSUFF if not assets else PASS
    else:
        conds["A6_creative_not_already_in_cbo"] = FAIL if assets & cbo_asset_ids else PASS
    cap = (rules or {}).get("migration", {}).get("max_ads_per_destination_ad_set", 6)
    n = (scaling_campaign or {}).get("destination_active_ads")
    conds["A7_destination_capacity"] = INSUFF if n is None else PASS if n < cap else FAIL
    lineage = {str(ad["ad_id"]), str(ad.get("ad_set_id")), str(ad.get("campaign_id"))}
    conds["A8_source_not_protected"] = FAIL if lineage & protected else PASS
    return {"stage": "A", "conditions": conds, "result": overall(conds)}


def _last3(daily):
    return [d for d in sorted(daily, key=lambda x: x["date"])][-3:]


def _day_ok(d, target_cpr, target_roas, value_based, min_daily):
    if d.get("results", 0) < min_daily:
        return False
    c = safe_div(d.get("spend", 0), d.get("results", 0))
    if c is None or c > target_cpr:
        return False
    if value_based and target_roas:
        r = safe_div(d.get("revenue", 0), d.get("spend", 0))
        return r is not None and r >= target_roas
    return True


def stage_b(conn, account_key: str, account_cfg: dict, rules: dict, original_ad: dict, copy_ad: dict | None,
            campaign_daily: list | None, account_daily: list | None, tracking_healthy, now: datetime) -> dict:
    m = rules["migration"]
    W = rules["winner"]
    objective = account_cfg["objective"]
    value_based = objective == "purchase"
    target = float(account_cfg["targets"]["target_cost_per_result"])
    t_roas = account_cfg["targets"].get("target_roas")
    t_roas = float(t_roas) if t_roas else None
    min_daily = m.get("min_daily_results", 1)
    c = {}
    # Rate limit (controlled migration)
    hours = m["max_migration_pauses_per_account_per_hours"]
    last = conn.execute("SELECT MAX(paused_at) FROM migration_pauses WHERE account_key=?", (account_key,)).fetchone()[0]
    c["B0_one_pause_per_48h"] = FAIL if last and now - datetime.fromisoformat(last) < timedelta(hours=hours) else PASS
    if not copy_ad:
        for k in ("B1_duplicate_seven_day_observation", "B2_three_consecutive_profitable_days", "B3_acceptable_cpa",
                  "B4_consistent_daily_results", "B5_sufficient_duplicate_spend", "B6_individual_creative_profitability",
                  "B7_stable_conversion_volume", "B8_account_level_protection", "B9_data_reliability"):
            c[k] = INSUFF
        return {"stage": "B", "conditions": c, "result": overall(c)}
    # 1 duplicate has its own 7-day clock
    e = elig.compute(copy_ad.get("timestamps", {}), now, rules["observation_hours"])
    c["B1_duplicate_seven_day_observation"] = PASS if e.eligible else INSUFF if not e.verified else FAIL
    # campaign-level days
    camp = _last3(campaign_daily or [])
    if len(camp) < 3:
        c["B2_three_consecutive_profitable_days"] = INSUFF
        c["B4_consistent_daily_results"] = INSUFF
    else:
        c["B2_three_consecutive_profitable_days"] = PASS if all(
            _day_ok(d, float("inf"), t_roas, value_based, 0) if value_based and t_roas else _day_ok(d, target, None, False, 0)
            for d in camp) else FAIL
        c["B4_consistent_daily_results"] = PASS if all(d.get("results", 0) >= min_daily for d in camp) else FAIL
    try:
        ct = aggregate(copy_ad.get("daily", []), objective)
        camp_t = aggregate(campaign_daily or [], objective) if campaign_daily else None
    except DataQualityError:
        ct, camp_t = None, None
    if ct is None:
        for k in ("B3_acceptable_cpa", "B5_sufficient_duplicate_spend", "B6_individual_creative_profitability",
                  "B7_stable_conversion_volume"):
            c[k] = INSUFF
    else:
        copy_cpr = ct.cost_per_result()
        camp_cpr = camp_t.cost_per_result() if camp_t else None
        if copy_cpr is None or camp_cpr is None:
            c["B3_acceptable_cpa"] = INSUFF
        else:
            c["B3_acceptable_cpa"] = PASS if copy_cpr <= target and camp_cpr <= target else FAIL
        enough = ct.spend >= W["min_spend_multiple_of_target"] * target and ct.results >= W["min_conversions"]
        c["B5_sufficient_duplicate_spend"] = PASS if enough else FAIL
        ok6 = copy_cpr is not None and copy_cpr <= target
        if value_based and t_roas:
            ok6 = ok6 and (ct.roas() or 0) >= t_roas
        c["B6_individual_creative_profitability"] = PASS if ok6 else FAIL
        days = sorted(copy_ad.get("daily", []), key=lambda d: d["date"])
        if len(days) < 6:
            c["B7_stable_conversion_volume"] = INSUFF
        else:
            prev, rec = days[-6:-3], days[-3:]
            pr, rr = sum(d["results"] for d in prev), sum(d["results"] for d in rec)
            drop = m.get("max_volume_drop_pct", 30)
            c["B7_stable_conversion_volume"] = (INSUFF if pr == 0 else
                                                PASS if (pr - rr) / pr * 100 < drop else FAIL)
    # 8 account-level protection
    try:
        at = aggregate(account_daily or [], objective) if account_daily else None
        ot = aggregate(original_ad.get("daily", [])[-7:], objective)
    except DataQualityError:
        at = None
    if at is None or at.results == 0:
        c["B8_account_level_protection"] = INSUFF
    else:
        share = ot.results / at.results * 100
        acc_cpr = at.cost_per_result()
        ok8 = acc_cpr is not None and acc_cpr <= target and share <= m.get("max_original_share_of_account_results_pct", 40)
        if value_based and t_roas:
            ok8 = ok8 and (at.roas() or 0) >= t_roas
        c["B8_account_level_protection"] = PASS if ok8 else FAIL
    # 9 data reliability
    dq = all(a.get("data_quality", "ok") == "ok" for a in (original_ad, copy_ad))
    c["B9_data_reliability"] = (INSUFF if tracking_healthy is None else
                                PASS if tracking_healthy and dq else FAIL)
    return {"stage": "B", "conditions": c, "result": overall(c)}
