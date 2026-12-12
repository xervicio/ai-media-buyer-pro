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

REFERENCE_VERSION = "2.0.0"
REFERENCE_VERIFIED = "2026-12-10"

# Logical operations that move or commit money. Every one of them goes
# through risk_management.budget before an approval can be granted.
SPEND_OPERATIONS = {
    "create_campaign", "create_ad_set", "create_ad", "enable_ad", "enable_ad_set",
    "enable_campaign", "publish_ad", "increase_budget", "increase_campaign_budget",
    "duplicate_ad_to_campaign", "recreate_ad", "duplicate_ad_set",
}

# Versioned compatibility reference. It is NOT proof that a tool exists in a
# given session: adapters.runtime_caps records what was actually discovered,
# per platform and account, and the guard consults that registry.
#
# TikTok keys ending in `__std` route through the generic gateway
# `tool_execute(tool_name=<inner>, params=...)`; `__sp` keys are the
# dedicated Upgraded Smart+ tools. A standard entity is never routed through a
# Smart+ tool and vice versa (see calls.py).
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
        "increase_campaign_budget": META + "ads_update_entity",
        "decrease_campaign_budget": META + "ads_update_entity",
        "duplicate_ad_to_campaign": META + "ads_duplicate_entity",
        "create_campaign": META + "ads_create_campaign",
        "create_ad_set": META + "ads_create_ad_set",
        "create_ad": META + "ads_create_ad",
        "create_creative": META + "ads_create_creative",
        "upload_creative": META + "ads_create_upload_url",
        "finalize_upload": META + "ads_finalize_upload",
        "enable_ad": META + "ads_activate_entity",
        "enable_ad_set": META + "ads_activate_entity",
        "enable_campaign": META + "ads_activate_entity",
    },
    "tiktok": {
        "list_accounts": TIKTOK + "auth_advertiser_get",
        "read_entities_and_metrics": TIKTOK + "report_integrated_get",
        "read_change_history": None,
        "read_errors": None,
        # standard (non-Smart+) campaigns, ad groups and ads via tool_execute
        "read_campaigns__std": TIKTOK + "tool_execute:campaign_get",
        "read_adgroups__std": TIKTOK + "tool_execute:adgroup_get",
        "read_ads__std": TIKTOK + "tool_execute:ad_get",
        "create_campaign__std": TIKTOK + "tool_execute:campaign_create",
        "create_ad_set__std": TIKTOK + "tool_execute:adgroup_create",
        "create_ad__std": TIKTOK + "tool_execute:ad_create",
        "recreate_ad__std": TIKTOK + "tool_execute:ad_create",
        "pause_ad__std": TIKTOK + "tool_execute:ad_status_update",
        "enable_ad__std": TIKTOK + "tool_execute:ad_status_update",
        "pause_ad_set__std": TIKTOK + "tool_execute:adgroup_status_update",
        "enable_ad_set__std": TIKTOK + "tool_execute:adgroup_status_update",
        "enable_campaign__std": TIKTOK + "tool_execute:campaign_status_update",
        "increase_budget__std": TIKTOK + "tool_execute:adgroup_budget_update",
        "decrease_budget__std": TIKTOK + "tool_execute:adgroup_budget_update",
        "increase_campaign_budget__std": TIKTOK + "tool_execute:campaign_update",
        "decrease_campaign_budget__std": TIKTOK + "tool_execute:campaign_update",
        "upload_creative__std": TIKTOK + "tool_execute:file_video_ad_upload",
        "upload_image__std": TIKTOK + "tool_execute:file_image_ad_upload",
        # Upgraded Smart+ entities
        "read_creatives__sp": TIKTOK + "smart_plus_ad_get",
        "create_campaign__sp": TIKTOK + "smart_plus_campaign_create",
        "create_ad_set__sp": TIKTOK + "smart_plus_adgroup_create",
        "create_ad__sp": TIKTOK + "smart_plus_ad_create",
        "recreate_ad__sp": TIKTOK + "smart_plus_ad_create",
        "pause_ad__sp": TIKTOK + "smart_plus_ad_status_update",
        "enable_ad__sp": TIKTOK + "smart_plus_ad_status_update",
        "pause_ad_set__sp": TIKTOK + "smart_plus_adgroup_status_update",
        "enable_ad_set__sp": TIKTOK + "smart_plus_adgroup_status_update",
        "enable_campaign__sp": TIKTOK + "smart_plus_campaign_status_update",
        "increase_budget__sp": TIKTOK + "smart_plus_adgroup_budget_update",
        "decrease_budget__sp": TIKTOK + "smart_plus_adgroup_budget_update",
        "increase_campaign_budget__sp": TIKTOK + "smart_plus_campaign_update",
        "decrease_campaign_budget__sp": TIKTOK + "smart_plus_campaign_update",
        "duplicate_ad_to_campaign": None,  # no single-ad copy: migration = recreate_ad
    },
    "drive": {
        "list_folder": DRIVE + "search_files",          # query "'<id>' in parents"
        "read_metadata": DRIVE + "search_files",
        "download_file": DRIVE + "download_file_content",  # base64 content; large videos -> gdrive_api
        "download_file__api": "gdrive_api:files.get?alt=media",
        "modify_file": DRIVE + "update_file",  # always requires separate permission
        "trash_file": DRIVE + "trash_file",    # always requires separate permission
    },
}

LIMITATIONS = [
    "Capabilities are verified at runtime per account (`amb caps record`); this static map is only a versioned reference.",
    "TikTok standard (non-Smart+) campaigns, ad groups and ads are reached only through the generic tool_execute gateway; each inner tool must be discovered with tool_get and recorded before any write.",
    "TikTok has no single-ad copy tool: winner migration recreates the ad with ad_create reusing the existing video/image/identity, and is recorded in the migration registry exactly like a duplicate.",
    "TikTok media upload (file_*_ad_upload / file_temporarily_upload) needs a public direct URL or a TikTok file_id; private Google Drive links are not accepted and the plugin never makes a Drive file public, so TikTok uploads of new Drive creatives stay BLOCKED until an upload route is verified.",
    "TikTok change-history is not exposed; edit timestamps come from entity modify_time, otherwise the result is DATE_UNVERIFIED.",
    "Google Drive MCP download_file_content returns base64 content through the conversation; it is suitable for images and short videos. Large videos need the official Drive API adapter (gdrive_api) with locally stored OAuth credentials.",
    "Meta uploads use ads_create_upload_url + a direct binary POST + ads_finalize_upload; ads_creative_upload_media URL mode needs a public URL and is not used for Drive files.",
    "Meta draft mode: create/edit calls may stage drafts that need ads_activate_entity to publish; staged != live.",
]


def tool_for(platform: str, op: str, family: str | None = None) -> str | None:
    """Reference lookup. For TikTok pass family='standard' or 'smart_plus'."""
    table = CAPABILITIES.get(platform, {})
    if platform == "tiktok" and op not in table:
        suffix = {"smart_plus": "__sp", "standard": "__std"}.get(family or "")
        if not suffix:
            return None
        return table.get(op + suffix)
    return table.get(op)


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
