# Changelog

## 1.0.0 — 2026-12-10
- Initial release: master `media-buyer` skill + 9 supporting skills, 10 agents.
- Deterministic engine: metrics, seven-day eligibility, 16-class classifier, creative registry and
  dedup (file ID, SHA-256, platform asset ID, perceptual hash quarantine), migration stage A/B,
  bounded scaling, risk guard, idempotent action lifecycle, SQLite state with migrations,
  backup/restore, per-account locks, kill switch, catch-up window, incidents, reports.
- PreToolUse write guard hook.
- Security review hardening: engine-verified action prerequisites, strict pinned-call matching,
  Write/Edit and Python-import guard patterns.
- 50 automated tests incl. the 30 mandatory scenarios and a multi-account dry-run simulation.
