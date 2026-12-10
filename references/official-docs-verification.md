# Official documentation and connector verification log

Verification date: 2026-12-10.

## Verified this date

| Source | URL | What was confirmed | Limitation recorded |
|---|---|---|---|
| Claude Code skills | https://code.claude.com/docs/en/skills.md | `${CLAUDE_PLUGIN_ROOT}` substituted in plugin skills; `$ARGUMENTS`; frontmatter keys incl. `argument-hint` | — |
| Plugin components | https://code.claude.com/docs/en/plugins/components.md | `hooks/hooks.json` format; `${CLAUDE_PLUGIN_ROOT}` in hook commands; plugin hooks active whenever plugin enabled | — |
| Hooks | https://code.claude.com/docs/en/hooks.md | PreToolUse `hookSpecificOutput.permissionDecision` allow/deny/ask; deny > ask > allow precedence | `allow` cannot override settings deny rules |
| Marketplace | https://code.claude.com/docs/en/plugins/marketplace-reference.md | `name`, `owner.name`, `plugins[].name/source`; root source `"."`; version in one place only | — |
| Install / private repos | https://code.claude.com/docs/en/plugins/install.md, https://code.claude.com/docs/en/plugins/host-marketplace.md | `/plugin marketplace add owner/repo`; private repos use local git credentials (`gh auth login` + `gh auth setup-git`) | no token field in manifests |
| Desktop scheduled tasks | https://code.claude.com/docs/en/desktop-scheduled-tasks.md | local tasks: app open + computer awake, local time cron, local files + connectors | not creatable from an external API; plugin hooks in scheduled runs not explicitly documented |
| Cloud routines | https://code.claude.com/docs/en/routines.md | fresh clone, claude.ai connectors only, cron in UTC, ≥1h interval | local plugins and `~/.ai-media-buyer-pro` state unavailable → not used |
| Sub-agents | https://code.claude.com/docs/en/sub-agents.md | agent frontmatter `name`, `description`, `tools`, `model` | `hooks`/`permissionMode` ignored in plugin agents |
| Meta Ads MCP connector | live tool schemas in a Claude Code session | tool names/params listed in `src/ai_media_buyer/adapters/capabilities.py` (`ad_account_id`, draft mode, minor-unit budgets, live pause semantics) | response field shapes for insights must be confirmed in the first account dry run |
| TikTok for Business MCP connector | live tool schemas | Smart+ status/budget/create tools, `report_integrated_get`, `tool_execute` gateway | no copy/upload/change-history tools |
| Google Drive MCP connector | live tool schemas | `update_file`, `trash_file`, `share_file`, metadata tools present | list/download tools not surfaced in the verification session |
| GitHub | `gh api user` | authenticated identity | repository creation via the session's GitHub App token returned HTTP 403 |

## Not fetched this date (re-verify before relying on platform specifics)

- Meta Marketing API: https://developers.facebook.com/docs/marketing-api
- Meta learning phase and Advantage campaign budget: Meta Business Help Center (https://www.facebook.com/business/help) — search "learning phase", "Advantage campaign budget"
- TikTok API for Business: https://business-api.tiktok.com/portal/docs
- TikTok learning phase / campaign budget optimization: TikTok Ads Help Center (https://ads.tiktok.com/help/)
- Google Drive API: https://developers.google.com/drive/api
- GitHub REST repos: https://docs.github.com/rest/repos

No API version numbers are hard-coded: all platform access goes through the MCP connectors.
