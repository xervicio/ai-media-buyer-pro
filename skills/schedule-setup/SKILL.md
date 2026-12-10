---
name: schedule-setup
description: Configure the AI Media Buyer Pro recurring schedules - weekly cycle every Saturday 00:00 Asia/Manila and daily read-only health monitor at 09:00 Asia/Manila - using Claude Code Desktop local scheduled tasks, or give exact manual setup steps.
---

# Scheduling

Show the definitions: `"${CLAUDE_PLUGIN_ROOT}/scripts/amb" schedule show` and next runs with
`amb schedule next`.

| Task | When | Prompt | Writes |
|---|---|---|---|
| `ai-media-buyer-weekly` | Saturday 00:00 Asia/Manila (`0 0 * * 6` local, `0 16 * * 5` UTC) | `/ai-media-buyer-pro:media-buyer weekly` | per account mode |
| `ai-media-buyer-health-monitor` | Daily 09:00 Asia/Manila (`0 9 * * *` local, `0 1 * * *` UTC) | `/ai-media-buyer-pro:media-buyer monitor` | read-only |

**Where to run.** Use Claude Code Desktop **local** scheduled tasks on the machine that holds
`~/.ai-media-buyer-pro/` and has the Meta/TikTok/Drive connectors signed in. Cloud sessions run
in ephemeral containers, so local state would be lost — do not use them for this plugin unless
durable state is set up. Do not use `/loop` as a permanent schedule.

Steps:
1. Confirm the computer's timezone. If it is Asia/Manila use the local cron; otherwise convert
   (the engine's `utc_cron` gives the UTC form).
2. If a scheduling tool is available in this session (e.g. a scheduled-task creation tool),
   create both tasks with the prompts above, add "This run was started by a schedule." to the
   prompt so `--scheduled` is passed, and verify they are listed. Otherwise give the user these
   exact manual steps for the Desktop app: Schedule → New task → name, prompt, frequency
   (Weekly / Saturday / 12:00 AM; Daily / 9:00 AM), working folder = a stable folder, not a
   temporary worktree.
3. Unattended runs cannot answer permission prompts. Writes therefore only happen for accounts
   in `autonomous` mode with actions inside approved permissions; anything needing approval is
   left `planned` for the user.
4. Daily and weekly runs cannot collide: each account is locked during a run. A weekly run that
   starts more than `catch_up_window_hours` (default 6h) after Saturday 00:00 is read-only, so
   missed runs never launch catch-up batches.
5. Never create duplicate schedules: list existing ones first.
