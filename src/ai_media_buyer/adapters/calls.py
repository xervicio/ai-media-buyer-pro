"""Build the exact MCP tool call for an approved action (V2 section 19).

Every action has an action-specific schema. The returned `match` pins the
COMPLETE tool input (strict): the PreToolUse hook refuses the call if any
pinned value differs or any extra non-bookkeeping field is present, so an
approved 10% budget increase cannot run as 50%, a create cannot gain a new
targeting field, and the account ID always comes from the stored account
configuration - never from caller-supplied parameters.

TikTok entities are routed by family: `standard` entities go through the
generic `tool_execute` gateway with the inner standard API tool, `smart_plus`
entities through the dedicated Smart+ tools. A standard entity is never sent
to a Smart+ tool. Budget changes on a CBO campaign target the campaign-level
operation; ad-group budget changes under a CBO campaign are refused.
"""
from __future__ import annotations

import json
import math

from ai_media_buyer.adapters.capabilities import TIKTOK, tool_for


class UnsupportedOperation(Exception):
    pass


class InvalidActionParams(Exception):
    pass


def to_minor(amount: float, factor: int) -> int:
    return int(round(amount * factor))


def _num(v, what: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise InvalidActionParams(f"{what} must be a finite number")
    if v < 0:
        raise InvalidActionParams(f"{what} must not be negative")
    return float(v)


# ------------------------------------------------------------ create schemas
# allowed: keys the caller may set (the account key is always injected and may
# not be supplied). required: keys that must be present. Anything else is
# rejected before planning, and the full input is pinned afterwards.
META_SCHEMAS = {
    "create_campaign": {
        "required": {"campaign_name", "objective", "buying_type"},
        "allowed": {"campaign_name", "objective", "buying_type", "special_ad_categories", "special_ad_category_country",
                    "campaign_daily_budget", "campaign_bid_strategy", "campaign_start_time", "campaign_stop_time",
                    "promoted_object", "adlabels", "source_campaign_id"},
        "forbidden": {"campaign_lifetime_budget": "lifetime budgets are not supported by the exposure planner",
                      "campaign_spend_cap": "spend caps are not managed by this plugin"},
    },
    "create_ad_set": {
        "required": {"campaign_id", "ad_set_name", "billing_event", "optimization_goal", "targeting"},
        "allowed": {"campaign_id", "ad_set_name", "billing_event", "optimization_goal", "targeting", "promoted_object",
                    "daily_budget", "bid_strategy", "bid_amount", "bid_constraints", "destination_type",
                    "attribution_spec", "start_time", "end_time", "dsa_beneficiary", "dsa_payor",
                    "regional_regulation_identities", "regional_regulated_categories",
                    "advantage_audience_off_reason", "source_adset_id", "adlabels", "pacing_type"},
        "forbidden": {"lifetime_budget": "lifetime budgets are not supported by the exposure planner",
                      "daily_min_spend_target": "spend targets are not managed by this plugin"},
    },
    "create_ad": {
        "required": {"ad_set_id", "ad_name", "creative"},
        "allowed": {"ad_set_id", "ad_name", "creative", "source_ad_id", "tracking_specs", "conversion_domain",
                    "adlabels", "advantage_plus_creative_defaults", "advantage_plus_creative_opt_out_features"},
        "forbidden": {"adset_spec": "inline ad set creation bypasses ad-set budget validation"},
    },
    "upload_creative": {
        "required": {"file_name", "mime_type", "file_size"},
        "allowed": {"file_name", "mime_type", "file_size"},
    },
    "finalize_upload": {
        "required": {"completion_token"},
        "allowed": {"completion_token"},
    },
}

TIKTOK_STD_SCHEMAS = {
    "create_campaign": {
        "inner": "campaign_create",
        "required": {"objective_type", "campaign_name", "budget_mode", "operation_status"},
        "allowed": {"objective_type", "campaign_name", "budget_mode", "budget", "budget_optimize_on", "operation_status",
                    "request_id", "special_industries"},
    },
    "create_ad_set": {
        "inner": "adgroup_create",
        "required": {"campaign_id", "adgroup_name", "budget_mode", "schedule_type", "schedule_start_time",
                     "optimization_goal", "billing_event", "pacing", "operation_status"},
        "allowed": {"campaign_id", "adgroup_name", "budget_mode", "budget", "schedule_type", "schedule_start_time",
                    "schedule_end_time", "optimization_goal", "optimization_event", "billing_event", "pacing",
                    "pixel_id", "placement_type", "placements", "location_ids", "bid_type", "bid_price",
                    "conversion_bid_price", "deep_bid_type", "age_groups", "gender", "languages", "operation_status",
                    "promotion_type", "request_id", "audience_ids", "excluded_audience_ids", "interest_category_ids",
                    "identity_id", "identity_type"},
    },
    "create_ad": {
        "inner": "ad_create",
        "required": {"adgroup_id", "creatives"},
        "allowed": {"adgroup_id", "creatives", "request_id"},
    },
    "recreate_ad": {
        "inner": "ad_create",
        "required": {"adgroup_id", "creatives"},
        "allowed": {"adgroup_id", "creatives", "request_id"},
    },
    "upload_creative": {
        "inner": "file_video_ad_upload",
        "required": {"upload_type"},
        "allowed": {"upload_type", "video_url", "file_id", "video_id", "file_name", "video_signature", "flaw_detect",
                    "auto_fix_enabled", "auto_bind_enabled"},
    },
    "upload_image": {
        "inner": "file_image_ad_upload",
        "required": {"upload_type"},
        "allowed": {"upload_type", "image_url", "file_id", "file_name", "image_signature"},
    },
}

# Smart+ create tools are exposed directly; their large schemas are recorded
# at runtime. Here we require the parent and pin the whole input.
TIKTOK_SP_REQUIRED = {
    "create_campaign": {"campaign_name"},
    "create_ad_set": {"campaign_id"},
    "create_ad": {"adgroup_id"},
    "recreate_ad": {"adgroup_id"},
}

TIKTOK_FAMILIES = ("standard", "smart_plus")
TIKTOK_GATEWAY = TIKTOK + "tool_execute"


def _check_spec(spec, schema: dict, acct_key: str, action_type: str) -> dict:
    if not isinstance(spec, dict) or not spec:
        raise InvalidActionParams(f"{action_type} needs params.tool_input with the full proposed tool input")
    if acct_key in spec:
        raise InvalidActionParams(f"{acct_key} may not be supplied; it is injected from the account configuration")
    for k, why in (schema.get("forbidden") or {}).items():
        if k in spec:
            raise InvalidActionParams(f"{k} is not allowed: {why}")
    allowed = schema.get("allowed")
    if allowed is not None:
        extra = set(spec) - allowed
        if extra:
            raise InvalidActionParams(f"fields not allowed for {action_type}: {sorted(extra)}")
    missing = set(schema.get("required") or ()) - set(spec)
    if missing:
        raise InvalidActionParams(f"{action_type} is missing required fields: {sorted(missing)}")
    return spec


def _jsonish(v):
    if isinstance(v, str) and v.strip()[:1] in "{[":
        try:
            return json.loads(v)
        except ValueError:
            return v
    return v


# ------------------------------------------------------- spend extraction
BUDGET_CHANGE = ("increase_budget", "decrease_budget", "increase_campaign_budget", "decrease_campaign_budget")


def spend_of(platform: str, account_cfg: dict, action_type: str, params: dict) -> dict:
    """Daily planning exposure (major currency units) that an action adds,
    and the level it lives at, so the budget engine counts CBO budgets at
    campaign level only. Raises InvalidActionParams when exposure cannot be
    determined (fail closed)."""
    params = params or {}
    spec = params.get("tool_input") or {}
    factor = account_cfg.get("currency_minor_unit_factor", 100)
    if action_type in BUDGET_CHANGE:
        old = _num(params.get("old_budget"), "old_budget")
        new = _num(params.get("new_budget"), "new_budget")
        return {"daily": new - old, "level": "campaign" if "campaign" in action_type else "ad_set"}
    if platform == "meta":
        if action_type == "create_campaign":
            v = spec.get("campaign_daily_budget")
            return {"daily": _num(v, "campaign_daily_budget") / factor if v is not None else 0.0,
                    "level": "campaign", "cbo": v is not None}
        if action_type == "create_ad_set":
            v = spec.get("daily_budget")
            return {"daily": _num(v, "daily_budget") / factor if v is not None else 0.0, "level": "ad_set"}
    if platform == "tiktok" and action_type in ("create_campaign", "create_ad_set"):
        mode = spec.get("budget_mode")
        if mode == "BUDGET_MODE_TOTAL":
            raise InvalidActionParams("lifetime (BUDGET_MODE_TOTAL) budgets are not supported by the exposure planner")
        v = spec.get("budget") if mode in ("BUDGET_MODE_DAY", None) else None
        if action_type == "create_campaign":
            return {"daily": _num(v, "budget") if v is not None else 0.0, "level": "campaign",
                    "cbo": bool(spec.get("budget_optimize_on"))}
        return {"daily": _num(v, "budget") if v is not None else 0.0, "level": "ad_set"}
    # enabling or publishing an entity commits its existing budget
    if action_type in ("enable_ad_set", "enable_campaign"):
        if params.get("entity_daily_budget") is None:
            raise InvalidActionParams(f"{action_type} needs entity_daily_budget from the latest snapshot")
        return {"daily": _num(params["entity_daily_budget"], "entity_daily_budget"),
                "level": "campaign" if action_type == "enable_campaign" else "ad_set"}
    return {"daily": 0.0, "level": None}


# --------------------------------------------------------------- builders
def _strict(tool: str, inp: dict) -> dict:
    return {"tool": tool, "input": inp, "match": {**inp, "__strict__": True}}


def _tiktok_family(params: dict) -> str:
    fam = params.get("family")
    if fam not in TIKTOK_FAMILIES:
        raise UnsupportedOperation("TikTok entity family unknown (standard or smart_plus); "
                                   "run discover-campaigns so the entity's family is recorded")
    return fam


def _gateway(inner: str, params_in: dict) -> dict:
    return _strict(TIKTOK_GATEWAY, {"tool_name": inner, "params": params_in})


def build_call(platform: str, account_cfg: dict, action_type: str, target_id: str, params: dict) -> dict:
    params = params or {}
    acct = str(account_cfg["account_id"])
    if params.get("account_id") is not None and str(params["account_id"]) != acct:
        raise InvalidActionParams("params.account_id differs from the configured account")
    if platform == "meta":
        return _build_meta(account_cfg, acct, action_type, str(target_id), params)
    if platform == "tiktok":
        return _build_tiktok(acct, action_type, str(target_id), params)
    raise UnsupportedOperation(platform)


def _build_meta(cfg: dict, acct: str, action_type: str, target_id: str, params: dict) -> dict:
    factor = cfg.get("currency_minor_unit_factor", 100)
    if action_type in META_SCHEMAS:
        spec = _check_spec(params.get("tool_input"), META_SCHEMAS[action_type], "ad_account_id", action_type)
        if action_type == "create_ad_set" and params.get("parent_is_cbo") and "daily_budget" in spec:
            raise InvalidActionParams("ad-set budget under a CBO campaign is not allowed")
        return _strict(tool_for("meta", action_type), {"ad_account_id": acct, **spec})
    tool = tool_for("meta", action_type)
    if not tool:
        raise UnsupportedOperation(f"meta connector has no reference tool for {action_type}")
    if action_type in ("pause_ad", "pause_ad_set"):
        et = "ad" if action_type == "pause_ad" else "ad_set"
        return _strict(tool, {"ad_account_id": acct, "entity_id": target_id, "entity_type": et,
                              "fields": json.dumps({"status": "PAUSED"})})
    if action_type in BUDGET_CHANGE:
        level = "campaign" if "campaign" in action_type else params.get("level", "ad_set")
        if level == "ad_set" and params.get("parent_is_cbo"):
            raise InvalidActionParams("this ad set's campaign uses CBO: change the campaign budget instead")
        new = _num(params.get("new_budget"), "new_budget")
        if new <= 0:
            raise InvalidActionParams("new_budget must be positive")
        return _strict(tool, {"ad_account_id": acct, "entity_id": target_id, "entity_type": level,
                              "fields": json.dumps({"daily_budget": to_minor(new, factor)})})
    if action_type == "duplicate_ad_to_campaign":
        dest = params.get("destination_ad_set_id")
        if not dest:
            raise InvalidActionParams("duplicate_ad_to_campaign needs destination_ad_set_id (from destination selection)")
        return _strict(tool, {"ad_account_id": acct, "entity_type": "ad",
                              "copy_requests": [{"entity_id": target_id, "destination_parent_id": str(dest)}]})
    if action_type in ("enable_ad", "enable_ad_set", "enable_campaign"):
        et = {"enable_ad": "ad", "enable_ad_set": "ad_set", "enable_campaign": "campaign"}[action_type]
        inp = {"ad_account_id": acct, "entity_id": target_id, "entity_type": et}
        if params.get("object_ids"):
            inp["object_ids"] = [str(x) for x in params["object_ids"]]
        if params.get("publish_as_active") is not None:
            inp["publish_as_active"] = bool(params["publish_as_active"])
        return _strict(tool, inp)
    raise UnsupportedOperation(f"meta: no builder for {action_type}")


def _status(action_type: str) -> str:
    return "DISABLE" if action_type.startswith("pause") else "ENABLE"


def _build_tiktok(acct: str, action_type: str, target_id: str, params: dict) -> dict:
    if action_type == "duplicate_ad_to_campaign":
        raise UnsupportedOperation("TikTok has no ad copy tool; plan recreate_ad (ad_create with the existing media)")
    fam = _tiktok_family(params)
    if action_type in ("increase_budget", "decrease_budget") and params.get("parent_is_cbo"):
        raise InvalidActionParams("this ad group's campaign uses CBO: change the campaign-level budget instead")
    campaign_budget = action_type in ("increase_campaign_budget", "decrease_campaign_budget")
    if fam == "standard":
        if action_type in TIKTOK_STD_SCHEMAS:
            schema = TIKTOK_STD_SCHEMAS[action_type]
            spec = _check_spec(params.get("tool_input"), schema, "advertiser_id", action_type)
            return _gateway(schema["inner"], {"advertiser_id": acct, **spec})
        if action_type in ("pause_ad", "enable_ad"):
            return _gateway("ad_status_update", {"advertiser_id": acct, "ad_ids": [target_id],
                                                 "operation_status": _status(action_type)})
        if action_type in ("pause_ad_set", "enable_ad_set"):
            return _gateway("adgroup_status_update", {"advertiser_id": acct, "adgroup_ids": [target_id],
                                                      "operation_status": _status(action_type)})
        if action_type == "enable_campaign":
            return _gateway("campaign_status_update", {"advertiser_id": acct, "campaign_ids": [target_id],
                                                       "operation_status": "ENABLE"})
        if action_type in ("increase_budget", "decrease_budget"):
            new = _num(params.get("new_budget"), "new_budget")
            return _gateway("adgroup_budget_update", {"advertiser_id": acct,
                                                      "budget": [{"adgroup_id": target_id, "budget": new}]})
        if campaign_budget:
            new = _num(params.get("new_budget"), "new_budget")
            return _gateway("campaign_update", {"advertiser_id": acct, "campaign_id": target_id, "budget": new})
        raise UnsupportedOperation(f"tiktok standard: no builder for {action_type}")
    tool = tool_for("tiktok", action_type, "smart_plus")
    if not tool:
        raise UnsupportedOperation(f"tiktok smart_plus: no connector tool for {action_type}")
    if action_type in TIKTOK_SP_REQUIRED:
        spec = _check_spec(params.get("tool_input"), {"required": TIKTOK_SP_REQUIRED[action_type]},
                           "advertiser_id", action_type)
        return _strict(tool, {"advertiser_id": acct, **spec})
    if action_type in ("pause_ad", "enable_ad"):
        return _strict(tool, {"advertiser_id": acct, "smart_plus_ad_ids": [target_id],
                              "operation_status": _status(action_type)})
    if action_type in ("pause_ad_set", "enable_ad_set"):
        return _strict(tool, {"advertiser_id": acct, "adgroup_ids": [target_id], "operation_status": _status(action_type)})
    if action_type == "enable_campaign":
        return _strict(tool, {"advertiser_id": acct, "campaign_ids": [target_id], "operation_status": "ENABLE"})
    if action_type in ("increase_budget", "decrease_budget"):
        new = _num(params.get("new_budget"), "new_budget")
        return _strict(tool, {"advertiser_id": acct, "budget": [{"adgroup_id": target_id, "budget": new}]})
    if campaign_budget:
        new = _num(params.get("new_budget"), "new_budget")
        return _strict(tool, {"advertiser_id": acct, "campaign_id": target_id, "budget": new})
    raise UnsupportedOperation(f"tiktok smart_plus: no builder for {action_type}")


# -------------------------------------------------------------- matching
def _norm(v):
    v = _jsonish(v)
    if isinstance(v, dict):
        return {k: _norm(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_norm(x) for x in v]
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        return v.strip()
    return v


# Connector bookkeeping fields that may accompany an approved call. They do
# not change what is executed.
BOOKKEEPING_KEYS = {"client_conversation_id", "client_model", "advertiser_job", "advertiser_request",
                    "scheduled_task_run", "hide_ui"}


def input_matches(match: dict, tool_input: dict) -> bool:
    """Every pinned key must match canonically. For strict calls the input
    may carry no other top-level keys except connector bookkeeping fields;
    nested values (e.g. the TikTok gateway `params`) must be equal as a
    whole, so nothing can be appended inside them either."""
    match = dict(match)
    strict = match.pop("__strict__", False)
    if strict and set(tool_input) - set(match) - BOOKKEEPING_KEYS:
        return False
    for k, expected in match.items():
        if k not in tool_input:
            return False
        if _norm(expected) != _norm(tool_input[k]):
            return False
    return True
