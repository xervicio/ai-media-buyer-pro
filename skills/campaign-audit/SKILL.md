---
name: campaign-audit
description: Read-only audit of a registered Meta Ads or TikTok Ads account - classifies every ad (seven-day rule, winners, losers, fatigue, delivery issues), checks campaign architecture (ABO testing / CBO scaling / protected legacy) and produces a report without changing anything.
---

# Campaign audit (read-only)

1. Collect the snapshot exactly as in the master skill's weekly step 2 (read-only tools only).
2. Run `"${CLAUDE_PLUGIN_ROOT}/scripts/amb" cycle <key> --snapshot <file> --kind audit --read-only`.
3. Review architecture against the strategy:
   - **A — ABO testing**: one reusable testing campaign per objective/product/market.
   - **B — CBO scaling**: one permanent scaling campaign; never launched empty or with unvalidated creatives.
   - **C — legacy ABO scaling**: if profitable, protected — no new creatives, no budget/status changes,
     no automatic conversion or consolidation. Suggest consolidation only with sustained evidence.
4. Flag, with evidence from the data only: DATE_UNVERIFIED ads (missing change history),
   delivery issues, tracking problems, structure gaps, missing designated campaigns.
5. Output the report. Every recommendation is labelled as a recommendation. Nothing is executed.
