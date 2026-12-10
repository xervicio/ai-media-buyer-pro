"""Global and per-account settings: mode, kill switch."""
from __future__ import annotations

from ai_media_buyer.constants import MODES
from ai_media_buyer.storage.db import log_event, now_iso, tx

GLOBAL = "global"


def get(conn, key: str, scope: str = GLOBAL, default=None):
    row = conn.execute("SELECT value FROM settings WHERE scope=? AND key=?", (scope, key)).fetchone()
    return row[0] if row else default


def set_(conn, key: str, value: str, scope: str = GLOBAL):
    with tx(conn):
        conn.execute(
            "INSERT INTO settings(scope,key,value,updated_at) VALUES (?,?,?,?) "
            "ON CONFLICT(scope,key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (scope, key, value, now_iso()),
        )
        log_event(conn, "setting_changed", f"{scope}.{key}={value}", None if scope == GLOBAL else scope)


def kill_switch_active(conn, account_key: str | None = None) -> bool:
    if get(conn, "kill_switch", GLOBAL, "off") == "on":
        return True
    return bool(account_key) and get(conn, "kill_switch", account_key, "off") == "on"


def account_mode(conn, account_key: str) -> str:
    """Effective mode. A missing or unknown value fails safe to dry_run."""
    mode = get(conn, "mode", account_key, "dry_run")
    return mode if mode in MODES else "dry_run"


def set_account_mode(conn, account_key: str, mode: str):
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
    set_(conn, "mode", mode, account_key)
