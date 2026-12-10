---
name: creative-testing
description: Weekly new-creative testing for one account - scan its own Google Drive folder, deduplicate against the creative registry (file ID, SHA-256, platform asset ID, perceptual similarity), select unused creatives and prepare ABO testing batches through approved actions only.
---

# Weekly creative testing

Engine: `amb` = `"${CLAUDE_PLUGIN_ROOT}/scripts/amb"`.

1. Read the account's `creative_source.drive_folder_id` from `amb account show <key>`. Only
   that folder (and its `allowed_subfolder_ids`) may be used for this account.
2. List files with the Google Drive connector's read tools. If no list/download tool is
   available in this session, say so and stop this phase (report "creative intake blocked:
   Drive read tools unavailable") — do not guess file contents.
3. For each supported image/video: download to `~/.ai-media-buyer-pro/tmp/<account>/`, compute
   the hash and register it:
   `amb creative register <key> --drive-file-id <id> --drive-folder-id <folder> --file <path> --name "<file name>"`
   (add `--phash <hex>` for images when a perceptual hash is available).
   - `DUPLICATE` → previously tested/registered (renamed or re-uploaded copies included). Skip.
   - `QUARANTINE` → possible near-duplicate; list it for manual review. Do not test it.
   - `NEW` → candidate.
4. Check each candidate: `amb creative eligible <key> <uid>`. Inspect format/duration/aspect
   ratio against current platform specs; check copy claims against approved facts only.
5. Batch 3–5 distinct creatives per testing ad set/ad group, never more groups than
   `test_budget_per_creative` and the budget limits allow. Reuse the existing ABO testing
   campaign; a new one only if none is compatible.
6. Every upload/creation is planned via `amb action plan <key> <type> <target> --params '{…}'`
   (types: upload_creative, create_ad_set, create_ad). By default these need user approval.
   Execute only `approved` actions, exactly as `amb action call <id>` specifies, verify, then
   `amb action complete`. After a verified launch: `amb creative mark <key> <uid> testing`.
7. Unsupported connector operations (e.g. TikTok upload) are reported as blocked — never simulated.
8. Delete downloaded temp files when done. Never modify, rename or trash Drive files.
9. If no eligible new creatives exist, report "new creatives required" and continue other work.
