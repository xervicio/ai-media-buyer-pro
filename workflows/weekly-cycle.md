# Weekly cycle (Saturday 00:00 Asia/Manila)

Per active account, sequentially (account lock held by the engine during `amb cycle`):

| Phase | Engine / Claude |
|---|---|
| 1 Preflight | `amb status`; reconcile `dispatched` actions; kill switch → analysis only |
| 2 Audit | read-only MCP → snapshot (30 completed days, timestamps, change history) |
| 3 Classification | `amb cycle` → 16 classes with reasons; seven-day eligibility per ad |
| 4 Pending migrations | stage B (B0–B9); one original pause per account per 48h |
| 5 Loss reduction | pause mature CONFIRMED_LOSER only; last active ad in group needs approval |
| 6 Promotion | stage A (A1–A8) → duplicate into existing CBO; create CBO only if allowed and ≥2 winners |
| 7 Scaling | bounded vertical scaling; deferred if winners promoted this cycle |
| 8 Creative testing | creative-testing skill (Drive → registry → batches via approved actions) |
| 9 Strategy | breakdown analyses (recommendations) |
| 10 Reporting | report per account, optimization log, approvals needed |

Execution key = `<platform>:<account>` + workflow + ISO week (Asia/Manila). Re-running the same
week re-uses existing actions (idempotent). A scheduled run outside the catch-up window is read-only.
