"""Runtime connector capability discovery (V2 section 20).

The agent lists the tools its session actually exposes (ToolSearch / MCP
tool listing, TikTok `tool_list` + `tool_get`, Meta `ads_get_ad_accounts`
flags) and records them here with a hash of each tool's input schema. The
guard only allows a write whose operation is recorded for that scope with a
state that permits it; a changed schema flips the operation to
SCHEMA_CHANGED and blocks writes until the operation is re-verified.

Scope is per platform and per account: "meta:1234", "tiktok:7788", "drive".
"""
from __future__ import annotations

import hashlib
import json

from ai_media_buyer.adapters.capabilities import CAPABILITIES, SPEND_OPERATIONS
from ai_media_buyer.util import utcnow_iso

AVAILABLE = "AVAILABLE"
UNAVAILABLE = "UNAVAILABLE"
UNSUPPORTED = "UNSUPPORTED"
AUTHENTICATION_REQUIRED = "AUTHENTICATION_REQUIRED"
HUMAN_APPROVAL_REQUIRED = "HUMAN_APPROVAL_REQUIRED"
SCHEMA_CHANGED = "SCHEMA_CHANGED"
FALLBACK_AVAILABLE = "FALLBACK_AVAILABLE"
VERIFIED_AUTONOMOUS = "VERIFIED_AUTONOMOUS"

STATES = (AVAILABLE, UNAVAILABLE, UNSUPPORTED, AUTHENTICATION_REQUIRED, HUMAN_APPROVAL_REQUIRED,
          SCHEMA_CHANGED, FALLBACK_AVAILABLE, VERIFIED_AUTONOMOUS)

# States under which a write may be dispatched at all, and under which it may
# run without a human approving that specific call.
WRITE_OK = {AVAILABLE, VERIFIED_AUTONOMOUS, HUMAN_APPROVAL_REQUIRED}
AUTONOMOUS_OK = {VERIFIED_AUTONOMOUS}


def schema_hash(schema) -> str | None:
    if schema is None:
        return None
    return hashlib.sha256(json.dumps(schema, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:16]


def scope_for(platform: str, account_id: str | None = None) -> str:
    return f"{platform}:{account_id}" if account_id else platform


def record(conn, scope: str, operation: str, tool_name: str | None, state: str,
           schema=None, detail: str = "") -> dict:
    """Record one discovered capability. If a previous record exists with a
    different schema hash the operation becomes SCHEMA_CHANGED, whatever
    state the caller asked for, until `revalidate` is called."""
    if state not in STATES:
        raise ValueError(f"unknown capability state {state}")
    h = schema_hash(schema)
    prev = conn.execute("SELECT schema_hash, state FROM capability_registry WHERE scope=? AND operation=?",
                        (scope, operation)).fetchone()
    if prev and prev["schema_hash"] and h and prev["schema_hash"] != h:
        state = SCHEMA_CHANGED
        detail = f"input schema changed ({prev['schema_hash']} -> {h}); writes disabled until revalidated. {detail}".strip()
    elif prev and prev["state"] == SCHEMA_CHANGED and state != UNAVAILABLE:
        state = SCHEMA_CHANGED
    conn.execute(
        "INSERT INTO capability_registry (scope, operation, tool_name, state, schema_hash, detail, verified_at) "
        "VALUES (?,?,?,?,?,?,?) ON CONFLICT(scope, operation) DO UPDATE SET tool_name=excluded.tool_name, "
        "state=excluded.state, schema_hash=COALESCE(excluded.schema_hash, capability_registry.schema_hash), "
        "detail=excluded.detail, verified_at=excluded.verified_at",
        (scope, operation, tool_name, state, h, detail, utcnow_iso()))
    conn.commit()
    return {"scope": scope, "operation": operation, "state": state, "schema_hash": h}


def revalidate(conn, scope: str, operation: str, schema, state: str = AVAILABLE, by: str = "user") -> dict:
    """Accept the current schema after a human (or the doctor) confirmed the
    adapter still builds valid calls for it."""
    h = schema_hash(schema)
    conn.execute("UPDATE capability_registry SET state=?, schema_hash=?, detail=?, verified_at=? "
                 "WHERE scope=? AND operation=?",
                 (state, h, f"revalidated by {by}", utcnow_iso(), scope, operation))
    conn.commit()
    return get(conn, scope, operation) or {}


def get(conn, scope: str, operation: str) -> dict | None:
    r = conn.execute("SELECT * FROM capability_registry WHERE scope=? AND operation=?", (scope, operation)).fetchone()
    return dict(r) if r else None


def listing(conn, scope_prefix: str | None = None) -> list[dict]:
    if scope_prefix:
        rows = conn.execute("SELECT * FROM capability_registry WHERE scope=? OR scope LIKE ? ORDER BY scope, operation",
                            (scope_prefix, scope_prefix + ":%")).fetchall()
    else:
        rows = conn.execute("SELECT * FROM capability_registry ORDER BY scope, operation").fetchall()
    return [dict(r) for r in rows]


def check_write(conn, platform: str, account_id: str, operation: str, autonomous: bool) -> tuple[bool, str]:
    """Is this write operation dispatchable for this account right now?
    Missing record -> not verified -> needs a human (never autonomous)."""
    rec = get(conn, scope_for(platform, account_id), operation) or get(conn, platform, operation)
    if rec is None:
        if autonomous:
            return False, f"capability {operation} not verified at runtime for {platform}:{account_id} (run verify-connectors)"
        return True, "capability not runtime-verified; human approval path only"
    st = rec["state"]
    if st not in WRITE_OK:
        return False, f"capability {operation} is {st}: {rec.get('detail') or ''}".strip()
    if autonomous and st not in AUTONOMOUS_OK:
        return False, f"capability {operation} is {st}, not VERIFIED_AUTONOMOUS"
    return True, st


def ingest_tool_list(conn, platform: str, account_id: str | None, tools: dict[str, dict | None]) -> dict:
    """`tools` maps discovered full tool names (or `tool_execute:<inner>`
    for the TikTok gateway) to their input schema (or None). Every reference
    operation is recorded AVAILABLE if its tool was seen, else UNAVAILABLE.
    Spend operations are recorded HUMAN_APPROVAL_REQUIRED until the user
    grants autonomy (see runtime.autonomy)."""
    scope = scope_for(platform, account_id)
    seen = {}

    def _short(name: str) -> str:
        # compare by server-agnostic suffix so claude.ai-prefixed names match
        return name.split("__", 2)[-1] if name.startswith("mcp__") else name

    by_short = {_short(k): v for k, v in tools.items()}
    for op, ref in CAPABILITIES.get(platform, {}).items():
        if ref is None:
            seen[op] = record(conn, scope, op, None, UNSUPPORTED, None, "no connector tool exists for this operation")
            continue
        if not ref.startswith("mcp__"):
            continue  # API-adapter entries are verified by `verify-drive`, not by tool listing
        key = _short(ref)
        if key in by_short:
            state = HUMAN_APPROVAL_REQUIRED if op in SPEND_OPERATIONS or op.split("__")[0] in SPEND_OPERATIONS else AVAILABLE
            prev = get(conn, scope, op)
            if prev and prev["state"] == VERIFIED_AUTONOMOUS:
                state = VERIFIED_AUTONOMOUS
            seen[op] = record(conn, scope, op, ref, state, by_short[key])
        else:
            seen[op] = record(conn, scope, op, ref, UNAVAILABLE, None, "tool not exposed in this session")
    return {"scope": scope, "operations": seen}


def mark_autonomous(conn, scope: str, operations: list[str]) -> list[str]:
    """Promote AVAILABLE/HUMAN_APPROVAL_REQUIRED operations to
    VERIFIED_AUTONOMOUS (called only from an explicit autonomy grant)."""
    done = []
    for op in operations:
        rec = get(conn, scope, op)
        if rec and rec["state"] in (AVAILABLE, HUMAN_APPROVAL_REQUIRED):
            conn.execute("UPDATE capability_registry SET state=?, verified_at=? WHERE scope=? AND operation=?",
                         (VERIFIED_AUTONOMOUS, utcnow_iso(), scope, op))
            done.append(op)
    conn.commit()
    return done
