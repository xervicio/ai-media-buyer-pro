---
name: account-setup
description: Onboard a Meta Ads or TikTok Ads account into AI Media Buyer Pro — collect ad account, Google Drive creative folder, objective, profitability targets and budget limits, validate, and register it in dry-run mode. Use for media-buyer setup or add-account.
---

# Account onboarding

Engine: `"${CLAUDE_PLUGIN_ROOT}/scripts/amb"` (called `amb` below).
Schema: `${CLAUDE_PLUGIN_ROOT}/config/account.schema.json`. Example: `config/account.example.json`.

Ask only for what is not already stored (`amb account list`). Never re-ask confirmed settings.

1. **Platform and account.** Discover accounts with read-only tools: Meta `ads_get_ad_accounts`,
   TikTok `auth_advertiser_get` / `advertiser_info_get`. Let the user pick; store the numeric
   ID only (Meta: no `act_` prefix). Record currency, the account timezone and, for Meta, the
   `currency_offset` as `currency_minor_unit_factor`.
2. **Creative source.** Ask for the Google Drive **folder ID** (if they paste a URL, extract the
   ID and do not store the URL). One folder belongs to exactly one account.
3. **Objective and targets.** `objective` ∈ purchase, lead, messaging, traffic, app_install,
   awareness, other. `target_cost_per_result` (target CPA / CPL / cost per conversation…),
   and for purchase `target_roas` and optionally `break_even_roas`. Never assume targets.
4. **Budget limits.** `max_daily_budget_per_entity`, `max_total_daily_budget`, optional
   `max_weekly_spend`, `max_single_increase_pct` (≤ 30), `test_budget_per_creative`.
5. **Structure.** Read the account's campaigns (read-only) and ask the user to confirm:
   ABO testing campaign IDs, the designated CBO scaling campaign ID (+ destination ad set),
   and **protected legacy** campaign/ad set IDs the agent must never touch. Ask whether
   automatic CBO creation is allowed (default no). Approved markets (ISO country codes).
6. Write the config to a temp file inside the runtime dir (`~/.ai-media-buyer-pro/tmp/`),
   run `amb account validate <file>`, fix errors, then `amb account add <file>`. Delete the
   temp file. The account starts in **dry_run**.
7. **Permissions (optional now).** Defaults allow only bounded pauses, budget changes and
   winner duplication, and require approval for any creation/upload. To customise, write a
   permissions JSON (see `config/permissions.example.json`) and run
   `amb permissions set <key> <file>` — the user confirms in the prompt.
8. **Historical import.** Read existing ads/creatives (read-only) and register known creative
   assets with `amb creative register` (platform asset IDs, Drive file IDs/hashes when
   available) so old creatives are never retested. Disclose any coverage gaps.
9. Run `/ai-media-buyer-pro:media-buyer dry-run <key>` and review the report with the user.
10. Only after a successful account dry run, ask explicitly whether to switch the account to
    `supervised` or `autonomous` (`amb mode <key> <mode>`; the user confirms in the prompt).

Never put real account configuration, tokens or Drive URLs into the plugin directory or git.
