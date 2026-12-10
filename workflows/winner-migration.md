# Winner migration

ABO winner (VALIDATED/SCALING_WINNER, mature) → stage A checks → `duplicate_ad_to_campaign`
(Meta) into the designated CBO destination ad set → verify new ad id → `amb action complete`
records MIGRATION_PENDING (original stays active) → the copy runs its own 7-day clock →
weekly stage B checks B0–B9 → only if all PASS: plan `pause_ad` (reason `migration_original`),
approval required unless `allow_autonomous_migration_pause` → verify → MIGRATION_COMPLETE.
Any FAIL/INSUFFICIENT_DATA: keep the original active and re-evaluate next cycle.
TikTok: no copy tool — migration is an approved `create_ad` reusing the original material.
