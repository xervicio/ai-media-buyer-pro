# TikTok Ads operating notes (as implemented)

- Testing: ABO with 3–5 distinct creatives per ad group.
- Scaling: CBO with 3–5 distinct ad groups and 2–3 winners each when budget allows; keep
  optimisation goals/bidding compatible; preserve Spark Ads posts.
- Vertical scaling: default 20%, max 30% per adjustment, ≥7 days apart.
- Connector: Upgraded Smart+ campaigns/ad groups/ads only; no copy, upload or change-history
  tools → migration needs approval, uploads are unsupported, missing timestamps → DATE_UNVERIFIED.
- Respect current platform minimum budgets (check in Ads Manager; not hard-coded here).
