---
name: winner-migration
description: Promote validated ABO testing winners into the permanent CBO scaling campaign and, only after the duplicate proves itself on all nine conditions, pause the original ABO winner (one per account per 48 hours).
---

# Winner migration

**Stage A — duplicate.** Conditions (all must PASS): validated/scaling winner; seven-day
eligibility; source is ABO testing; compatible CBO destination ad set exists; not previously
duplicated; creative not already in CBO; destination has capacity; source not protected.
Meta: executed with `ads_duplicate_entity` into the destination ad set (ad-level only — never
whole testing groups). Record the verified new ad id:
`amb action complete <id> --success --result '{"new_ad_id":"<verified id>"}'`. The original
becomes MIGRATION_PENDING and stays active.
TikTok: no copy tool exists in the connector; migration needs an approved `create_ad` that
reuses the original material / Spark post. Report it as needing approval.

**Stage B — pause the original** (all must PASS; any FAIL or INSUFFICIENT_DATA keeps it active):
B0 one migration pause per account per 48h · B1 duplicate's own seven-day observation ·
B2 CBO campaign profitable on each of the last 3 completed days · B3 copy and campaign CPA ≤
target · B4 results every day of those 3 days · B5 copy spend ≥ 3× target and ≥ 5 results ·
B6 copy individually meets CPA/ROAS · B7 conversion volume not deteriorating · B8 account-level
profitability protected (original's share of account results ≤ 40%) · B9 tracking/data healthy.
For the snapshot include `campaign_daily[<cbo campaign id>]`, `account_daily`, and
`tracking_healthy`.

Pausing the original needs user approval unless the account permissions set
`allow_autonomous_migration_pause: true`. Never delete migrated ads. If blended performance
deteriorates afterwards, propose a rollback (`enable_ad` on the original) for approval.
