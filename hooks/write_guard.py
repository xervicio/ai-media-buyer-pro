#!/usr/bin/env python3
"""PreToolUse enforcement hook for AI Media Buyer Pro.

* Meta / TikTok write tools: ALLOWED only if the exact call matches an
  approved, unexpired, single-use action in the state DB; otherwise DENIED.
  Any internal error also DENIES (fail closed).
* Google Drive modify/trash/share tools: ASK (separate human permission).
* Bash commands that would grant authority (approve actions, change mode,
  disable the kill switch, set permissions, restore state, or touch the
  state DB directly): ASK, so a human must confirm in the permission prompt.
  In unattended scheduled runs nobody can confirm, so these cannot happen.
* Browser fallbacks (Claude in Chrome / built-in browser / computer use)
  that would interact with an ads-manager page: ASK. Browser writes always
  stay supervised and never bypass this guard, login, CAPTCHA or approvals.
* Everything else: no opinion (normal Claude Code permissions apply).
"""
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

AUTHORITY_BASH = re.compile(
    r"(amb(\.py)?\b[^\n|;&]*\b(action\s+approve|mode\s+\S+\s+(supervised|autonomous)|kill-switch\s+off|"
    r"permissions\s+set|restore|account\s+(update|resume)|lock\s+clear|autonomy\s+grant|caps\s+revalidate|"
    r"discover\s+confirm|creative\s+transition\s+\S+\s+\S+\s+\S+.*--human-release))|(state\.sqlite3)|(AMB_HOME=)|"
    r"(ai_media_buyer)|(\.ai-media-buyer-pro/(?!reports/|tmp/))"
)
ADS_DOMAINS = re.compile(r"(adsmanager\.facebook\.com|business\.facebook\.com|facebook\.com/adsmanager|"
                        r"ads\.tiktok\.com|business\.tiktok\.com)", re.I)
BROWSER_TOOL = re.compile(r"(claude-in-chrome|Claude_Browser|computer-use|remote-devices__computer)", re.I)
BROWSER_READ_ONLY = re.compile(r"(screenshot|read_page|get_page_text|tabs_context|read_console|find|get_url)", re.I)
PROTECTED_PATH = re.compile(r"\.ai-media-buyer-pro/(?!reports/|tmp/)|/ai-media-buyer-pro/(src|hooks|scripts|config)/|ai_media_buyer")


def emit(decision, reason):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision,
                                             "permissionDecisionReason": f"[ai-media-buyer-pro] {reason}"}}))
    sys.exit(0)


def main():
    try:
        data = json.load(sys.stdin)
    except Exception:
        emit("deny", "unreadable hook input")
    tool = data.get("tool_name", "")
    tin = data.get("tool_input") or {}
    if tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        blob = " ".join(str(tin.get(k, "")) for k in ("file_path", "notebook_path", "content", "new_string"))
        if PROTECTED_PATH.search(blob):
            emit("ask", "this edit touches AI Media Buyer Pro state, engine code or engine imports; a human must confirm it")
        sys.exit(0)
    if tool == "Bash":
        cmd = str(tin.get("command", ""))
        if AUTHORITY_BASH.search(cmd):
            emit("ask", "this command changes AI Media Buyer Pro authority or state; a human must confirm it")
        sys.exit(0)
    if BROWSER_TOOL.search(tool):
        if not BROWSER_READ_ONLY.search(tool.split("__")[-1]) and (
                ADS_DOMAINS.search(json.dumps(tin)) or os.environ.get("AMB_ACTIVE_RUN")):
            emit("ask", "browser fallback on an ads manager page: browser writes are always supervised by a human")
        sys.exit(0)
    try:
        from ai_media_buyer.adapters.capabilities import account_from_input, classify_tool
        kind = classify_tool(tool, tin)
        if kind in ("read", "other"):
            sys.exit(0)
        if kind == "drive_write":
            emit("ask", "Google Drive files are never modified without separate permission")
        if os.environ.get("AMB_HOOK_PASSTHROUGH_UNMANAGED") == "1" and not _has_account(account_from_input(tool, tin)):
            sys.exit(0)
        from ai_media_buyer.campaign_management.actions import authorize_tool_call
        from ai_media_buyer.storage.db import connect
        conn = connect()
        ok, why, _aid = authorize_tool_call(conn, tool, tin, account_from_input(tool, tin))
        emit("allow" if ok else "deny", why)
    except SystemExit:
        raise
    except Exception as ex:  # fail closed
        emit("deny", f"guard error, write refused: {type(ex).__name__}")


def _has_account(account_id):
    if not account_id:
        return True
    from ai_media_buyer.storage.db import connect
    conn = connect()
    return bool(conn.execute("SELECT 1 FROM accounts WHERE account_id=?", (str(account_id),)).fetchone())


if __name__ == "__main__":
    main()
