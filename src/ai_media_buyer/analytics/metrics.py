"""Deterministic performance math.

Every ratio handles a zero denominator explicitly and returns None (meaning
"undefined", never 0 or infinity). Blended metrics are always computed from
summed numerators and denominators (spend-weighted), never by averaging
per-day ratios.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from ai_media_buyer.constants import OBJECTIVE_RESULTS


def safe_div(num, den, scale: float = 1.0):
    if num is None or den is None:
        return None
    if den == 0:
        return None
    return round(num / den * scale, 6)


def cpa(spend, conversions):
    return safe_div(spend, conversions)


def roas(revenue, spend):
    return safe_div(revenue, spend)


def ctr(clicks, impressions):
    return safe_div(clicks, impressions, 100.0)


def cpc(spend, clicks):
    return safe_div(spend, clicks)


def cpm(spend, impressions):
    return safe_div(spend, impressions, 1000.0)


class DataQualityError(ValueError):
    pass


NUMERIC_FIELDS = ("spend", "impressions", "clicks", "results", "revenue")


def validate_daily_row(row: dict) -> list[str]:
    errs = []
    if not isinstance(row.get("date"), str) or len(row["date"]) != 10:
        errs.append("missing/invalid date")
    for f in NUMERIC_FIELDS:
        v = row.get(f, 0)
        if v is None:
            continue
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or v in (float("inf"), float("-inf")):
            errs.append(f"{f} not a finite number")
        elif v < 0:
            errs.append(f"{f} negative")
    if isinstance(row.get("clicks"), (int, float)) and isinstance(row.get("impressions"), (int, float)):
        if row["clicks"] > row["impressions"] > 0:
            errs.append("clicks exceed impressions")
    return errs


@dataclass
class Totals:
    spend: float = 0.0
    impressions: int = 0
    clicks: int = 0
    results: float = 0.0
    revenue: float = 0.0
    days: int = 0
    days_with_results: int = 0
    daily: list = field(default_factory=list)

    def cost_per_result(self):
        return cpa(self.spend, self.results)

    def roas(self):
        return roas(self.revenue, self.spend)

    def as_dict(self):
        return {
            "spend": round(self.spend, 2), "impressions": self.impressions, "clicks": self.clicks,
            "results": self.results, "revenue": round(self.revenue, 2), "days": self.days,
            "days_with_results": self.days_with_results,
            "cost_per_result": self.cost_per_result(), "roas": self.roas(),
            "ctr": ctr(self.clicks, self.impressions), "cpc": cpc(self.spend, self.clicks),
            "cpm": cpm(self.spend, self.impressions),
        }


def aggregate(rows: list[dict], objective: str = "purchase") -> Totals:
    """Sum daily rows. For awareness the result unit is thousand impressions."""
    t = Totals()
    for r in sorted(rows, key=lambda x: x["date"]):
        errs = validate_daily_row(r)
        if errs:
            raise DataQualityError(f"{r.get('date')}: {', '.join(errs)}")
        states = r.get("metric_states") or {}
        bad = {k: v for k, v in states.items() if v not in ("OK", "CONFIRMED_ZERO")}
        if bad:
            raise DataQualityError(f"{r.get('date')}: metric unavailable ({', '.join(f'{k}={v}' for k, v in bad.items())})")
        if r.get("spend") is None:
            raise DataQualityError(f"{r.get('date')}: spend unavailable")
        if objective != "awareness" and "results" in r and r["results"] is None:
            raise DataQualityError(f"{r.get('date')}: results unavailable (not treated as zero)")
        if objective == "purchase" and "revenue" in r and r["revenue"] is None:
            raise DataQualityError(f"{r.get('date')}: revenue unavailable (not treated as zero)")
        spend = float(r.get("spend") or 0)
        imps = int(r.get("impressions") or 0)
        res = imps / 1000.0 if objective == "awareness" else float(r.get("results") or 0)
        t.spend += spend
        t.impressions += imps
        t.clicks += int(r.get("clicks") or 0)
        t.results += res
        t.revenue += float(r.get("revenue") or 0)
        t.days += 1
        if res > 0:
            t.days_with_results += 1
        t.daily.append({"date": r["date"], "spend": spend, "results": res, "revenue": float(r.get("revenue") or 0)})
    return t


def result_label(objective: str) -> str:
    return OBJECTIVE_RESULTS.get(objective, OBJECTIVE_RESULTS["other"])[1]
