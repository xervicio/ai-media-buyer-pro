---
name: campaign-optimization
description: Loss reduction and optimization analysis for a registered ad account - pause only mature confirmed losers, protect learning ads, and analyze placements, demographics, geography, bid strategy, audience overlap and funnel bottlenecks as recommendations.
---

# Optimization

**Pausing** (automatic only for CONFIRMED_LOSER, never for immature, DATE_UNVERIFIED,
protected, or invalid-data ads):
- Zero results: <1× target cost → insufficient data; 1–2× → monitor; ≥2× → potential loser;
  ≥3× after the seven-day window → confirmed loser.
- With results: cost per result ≥30% over target **and** ROAS below target (purchase) **and**
  at least 2 of the last 3 completed days unprofitable **and** spend ≥3× target.
- Never because of CTR, CPM, low spend share or one bad day. Pausing the last active ad of a
  group needs approval (the engine marks it).
- FATIGUED is diagnostic only: investigate tracking, landing page, price/offer, CPM shifts and
  frequency before recommending replacement creatives.

**Strategic analysis** (recommendations only, from real breakdown data you read with
read-only tools — Meta `ads_get_ad_entities` breakdowns, TikTok `report_integrated_get`
dimensions): placements, age/gender, geography, device, bid strategy, audience overlap and
cannibalisation, funnel (click → landing page view → add to cart → checkout → purchase).
Never pause or restructure based on these analyses without explicit approval; material
restructuring always needs separate authorization.
