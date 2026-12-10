# Rollback

Every executed action is logged with old/new values (`amb action list`, `amb log`).
- Pause → plan `enable_ad` for the same entity (approval required by default).
- Budget change → plan the reverse `decrease_budget`/`increase_budget` with the logged old value
  (still subject to limits and the 7-day interval unless the user approves an exception).
- Migration → re-enable the original ABO ad; never delete the CBO copy (pause it if approved).
Deletions are never performed, so there is always a rollback path.
State rollback: `amb backup` before risky changes; `amb restore <file>` (user-confirmed) keeps a
`.pre-restore` copy of the current DB.
