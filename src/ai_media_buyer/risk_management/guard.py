"""Mandatory validation for every proposed advertising write.

`validate_action` is the single gate. The PreToolUse hook additionally
refuses any ad-platform write tool call that does not match an action this
gate approved, so prompt text alone can never authorize a write.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from ai_media_buyer.constants import FORBIDDEN_ACTIONS, SEPARATE_AUTH_ACTIONS
from ai_media_buyer.storage import settings

KNOWN_ACTIONS = {
    "pause_ad", "pause_ad_set", "increase_budget", "decrease_budget", "increase_campaign_budget",
    "decrease_campaign_budget", "duplicate_ad_to_campaign", "recreate_ad", "create_ad", "create_ad_set",
    "create_campaign", "upload_creative", "upload_image", "finalize_upload", "enable_ad", "enable_ad_set",
    "enable_campaign", *SEPARATE_AUTH_ACTIONS,
}
BUDGET_ACTIONS = {"increase_budget", "decrease_budget", "increase_campaign_budget", "decrease_campaign_budget"}
# actions on an EXISTING entity: its lineage must be verified against the
# latest platform snapshot and its campaign must be managed
EXISTING_ENTITY_ACTIONS = {"pause_ad", "pause_ad_set", "increase_budget", "decrease_budget",
                           "increase_campaign_budget", "decrease_campaign_budget", "enable_ad", "enable_ad_set",
                           "enable_campaign", "duplicate_ad_to_campaign", "recreate_ad"}
MANAGED_MODIFY_ROLES = {"ABO_TESTING", "CBO_SCALING"}


def latest_snapshot(conn, account_key: str):
    row = conn.execute("SELECT id, captured_at, snapshot_json FROM performance_snapshots WHERE account_key=? "
                       "ORDER BY id DESC LIMIT 1", (account_key,)).fetchone()
    if not row:
        return None, None, None
    return json.loads(row["snapshot_json"]), row["id"], row["captured_at"]


def lineage(snapshot: dict | None, entity_id: str) -> dict | None:
    """Where an entity lives according to the platform snapshot (never
    according to caller-supplied params)."""
    if not snapshot:
        return None
    eid = str(entity_id)
    for a in snapshot.get("ads") or []:
        if str(a.get("ad_id")) == eid:
            return {"level": "ad", "campaign_id": str(a.get("campaign_id")), "ad_set_id": str(a.get("ad_set_id")),
                    "family": a.get("family")}
    for s in snapshot.get("ad_sets") or []:
        if str(s.get("ad_set_id")) == eid:
            return {"level": "ad_set", "campaign_id": str(s.get("campaign_id")), "ad_set_id": eid,
                    "family": s.get("family")}
    for c in snapshot.get("campaigns") or []:
        if str(c.get("campaign_id")) == eid:
            return {"level": "campaign", "campaign_id": eid, "ad_set_id": None, "family": c.get("family")}
    return None


@dataclass
class GuardResult:
    allowed: bool
    requires_separate_auth: bool = False
    reasons: list = field(default_factory=list)


def _hours_since(ts: str, now: datetime) -> float:
    return (now - datetime.fromisoformat(ts)).total_seconds() / 3600


def validate_action(conn, account: dict, action: dict, rules: dict, now: datetime | None = None,
                    cycle_budget_delta: float = 0.0) -> GuardResult:
    """account: row from accounts.get_account; action: planned action dict with
    keys action_type, account_key, target_id, params."""
    now = now or datetime.now(timezone.utc)
    cfg = account["config"]
    key = account["account_key"]
    r = GuardResult(True)
    a_type = action.get("action_type")
    params = action.get("params") or {}

    def block(msg):
        r.allowed = False
        r.reasons.append(msg)

    # 1. account isolation: the action must target exactly this account
    if action.get("account_key") != key:
        block("account mismatch: action targets a different account")
    if params.get("account_id") and str(params["account_id"]) != cfg["account_id"]:
        block("account mismatch in params")
    # 2. global / account state
    if settings.kill_switch_active(conn, key):
        block("kill switch active")
    if account.get("status") != "active":
        block("account suspended")
    # 3. action type
    if a_type not in KNOWN_ACTIONS:
        block(f"unknown action type {a_type}")
    if a_type in FORBIDDEN_ACTIONS:
        block(f"{a_type} is never performed by this agent")
    perms = account.get("permissions") or {}
    if a_type in set(perms.get("never", [])):
        block(f"{a_type} is forbidden by account permissions")
    if a_type in SEPARATE_AUTH_ACTIONS or a_type in set(perms.get("require_approval", [])):
        r.requires_separate_auth = True
    allowed_list = perms.get("allowed_actions")
    if allowed_list is not None and a_type not in allowed_list and not r.requires_separate_auth:
        r.requires_separate_auth = True
        r.reasons.append(f"{a_type} not in allowed_actions; needs approval")
    # 4. protected entities
    structure = cfg.get("structure", {})
    protected = set(map(str, structure.get("protected_entity_ids", [])))
    lineage = {str(action.get("target_id", "")), str(params.get("ad_set_id", "")), str(params.get("campaign_id", ""))}
    if protected & lineage:
        if a_type in ("pause_ad", "pause_ad_set", "decrease_budget", "deactivate_protected"):
            block("target is a protected entity; requires separate authorization (deactivate_protected)")
        elif a_type not in ("duplicate_ad_to_campaign",):  # copying a protected winner out is read-only for it
            block("target is a protected entity and may not be modified")
    # 4b. V2 ownership / managed-campaign / capability / execution context
    _v2_checks(conn, account, action, rules, now, r, block)
    # 5. budgets
    if a_type in BUDGET_ACTIONS and a_type in ("increase_budget", "decrease_budget"):
        bl = cfg["budget_limits"]
        old, new = params.get("old_budget"), params.get("new_budget")
        if not isinstance(old, (int, float)) or not isinstance(new, (int, float)) or new <= 0:
            block("budget action requires numeric old_budget and new_budget")
        else:
            if new > bl["max_daily_budget_per_entity"]:
                block(f"new budget {new} exceeds per-entity limit {bl['max_daily_budget_per_entity']}")
            platform = account["platform"]
            max_pct = min(rules["scaling"][platform]["max_pct"], bl.get("max_single_increase_pct", 100))
            if a_type == "increase_budget":
                if new <= old:
                    block("increase_budget must increase")
                elif (new - old) / old * 100 > max_pct + 1e-9:
                    block(f"increase {(new - old) / old * 100:.1f}% exceeds max {max_pct}%")
                total_now = params.get("account_total_daily_budget")
                if not isinstance(total_now, (int, float)):
                    block("account_total_daily_budget unknown; cannot verify total limit")
                elif total_now + cycle_budget_delta + (new - old) > bl["max_total_daily_budget"]:
                    block("account total daily budget limit would be exceeded")
            if a_type == "decrease_budget" and new >= old:
                block("decrease_budget must decrease")
            last = conn.execute("SELECT MAX(changed_at) FROM budget_changes WHERE account_key=? AND entity_id=?",
                                (key, str(action.get("target_id")))).fetchone()[0]
            min_days = rules["scaling"]["min_days_between_budget_changes"]
            if last and _hours_since(last, now) < min_days * 24:
                block(f"budget changed less than {min_days} days ago")
            if params.get("in_learning"):
                block("entity is in learning phase; budget change would reset learning")
    # 6. migration pause rate limit + engine-recorded stage B PASS
    target = str(action.get("target_id"))
    if a_type == "pause_ad" and params.get("reason_code") == "migration_original":
        hours = rules["migration"]["max_migration_pauses_per_account_per_hours"]
        last = conn.execute("SELECT MAX(paused_at) FROM migration_pauses WHERE account_key=?", (key,)).fetchone()[0]
        if last and _hours_since(last, now) < hours:
            block(f"only one migration pause per account per {hours}h")
        mr = conn.execute("SELECT status, last_evaluation_json FROM migration_registry WHERE account_key=? AND original_ad_id=?",
                          (key, target)).fetchone()
        ev = json.loads(mr["last_evaluation_json"]) if mr and mr["last_evaluation_json"] else {}
        if not mr or mr["status"] != "MIGRATION_PENDING" or ev.get("result") != "PASS":
            block("engine has no recorded stage-B PASS for this migration")
    # 7. prerequisites come from the engine's own stored verdicts, never from caller params
    if a_type == "pause_ad" and params.get("reason_code") not in ("migration_original",):
        st = conn.execute("SELECT classification, last_verdict_json FROM ad_state WHERE account_key=? AND ad_id=?",
                          (key, target)).fetchone()
        verdict = json.loads(st["last_verdict_json"]) if st and st["last_verdict_json"] else {}
        if params.get("reason_code") != "performance":
            block("pause_ad needs reason_code performance or migration_original")
        if not st or st["classification"] != "CONFIRMED_LOSER" or not verdict.get("pause_allowed"):
            block("performance pause requires an engine-recorded CONFIRMED_LOSER verdict that allows pausing")
    if a_type == "duplicate_ad_to_campaign":
        st = conn.execute("SELECT classification FROM ad_state WHERE account_key=? AND ad_id=?", (key, target)).fetchone()
        if not st or st["classification"] not in ("VALIDATED_WINNER", "SCALING_WINNER"):
            block("duplication requires an engine-recorded validated winner")
        if conn.execute("SELECT 1 FROM migration_registry WHERE account_key=? AND original_ad_id=?", (key, target)).fetchone():
            block("ad was already duplicated")
    if a_type in BUDGET_ACTIONS and isinstance(params.get("old_budget"), (int, float)):
        snap = conn.execute("SELECT snapshot_json FROM performance_snapshots WHERE account_key=? ORDER BY id DESC LIMIT 1",
                            (key,)).fetchone()
        if not snap:
            block("no engine snapshot to verify the current budget against")
        else:
            sj = json.loads(snap[0])
            known = {str(c.get("campaign_id")): c.get("daily_budget") for c in sj.get("campaigns", [])}
            known.update({str(a.get("ad_set_id")): a.get("daily_budget") for a in sj.get("ad_sets", [])})
            if known.get(target) is None or abs(float(known[target]) - float(params["old_budget"])) > 0.005:
                block("old_budget does not match the budget in the latest engine snapshot")
            if params.get("account_total_daily_budget") is not None and sj.get("account_total_daily_budget") is not None \
                    and float(params["account_total_daily_budget"]) < float(sj["account_total_daily_budget"]):
                block("account_total_daily_budget understated versus the latest snapshot")
    if a_type == "pause_ad" and params.get("reason_code") == "migration_original" and not perms.get("allow_autonomous_migration_pause"):
        r.requires_separate_auth = True
        r.reasons.append("pausing an original ABO winner needs approval unless autonomous migration is authorized")
    if a_type in ("pause_ad", "pause_ad_set") and params.get("last_active_in_group"):
        r.requires_separate_auth = True
        r.reasons.append("would pause the last active ad in its group; needs approval")
    if a_type == "create_campaign" and params.get("budget_type") == "CBO" and not structure.get("allow_create_cbo"):
        block("account does not allow automatic CBO campaign creation")
    # 8. per-cycle cap
    cap = perms.get("max_actions_per_cycle")
    if cap and action.get("cycle_id"):
        n = conn.execute("SELECT COUNT(*) FROM actions WHERE account_key=? AND cycle_id=? AND status NOT IN "
                         "('blocked','simulated','expired')", (key, action["cycle_id"])).fetchone()[0]
        if n >= cap:
            block(f"max_actions_per_cycle {cap} reached")
    return r


def _v2_checks(conn, account, action, rules, now, r, block):
    from ai_media_buyer.discovery.campaigns import managed_role

    key = account["account_key"]
    a_type = action.get("action_type")
    params = action.get("params") or {}
    target = str(action.get("target_id"))
    ctx = action.get("context") or {}
    if ctx:
        if ctx.get("account_key") not in (None, key):
            block("execution context belongs to a different account")
        if ctx.get("kill_switch"):
            block("execution context: kill switch was active when the run started")
    snap, snap_id, captured = latest_snapshot(conn, key)
    if a_type in EXISTING_ENTITY_ACTIONS:
        lin = lineage(snap, target)
        if lin is None and a_type in ("increase_campaign_budget", "decrease_campaign_budget", "enable_campaign"):
            lin = {"level": "campaign", "campaign_id": target} if managed_role(conn, key, target) else None
        if lin is None:
            block("target entity not found in this account's latest platform snapshot; ownership unverified")
        else:
            for k in ("campaign_id", "ad_set_id"):
                if params.get(k) not in (None, "") and lin.get(k) not in (None, "None") and str(params[k]) != lin[k]:
                    block(f"params.{k} disagrees with the platform snapshot")
            role = managed_role(conn, key, lin["campaign_id"])
            if a_type in ("duplicate_ad_to_campaign", "recreate_ad"):
                if role != "ABO_TESTING" and not (params.get("legacy_copy_authorized") and role is None):
                    block("winner source campaign is not a registered ABO_TESTING campaign")
            elif role not in MANAGED_MODIFY_ROLES:
                block(f"campaign {lin['campaign_id']} is not a managed ABO_TESTING/CBO_SCALING campaign "
                      "(unknown, unmanaged and legacy campaigns are protected)")
    if a_type in ("create_ad_set", "create_ad"):
        spec = params.get("tool_input") or {}
        parent_c = spec.get("campaign_id")
        parent_g = spec.get("ad_set_id") or spec.get("adgroup_id")
        if parent_c is not None and managed_role(conn, key, parent_c) not in MANAGED_MODIFY_ROLES:
            block(f"parent campaign {parent_c} is not a managed campaign of this account")
        if parent_g is not None:
            lin = lineage(snap, parent_g)
            pending = conn.execute("SELECT 1 FROM actions WHERE account_key=? AND status='executed' AND "
                                   "json_extract(result_json,'$.new_ad_set_id')=?", (key, str(parent_g))).fetchone()
            if lin is None and not pending:
                block(f"parent group {parent_g} not found in this account's snapshot or verified creations")
            elif lin is not None and managed_role(conn, key, lin["campaign_id"]) not in MANAGED_MODIFY_ROLES:
                block(f"parent group {parent_g} belongs to an unmanaged campaign")
    if a_type == "duplicate_ad_to_campaign" and params.get("destination_ad_set_id"):
        dest = str(params["destination_ad_set_id"])
        lin = lineage(snap, dest)
        if lin is None or managed_role(conn, key, lin["campaign_id"]) != "CBO_SCALING":
            block("destination group is not inside a managed CBO_SCALING campaign of this account")
    if a_type == "recreate_ad":
        dest = str((params.get("tool_input") or {}).get("adgroup_id") or "")
        lin = lineage(snap, dest)
        if lin is None or managed_role(conn, key, lin["campaign_id"]) != "CBO_SCALING":
            block("recreation destination group is not inside a managed CBO_SCALING campaign")
        if conn.execute("SELECT 1 FROM migration_registry WHERE account_key=? AND original_ad_id=?", (key, target)).fetchone():
            block("ad was already migrated")
        st = conn.execute("SELECT classification FROM ad_state WHERE account_key=? AND ad_id=?", (key, target)).fetchone()
        if not st or st["classification"] not in ("VALIDATED_WINNER", "SCALING_WINNER"):
            block("recreation requires an engine-recorded validated winner")
    # runtime capability state (autonomous runs need VERIFIED_AUTONOMOUS)
    if account.get("_check_capabilities"):
        from ai_media_buyer.adapters import runtime_caps
        op = a_type if account["platform"] != "tiktok" else f"{a_type}__{'sp' if params.get('family') == 'smart_plus' else 'std'}"
        ok, why = runtime_caps.check_write(conn, account["platform"], account["config"]["account_id"], op,
                                           autonomous=bool(account.get("_autonomous")))
        if not ok:
            block(why)


# Conservative defaults until the user stores explicit permissions: only
# bounded pauses, budget changes and winner duplication may ever run
# unattended; any creation/upload needs a human approval.
DEFAULT_PERMISSIONS = {
    "allowed_actions": ["pause_ad", "increase_budget", "decrease_budget", "duplicate_ad_to_campaign"],
    "require_approval": ["create_campaign", "create_ad_set", "create_ad", "upload_creative", "enable_ad", "pause_ad_set"],
    "never": ["billing_change", "delete_asset"],
    "max_actions_per_cycle": 25,
    "allow_autonomous_migration_pause": False,
    "allow_daily_migration": False,
}


def load_permissions(conn, account_key: str) -> dict:
    raw = settings.get(conn, "permissions", account_key)
    return json.loads(raw) if raw else dict(DEFAULT_PERMISSIONS)


def approved_ttl(rules: dict, now: datetime) -> str:
    return (now + timedelta(hours=rules.get("approved_action_ttl_hours", 24))).isoformat()
