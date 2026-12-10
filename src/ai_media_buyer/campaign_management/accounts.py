"""Account registry. Every account is isolated by platform + account_id."""
from __future__ import annotations

import json

from ai_media_buyer.storage.db import log_event, now_iso, tx
from ai_media_buyer.validation.schema import validate_account_config


class AccountError(Exception):
    pass


def account_key(platform: str, account_id: str) -> str:
    return f"{platform}:{account_id}"


def add_account(conn, cfg: dict) -> str:
    errs = validate_account_config(cfg)
    if errs:
        raise AccountError("invalid account config: " + "; ".join(errs))
    key = account_key(cfg["platform"], cfg["account_id"])
    with tx(conn):
        if conn.execute("SELECT 1 FROM accounts WHERE account_key=?", (key,)).fetchone():
            raise AccountError(f"account {key} already exists; use update-account")
        # A Drive folder may belong to exactly one account (no mixing).
        for row in conn.execute("SELECT account_key, config_json FROM accounts"):
            other = json.loads(row["config_json"])["creative_source"]
            mine = cfg["creative_source"]
            mine_ids = {mine["drive_folder_id"], *mine.get("allowed_subfolder_ids", [])}
            other_ids = {other["drive_folder_id"], *other.get("allowed_subfolder_ids", [])}
            if mine_ids & other_ids:
                raise AccountError(f"Drive folder already assigned to {row['account_key']}")
        ts = now_iso()
        conn.execute(
            "INSERT INTO accounts(account_key,platform,account_id,display_name,config_json,status,created_at,updated_at) "
            "VALUES (?,?,?,?,?,'active',?,?)",
            (key, cfg["platform"], cfg["account_id"], cfg["display_name"], json.dumps(cfg), ts, ts),
        )
        conn.execute(
            "INSERT OR IGNORE INTO settings(scope,key,value,updated_at) VALUES (?,?,?,?)",
            (key, "mode", "dry_run", ts),
        )
        log_event(conn, "account_added", key, key)
    return key


def update_account(conn, key: str, cfg: dict) -> None:
    errs = validate_account_config(cfg)
    if errs:
        raise AccountError("invalid account config: " + "; ".join(errs))
    if account_key(cfg["platform"], cfg["account_id"]) != key:
        raise AccountError("platform/account_id cannot change; add a new account instead")
    with tx(conn):
        cur = conn.execute(
            "UPDATE accounts SET config_json=?, display_name=?, updated_at=? WHERE account_key=?",
            (json.dumps(cfg), cfg["display_name"], now_iso(), key),
        )
        if cur.rowcount != 1:
            raise AccountError(f"unknown account {key}")
        log_event(conn, "account_updated", key, key)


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
        log_event(conn, f"account_{status}", key, key)
