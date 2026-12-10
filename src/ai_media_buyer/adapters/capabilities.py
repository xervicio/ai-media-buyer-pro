"""Connector capability map, verified 2026-12-10 against the tool schemas the
Meta Ads (FACEBOOK_ADS), TikTok for Business and Google Drive MCP connectors
actually exposed in a Claude Code session. Re-verify with
`amb capabilities verify --tools <list>` after connector updates.

Each logical operation maps to an MCP tool name, or to None when no
connector tool supports it (the agent must report it as unsupported and
never simulate it).
"""
from __future__ import annotations

import re

META = "mcp__FACEBOOK_ADS__"
TIKTOK = "mcp__TikTok_for_Business__"
DRIVE = "mcp__Google_Drive__"

CAPABILITIES = {
    "meta": {
        "list_accounts": META + "ads_get_ad_accounts",
        "read_entities_and_metrics": META + "ads_get_ad_entities",
        "read_change_history": META + "ads_account_get_activity_logs",
        "read_creatives": META + "ads_get_creatives",
        "read_errors": META + "ads_get_errors",
        "pause_ad": META + "ads_update_entity",
        "pause_ad_set": META + "ads_update_entity",
        "increase_budget": META + "ads_update_entity",
        "decrease_budget": META + "ads_update_entity",
        "duplicate_ad_to_campaign": META + "ads_duplicate_entity",
        "create_campaign": META + "ads_create_campaign",
        "create_ad_set": META + "ads_create_ad_set",
        "create_ad": META + "ads_create_ad",
        "create_creative": META + "ads_create_creative",
        "upload_creative": META + "ads_creative_upload_media",
        "enable_ad": META + "ads_activate_entity",
    },
    "tiktok": {
        "list_accounts": TIKTOK + "auth_advertiser_get",
        "read_entities_and_metrics": TIKTOK + "report_integrated_get",
        "read_change_history": None,
        "read_creatives": TIKTOK + "smart_plus_ad_get",
        "read_errors": None,
        "pause_ad": TIKTOK + "smart_plus_ad_status_update",
        "pause_ad_set": TIKTOK + "smart_plus_adgroup_status_update",
        "increase_budget": TIKTOK + "smart_plus_adgroup_budget_update",
        "decrease_budget": TIKTOK + "smart_plus_adgroup_budget_update",
        "duplicate_ad_to_campaign": None,  # no copy tool: migration = create_ad with existing material
        "create_campaign": TIKTOK + "smart_plus_campaign_create",
        "create_ad_set": TIKTOK + "smart_plus_adgroup_create",
        "create_ad": TIKTOK + "smart_plus_ad_create",
        "create_creative": None,
        "upload_creative": None,  # not exposed as a dedicated tool; tool_execute gateway only, unverified
        "enable_ad": TIKTOK + "smart_plus_ad_status_update",
    },
    "drive": {
        "list_folder": None,      # read/list/download tools were not surfaced in the verification session
        "download_file": None,
        "modify_file": DRIVE + "update_file",  # always requires separate permission
        "trash_file": DRIVE + "trash_file",    # always requires separate permission
    },
}

LIMITATIONS = [
    "TikTok connector manages Upgraded Smart+ campaigns/ad groups/ads only; non-Smart+ entities are reachable only through the generic tool_execute gateway, which this plugin treats as unverified.",
    "TikTok has no duplicate/copy tool: winner migration on TikTok creates a new ad that reuses the existing material and always needs approval.",
    "TikTok creative upload has no dedicated tool; uploads are unsupported until verified.",
    "TikTok change-history is not exposed; first-delivery and edit timestamps must come from entity create/modify times or the result is DATE_UNVERIFIED.",
    "Google Drive list/download tools were not available in the verification session; creative intake falls back to manual file registration (`amb creative register`).",
    "Meta draft mode: create/edit calls may stage drafts that need ads_activate_entity to publish; staged != live.",
]


def tool_for(platform: str, op: str) -> str | None:
    return CAPABILITIES.get(platform, {}).get(op)


# ---------------------------------------------------------------- hook policy
META_READ = re.compile(r"^ads_(get_|insights_|account_get_|library_search|experiment_(list|get|check)|"
                       r"catalog_(list|get)|permission_(list|preview)|pixel_\w+_read|get_async_result)")
TIKTOK_READ = re.compile(r"(_get|_list|_list_get|_search)$|^report_|^tool_(get|list)$")
DRIVE_READ = re.compile(r"^(get_|list_|search_|read_|download_|export_)")


_SERVER_RE = re.compile(r"^mcp__(?P<server>.+?)__(?P<tool>[A-Za-z0-9_]+)$")


def split_tool(tool_name: str) -> tuple[str | None, str]:
    """Return (platform, short_tool_name). Connector server prefixes differ
    between environments (e.g. `mcp__FACEBOOK_ADS__` vs a claude.ai-prefixed
    name), so the platform is recognised from the server segment."""
    m = _SERVER_RE.match(tool_name or "")
    if not m:
        return None, tool_name
    server = m.group("server").lower()
    short = m.group("tool")
    if "facebook" in server or "meta_ads" in server or "meta-ads" in server or server.endswith("meta"):
        return "meta", short
    if "tiktok" in server:
        return "tiktok", short
    if "google_drive" in server or "googledrive" in server or "drive" == server.split("_")[-1]:
        return "drive", short
    return None, short


def classify_tool(tool_name: str, tool_input: dict | None = None) -> str:
    """Returns 'read', 'write', 'drive_write' or 'other'."""
    platform, short = split_tool(tool_name)
    if platform == "meta":
        return "read" if META_READ.match(short) else "write"
    if platform == "tiktok":
        if short == "tool_execute":
            inner = str((tool_input or {}).get("tool_name", ""))
            return "read" if re.search(r"(_get|_list)$|^report_", inner) else "write"
        return "read" if TIKTOK_READ.search(short) else "write"
    if platform == "drive":
        return "read" if DRIVE_READ.match(short) else "drive_write"
    return "other"


def account_from_input(tool_name: str, tool_input: dict) -> str | None:
    platform, _ = split_tool(tool_name)
    if platform == "meta":
        v = tool_input.get("ad_account_id")
        return str(v).removeprefix("act_") if v else None
    if platform == "tiktok":
        v = tool_input.get("advertiser_id") or (tool_input.get("params") or {}).get("advertiser_id")
        return str(v) if v else None
    return None
