# Security model

## Enforcement (code, not prompts)

1. **Write guard hook** (`hooks/write_guard.py`, PreToolUse on `mcp__.*` and `Bash`):
   - Meta / TikTok write tools are allowed only when the call matches an engine-approved action
     exactly (tool, account, entity, pinned parameters such as the new budget). Approvals are
     single use and expire after 24h. Unknown or unparseable input → deny (fail closed).
   - TikTok `tool_execute` gateway: only `*_get` / `*_list` / `report_*` inner tools pass.
   - Google Drive modify/trash/share → permission prompt.
   - Pinned calls are strict: besides connector bookkeeping fields (`client_conversation_id`,
     `advertiser_job`, …) no extra keys are accepted, so nothing can ride along with an approved call.
   - Write/Edit of the state directory, engine code, or any file importing `ai_media_buyer` → prompt.
   - Shell commands that grant authority (approve, mode supervised/autonomous, kill switch off,
     permissions set, restore, account update/resume, lock clear, touching the state DB or
     `AMB_HOME`) → permission prompt. Unattended runs cannot answer it, so they cannot escalate.
2. **Risk engine** (`risk_management/guard.py`) validates every action: account isolation, kill
   switch, suspension, forbidden/separately-authorized actions, protected entities, per-entity /
   total / percentage budget limits, 7-day budget interval, learning-phase protection, migration
   pause rate limit, performance-pause prerequisites, per-cycle caps.
3. **Engine-verified prerequisites.** A performance pause needs a CONFIRMED_LOSER verdict the engine
   itself recorded; a duplication needs an engine-recorded winner not yet migrated; an original-winner
   pause needs a recorded stage-B PASS; a budget change's `old_budget` and account total must match
   the latest engine snapshot. Parameters supplied by the caller are never trusted for these.
4. **Classifier** never reads names, captions or other free text; instruction-like metadata is
   flagged `UNTRUSTED_METADATA_INSTRUCTIONS` and has no effect on decisions.

## Data handling

- No credentials are stored by this plugin; connectors handle authentication.
- Account configs, permissions, reports and state live in `~/.ai-media-buyer-pro/` (mode 0700),
  never in the repository. `.gitignore` excludes common runtime/secret files.
- Drive URLs are rejected in configs (IDs only). Logs and reports pass through `redact()`
  (tokens, bearer headers, emails, Drive URLs).

## Known limitations

- The hook is a strong guardrail against mistakes and prompt injection, not a sandbox against a
  person who deliberately obfuscates shell commands. Keep permission prompts on (no global bypass
  modes) so such commands still reach you.

- Hooks only protect sessions where the plugin is enabled. A session without the plugin, or a
  user acting manually, is not guarded.
- Running plugin hooks inside Desktop scheduled tasks is not explicitly documented; verify with a
  dry-run scheduled run before enabling autonomous mode.
- The state DB is a local file: anyone with your OS account can edit it. Protect the machine.
- `create_*` actions can only pin the account and tool (their parameters are composed at execution
  time); they therefore require human approval by default.

Report issues privately to the repository owner.
