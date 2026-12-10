"""Build the exact MCP tool call for an approved action.

The returned `match` dict is what the PreToolUse hook compares against the
real tool input. Values are compared canonically (JSON strings parsed), so
an approved 10% budget increase cannot be executed as 50%.
"""
from __future__ import annotations

import json

from ai_media_buyer.adapters.capabilities import tool_for


class UnsupportedOperation(Exception):
    pass


def to_minor(amount: float, factor: int) -> int:
    return int(round(amount * factor))


def build_call(platform: str, account_cfg: dict, action_type: str, target_id: str, params: dict) -> dict:
    tool = tool_for(platform, action_type)
    if not tool:
        raise UnsupportedOperation(f"{platform} connector has no verified tool for {action_type}")
    acct = account_cfg["account_id"]
    if platform == "meta":
        factor = account_cfg.get("currency_minor_unit_factor", 100)
        if action_type in ("pause_ad", "pause_ad_set"):
            et = "ad" if action_type == "pause_ad" else "ad_set"
            inp = {"ad_account_id": acct, "entity_id": target_id, "entity_type": et,
                   "fields": json.dumps({"status": "PAUSED"})}
            return {"tool": tool, "input": inp, "match": {**inp, "__strict__": True}}
        if action_type in ("increase_budget", "decrease_budget"):
            level = params.get("level", "ad_set")
            inp = {"ad_account_id": acct, "entity_id": target_id, "entity_type": level,
                   "fields": json.dumps({"daily_budget": to_minor(params["new_budget"], factor)})}
            return {"tool": tool, "input": inp, "match": {**inp, "__strict__": True}}
        if action_type == "duplicate_ad_to_campaign":
            inp = {"ad_account_id": acct, "entity_type": "ad",
                   "copy_requests": [{"entity_id": target_id, "destination_parent_id": params["destination_ad_set_id"]}]}
            return {"tool": tool, "input": inp, "match": {**inp, "__strict__": True}}
        if action_type == "enable_ad":
            inp = {"ad_account_id": acct, "entity_id": target_id, "entity_type": params.get("entity_type", "ad")}
            return {"tool": tool, "input": inp, "match": {**inp, "__strict__": True}}
        # create_* / upload: parameters are composed by Claude from the approved
        # plan; the hook pins the account and the tool, single use.
        return {"tool": tool, "input": {"ad_account_id": acct, **params.get("tool_input", {})},
                "match": {"ad_account_id": acct}}
    if platform == "tiktok":
        if action_type == "pause_ad":
            inp = {"advertiser_id": acct, "smart_plus_ad_ids": [target_id], "operation_status": "DISABLE"}
            return {"tool": tool, "input": inp, "match": {**inp, "__strict__": True}}
        if action_type == "enable_ad":
            inp = {"advertiser_id": acct, "smart_plus_ad_ids": [target_id], "operation_status": "ENABLE"}
            return {"tool": tool, "input": inp, "match": {**inp, "__strict__": True}}
        if action_type == "pause_ad_set":
            inp = {"advertiser_id": acct, "adgroup_ids": [target_id], "operation_status": "DISABLE"}
            return {"tool": tool, "input": inp, "match": {**inp, "__strict__": True}}
        if action_type in ("increase_budget", "decrease_budget"):
            inp = {"advertiser_id": acct, "budget": [{"adgroup_id": target_id, "budget": float(params["new_budget"])}]}
            return {"tool": tool, "input": inp, "match": {**inp, "__strict__": True}}
        return {"tool": tool, "input": {"advertiser_id": acct, **params.get("tool_input", {})},
                "match": {"advertiser_id": acct}}
    raise UnsupportedOperation(platform)


def _norm(v):
    if isinstance(v, str):
        s = v.strip()
        if s[:1] in "{[":
            try:
                return _norm(json.loads(s))
            except ValueError:
                return v
        return v
    if isinstance(v, dict):
        return {k: _norm(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_norm(x) for x in v]
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return float(v)
    return v


# Connector bookkeeping fields that may accompany an approved call.
BOOKKEEPING_KEYS = {"client_conversation_id", "client_model", "advertiser_job", "advertiser_request",
                    "scheduled_task_run", "hide_ui"}


def input_matches(match: dict, tool_input: dict) -> bool:
    """Every pinned key must match. For pinned (strict) calls, the input may
    carry no other keys except connector bookkeeping fields, so nothing can
    be smuggled in (e.g. a TikTok `scheduled_budget`, Meta targeting)."""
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
