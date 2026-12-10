"""Action lifecycle: planned -> (blocked | approved | simulated) ->
dispatched -> executed | failed.

* Every action carries an idempotency key; re-planning the same action in
  the same cycle is a no-op, so repeated or resumed runs never duplicate.
* Approved actions expire (default 24h) and are single use.
* A dispatched action that was never verified blocks re-dispatch of the same
  key until reconciled (prevents duplicates after a partial run).
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

from ai_media_buyer.adapters.calls import UnsupportedOperation, build_call, input_matches
from ai_media_buyer.campaign_management.accounts import get_account
from ai_media_buyer.risk_management.guard import approved_ttl, load_permissions, validate_action
from ai_media_buyer.storage import settings
from ai_media_buyer.storage.db import log_event, now_iso, tx
from ai_media_buyer.util import canonical_json, sha256_hex


def idempotency_key(account_key, cycle_id, action_type, target_id, params) -> str:
    stable = {k: v for k, v in (params or {}).items() if k not in ("account_total_daily_budget", "reason_text")}
    return sha256_hex(canonical_json([account_key, cycle_id, action_type, str(target_id), stable]))


def plan(conn, account_key: str, action_type: str, target_id: str, params: dict, rules: dict,
         cycle_id: str, reason: str = "", now: datetime | None = None, cycle_budget_delta: float = 0.0) -> dict:
    now = now or datetime.now(timezone.utc)
    account = get_account(conn, account_key)
    account["permissions"] = load_permissions(conn, account_key)
    ikey = idempotency_key(account_key, cycle_id, action_type, target_id, params)
    existing = conn.execute("SELECT * FROM actions WHERE idempotency_key=?", (ikey,)).fetchone()
    if existing:
        d = dict(existing)
        d["duplicate"] = True
        return d
    action = {"account_key": account_key, "action_type": action_type, "target_id": str(target_id),
              "params": params, "cycle_id": cycle_id}
    g = validate_action(conn, account, action, rules, now, cycle_budget_delta)
    mode = settings.account_mode(conn, account_key)
    tool_name, match = None, None
    reasons = list(g.reasons)
    try:
        call = build_call(account["platform"], account["config"], action_type, target_id, params)
        tool_name, match = call["tool"], call["match"]
    except UnsupportedOperation as ex:
        g.allowed = False
        reasons.append(f"UNSUPPORTED: {ex}")
    if not g.allowed:
        status = "blocked"
    elif mode == "dry_run":
        status = "simulated"
    elif mode == "autonomous" and not g.requires_separate_auth:
        status = "approved"
    else:
        status = "planned"  # waits for a human: `amb action approve`
    aid = uuid.uuid4().hex[:16]
    ts = now.isoformat()
    with tx(conn):
        conn.execute(
            "INSERT INTO actions(action_id,idempotency_key,account_key,cycle_id,action_type,target_id,tool_name,match_json,"
            "params_json,reason,status,block_reasons,requires_separate_auth,approved_by,created_at,updated_at,expires_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (aid, ikey, account_key, cycle_id, action_type, str(target_id), tool_name,
             json.dumps(match) if match else None, json.dumps(params), reason[:500], status,
             json.dumps(reasons), int(g.requires_separate_auth),
             "autonomous-policy" if status == "approved" else None, ts, ts,
             approved_ttl(rules, now) if status == "approved" else None),
        )
        log_event(conn, f"action_{status}", f"{aid} {action_type} {target_id} {'; '.join(reasons)}", account_key)
    return dict(conn.execute("SELECT * FROM actions WHERE action_id=?", (aid,)).fetchone())


def approve(conn, action_id: str, approver: str, rules: dict, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    with tx(conn):
        row = conn.execute("SELECT * FROM actions WHERE action_id=?", (action_id,)).fetchone()
        if not row:
            raise KeyError(action_id)
        if row["status"] != "planned":
            raise ValueError(f"only planned actions can be approved (status={row['status']})")
        if settings.account_mode(conn, row["account_key"]) == "dry_run":
            raise ValueError("account is in dry_run mode; switch to supervised first")
        if settings.kill_switch_active(conn, row["account_key"]):
            raise ValueError("kill switch active")
        conn.execute("UPDATE actions SET status='approved', approved_by=?, updated_at=?, expires_at=? WHERE action_id=?",
                     (approver, now.isoformat(), approved_ttl(rules, now), action_id))
        log_event(conn, "action_approved", f"{action_id} by {approver}", row["account_key"])
    return dict(conn.execute("SELECT * FROM actions WHERE action_id=?", (action_id,)).fetchone())


def authorize_tool_call(conn, tool_name: str, tool_input: dict, account_id: str | None,
                        now: datetime | None = None) -> tuple[bool, str, str | None]:
    """Called by the PreToolUse hook. Finds one approved, unexpired,
    undispatched action whose tool and pinned parameters match, and marks it
    dispatched atomically (single use)."""
    now = now or datetime.now(timezone.utc)
    if settings.kill_switch_active(conn):
        return False, "global kill switch active", None
    if not account_id:
        return False, "could not determine target ad account from tool input", None
    from ai_media_buyer.adapters.capabilities import split_tool

    platform, short = split_tool(tool_name)
    if platform not in ("meta", "tiktok"):
        return False, "not a recognised ad-platform tool", None
    with tx(conn):
        rows = conn.execute(
            "SELECT a.* FROM actions a JOIN accounts c ON c.account_key=a.account_key "
            "WHERE a.status='approved' AND c.platform=? AND c.account_id=?",
            (platform, str(account_id)),
        ).fetchall()
        for row in rows:
            if split_tool(row["tool_name"] or "")[1] != short:
                continue
            if row["expires_at"] and datetime.fromisoformat(row["expires_at"]) < now:
                conn.execute("UPDATE actions SET status='expired', updated_at=? WHERE action_id=?",
                             (now.isoformat(), row["action_id"]))
                continue
            if settings.kill_switch_active(conn, row["account_key"]):
                return False, "account kill switch active", None
            if settings.account_mode(conn, row["account_key"]) == "dry_run":
                return False, "account is in dry_run mode", None
            acct = conn.execute("SELECT status FROM accounts WHERE account_key=?", (row["account_key"],)).fetchone()
            if acct["status"] != "active":
                return False, "account suspended", None
            if input_matches(json.loads(row["match_json"] or "{}"), tool_input):
                conn.execute("UPDATE actions SET status='dispatched', updated_at=? WHERE action_id=?",
                             (now.isoformat(), row["action_id"]))
                log_event(conn, "action_dispatched", row["action_id"], row["account_key"])
                return True, f"matches approved action {row['action_id']}", row["action_id"]
    return False, "no approved, unexpired action matches this exact tool call", None


def complete(conn, action_id: str, success: bool, result: dict | None = None, now: datetime | None = None) -> dict:
    """Record the verified outcome. Callers must verify by reading the entity
    back from the platform before passing success=True."""
    now = now or datetime.now(timezone.utc)
    with tx(conn):
        row = conn.execute("SELECT * FROM actions WHERE action_id=?", (action_id,)).fetchone()
        if not row:
            raise KeyError(action_id)
        if row["status"] != "dispatched":
            raise ValueError(f"action is {row['status']}, not dispatched")
        status = "executed" if success else "failed"
        conn.execute("UPDATE actions SET status=?, result_json=?, updated_at=? WHERE action_id=?",
                     (status, json.dumps(result or {})[:8000], now.isoformat(), action_id))
        params = json.loads(row["params_json"] or "{}")
        if success and row["action_type"] in ("increase_budget", "decrease_budget"):
            conn.execute("INSERT INTO budget_changes VALUES (?,?,?,?,?,?)",
                         (row["account_key"], row["target_id"], params.get("old_budget"), params.get("new_budget"),
                          now.isoformat(), action_id))
        if success and row["action_type"] == "pause_ad" and params.get("reason_code") == "migration_original":
            conn.execute("INSERT INTO migration_pauses VALUES (?,?,?,?)",
                         (row["account_key"], row["target_id"], now.isoformat(), action_id))
            conn.execute("UPDATE ad_state SET migration_state='MIGRATION_COMPLETE', updated_at=? "
                         "WHERE account_key=? AND ad_id=?", (now.isoformat(), row["account_key"], row["target_id"]))
        if success and row["action_type"] == "duplicate_ad_to_campaign":
            new_id = (result or {}).get("new_ad_id")
            if not new_id:
                raise ValueError("duplicate completion requires the verified new_ad_id in --result")
            ts = now.isoformat()
            conn.execute(
                "INSERT INTO migration_registry(account_key,original_ad_id,duplicated_ad_id,destination_ad_set_id,"
                "duplicated_at,status,updated_at) VALUES (?,?,?,?,?,?,?) ON CONFLICT(account_key,original_ad_id) "
                "DO UPDATE SET duplicated_ad_id=excluded.duplicated_ad_id, status=excluded.status, updated_at=excluded.updated_at",
                (row["account_key"], row["target_id"], str(new_id), params.get("destination_ad_set_id"), ts,
                 "MIGRATION_PENDING", ts))
            conn.execute(
                "INSERT INTO ad_state(account_key,ad_id,migration_state,migrated_ad_id,updated_at) VALUES (?,?,?,?,?) "
                "ON CONFLICT(account_key,ad_id) DO UPDATE SET migration_state=excluded.migration_state, "
                "migrated_ad_id=excluded.migrated_ad_id, updated_at=excluded.updated_at",
                (row["account_key"], row["target_id"], "MIGRATION_PENDING", str(new_id), ts))
        if success and row["action_type"] == "pause_ad" and params.get("reason_code") == "migration_original":
            conn.execute("UPDATE migration_registry SET status='MIGRATION_COMPLETE', updated_at=? "
                         "WHERE account_key=? AND original_ad_id=?", (now.isoformat(), row["account_key"], row["target_id"]))
        log_event(conn, f"action_{status}", action_id, row["account_key"])
    return dict(conn.execute("SELECT * FROM actions WHERE action_id=?", (action_id,)).fetchone())


def list_actions(conn, account_key: str | None = None, status: str | None = None, limit: int = 200) -> list[dict]:
    q, args = "SELECT * FROM actions WHERE 1=1", []
    if account_key:
        q += " AND account_key=?"; args.append(account_key)
    if status:
        q += " AND status=?"; args.append(status)
    q += " ORDER BY created_at DESC LIMIT ?"; args.append(limit)
    return [dict(r) for r in conn.execute(q, args)]


def unreconciled(conn, account_key: str) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT * FROM actions WHERE account_key=? AND status='dispatched'", (account_key,))]
