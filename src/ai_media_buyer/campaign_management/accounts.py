"""Account registry. Every account is isolated by platform + account_id.

Isolation rules enforced here (on add AND update):
  * a Drive folder (root, allowed subfolder, or one nested in another via
    resolved ancestry) belongs to exactly one account;
  * platform/account_id never change;
  * a material change (targets, budgets, objective, folder, structure) expires
    every pending/approved action, releases its budget reservation and
    revokes the autonomy grant.
"""
from __future__ import annotations

import json

from ai_media_buyer.storage.db import log_event, now_iso, tx
from ai_media_buyer.util import canonical_json, sha256_hex
from ai_media_buyer.validation.schema import validate_account_config

MATERIAL_KEYS = ("objective", "currency", "targets", "budget_limits", "creative_source", "structure", "markets",
                 "product", "tracking", "rules_override")


class AccountError(Exception):
    pass


def account_key(platform: str, account_id: str) -> str:
    return f"{platform}:{account_id}"


def config_hash(cfg: dict) -> str:
    return sha256_hex(canonical_json({k: cfg.get(k) for k in MATERIAL_KEYS}))[:16]


def _folder_sets(cfg: dict) -> tuple[set, set]:
    src = cfg.get("creative_source") or {}
    owned = {src.get("drive_folder_id"), *src.get("allowed_subfolder_ids", [])} - {None}
    return owned, set(src.get("ancestor_folder_ids", []))


def folder_conflict(conn, cfg: dict, exclude_key: str | None = None) -> str | None:
    """The other account whose folders overlap this config's: same folder, a
    shared subfolder, or one folder nested inside the other (resolved ancestry)."""
    mine, my_anc = _folder_sets(cfg)
    for row in conn.execute("SELECT account_key, config_json FROM accounts"):
        if row["account_key"] == exclude_key:
            continue
        theirs, their_anc = _folder_sets(json.loads(row["config_json"]))
        if mine & theirs or mine & their_anc or theirs & my_anc:
            return row["account_key"]
    return None


def _sync_structure(conn, key: str, cfg: dict, ts: str):
    """IDs written into the config by the user/onboarding are confirmed roles."""
    st = cfg.get("structure") or {}
    for role, ids in (("ABO_TESTING", st.get("testing_campaign_ids", [])),
                      ("CBO_SCALING", st.get("scaling_campaign_ids", []))):
        for cid in ids:
            conn.execute(
                "INSERT INTO campaign_registry(account_key,campaign_id,role,proposed_role,confidence,managed,confirmed_by,"
                "evidence_json,discovered_at,updated_at) VALUES (?,?,?,?,?,1,?,?,?,?) "
                "ON CONFLICT(account_key,campaign_id) DO UPDATE SET role=excluded.role, managed=1, "
                "confirmed_by=excluded.confirmed_by, updated_at=excluded.updated_at",
                (key, str(cid), role, role, "user_configured", "account-config",
                 json.dumps(["listed in the account configuration"]), ts, ts))
    for cid in st.get("protected_entity_ids", []):
        conn.execute("UPDATE campaign_registry SET managed=0, updated_at=? WHERE account_key=? AND campaign_id=?",
                     (ts, key, str(cid)))


def invalidate_pending(conn, key: str, reason: str) -> int:
    """Expire approved/planned actions, release their reservations, revoke grants.
    Must be called inside a transaction."""
    ts = now_iso()
    ids = [r[0] for r in conn.execute(
        "SELECT action_id FROM actions WHERE account_key=? AND status IN ('approved','planned')", (key,))]
    for aid in ids:
        conn.execute("UPDATE actions SET status='expired', block_reasons=?, updated_at=? WHERE action_id=?",
                     (json.dumps([f"invalidated: {reason}"]), ts, aid))
        conn.execute("UPDATE budget_reservations SET status='released', updated_at=? WHERE action_id=? AND status='held'",
                     (ts, aid))
    n = conn.execute("UPDATE autonomy_grants SET revoked_at=?, revoke_reason=? WHERE account_key=? AND revoked_at IS NULL",
                     (ts, reason, key)).rowcount
    if ids or n:
        log_event(conn, "approvals_invalidated", f"{len(ids)} action(s), {n} grant(s): {reason}", key, "warning")
    return len(ids)


def add_account(conn, cfg: dict) -> str:
    errs = validate_account_config(cfg)
    if errs:
        raise AccountError("invalid account config: " + "; ".join(errs))
    key = account_key(cfg["platform"], cfg["account_id"])
    with tx(conn):
        if conn.execute("SELECT 1 FROM accounts WHERE account_key=?", (key,)).fetchone():
            raise AccountError(f"account {key} already exists; use update-account")
        other = folder_conflict(conn, cfg)
        if other:
            raise AccountError(f"Drive folder overlaps the folder assigned to {other} (same, nested or shared folder)")
        ts = now_iso()
        conn.execute(
            "INSERT INTO accounts(account_key,platform,account_id,display_name,config_json,status,created_at,updated_at) "
            "VALUES (?,?,?,?,?,'active',?,?)",
            (key, cfg["platform"], cfg["account_id"], cfg["display_name"], json.dumps(cfg), ts, ts))
        conn.execute("INSERT OR IGNORE INTO settings(scope,key,value,updated_at) VALUES (?,?,?,?)",
                     (key, "mode", "dry_run", ts))
        _sync_structure(conn, key, cfg, ts)
        log_event(conn, "account_added", key, key)
    return key


def update_account(conn, key: str, cfg: dict) -> dict:
    errs = validate_account_config(cfg)
    if errs:
        raise AccountError("invalid account config: " + "; ".join(errs))
    if account_key(cfg["platform"], cfg["account_id"]) != key:
        raise AccountError("platform/account_id cannot change; add a new account instead")
    with tx(conn):
        row = conn.execute("SELECT config_json FROM accounts WHERE account_key=?", (key,)).fetchone()
        if not row:
            raise AccountError(f"unknown account {key}")
        other = folder_conflict(conn, cfg, exclude_key=key)
        if other:
            raise AccountError(f"Drive folder overlaps the folder assigned to {other} (same, nested or shared folder)")
        old = json.loads(row["config_json"])
        ts = now_iso()
        conn.execute("UPDATE accounts SET config_json=?, display_name=?, updated_at=? WHERE account_key=?",
                     (json.dumps(cfg), cfg["display_name"], ts, key))
        _sync_structure(conn, key, cfg, ts)
        material = config_hash(old) != config_hash(cfg)
        invalidated = invalidate_pending(conn, key, "material account settings changed") if material else 0
        log_event(conn, "account_updated", key, key)
    return {"updated": key, "material_change": material, "invalidated_actions": invalidated}


def get_account(conn, key: str) -> dict:
    row = conn.execute("SELECT * FROM accounts WHERE account_key=?", (key,)).fetchone()
    if not row:
        raise AccountError(f"unknown account {key}")
    d = dict(row)
    d["config"] = json.loads(d.pop("config_json"))
    return d


def list_accounts(conn) -> list[dict]:
    rows = conn.execute("SELECT account_key, platform, account_id, display_name, status FROM accounts ORDER BY account_key")
    return [dict(r) for r in rows]


def set_status(conn, key: str, status: str) -> None:
    if status not in ("active", "suspended"):
        raise AccountError("status must be active or suspended")
    with tx(conn):
        cur = conn.execute("UPDATE accounts SET status=?, updated_at=? WHERE account_key=?", (status, now_iso(), key))
        if cur.rowcount != 1:
            raise AccountError(f"unknown account {key}")
        if status == "suspended":
            invalidate_pending(conn, key, "account suspended")
        log_event(conn, f"account_{status}", key, key)
