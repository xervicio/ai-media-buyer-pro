"""Deterministic campaign discovery and classification.

Input: normalized campaign records built from connector reads (Meta
`ads_get_ad_entities`, TikTok `campaign_get`/`adgroup_get` and the Smart+
get tools). Tolerant of raw field names from either platform.

Roles: ABO_TESTING, CBO_SCALING, ABO_LEGACY_SCALING, RETARGETING,
ADVANTAGE_PLUS, SMART_PLUS, UNMANAGED, UNKNOWN.

Real settings (budget level, automation type, objective, status, audience
type, age, spend/performance) decide the role; names only add or subtract
a small amount of evidence and can never decide on their own. Discovery
never enrolls a campaign in managed automation: `confirm` does, either for
a unique high-confidence candidate or for the user's numbered choice.
"""
from __future__ import annotations

import json
import re
from datetime import datetime

from ai_media_buyer.storage.db import log_event, now_iso, tx
from ai_media_buyer.util import canonical_json, parse_ts, sha256_hex

ROLES = ("ABO_TESTING", "CBO_SCALING", "ABO_LEGACY_SCALING", "RETARGETING", "ADVANTAGE_PLUS", "SMART_PLUS",
         "UNMANAGED", "UNKNOWN")
MANAGEABLE = ("ABO_TESTING", "CBO_SCALING")

OBJECTIVE_MAP = {
    "OUTCOME_SALES": "purchase", "CONVERSIONS": "purchase", "WEB_CONVERSIONS": "purchase", "PRODUCT_SALES": "purchase",
    "SALES": "purchase", "PRODUCT_CATALOG_SALES": "purchase",
    "OUTCOME_LEADS": "lead", "LEAD_GENERATION": "lead",
    "MESSAGES": "messaging", "OUTCOME_ENGAGEMENT": "messaging", "ENGAGEMENT": "messaging",
    "OUTCOME_TRAFFIC": "traffic", "TRAFFIC": "traffic", "LINK_CLICKS": "traffic",
    "OUTCOME_APP_PROMOTION": "app_install", "APP_PROMOTION": "app_install", "APP_INSTALLS": "app_install",
    "OUTCOME_AWARENESS": "awareness", "REACH": "awareness", "BRAND_AWARENESS": "awareness", "VIDEO_VIEWS": "awareness",
}
_TEST_HINT = re.compile(r"(?i)\b(test|testing|abo[ _-]?test|creative[ _-]?test|ct)\b")
_SCALE_HINT = re.compile(r"(?i)(scal|cbo|evergreen|winners?|legacy|always[ _-]?on)")
_RT_HINT = re.compile(r"(?i)\b(rt|retarget|remarket|warm|atc|vc|visitors?)\b")
_DEAD = {"DELETED", "ARCHIVED", "CAMPAIGN_STATUS_DELETE", "CAMPAIGN_STATUS_ARCHIVED"}
_ACTIVE = {"ACTIVE", "ENABLE", "CAMPAIGN_STATUS_ENABLE"}


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def normalize(raw: dict, platform: str) -> dict:
    """Tolerant mapping of one raw campaign (with nested ad sets / ad groups)."""
    c = dict(raw)
    cid = str(c.get("campaign_id") or c.get("id") or "")
    status = str(c.get("effective_status") or c.get("operation_status") or c.get("status") or "").upper()
    if platform == "tiktok":
        cbo = bool(c.get("budget_optimize_on")) or str(c.get("budget_optimize_switch", "")).upper() == "ON"
        smart = (str(c.get("campaign_automation_type", "")).upper() in ("UPGRADED_SMART_PLUS", "SMART_PLUS")
                 or bool(c.get("is_smart_plus")) or bool(c.get("is_smart_performance_campaign")))
        adv = False
    else:
        cbo = bool(_f(c.get("daily_budget")) or _f(c.get("lifetime_budget")) or c.get("is_campaign_budget_optimization"))
        smart = False
        adv = (str(c.get("smart_promotion_type", "")).upper() in ("AUTOMATED_SHOPPING_ADS", "SMART_APP_PROMOTION")
               or str((c.get("advantage_state_info") or {}).get("advantage_state", "")).upper().startswith("ADVANTAGE_PLUS"))
    groups = []
    for g in c.get("ad_sets") or c.get("adsets") or c.get("ad_groups") or c.get("adgroups") or []:
        tgt = g.get("targeting") or {}
        aud_types = set(map(str, g.get("custom_audience_types") or tgt.get("custom_audience_types") or []))
        groups.append({
            "group_id": str(g.get("ad_set_id") or g.get("adgroup_id") or g.get("id") or ""),
            "name": g.get("name") or g.get("adgroup_name"),
            "status": str(g.get("effective_status") or g.get("operation_status") or g.get("status") or "").upper(),
            "daily_budget": _f(g.get("daily_budget") if platform == "meta" else
                               (g.get("budget") if str(g.get("budget_mode", "")).endswith("DAY") else g.get("daily_budget"))),
            "optimization_event": g.get("optimization_event") or (g.get("promoted_object") or {}).get("custom_event_type")
                                  or g.get("optimization_goal"),
            "pixel_id": str(g.get("pixel_id") or (g.get("promoted_object") or {}).get("pixel_id") or "") or None,
            "bid_strategy": g.get("bid_strategy") or g.get("bid_type"),
            "placements": sorted(map(str, g.get("placements") or tgt.get("publisher_platforms") or [])) or ["AUTOMATIC"],
            "countries": sorted(map(str, g.get("countries") or (tgt.get("geo_locations") or {}).get("countries")
                                    or g.get("location_ids") or [])),
            "audience_ids": sorted(map(str, g.get("audience_ids") or [a.get("id") for a in tgt.get("custom_audiences", [])
                                                                       if isinstance(a, dict)] or [])),
            "retargeting_audience": bool(aud_types & {"WEBSITE", "ENGAGEMENT", "CUSTOMER_LIST", "VIDEO", "APP"})
                                    or bool(g.get("retargeting")),
            "active_ads": g.get("active_ads"),
            "destination_url": g.get("destination_url"),
            "product": g.get("product"),
            "created_time": g.get("created_time") or g.get("create_time"),
            "spend_7d": _f(g.get("spend_7d")), "results_7d": _f(g.get("results_7d")), "revenue_7d": _f(g.get("revenue_7d")),
        })
    return {
        "campaign_id": cid, "name": c.get("name") or c.get("campaign_name") or "", "platform": platform,
        "objective_raw": str(c.get("objective") or c.get("objective_type") or "").upper(),
        "objective": OBJECTIVE_MAP.get(str(c.get("objective") or c.get("objective_type") or "").upper()),
        "status": status, "budget_level": "campaign" if cbo else "group", "smart_plus": smart, "advantage_plus": adv,
        "daily_budget": _f(c.get("daily_budget") if platform == "meta" else
                           (c.get("budget") if str(c.get("budget_mode", "")).endswith("DAY") else c.get("daily_budget"))),
        "lifetime_budget": _f(c.get("lifetime_budget")),
        "bid_strategy": c.get("bid_strategy"),
        "created_time": c.get("created_time") or c.get("create_time"),
        "spend_7d": _f(c.get("spend_7d")), "results_7d": _f(c.get("results_7d")), "revenue_7d": _f(c.get("revenue_7d")),
        "groups": groups,
    }


def fingerprint(c: dict) -> str:
    keys = ("objective_raw", "budget_level", "smart_plus", "advantage_plus", "bid_strategy")
    return sha256_hex(canonical_json({k: c.get(k) for k in keys}))[:16]


def _age_days(c, now):
    t = parse_ts(c.get("created_time"))
    return (now - t).total_seconds() / 86400 if t else None


def classify(c: dict, account_cfg: dict, now: datetime) -> dict:
    """Returns {role, confidence, score, evidence}."""
    ev, name = [], c.get("name") or ""
    target = float(account_cfg["targets"]["target_cost_per_result"])
    if c["status"] in _DEAD:
        return {"role": "UNMANAGED", "confidence": "high", "score": 0, "evidence": [f"status {c['status']} (historical)"]}
    if c["objective"] and c["objective"] != account_cfg["objective"]:
        return {"role": "UNMANAGED", "confidence": "high", "score": 0,
                "evidence": [f"objective {c['objective_raw']} does not match the managed objective {account_cfg['objective']}"]}
    if c["smart_plus"]:
        return {"role": "SMART_PLUS", "confidence": "high", "score": 0, "evidence": ["TikTok Smart+ automation type"]}
    if c["advantage_plus"]:
        return {"role": "ADVANTAGE_PLUS", "confidence": "high", "score": 0, "evidence": ["Meta Advantage+ campaign"]}
    groups = c["groups"]
    rt = groups and all(g["retargeting_audience"] for g in groups)
    if rt:
        ev.append("every ad set/ad group targets a retargeting custom audience")
        if _RT_HINT.search(name):
            ev.append("name suggests retargeting (supporting only)")
        return {"role": "RETARGETING", "confidence": "high", "score": 0, "evidence": ev}
    age = _age_days(c, now)
    spend, results = c.get("spend_7d"), c.get("results_7d")
    cpr = spend / results if spend and results else None
    profitable = cpr is not None and cpr <= target
    if c["budget_level"] == "campaign":
        score = 2
        ev.append("budget is set at campaign level (CBO / campaign budget optimization)")
        if c["status"] in _ACTIVE:
            score += 1
            ev.append("campaign is active")
        if len(groups) >= 1 and any((g.get("active_ads") or 0) > 0 for g in groups):
            score += 1
            ev.append("has delivering ad sets with ads")
        if profitable:
            score += 1
            ev.append(f"7-day cost per result {cpr:.2f} within target {target}")
        if _SCALE_HINT.search(name):
            score += 1
            ev.append("name suggests scaling (supporting only)")
        if _TEST_HINT.search(name):
            score -= 1
            ev.append("name suggests testing, unusual for CBO (supporting only)")
        return {"role": "CBO_SCALING", "confidence": "high" if score >= 4 else "medium" if score >= 3 else "low",
                "score": score, "evidence": ev}
    # ABO: testing vs legacy scaling
    t_score, l_score = 0, 0
    budgets = [g["daily_budget"] for g in groups if g["daily_budget"]]
    recent_groups = [g for g in groups if (a := _age_days(g, now)) is not None and a <= 45]
    if len(groups) >= 2 and budgets and max(budgets) <= 1.5 * min(budgets):
        t_score += 1
        ev.append("several ad sets with similar budgets (test structure)")
    if recent_groups:
        t_score += 1
        ev.append(f"{len(recent_groups)} ad set(s) created in the last 45 days")
    small = [g for g in groups if g.get("active_ads") is not None and g["active_ads"] <= 3]
    if groups and len(small) == len(groups):
        t_score += 1
        ev.append("few ads per ad set (one creative per test cell)")
    if _TEST_HINT.search(name):
        t_score += 1
        ev.append("name suggests testing (supporting only)")
    if age is not None and age >= 60 and profitable and not recent_groups:
        l_score += 2
        ev.append(f"running {int(age)} days with profitable results and no new test cells")
    if spend and budgets and spend >= 7 * 0.7 * sum(budgets) and profitable:
        l_score += 1
        ev.append("spending most of its budget profitably")
    if _SCALE_HINT.search(name):
        l_score += 1
        ev.append("name suggests scaling/legacy (supporting only)")
    if t_score >= 2 and t_score > l_score:
        return {"role": "ABO_TESTING", "confidence": "high" if t_score >= 3 and l_score == 0 else "medium",
                "score": t_score, "evidence": ev}
    if l_score >= 2 and l_score > t_score:
        return {"role": "ABO_LEGACY_SCALING", "confidence": "high" if l_score >= 3 else "medium",
                "score": l_score, "evidence": ev}
    return {"role": "UNKNOWN", "confidence": "low", "score": max(t_score, l_score),
            "evidence": ev + ["ABO campaign without a clear testing or scaling pattern"]}


def discover(conn, account_key: str, account_cfg: dict, raw_campaigns: list, now: datetime, platform: str) -> dict:
    """Classify, persist and diff against the previous discovery. Never
    enrolls anything; material changes to a managed campaign un-enroll it
    until re-confirmed."""
    cams = [normalize(r, platform) for r in raw_campaigns]
    cams = [c for c in cams if c["campaign_id"]]
    seen, new, changed, unenrolled = set(), [], [], []
    ts = now_iso()
    with tx(conn):
        prev = {r["campaign_id"]: dict(r) for r in conn.execute(
            "SELECT * FROM campaign_registry WHERE account_key=?", (account_key,))}
        for c in cams:
            cl = classify(c, account_cfg, now)
            fp = fingerprint(c)
            seen.add(c["campaign_id"])
            p = prev.get(c["campaign_id"])
            evidence = json.dumps({"evidence": cl["evidence"], "summary": _summary(c)})
            if not p:
                new.append(c["campaign_id"])
                conn.execute(
                    "INSERT INTO campaign_registry(account_key,campaign_id,name,role,proposed_role,confidence,managed,"
                    "budget_type,objective,status,evidence_json,fingerprint,discovered_at,updated_at) "
                    "VALUES (?,?,?,?,?,?,0,?,?,?,?,?,?,?)",
                    (account_key, c["campaign_id"], c["name"][:200], cl["role"], cl["role"], cl["confidence"],
                     "CBO" if c["budget_level"] == "campaign" else "ABO", c["objective_raw"], c["status"], evidence, fp, ts, ts))
                continue
            role = p["role"] if p["managed"] else cl["role"]
            managed = p["managed"]
            if p["fingerprint"] and p["fingerprint"] != fp:
                changed.append(c["campaign_id"])
                if managed:
                    managed = 0
                    unenrolled.append(c["campaign_id"])
                    log_event(conn, "campaign_unenrolled", f"{c['campaign_id']} materially changed; re-confirm", account_key,
                              "warning")
            conn.execute(
                "UPDATE campaign_registry SET name=?, role=?, proposed_role=?, confidence=?, managed=?, budget_type=?, "
                "objective=?, status=?, evidence_json=?, fingerprint=?, updated_at=?, removed_at=NULL "
                "WHERE account_key=? AND campaign_id=?",
                (c["name"][:200], role, cl["role"], cl["confidence"], managed,
                 "CBO" if c["budget_level"] == "campaign" else "ABO", c["objective_raw"], c["status"], evidence, fp, ts,
                 account_key, c["campaign_id"]))
        removed = [cid for cid in prev if cid not in seen and not prev[cid]["removed_at"]
                   and prev[cid]["confirmed_by"] != "account-config"]
        for cid in removed:
            conn.execute("UPDATE campaign_registry SET removed_at=?, managed=0 WHERE account_key=? AND campaign_id=?",
                         (ts, account_key, cid))
        log_event(conn, "campaigns_discovered",
                  f"{len(cams)} campaigns, {len(new)} new, {len(changed)} changed, {len(removed)} gone", account_key)
    return {"campaigns": len(cams), "new": new, "changed": changed, "unenrolled": unenrolled, "removed": removed,
            "proposal": proposal(conn, account_key), "normalized": {c["campaign_id"]: c for c in cams}}


def _summary(c):
    return {"objective": c["objective_raw"], "status": c["status"], "budget_level": c["budget_level"],
            "daily_budget": c["daily_budget"], "groups": len(c["groups"]), "spend_7d": c.get("spend_7d"),
            "results_7d": c.get("results_7d")}


def proposal(conn, account_key: str) -> dict:
    """Per manageable role: auto-pick a unique high-confidence candidate,
    otherwise return a numbered list for the user."""
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM campaign_registry WHERE account_key=? AND removed_at IS NULL", (account_key,))]
    out = {}
    order = {"high": 0, "user_configured": 0, "medium": 1, "low": 2}
    for role in MANAGEABLE:
        managed = [r for r in rows if r["managed"] and r["role"] == role]
        cands = sorted([r for r in rows if r["proposed_role"] == role and not r["managed"]],
                       key=lambda r: (order.get(r["confidence"], 3),
                                      -(json.loads(r["evidence_json"] or "{}").get("summary", {}).get("spend_7d") or 0)))
        high = [r for r in cands if r["confidence"] == "high"]
        if managed:
            decision = "already_confirmed"
        elif len(high) == 1 and len(cands) == 1:
            decision = "auto"
        elif cands:
            decision = "ask_user"
        else:
            decision = "none_found"
        out[role] = {"decision": decision,
                     "confirmed": [{"campaign_id": r["campaign_id"], "name": r["name"]} for r in managed],
                     "choices": [{"number": i, "campaign_id": r["campaign_id"], "name": r["name"],
                                  "confidence": r["confidence"],
                                  "summary": json.loads(r["evidence_json"] or "{}").get("summary"),
                                  "evidence": json.loads(r["evidence_json"] or "{}").get("evidence")}
                                 for i, r in enumerate(cands, 1)]}
    out["protected"] = [{"campaign_id": r["campaign_id"], "name": r["name"], "role": r["role"]}
                        for r in rows if not r["managed"] and r["proposed_role"] not in MANAGEABLE]
    return out


def confirm(conn, account_key: str, selections: dict | None = None, confirmed_by: str = "user") -> dict:
    """Enroll campaigns. selections: {role: number_or_campaign_id}. Roles with
    a unique high-confidence candidate are enrolled when not given; roles that
    need a choice and were not given are left un-enrolled."""
    selections = selections or {}
    prop = proposal(conn, account_key)
    enrolled, pending = [], []
    with tx(conn):
        for role in MANAGEABLE:
            p = prop[role]
            pick = selections.get(role)
            chosen = None
            if pick is not None:
                for ch in p["choices"]:
                    if str(pick) in (str(ch["number"]), ch["campaign_id"]):
                        chosen = ch
                if not chosen:
                    raise ValueError(f"{role}: selection {pick!r} is not one of the listed campaigns")
            elif p["decision"] == "auto":
                chosen = p["choices"][0]
            elif p["decision"] == "ask_user":
                pending.append(role)
            if chosen:
                conn.execute("UPDATE campaign_registry SET role=?, managed=1, confirmed_by=?, updated_at=? "
                             "WHERE account_key=? AND campaign_id=?",
                             (role, confirmed_by, now_iso(), account_key, chosen["campaign_id"]))
                enrolled.append({"role": role, **{k: chosen[k] for k in ("campaign_id", "name")}})
        log_event(conn, "campaigns_confirmed", json.dumps(enrolled), account_key)
    return {"enrolled": enrolled, "needs_user_choice": pending}


def managed_role(conn, account_key: str, campaign_id) -> str | None:
    """The managed role of a campaign, or None if it is unknown, unmanaged,
    removed or protected. Unknown campaigns are protected by default."""
    if campaign_id in (None, ""):
        return None
    row = conn.execute("SELECT role, managed, removed_at FROM campaign_registry WHERE account_key=? AND campaign_id=?",
                       (account_key, str(campaign_id))).fetchone()
    if not row or not row["managed"] or row["removed_at"]:
        return None
    return row["role"]


def register_created(conn, account_key: str, campaign_id: str, role: str, name: str = "") -> None:
    """A campaign this plugin created (verified) is enrolled with its role so
    later runs reuse it instead of creating another."""
    if role not in MANAGEABLE:
        raise ValueError("only ABO_TESTING / CBO_SCALING campaigns are created by the plugin")
    ts = now_iso()
    conn.execute(
        "INSERT INTO campaign_registry(account_key,campaign_id,name,role,proposed_role,confidence,managed,confirmed_by,"
        "budget_type,evidence_json,discovered_at,updated_at) VALUES (?,?,?,?,?,?,1,?,?,?,?,?) "
        "ON CONFLICT(account_key,campaign_id) DO UPDATE SET role=excluded.role, managed=1, confirmed_by=excluded.confirmed_by",
        (account_key, str(campaign_id), name[:200], role, role, "created_by_plugin", "plugin-created",
         "CBO" if role == "CBO_SCALING" else "ABO", json.dumps({"evidence": ["created by AI Media Buyer Pro"]}), ts, ts))


def render_choices(prop: dict) -> str:
    lines = []
    for role in MANAGEABLE:
        p = prop[role]
        if p["decision"] == "already_confirmed":
            lines.append(f"{role}: {', '.join(c['name'] for c in p['confirmed'])} (confirmed)")
        elif p["decision"] == "none_found":
            lines.append(f"{role}: none found")
        else:
            lines.append(f"{role}: {'proposed' if p['decision'] == 'auto' else 'please choose'}")
            for ch in p["choices"]:
                s = ch.get("summary") or {}
                lines.append(f"  {ch['number']}. {ch['name']}  ({ch['confidence']} confidence; status {s.get('status')}; "
                             f"7d spend {s.get('spend_7d')}; 7d results {s.get('results_7d')})")
    if prop.get("protected"):
        lines.append("Protected (never modified): " + "; ".join(f"{p['name']} [{p['role']}]" for p in prop["protected"]))
    return "\n".join(lines)
