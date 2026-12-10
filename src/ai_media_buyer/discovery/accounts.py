"""Connector-independent ad account discovery.

Claude reads the accounts with the platform's own list tools (Meta
`ads_get_ad_accounts` + entity reads, TikTok `auth_advertiser_get` +
`advertiser_info_get`) and passes the raw JSON here. This module normalizes
both shapes, persists them, and lets the user pick an account by name or
number - never by typing an ID.
"""
from __future__ import annotations

import json
import re

from ai_media_buyer.storage.db import now_iso, tx

META_STATUS = {1: "ACTIVE", 2: "DISABLED", 3: "UNSETTLED", 7: "PENDING_RISK_REVIEW", 8: "PENDING_SETTLEMENT",
               9: "IN_GRACE_PERIOD", 100: "PENDING_CLOSURE", 101: "CLOSED", 201: "ANY_ACTIVE", 202: "ANY_CLOSED"}


class SelectionError(ValueError):
    def __init__(self, message, candidates=None):
        super().__init__(message)
        self.candidates = candidates or []


def _items(raw):
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        for k in ("data", "accounts", "ad_accounts", "list", "advertisers", "results"):
            v = raw.get(k)
            if isinstance(v, list):
                return v
            if isinstance(v, dict):
                inner = _items(v)
                if inner:
                    return inner
    return []


def _digits(v):
    s = str(v or "").removeprefix("act_")
    return s if re.fullmatch(r"[0-9]{5,25}", s) else None


def normalize_meta(raw) -> list[dict]:
    out = []
    for a in _items(raw):
        aid = _digits(a.get("ad_account_id") or a.get("account_id") or a.get("id"))
        if not aid:
            continue
        st = a.get("account_status")
        status = META_STATUS.get(st, str(st)) if st is not None else None
        caps = {"mcp_enabled": a.get("is_ads_mcp_enabled"), "queryable": a.get("is_queryable"),
                "not_queryable_reason": a.get("not_queryable_reason"), "has_payment_method": a.get("has_payment_method")}
        out.append({"platform": "meta", "account_id": aid,
                    "name": a.get("ad_account_name") or a.get("name"),
                    "currency": a.get("currency"),
                    "timezone": a.get("timezone_name") or a.get("timezone"),
                    "account_status": status,
                    "business_name": a.get("business_name") or (a.get("business") or {}).get("name"),
                    "campaign_count": a.get("campaign_count"),
                    "capabilities": {k: v for k, v in caps.items() if v is not None}})
    return out


def normalize_tiktok(raw, info=None) -> list[dict]:
    """raw: auth_advertiser_get output; info: optional advertiser_info_get output."""
    details = {str(i.get("advertiser_id")): i for i in _items(info or [])}
    out = []
    for a in _items(raw):
        aid = _digits(a.get("advertiser_id") or a.get("id"))
        if not aid:
            continue
        d = details.get(aid, {})
        out.append({"platform": "tiktok", "account_id": aid,
                    "name": a.get("advertiser_name") or d.get("name") or a.get("name"),
                    "currency": d.get("currency") or a.get("currency"),
                    "timezone": d.get("timezone") or d.get("display_timezone") or a.get("timezone"),
                    "account_status": d.get("status") or a.get("status"),
                    "business_name": d.get("company") or a.get("company"),
                    "campaign_count": a.get("campaign_count"),
                    "capabilities": {}})
    return out


def persist(conn, records: list[dict]) -> int:
    ts = now_iso()
    with tx(conn):
        for r in records:
            conn.execute(
                "INSERT INTO discovered_accounts(platform,account_id,name,currency,timezone,account_status,business_name,"
                "campaign_count,capabilities_json,discovered_at) VALUES (?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(platform,account_id) DO UPDATE SET name=excluded.name, "
                "currency=COALESCE(excluded.currency,currency), timezone=COALESCE(excluded.timezone,timezone), "
                "account_status=excluded.account_status, business_name=excluded.business_name, "
                "campaign_count=COALESCE(excluded.campaign_count,campaign_count), "
                "capabilities_json=excluded.capabilities_json, discovered_at=excluded.discovered_at",
                (r["platform"], r["account_id"], r.get("name"), r.get("currency"), r.get("timezone"),
                 r.get("account_status"), r.get("business_name"), r.get("campaign_count"),
                 json.dumps(r.get("capabilities") or {}), ts))
    return len(records)


def listing(conn, platform: str | None = None) -> list[dict]:
    q, a = "SELECT * FROM discovered_accounts", []
    if platform:
        q += " WHERE platform=?"
        a.append(platform)
    q += " ORDER BY platform, LOWER(COALESCE(name,'')), account_id"
    rows = [dict(r) for r in conn.execute(q, a)]
    registered = {r[0] for r in conn.execute("SELECT account_key FROM accounts")}
    for i, r in enumerate(rows, 1):
        r["number"] = i
        r["capabilities"] = json.loads(r.pop("capabilities_json") or "{}")
        r["registered"] = f"{r['platform']}:{r['account_id']}" in registered
    return rows


def render_choices(rows: list[dict]) -> str:
    lines = []
    for r in rows:
        bits = [r.get("platform", "").upper(), r.get("currency") or "currency ?", r.get("timezone") or "timezone ?",
                r.get("account_status") or "status ?"]
        if r.get("business_name"):
            bits.insert(1, r["business_name"])
        if r.get("campaign_count") is not None:
            bits.append(f"{r['campaign_count']} campaigns")
        if r["capabilities"].get("queryable") is False:
            bits.append("NOT readable: " + str(r["capabilities"].get("not_queryable_reason") or "no access"))
        if r.get("registered"):
            bits.append("already set up")
        lines.append(f"{r['number']}. {r.get('name') or '(unnamed)'}  -  " + " | ".join(bits))
    return "\n".join(lines)


def select(conn, answer: str, platform: str | None = None) -> dict:
    """Resolve the user's answer (a number from the list, or a name or part of
    one) to exactly one discovered account."""
    rows = listing(conn, platform)
    if not rows:
        raise SelectionError("no discovered accounts; run account discovery first")
    a = (answer or "").strip()
    if a.isdigit() and 1 <= int(a) <= len(rows) and len(a) <= 3:
        return rows[int(a) - 1]
    exact = [r for r in rows if (r.get("name") or "").strip().lower() == a.lower()]
    if len(exact) == 1:
        return exact[0]
    part = [r for r in rows if a and a.lower() in (r.get("name") or "").lower()]
    if len(part) == 1:
        return part[0]
    by_id = [r for r in rows if r["account_id"] == a.removeprefix("act_")]
    if len(by_id) == 1:
        return by_id[0]
    cands = exact or part
    if cands:
        raise SelectionError(f"'{answer}' matches {len(cands)} accounts; choose by number", cands)
    raise SelectionError(f"no discovered account matches '{answer}'", rows)
