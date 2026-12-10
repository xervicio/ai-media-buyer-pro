# Meta Ads operating notes (as implemented)

- Testing: ABO testing campaign, 3–5 distinct creatives per ad set, reused weekly.
- Scaling: one permanent CBO (Advantage campaign budget) scaling campaign; 1–3 distinct ad sets;
  prefer broad / Advantage+ Audience and Advantage+ placements when validated.
- Vertical scaling: default 15%, max 20% per adjustment, ≥7 days apart, never during learning.
- Preserve Post IDs where possible when duplicating winners.
- Connector specifics: pauses via `ads_update_entity` `{"status":"PAUSED"}` are live immediately;
  other edits may be staged as drafts and need publishing; duplicates via `ads_duplicate_entity`
  into the destination ad set; budgets in account minor units (`currency_offset`).
- Learning phase: an ad set exits learning after roughly 50 optimisation events in 7 days per
  Meta's published guidance (not re-fetched 2026-12-10; re-verify); significant edits restart learning. Seven days elapsed ≠ learning complete.
These are operating defaults, not platform requirements; adapt per account.
