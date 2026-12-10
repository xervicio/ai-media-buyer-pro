# Daily health monitor (09:00 Asia/Manila)

Read-only. Same snapshot as weekly; `amb cycle <key> --kind monitor`. Detects spend spikes,
conversion collapse, tracking/connector failures, weekly spend over the approved cap, delivery
issues and pending migrations, and records incidents. No launches, no budget changes, no loser
pauses. Exception: if the account's permissions set `allow_daily_migration: true`, an already
fully-eligible stage-B migration pause may be executed.
