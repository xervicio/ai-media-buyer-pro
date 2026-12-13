"""Action lifecycle (V2):

planned -> (blocked | approved | simulated) -> dispatched -> executed | failed
plus `expired` (TTL or invalidated by a material config change) and
`reconciled` notes on dispatched actions that were checked against the
platform after a crash.

* Idempotency key per (account, cycle, type, target, params): re-planning is
  a no-op, so resumed runs never duplicate.
* Every spend operation reserves its daily exposure when it is planned or
  approved; the reservation is committed on verified success and released
  on failure/expiry, so simultaneous approvals can never jointly exceed the
  account limits.
* A create proposal without a concrete tool input is stored as `planned`
  with `needs_spec`; it cannot be dispatched until `specify` supplies the
  full input, which is then validated and pinned in full.
* Before dispatch the hook re-runs the guard and budget checks with the
  latest snapshot (must be fresh), the current configuration hash, the
  run's execution context and the account lock.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

from ai_media_buyer.adapters.calls import InvalidActionParams, UnsupportedOperation, build_call, input_matches, spend_of
from ai_media_buyer.campaign_management.accounts import config_hash, get_account
from ai_media_buyer.risk_management import budget
from ai_media_buyer.risk_management.guard import approved_ttl, latest_snapshot, load_permissions, validate_action
from ai_media_buyer.storage import settings
from ai_media_buyer.storage.db import log_event, now_iso, tx
from ai_media_buyer.util import canonical_json, sha256_hex

CREATE_TYPES = {"create_campaign", "create_ad_set", "create_ad", "recreate_ad", "upload_creative", "upload_image",
                "finalize_upload"}
SPEND_TYPES = {"create_campaign", "create_ad_set", "increase_budget", "increase_campaign_budget", "enable_ad_set",
               "enable_campaign"}
DEFAULT_SNAPSHOT_MAX_AGE_H = 6.0


def idempotency_key(account_key, cycle_id, action_type, target_id, params) -> str:
    stable = {k: v for k, v in (params or {}).items() if k not in ("account_total_daily_budget", "reason_text")}
    return sha256_hex(canonical_json([account_key, cycle_id, action_type, str(target_id), stable]))


def _grant_op(action_type: str, params: dict) -> str:
    if action_type == "pause_ad" and params.get("reason_code") == "migration_original":
        return "migration_original_pause"
    if action_type == "enable_ad" and params.get("reason_code") == "migration_rollback":
        return "migration_rollback"
    return action_type


def _evaluate(conn, account, action, rules, now, cycle_budget_delta, context, exclude_action=None):
    """Guard + call build + budget. Returns (guard_result, call|None, spend, reasons, needs_spec)."""
    a_type, params = action["action_type"], action.get("params") or {}
    g = validate_action(conn, account, action, rules, now, cycle_budget_delta)
    reasons = list(g.reasons)
    call, needs_spec, spend = None, False, {"daily": 0.0}
    try:
        call = build_call(account["platform"], account["config"], a_type, action["target_id"], params)
    except UnsupportedOperation as ex:
        g.allowed = False
        reasons.append(f"UNSUPPORTED: {ex}")
    except InvalidActionParams as ex:
        if a_type in CREATE_TYPES and not params.get("tool_input"):
            needs_spec = True
            reasons.append("awaiting concrete tool input (amb action specify) before it can be approved")
        else:
            g.allowed = False
            reasons.append(f"INVALID: {ex}")
    if g.allowed and not needs_spec and (a_type in SPEND_TYPES or a_type in ("create_campaign", "create_ad_set")):
        try:
            spend = spend_of(account["platform"], account["config"], a_type, params)
        except InvalidActionParams as ex:
            g.allowed = False
            reasons.append(f"budget check failed closed: {ex}")
        else:
            if a_type in ("increase_budget", "increase_campaign_budget"):
                spend["new_entity_budget"] = params.get("new_budget")
            elif a_type in ("create_campaign", "create_ad_set") and spend.get("daily"):
                spend["new_entity_budget"] = spend["daily"]
            snap, _sid, captured = latest_snapshot(conn, account["account_key"])
            if a_type in ("increase_budget", "decrease_budget") and spend["daily"] > 0 and snap is not None:
                # v1 guard already checked total limit with caller totals; budget engine re-checks from the snapshot
                pass
            ok, why, info = budget.check(conn, account, snap, spend, rules, captured, exclude_action)
            spend["check"] = info
            if not ok:
                g.allowed = False
                reasons.extend(why)
    return g, call, spend, reasons, needs_spec


def plan(conn, account_key: str, action_type: str, target_id: str, params: dict, rules: dict,
         cycle_id: str, reason: str = "", now: datetime | None = None, cycle_budget_delta: float = 0.0,
         context=None) -> dict:
    now = now or datetime.now(timezone.utc)
    params = params or {}
    account = get_account(conn, account_key)
    account["permissions"] = load_permissions(conn, account_key)
    ikey = idempotency_key(account_key, cycle_id, action_type, target_id, params)
    existing = conn.execute("SELECT * FROM actions WHERE idempotency_key=?", (ikey,)).fetchone()
    if existing:
        d = dict(existing)
        d["duplicate"] = True
        return d
    ctx = context.as_dict() if hasattr(context, "as_dict") else (context or {})
    action = {"account_key": account_key, "action_type": action_type, "target_id": str(target_id),
              "params": params, "cycle_id": cycle_id, "context": ctx}
    mode = ctx.get("mode") or settings.account_mode(conn, account_key)
    if mode == "autonomous":
        account["_check_capabilities"] = True
        account["_autonomous"] = True
    g, call, spend, reasons, needs_spec = _evaluate(conn, account, action, rules, now, cycle_budget_delta, ctx)
    if ctx.get("read_only") and g.allowed:
        g.allowed = False
        reasons.append(f"{ctx.get('workflow')} run is read-only")
    restr = set(ctx.get("restrictions") or ())
    if g.allowed and "no_new_tests" in restr and action_type in ("create_ad", "create_ad_set", "upload_creative",
                                                                  "upload_image", "enable_ad"):
        g.allowed = False
        reasons.append("emergency: new creative testing is suspended for this run")
    if g.allowed and "no_promotion" in restr and action_type in ("duplicate_ad_to_campaign", "recreate_ad"):
        g.allowed = False
        reasons.append("emergency: winner promotion is suspended for this run")
    if g.allowed and "no_scaling" in restr and action_type in ("increase_budget", "increase_campaign_budget"):
        g.allowed = False
        reasons.append("emergency: scaling is suspended for this run")
    grant_ok = mode == "autonomous" and _covers_grant(conn, account_key, _grant_op(action_type, params))
    requires_auth = g.requires_separate_auth and not grant_ok
    if not g.allowed:
        status = "blocked"
    elif mode == "dry_run":
        status = "simulated"
    elif needs_spec:
        status = "planned"
    elif mode == "autonomous" and not requires_auth:
        status = "approved"
    else:
        status = "planned"
    aid = uuid.uuid4().hex[:16]
    ts = now.isoformat()
    _snap, snap_id, _captured = latest_snapshot(conn, account_key)
    with tx(conn):
        conn.execute(
            "INSERT INTO actions(action_id,idempotency_key,account_key,cycle_id,action_type,target_id,tool_name,match_json,"
            "params_json,reason,status,block_reasons,requires_separate_auth,approved_by,created_at,updated_at,expires_at,"
            "run_id,config_hash,snapshot_id,spend_delta) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (aid, ikey, account_key, cycle_id, action_type, str(target_id), call["tool"] if call else None,
             json.dumps(call["match"]) if call else None, json.dumps(params), reason[:500], status,
             json.dumps(reasons), int(g.requires_separate_auth or needs_spec),
             ("autonomy-grant" if grant_ok and g.requires_separate_auth else "autonomous-policy") if status == "approved" else None,
             ts, ts, approved_ttl(rules, now) if status == "approved" else None,
             ctx.get("run_id"), config_hash(account["config"]), snap_id, float(spend.get("daily") or 0.0)))
        log_event(conn, f"action_{status}", f"{aid} {action_type} {target_id} {'; '.join(reasons)}", account_key)
    if status in ("approved", "planned") and not needs_spec and (spend.get("daily") or 0) > 0:
        budget.hold(conn, account_key, aid, ctx.get("run_id"), float(spend["daily"]))
    return dict(conn.execute("SELECT * FROM actions WHERE action_id=?", (aid,)).fetchone())


def _covers_grant(conn, key, op) -> bool:
    from ai_media_buyer.runtime import autonomy
    return autonomy.covers(conn, key, op)


def specify(conn, action_id: str, tool_input: dict, rules: dict, now: datetime | None = None) -> dict:
    """Attach the full proposed tool input to a planned create proposal; it is
    validated against the action schema, budget-checked and pinned in full."""
    now = now or datetime.now(timezone.utc)
    row = conn.execute("SELECT * FROM actions WHERE action_id=?", (action_id,)).fetchone()
    if not row:
        raise KeyError(action_id)
    if row["status"] != "planned" or row["match_json"]:
        raise ValueError("only planned proposals without a pinned call can be specified")
    params = json.loads(row["params_json"] or "{}")
    params["tool_input"] = tool_input
    account = get_account(conn, row["account_key"])
    account["permissions"] = load_permissions(conn, row["account_key"])
    action = {"account_key": row["account_key"], "action_type": row["action_type"], "target_id": row["target_id"],
              "params": params, "cycle_id": row["cycle_id"]}
    g, call, spend, reasons, needs_spec = _evaluate(conn, account, action, rules, now, 0.0, None, action_id)
    status = "blocked" if (not g.allowed or needs_spec or not call) else "planned"
    mode = settings.account_mode(conn, row["account_key"])
    if status == "planned" and mode == "autonomous" and (
            not g.requires_separate_auth or _covers_grant(conn, row["account_key"], _grant_op(row["action_type"], params))):
        status = "approved"
    with tx(conn):
        conn.execute("UPDATE actions SET params_json=?, tool_name=?, match_json=?, status=?, block_reasons=?, updated_at=?, "
                     "expires_at=?, approved_by=?, spend_delta=?, config_hash=? WHERE action_id=?",
                     (json.dumps(params), call["tool"] if call else None, json.dumps(call["match"]) if call else None,
                      status, json.dumps(reasons), now.isoformat(),
                      approved_ttl(rules, now) if status == "approved" else None,
                      "autonomy-grant" if status == "approved" else None, float(spend.get("daily") or 0.0),
                      config_hash(account["config"]), action_id))
        log_event(conn, f"action_specified_{status}", f"{action_id} {'; '.join(reasons)}", row["account_key"])
    if status in ("planned", "approved") and (spend.get("daily") or 0) > 0:
        budget.hold(conn, row["account_key"], action_id, row["run_id"], float(spend["daily"]))
    return dict(conn.execute("SELECT * FROM actions WHERE action_id=?", (action_id,)).fetchone())


def approve(conn, action_id: str, approver: str, rules: dict, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    with tx(conn):
        row = conn.execute("SELECT * FROM actions WHERE action_id=?", (action_id,)).fetchone()
        if not row:
            raise KeyError(action_id)
        if row["status"] != "planned":
            raise ValueError(f"only planned actions can be approved (status={row['status']})")
        if not row["match_json"]:
            raise ValueError("this proposal has no concrete tool input yet; run `amb action specify` first")
        if settings.account_mode(conn, row["account_key"]) == "dry_run":
            raise ValueError("account is in dry_run mode; switch to supervised first")
        if settings.kill_switch_active(conn, row["account_key"]):
            raise ValueError("kill switch active")
        acct = get_account(conn, row["account_key"])
        if row["config_hash"] and row["config_hash"] != config_hash(acct["config"]):
            raise ValueError("account configuration changed since this action was planned; re-plan it")
        conn.execute("UPDATE actions SET status='approved', approved_by=?, updated_at=?, expires_at=? WHERE action_id=?",
                     (approver, now.isoformat(), approved_ttl(rules, now), action_id))
        log_event(conn, "action_approved", f"{action_id} by {approver}", row["account_key"])
    return dict(conn.execute("SELECT * FROM actions WHERE action_id=?", (action_id,)).fetchone())


def _expire(conn, row, now, why):
    conn.execute("UPDATE actions SET status='expired', block_reasons=?, updated_at=? WHERE action_id=?",
                 (json.dumps([why]), now.isoformat(), row["action_id"]))
    conn.execute("UPDATE budget_reservations SET status='released', updated_at=? WHERE action_id=? AND status='held'",
                 (now.isoformat(), row["action_id"]))


def _revalidate(conn, row, rules, now) -> str | None:
    """Fresh-state re-check right before dispatch. Returns a refusal reason or None."""
    acct = get_account(conn, row["account_key"])
    if row["config_hash"] and row["config_hash"] != config_hash(acct["config"]):
        return "account configuration changed after approval"
    snap, snap_id, captured = latest_snapshot(conn, row["account_key"])
    max_age = float((rules or {}).get("snapshot_max_age_hours", DEFAULT_SNAPSHOT_MAX_AGE_H))
    ctx = {}
    if row["run_id"]:
        from ai_media_buyer.runtime import context as rc
        try:
            c = rc.load(conn, row["run_id"])
        except (KeyError, ValueError) as ex:
            return f"execution context invalid: {ex}"
        ctx = c.as_dict()
        if not c.writes_allowed:
            return f"execution context does not allow writes (mode={c.mode}, read_only={c.read_only})"
        max_age = c.snapshot_max_age_hours
    from ai_media_buyer.runtime.context import snapshot_is_fresh
    if row["action_type"] not in ("upload_creative", "upload_image", "finalize_upload") and \
            not snapshot_is_fresh(captured, max_age, now):
        return f"latest platform snapshot is stale or missing (older than {max_age}h); refresh before dispatch"
    params = json.loads(row["params_json"] or "{}")
    acct["permissions"] = load_permissions(conn, row["account_key"])
    action = {"account_key": row["account_key"], "action_type": row["action_type"], "target_id": row["target_id"],
              "params": params, "cycle_id": None, "context": ctx}
    g, call, _spend, reasons, needs_spec = _evaluate(conn, acct, action, rules or {}, now, 0.0, ctx, row["action_id"])
    if not g.allowed or needs_spec or not call:
        return "revalidation failed: " + "; ".join(reasons)
    if canonical_json(call["match"]) != canonical_json(json.loads(row["match_json"])):
        return "revalidation produced a different call than the approved one"
    return None


def _lock_ok(conn, row, now) -> str | None:
    lk = conn.execute("SELECT owner, expires_at, run_id FROM locks WHERE lock_key=?",
                      (f"account:{row['account_key']}",)).fetchone()
    live = lk and datetime.fromisoformat(lk["expires_at"]) > now
    if row["run_id"]:
        if not live or lk["run_id"] != row["run_id"]:
            return "the run that planned this action no longer holds the account lock"
    elif live:
        return "another run holds this account's lock"
    return None


def authorize_tool_call(conn, tool_name: str, tool_input: dict, account_id: str | None,
                        now: datetime | None = None, rules: dict | None = None) -> tuple[bool, str, str | None]:
    """Called by the PreToolUse hook. Finds one approved, unexpired,
    undispatched action whose tool and pinned parameters match, re-validates
    it against fresh state, and marks it dispatched atomically (single use)."""
    now = now or datetime.now(timezone.utc)
    if settings.kill_switch_active(conn):
        return False, "global kill switch active", None
    if not account_id:
        return False, "could not determine target ad account from tool input", None
    from ai_media_buyer.adapters.capabilities import split_tool

    platform, short = split_tool(tool_name)
    if platform not in ("meta", "tiktok"):
        return False, "not a recognised ad-platform tool", None
    if rules is None:
        from ai_media_buyer.validation.schema import load_rules
        rules = load_rules()
    refusal = None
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
                _expire(conn, row, now, "approval expired before dispatch")
                continue
            if not input_matches(json.loads(row["match_json"] or "{}"), tool_input):
                continue
            if settings.kill_switch_active(conn, row["account_key"]):
                return False, "account kill switch active", None
            if settings.account_mode(conn, row["account_key"]) == "dry_run":
                return False, "account is in dry_run mode", None
            acct = conn.execute("SELECT status FROM accounts WHERE account_key=?", (row["account_key"],)).fetchone()
            if acct["status"] != "active":
                return False, "account suspended", None
            why = _lock_ok(conn, row, now) or _revalidate(conn, row, rules, now)
            if why:
                refusal = why
                if "configuration changed" in why:
                    _expire(conn, row, now, why)
                continue
            conn.execute("UPDATE actions SET status='dispatched', revalidated_at=?, updated_at=? WHERE action_id=?",
                         (now.isoformat(), now.isoformat(), row["action_id"]))
            log_event(conn, "action_dispatched", row["action_id"], row["account_key"])
            return True, f"matches approved action {row['action_id']} (revalidated)", row["action_id"]
    return False, refusal or "no approved, unexpired action matches this exact tool call", None


def complete(conn, action_id: str, success: bool, result: dict | None = None, now: datetime | None = None) -> dict:
    """Record the verified outcome. Callers must verify by reading the entity
    back from the platform before passing success=True."""
    now = now or datetime.now(timezone.utc)
    result = result or {}
    ts = now.isoformat()
    with tx(conn):
        row = conn.execute("SELECT * FROM actions WHERE action_id=?", (action_id,)).fetchone()
        if not row:
            raise KeyError(action_id)
        if row["status"] != "dispatched":
            raise ValueError(f"action is {row['status']}, not dispatched")
        key, a_type, target = row["account_key"], row["action_type"], row["target_id"]
        params = json.loads(row["params_json"] or "{}")
        if success and a_type in ("duplicate_ad_to_campaign", "recreate_ad") and not result.get("new_ad_id"):
            raise ValueError("duplicate/recreate completion requires the verified new_ad_id in --result")
        if success and a_type == "create_campaign" and not result.get("new_campaign_id"):
            raise ValueError("create_campaign completion requires the verified new_campaign_id")
        status = "executed" if success else "failed"
        conn.execute("UPDATE actions SET status=?, result_json=?, updated_at=?, verified_at=? WHERE action_id=?",
                     (status, json.dumps(result)[:8000], ts, ts if success else None, action_id))
        conn.execute("UPDATE budget_reservations SET status=?, updated_at=? WHERE action_id=? AND status='held'",
                     ("committed" if success else "released", ts, action_id))
        if success and a_type in ("increase_budget", "decrease_budget", "increase_campaign_budget", "decrease_campaign_budget"):
            conn.execute("INSERT INTO budget_changes VALUES (?,?,?,?,?,?)",
                         (key, target, params.get("old_budget"), params.get("new_budget"), ts, action_id))
        if success and a_type == "create_campaign":
            from ai_media_buyer.discovery.campaigns import register_created
            role = params.get("role") or ("CBO_SCALING" if params.get("budget_type") == "CBO" else "ABO_TESTING")
            register_created(conn, key, str(result["new_campaign_id"]), role, params.get("name", ""))
        if a_type in ("duplicate_ad_to_campaign", "recreate_ad"):
            method = "duplicate" if a_type == "duplicate_ad_to_campaign" else "recreate"
            dest_group = params.get("destination_ad_set_id") or (params.get("tool_input") or {}).get("adgroup_id")
            if success:
                new_id = str(result["new_ad_id"])
                conn.execute(
                    "INSERT INTO migration_registry(account_key,original_ad_id,duplicated_ad_id,destination_ad_set_id,"
                    "duplicated_at,status,updated_at,original_campaign_id,original_ad_set_id,destination_campaign_id,"
                    "duplication_method,rollback_status,failure_count) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,0) "
                    "ON CONFLICT(account_key,original_ad_id) DO UPDATE SET duplicated_ad_id=excluded.duplicated_ad_id, "
                    "destination_ad_set_id=excluded.destination_ad_set_id, duplicated_at=excluded.duplicated_at, "
                    "status=excluded.status, duplication_method=excluded.duplication_method, updated_at=excluded.updated_at",
                    (key, target, new_id, str(dest_group) if dest_group else None, ts, "MIGRATION_PENDING", ts,
                     params.get("campaign_id"), params.get("ad_set_id"), params.get("destination_campaign_id"),
                     method, "none"))
                conn.execute(
                    "INSERT INTO ad_state(account_key,ad_id,migration_state,migrated_ad_id,updated_at) VALUES (?,?,?,?,?) "
                    "ON CONFLICT(account_key,ad_id) DO UPDATE SET migration_state=excluded.migration_state, "
                    "migrated_ad_id=excluded.migrated_ad_id, updated_at=excluded.updated_at",
                    (key, target, "MIGRATION_PENDING", new_id, ts))
            else:
                # the original winner stays active; record the failure for safe retry
                conn.execute(
                    "INSERT INTO migration_failures(account_key,original_ad_id,action_id,failed_at,detail) VALUES (?,?,?,?,?)",
                    (key, target, action_id, ts, json.dumps(result)[:2000]))
        if success and a_type == "pause_ad" and params.get("reason_code") == "migration_original":
            conn.execute("INSERT INTO migration_pauses VALUES (?,?,?,?)", (key, target, ts, action_id))
            conn.execute("UPDATE ad_state SET migration_state='MIGRATION_COMPLETE', updated_at=? "
                         "WHERE account_key=? AND ad_id=?", (ts, key, target))
            conn.execute("UPDATE migration_registry SET status='MIGRATION_COMPLETE', original_paused_at=?, "
                         "rollback_status='monitoring', updated_at=? WHERE account_key=? AND original_ad_id=?",
                         (ts, ts, key, target))
        if success and a_type == "enable_ad" and params.get("reason_code") == "migration_rollback":
            conn.execute("UPDATE migration_registry SET status='ROLLED_BACK', rollback_status='rolled_back', updated_at=? "
                         "WHERE account_key=? AND original_ad_id=?", (ts, key, target))
            conn.execute("UPDATE ad_state SET migration_state='ROLLED_BACK', updated_at=? WHERE account_key=? AND ad_id=?",
                         (ts, key, target))
        log_event(conn, f"action_{status}", action_id, key)
    return dict(conn.execute("SELECT * FROM actions WHERE action_id=?", (action_id,)).fetchone())


def reconcile(conn, action_id: str, observed_applied: bool, observed: dict | None = None,
              now: datetime | None = None) -> dict:
    """Resolve a `dispatched` action whose outcome was never recorded (crash,
    timeout) by reading the platform: if the change is present it is
    completed as executed, otherwise marked failed so a retry is allowed."""
    row = conn.execute("SELECT status FROM actions WHERE action_id=?", (action_id,)).fetchone()
    if not row:
        raise KeyError(action_id)
    if row["status"] not in ("dispatched", "needs_reconcile"):
        raise ValueError(f"only dispatched actions need reconciliation (status={row['status']})")
    res = dict(observed or {})
    res["reconciled"] = True
    return complete(conn, action_id, observed_applied, res, now)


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
