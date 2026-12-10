"""Budget scaling proposals for ad sets (ABO) or CBO campaigns."""
from __future__ import annotations

import math


def propose_increase(platform: str, rules: dict, account_cfg: dict, current_budget: float,
                     pct: float | None = None) -> dict:
    s = rules["scaling"][platform]
    bl = account_cfg["budget_limits"]
    max_pct = min(s["max_pct"], bl.get("max_single_increase_pct", s["max_pct"]))
    pct = min(pct if pct is not None else s["default_pct"], max_pct)
    new = math.floor(current_budget * (1 + pct / 100) * 100) / 100
    capped = min(new, bl["max_daily_budget_per_entity"])
    return {"old_budget": current_budget, "new_budget": capped, "pct": round((capped - current_budget) / current_budget * 100, 2),
            "capped_by_entity_limit": capped < new}
