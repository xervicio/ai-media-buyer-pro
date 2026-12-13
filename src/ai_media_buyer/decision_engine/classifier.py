"""Creative/ad classification.

Inputs are normalized ad snapshots (see adapters/normalize.py). Untrusted
text fields (names, captions) are never read here.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from ai_media_buyer.analytics import eligibility as elig
from ai_media_buyer.analytics.metrics import DataQualityError, aggregate, safe_div
from ai_media_buyer.constants import Classification as C
from ai_media_buyer.util import get_tz

DELIVERY_PROBLEM_STATUSES = {"DISAPPROVED", "WITH_ISSUES", "REJECTED", "PENDING_BILLING_INFO",
                             "AD_STATUS_REJECT", "AD_STATUS_DISABLE_BY_SYSTEM", "NOT_DELIVERING"}


@dataclass
class Verdict:
    ad_id: str
    classification: C
    reasons: list = field(default_factory=list)
    metrics: dict = field(default_factory=dict)
    eligibility: dict = field(default_factory=dict)
    flags: list = field(default_factory=list)
    pause_allowed: bool = False
    promote_allowed: bool = False

    def as_dict(self):
        return {
            "ad_id": self.ad_id, "classification": self.classification.value, "reasons": self.reasons,
            "metrics": self.metrics, "eligibility": self.eligibility, "flags": self.flags,
            "pause_allowed": self.pause_allowed, "promote_allowed": self.promote_allowed,
        }


def _profitable_day(day: dict, target_cpr: float, target_roas: float | None, value_based: bool) -> bool:
    if day["results"] <= 0:
        return False
    if safe_div(day["spend"], day["results"]) > target_cpr:
        return False
    if value_based and target_roas:
        r = safe_div(day["revenue"], day["spend"])
        if r is None or r < target_roas:
            return False
    return True


MANAGED_LOSER_ROLES = {"ABO_TESTING", "CBO_SCALING"}


def classify(ad: dict, account_cfg: dict, rules: dict, now: datetime,
             protected_ids: set | None = None, stored_state: dict | None = None) -> Verdict:
    """v2 wrapper: performance analysis always runs (a recorded migration
    state no longer short-circuits it), then safety overlays are applied:
    pending/complete migration originals are never paused by the loser path,
    only managed campaigns can yield pausable losers, only registered
    ABO_TESTING campaigns can yield promotable winners, and unhealthy
    tracking never produces a loser."""
    stored_state = dict(stored_state or {})
    mig = stored_state.pop("migration_state", None)
    v = _classify(ad, account_cfg, rules, now, protected_ids, stored_state)
    if v.classification == C.PROTECTED:
        return v
    role = ad.get("managed_role", "__unset__")
    if role != "__unset__":
        if role not in MANAGED_LOSER_ROLES and v.pause_allowed:
            v.pause_allowed = False
            v.reasons.append(f"campaign role {role or 'UNMANAGED'} is protected: no automatic pause")
        if role != "ABO_TESTING" and v.promote_allowed:
            v.promote_allowed = False
            v.reasons.append(f"winners are only promoted from registered ABO_TESTING campaigns (role {role or 'UNMANAGED'})")
    if ad.get("tracking_healthy") is False and v.classification in (C.CONFIRMED_LOSER, C.POTENTIAL_LOSER):
        v.pause_allowed = False
        v.classification = C.MANUAL_REVIEW_REQUIRED
        v.reasons.append("tracking unhealthy: missing conversions cannot confirm a loser")
    if mig in ("MIGRATION_PENDING", "MIGRATION_COMPLETE"):
        v.flags.append(f"performance_classification={v.classification.value}")
        v.reasons.append(f"migration state recorded as {mig}; original follows migration rules, never the loser path")
        v.classification = C(mig)
        v.pause_allowed = False
        v.promote_allowed = False
    return v


def _classify(ad: dict, account_cfg: dict, rules: dict, now: datetime,
              protected_ids: set | None = None, stored_state: dict | None = None) -> Verdict:
    ad_id = str(ad["ad_id"])
    objective = account_cfg["objective"]
    target_cpr = float(account_cfg["targets"]["target_cost_per_result"])
    target_roas = account_cfg["targets"].get("target_roas")
    value_based = objective == "purchase"
    tz = get_tz(account_cfg.get("timezone"))
    protected_ids = protected_ids or set()
    v = Verdict(ad_id, C.MANUAL_REVIEW_REQUIRED)

    ids = {ad_id, str(ad.get("ad_set_id", "")), str(ad.get("campaign_id", ""))}
    if ids & protected_ids or ad.get("protected"):
        v.classification, v.reasons = C.PROTECTED, ["entity or parent is in the protected list"]
        return v

    stored_state = stored_state or {}

    status = str(ad.get("effective_status") or ad.get("status") or "").upper()
    if status in DELIVERY_PROBLEM_STATUSES:
        v.classification, v.reasons = C.DELIVERY_ISSUE, [f"delivery status {status}"]
        return v

    e = elig.compute(ad.get("timestamps", {}), now, rules["observation_hours"])
    v.eligibility = e.as_dict()
    if not e.verified:
        v.classification, v.reasons = C.DATE_UNVERIFIED, e.reasons
        return v

    if ad.get("data_quality") == "invalid":
        v.classification, v.reasons = C.INSUFFICIENT_DATA, ["metrics flagged invalid/unavailable by adapter"]
        return v
    try:
        rows = elig.rows_since(ad.get("daily", []), e.evaluation_start, tz)
        t = aggregate(rows, objective)
    except DataQualityError as ex:
        v.classification, v.reasons = C.INSUFFICIENT_DATA, [f"data quality: {ex}"]
        return v
    v.metrics = t.as_dict()

    if t.impressions == 0 and t.spend == 0:
        v.classification = C.NEW
        v.reasons = ["no delivery since evaluation start"]
        return v

    W, L = rules["winner"], rules["loser"]
    spend_mult = t.spend / target_cpr
    cpr = t.cost_per_result()
    r = t.roas()

    # --- immature: never a confirmed loser, never promoted -----------------
    if not e.eligible:
        if t.results == 0 and spend_mult >= L["zero_conversion_potential_multiple"]:
            v.classification = C.POTENTIAL_LOSER
            v.reasons = [f"zero results at {spend_mult:.2f}x target spend, inside observation window"]
            if spend_mult >= L["zero_conversion_confirmed_multiple"]:
                v.flags.append("EMERGENCY_REVIEW: zero results at >=3x target before maturity")
        else:
            v.classification = C.LEARNING_PROTECTED
            v.reasons = [f"observation window not complete ({e.hours_remaining}h remaining)"]
        return v

    # --- mature ---------------------------------------------------------------
    if t.results == 0:
        if spend_mult >= L["zero_conversion_confirmed_multiple"]:
            v.classification, v.pause_allowed = C.CONFIRMED_LOSER, True
            v.reasons = [f"zero results after {spend_mult:.2f}x target cost"]
        elif spend_mult >= L["zero_conversion_potential_multiple"]:
            v.classification = C.POTENTIAL_LOSER
            v.reasons = [f"zero results after {spend_mult:.2f}x target cost"]
        elif spend_mult >= L["zero_conversion_watch_multiple"]:
            v.classification = C.TESTING
            v.reasons = [f"zero results at {spend_mult:.2f}x target cost (watch)"]
        else:
            v.classification = C.INSUFFICIENT_DATA
            v.reasons = ["spend below 1x target cost"]
        return v

    over = (cpr - target_cpr) / target_cpr * 100 if cpr is not None else None
    roas_bad = value_based and target_roas and r is not None and r < float(target_roas)

    if over is not None and over >= L["cpa_over_target_pct"] and (roas_bad or not (value_based and target_roas)):
        # persistence: the majority of the last 3 completed days with spend must
        # also be unprofitable; one isolated bad day never confirms a loser.
        recent = [d for d in t.daily if d["spend"] > 0][-3:]
        bad_days = sum(1 for d in recent if not _profitable_day(
            d, target_cpr, float(target_roas) if target_roas else None, value_based))
        persistent = len(recent) == 3 and bad_days >= 2
        if spend_mult >= L["min_spend_multiple_for_cpa_loser"] and persistent:
            v.classification, v.pause_allowed = C.CONFIRMED_LOSER, True
        else:
            v.classification = C.POTENTIAL_LOSER
        v.reasons = [f"cost per result {cpr} is {over:.1f}% over target {target_cpr}"
                     + ("" if persistent else "; underperformance not yet persistent across completed days")]
        return v

    # fatigue applies to things that were winners before
    prev = stored_state.get("classification")
    if prev in (C.VALIDATED_WINNER.value, C.SCALING_WINNER.value, C.FATIGUED.value):
        fat = _fatigue(t.daily, rules["fatigue"], value_based)
        if fat:
            # Fatigue is diagnostic: investigate tracking/landing page/offer/CPM first.
            v.classification, v.reasons = C.FATIGUED, fat + ["investigate before replacing; never auto-paused"]
            return v

    winner_checks = {
        "min_conversions": t.results >= W["min_conversions"],
        "min_spend": spend_mult >= W["min_spend_multiple_of_target"],
        "days_with_results": t.days_with_results >= W["min_days_with_conversions"],
        "cost_on_target": cpr is not None and cpr <= target_cpr,
        "roas_on_target": not roas_bad,
    }
    last_days = [d for d in t.daily if d["spend"] > 0][-W["validation_days"]:]
    validation_ok = len(last_days) == W["validation_days"] and all(
        _profitable_day(d, target_cpr, float(target_roas) if target_roas else None, value_based) for d in last_days)
    winner_checks["last_days_profitable"] = validation_ok

    deteriorating = _fatigue(t.daily, rules["fatigue"], value_based)
    winner_checks["not_deteriorating"] = not deteriorating
    if all(winner_checks.values()):
        v.promote_allowed = True
        if t.results >= W["preferred_conversions"]:
            v.classification = C.SCALING_WINNER
        else:
            v.classification = C.VALIDATED_WINNER
        v.reasons = ["all winner checks passed"]
        return v
    if winner_checks["cost_on_target"] and winner_checks["roas_on_target"]:
        v.classification = C.POTENTIAL_WINNER
        if deteriorating:
            v.flags.extend(deteriorating)
        v.reasons = ["on target but not validated: " + ", ".join(k for k, ok in winner_checks.items() if not ok)]
        return v
    v.classification = C.TESTING
    v.reasons = ["within tolerance; continue testing"]
    return v


def _fatigue(daily: list, cfg: dict, value_based: bool) -> list:
    n = cfg["recent_days"]
    if len(daily) < n * 2:
        return []
    recent, base = daily[-n:], daily[:-n]
    rs, rr = sum(d["spend"] for d in recent), sum(d["results"] for d in recent)
    bs, br = sum(d["spend"] for d in base), sum(d["results"] for d in base)
    if br == 0 or rr < cfg["min_recent_conversions"]:
        return []
    out = []
    base_cpa, rec_cpa = safe_div(bs, br), safe_div(rs, rr)
    if rec_cpa and base_cpa and (rec_cpa - base_cpa) / base_cpa * 100 >= cfg["cpa_increase_pct"]:
        out.append(f"recent CPA {rec_cpa} up >= {cfg['cpa_increase_pct']}% vs baseline {base_cpa}")
    if value_based:
        b_roas = safe_div(sum(d["revenue"] for d in base), bs)
        r_roas = safe_div(sum(d["revenue"] for d in recent), rs)
        if b_roas and r_roas is not None and (b_roas - r_roas) / b_roas * 100 >= cfg["roas_decrease_pct"]:
            out.append(f"recent ROAS {r_roas} down >= {cfg['roas_decrease_pct']}% vs baseline {b_roas}")
    return out
