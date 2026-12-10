"""Automatic CBO destination selection (replaces the v1 manual
destination_ad_set_id).

Given the winning ad's source group and the ad sets / ad groups of the
managed CBO scaling campaign, pick the compatible group with capacity:
  hard requirements: same optimization event, same pixel/dataset, same
    market (countries), compatible product, healthy delivery (active, not
    rejected), no retargeting-only audience for a prospecting winner;
  capacity: active ads < max per group;
  preference: same bid strategy, same placements, overlapping audience,
    better cost per result, fewer ads.
If none qualifies but a compatible configuration exists, the result is
`create_group` (a new group INSIDE the existing CBO campaign, only when
authorized). It never proposes a new CBO campaign because a group is full.
"""
from __future__ import annotations

UNHEALTHY = {"DISAPPROVED", "WITH_ISSUES", "REJECTED", "DELETED", "ARCHIVED", "ADGROUP_STATUS_DELETE",
             "CAMPAIGN_PAUSED", "ADSET_PAUSED_BY_SYSTEM"}


def _same(a, b):
    return a in (None, "", []) or b in (None, "", []) or a == b


def evaluate(source: dict, groups: list[dict], max_ads: int = 6, target_cpr: float | None = None) -> dict:
    """source/groups use the discovery `groups` shape (group_id, optimization_event,
    pixel_id, bid_strategy, placements, countries, audience_ids, product,
    retargeting_audience, status, active_ads, spend_7d, results_7d)."""
    rejected, ok = [], []
    for g in groups:
        why = []
        if not _same(source.get("optimization_event"), g.get("optimization_event")):
            why.append("different optimization event")
        if not _same(source.get("pixel_id"), g.get("pixel_id")):
            why.append("different pixel/dataset")
        if source.get("countries") and g.get("countries") and set(source["countries"]) != set(g["countries"]):
            why.append("different market")
        if not _same(source.get("product"), g.get("product")):
            why.append("different product")
        if g.get("retargeting_audience") and not source.get("retargeting_audience"):
            why.append("retargeting audience; winner was proven on prospecting")
        if str(g.get("status") or "").upper() in UNHEALTHY:
            why.append(f"delivery unhealthy ({g.get('status')})")
        if g.get("active_ads") is None:
            why.append("ad count unknown")
        elif g["active_ads"] >= max_ads:
            why.append(f"full ({g['active_ads']}/{max_ads} ads)")
        if why:
            rejected.append({"group_id": g.get("group_id"), "reasons": why})
            continue
        score = 0.0
        score += 2 if source.get("bid_strategy") == g.get("bid_strategy") else 0
        score += 1 if source.get("placements") == g.get("placements") else 0
        score += 1 if set(source.get("audience_ids") or []) & set(g.get("audience_ids") or []) else 0
        cpr = (g["spend_7d"] / g["results_7d"]) if g.get("spend_7d") and g.get("results_7d") else None
        if cpr is not None and target_cpr:
            score += max(0.0, min(2.0, 2 * (target_cpr - cpr) / target_cpr + 1))
        score -= 0.1 * (g.get("active_ads") or 0)
        ok.append({"group_id": g["group_id"], "score": round(score, 3), "active_ads": g.get("active_ads"),
                   "cost_per_result_7d": cpr})
    ok.sort(key=lambda x: -x["score"])
    if ok:
        return {"decision": "use_existing", "group_id": ok[0]["group_id"], "ranked": ok, "rejected": rejected}
    full_only = [r for r in rejected if all(x.startswith("full") for x in r["reasons"])]
    if full_only:
        return {"decision": "create_group", "template_group_id": full_only[0]["group_id"], "ranked": [],
                "rejected": rejected,
                "reason": "compatible groups exist but are full; a new group inside the same CBO campaign is needed"}
    if not groups:
        return {"decision": "create_group", "template_group_id": None, "ranked": [], "rejected": [],
                "reason": "the CBO campaign has no groups yet"}
    return {"decision": "none", "ranked": [], "rejected": rejected,
            "reason": "no group in the CBO campaign matches the winner's event, pixel, market and product"}
