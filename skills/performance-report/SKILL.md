---
name: performance-report
description: Produce the weekly per-account performance report for AI Media Buyer Pro - executive summary, campaigns, winners, losers, migration condition tables, creative testing, strategic analysis, optimization log and next-week recommendations.
---

# Reporting

Start from the Markdown the engine wrote (`report_path` in `amb cycle` output, under
`~/.ai-media-buyer-pro/reports/<account>/`). Use `${CLAUDE_PLUGIN_ROOT}/templates/weekly-report.md`
for structure and fill only with data you actually have:

- Executive summary: period, platform, account, spend, conversion value, results, blended
  cost per result and ROAS (computed from sums, never averaged ratios), week-over-week change.
- Campaigns, winners (with evaluation start and earliest eligibility), losers, migrations
  with every condition PASS/FAIL/INSUFFICIENT_DATA, creative testing intake numbers.
- Optimization log from `amb action list --account <key>`: executed (verified) vs planned vs
  blocked vs simulated. Never call an action executed unless its status is `executed`.
- Incidents, strategic analysis, next week's recommendations and required approvals.

Keep one report per account. Do not include tokens, emails or Drive URLs. Optional export
to a Drive/Sheets destination only if the user configured one and approved it.
