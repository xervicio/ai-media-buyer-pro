---
name: campaign-scaling
description: Vertical and horizontal scaling of profitable CBO scaling campaigns within approved budget limits (Meta default 10-15% max 20%, TikTok default 20% max 30%, 7-day minimum between budget changes).
---

# Scaling

The weekly cycle already proposes vertical scaling for designated CBO scaling campaigns when
the last 7 completed days meet the cost-per-result target (and ROAS for purchase), with enough
conversions, healthy tracking, no learning phase, and no emergency. The guard blocks anything
over the per-entity limit, account total limit, max % per adjustment, or within 7 days of the
previous change, and never compounds increases in one run.

To run scaling only: collect the snapshot, run
`"${CLAUDE_PLUGIN_ROOT}/scripts/amb" cycle <key> --snapshot <file> --kind scaling`, then execute
only `approved` `increase_budget` actions exactly as `amb action call <id>` prints, verify the new
budget by reading the entity back, and `amb action complete`.

Horizontal scaling = promoting validated winners into the existing CBO campaign (see
**winner-migration**). Do not perform major horizontal and vertical changes in the same cycle —
the engine defers vertical scaling when winners were promoted. Never increase budgets just
because a campaign is CBO. Never touch protected legacy campaigns.
