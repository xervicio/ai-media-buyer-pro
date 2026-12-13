"""One-time bounded autonomy authorization (V2 section 24).

After a successful account dry run the user grants a bounded policy once:
which operations may run unattended, for which account, objective,
product/market, and within which budget limits. The grant is pinned to the
hash of the account's material configuration; any material change (budget,
objective, folder, structure, targets) revokes it automatically and the
user is asked again. Operations outside the grant still need per-action
approval or stay blocked.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

GRANTABLE = (
    "upload_creative", "upload_image", "finalize_upload", "create_ad_set", "create_ad", "enable_ad", "enable_ad_set",
    "create_campaign", "duplicate_ad_to_campaign", "recreate_ad", "pause_ad", "pause_ad_set",
    "migration_original_pause", "increase_budget", "decrease_budget", "increase_campaign_budget",
    "decrease_campaign_budget", "migration_rollback",
)
NEVER_GRANTABLE = ("billing_change", "delete_asset", "deactivate_protected", "modify_legacy", "consolidate_legacy",
                   "targeting_change", "bid_strategy_change", "placement_change", "restructure")


class GrantError(ValueError):
    pass


def grant(conn, account_key: str, operations: list[str], granted_by: str, require_dry_run: bool = True,
          note: str = "") -> dict:
    from ai_media_buyer.campaign_management.accounts import config_hash, get_account

    bad = [o for o in operations if o not in GRANTABLE]
    if bad:
        raise GrantError(f"not grantable: {bad} (never grantable: {list(NEVER_GRANTABLE)})")
    acct = get_account(conn, account_key)
    if require_dry_run:
        ok = conn.execute("SELECT 1 FROM run_contexts WHERE account_key=? AND status='finished' AND "
                          "json_extract(context_json,'$.mode')='dry_run'", (account_key,)).fetchone()
        if not ok:
            raise GrantError("autonomy can only be granted after a completed account-specific dry run")
    cfg = acct["config"]
    body = {"operations": sorted(set(operations)), "objective": cfg.get("objective"),
            "product": cfg.get("product"), "market": cfg.get("market"),
            "budget_limits": cfg.get("budget_limits"), "note": note[:300]}
    revoke(conn, account_key, "superseded by a new grant")
    ts = datetime.now(timezone.utc).isoformat()
    cur = conn.execute("INSERT INTO autonomy_grants(account_key,grant_json,config_hash,granted_by,granted_at) "
                       "VALUES (?,?,?,?,?)", (account_key, json.dumps(body), config_hash(cfg), granted_by, ts))
    conn.commit()
    from ai_media_buyer.adapters import runtime_caps
    scope = runtime_caps.scope_for(acct["platform"], cfg["account_id"])
    caps_ops = []
    for o in operations:
        if acct["platform"] == "tiktok":
            caps_ops += [f"{o}__std", f"{o}__sp"]
        else:
            caps_ops.append(o)
    promoted = runtime_caps.mark_autonomous(conn, scope, caps_ops)
    return {"grant_id": cur.lastrowid, **body, "capabilities_promoted": promoted}


def active_grant(conn, account_key: str) -> dict | None:
    from ai_media_buyer.campaign_management.accounts import config_hash, get_account

    row = conn.execute("SELECT * FROM autonomy_grants WHERE account_key=? AND revoked_at IS NULL ORDER BY id DESC LIMIT 1",
                       (account_key,)).fetchone()
    if not row:
        return None
    try:
        cur_hash = config_hash(get_account(conn, account_key)["config"])
    except KeyError:
        return None
    if cur_hash != row["config_hash"]:
        revoke(conn, account_key, "material account configuration changed")
        return None
    d = dict(row)
    d.update(json.loads(row["grant_json"]))
    return d


def covers(conn, account_key: str, operation: str) -> bool:
    g = active_grant(conn, account_key)
    return bool(g and operation in g["operations"])


def revoke(conn, account_key: str, reason: str) -> int:
    cur = conn.execute("UPDATE autonomy_grants SET revoked_at=?, revoke_reason=? WHERE account_key=? AND revoked_at IS NULL",
                       (datetime.now(timezone.utc).isoformat(), reason[:200], account_key))
    conn.commit()
    return cur.rowcount
