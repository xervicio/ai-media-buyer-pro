# AI Media Buyer Pro

A Claude Code plugin that runs repetitive media-buying operations for multiple **Meta Ads**
(Facebook/Instagram) and **TikTok Ads** accounts: seven-day observation rules, creative
deduplication, ABO-testing → CBO-scaling winner migration, loser pausing, bounded budget
scaling, emergency detection, persistent state and per-account reports.

Claude does the analysis, MCP orchestration and writing. A deterministic Python engine
(`scripts/amb`, standard library only) does every calculation and every permission decision,
and a **PreToolUse hook refuses any ad-platform write that the engine did not approve**.
Every account starts in **dry-run**.

## Requirements

- Claude Code with plugin support; Python 3.10+ on `PATH` as `python3`.
- Connectors signed in: Meta Ads, TikTok for Business, Google Drive (read access).
- For a private repository: local git credentials for GitHub (`gh auth login` then `gh auth setup-git`).

## Install

```bash
claude plugin marketplace add xervicio/ai-media-buyer-pro
```

```bash
claude plugin install ai-media-buyer-pro@ai-media-buyer-marketplace
```

Inside a session the same commands are `/plugin marketplace add xervicio/ai-media-buyer-pro`
and `/plugin install ai-media-buyer-pro@ai-media-buyer-marketplace`; run `/reload-plugins` afterwards.

Update:

```bash
claude plugin marketplace update ai-media-buyer-marketplace
```

```bash
claude plugin update ai-media-buyer-pro@ai-media-buyer-marketplace
```

Uninstall (state in `~/.ai-media-buyer-pro/` is kept):

```bash
claude plugin uninstall ai-media-buyer-pro@ai-media-buyer-marketplace
```

## First run

```
/ai-media-buyer-pro:media-buyer setup
/ai-media-buyer-pro:media-buyer add-account
/ai-media-buyer-pro:media-buyer dry-run meta:<account_id>
```

Onboarding asks for: ad account, Google Drive creative folder ID, objective, target cost per
result (and target ROAS for purchases), budget limits, testing/scaling/protected campaign IDs.
After a successful dry run you decide whether to move the account to `supervised` or `autonomous`.

## Commands

`/ai-media-buyer-pro:media-buyer <command> [account_key|platform]`

`setup` · `add-account` · `list-accounts` · `update-account` · `suspend-account` · `resume-account` ·
`audit` · `weekly` · `monitor` · `testing` · `scaling` · `migration` · `report` · `dry-run` ·
`schedule` · `status` · `kill-switch` · `backup` · `restore`

Supporting skills: `account-setup`, `campaign-audit`, `creative-testing`, `campaign-scaling`,
`winner-migration`, `campaign-optimization`, `creative-intelligence`, `performance-report`, `schedule-setup`.

## Modes

| Mode | Behaviour |
|---|---|
| `dry_run` (default) | read, analyse, plan, report; actions are `simulated`; the hook allows no writes |
| `supervised` | actions are `planned`; you approve each (`amb action approve <id>`, confirmed in a permission prompt) |
| `autonomous` | actions inside the account's permissions are auto-approved; anything needing separate authorization stays `planned` |

Always separately authorized: exceeding budgets, deleting assets, deactivating protected legacy
campaigns, pixel/event/objective changes, new markets, restricted targeting, material
restructuring, any Google Drive modification. Billing changes are never performed.

## Scheduling

| Task | Schedule (Asia/Manila) | Prompt |
|---|---|---|
| `ai-media-buyer-weekly` | Saturday 00:00 (`0 0 * * 6`; UTC `0 16 * * 5`) | `/ai-media-buyer-pro:media-buyer weekly` |
| `ai-media-buyer-health-monitor` | daily 09:00 (`0 9 * * *`; UTC `0 1 * * *`) | `/ai-media-buyer-pro:media-buyer monitor` |

Use Claude Code Desktop **local** scheduled tasks on the computer that holds the state directory
and signed-in connectors (Schedule → New task). Cloud routines run on fresh clones without your
local plugin state, so they are not suitable. See `skills/schedule-setup/SKILL.md`.

## State, backup and restore

State: `~/.ai-media-buyer-pro/state.sqlite3` (override with `AMB_HOME`), reports under
`~/.ai-media-buyer-pro/reports/`. Plugin updates never touch it; schema changes are additive
migrations.

```bash
python3 ~/.claude/plugins/cache/ai-media-buyer-marketplace/ai-media-buyer-pro/*/scripts/amb.py backup
```

Or ask: `/ai-media-buyer-pro:media-buyer backup` / `restore <file>`. A restore first saves the
current database as `state.pre-restore.sqlite3`. To move to a new computer copy the whole
`~/.ai-media-buyer-pro/` directory.

## Connector capabilities

See `references/official-docs-verification.md` and `amb capabilities`. Unsupported operations
are reported, never simulated: TikTok has no copy, upload or change-history tool in the connector;
Google Drive list/download tools must be available in your session for creative intake.

## Troubleshooting

| Symptom | Fix |
|---|---|
| A write is denied with `[ai-media-buyer-pro] no approved … action` | Expected: run the cycle so the engine plans/approves it, or approve the planned action. |
| `account is locked by another run` | Another task is running; wait. After a crash: `amb lock status <key>` then `amb lock clear <key>` (confirmed). |
| `unreconciled actions` | Read the entity on the platform and record `amb action complete <id> --success|--failed`. |
| Ads always `DATE_UNVERIFIED` | Change history/creation timestamps are missing from the snapshot; fix the data collection, do not guess. |
| Plugin install fails on a private repo | `gh auth login` and `gh auth setup-git`, then retry. |
| Writes blocked in other ad work | The hook guards all Meta/TikTok writes while the plugin is enabled. Disable the plugin, or set `AMB_HOOK_PASSTHROUGH_UNMANAGED=1` in your shell to let writes to accounts not registered in this plugin follow normal permissions. |

## Development

```bash
python3 -m pytest -q
```

```bash
claude plugin validate .
```

Repository layout: `.claude-plugin/` manifests, `skills/`, `agents/`, `hooks/` (write guard),
`scripts/` (CLI), `src/ai_media_buyer/` (engine), `config/` (schema/defaults/examples),
`workflows/`, `references/`, `templates/`, `tests/`.
