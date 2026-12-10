# Onboarding workflow

1. `/ai-media-buyer-pro:media-buyer setup` → environment check (`amb doctor`), capability map.
2. Per account (`add-account`): discover account (read-only) → Drive folder ID → objective and
   targets → budget limits → confirm ABO testing / CBO scaling / protected legacy IDs →
   `amb account validate` → `amb account add` (mode **dry_run**).
3. Optional permissions JSON (`amb permissions set`, user-confirmed).
4. Import historical creatives into the registry (`amb creative register`), disclose gaps.
5. `dry-run <key>`; review the report together; confirm metric mappings against live responses.
6. Only then, with explicit user consent: `amb mode <key> supervised` (or `autonomous`).
