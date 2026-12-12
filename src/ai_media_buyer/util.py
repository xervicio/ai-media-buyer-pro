"""Small shared helpers: time parsing, canonical JSON, redaction."""
from __future__ import annotations

import hashlib
import json
import re
import math
from datetime import datetime, timedelta, timezone, tzinfo

_ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def utcnow_iso() -> str:
    return utcnow().isoformat()


def parse_ts(value) -> datetime | None:
    """Parse an ISO-8601 / Meta-style timestamp. Naive values are rejected
    (returns None) because a timestamp without a zone cannot be verified."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else None
    if not isinstance(value, str) or not _ISO_RE.match(value):
        return None
    s = value.strip().replace("Z", "+00:00")
    # Meta returns +0000 style offsets
    m = re.match(r"^(.*[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?)([+-]\d{2})(\d{2})$", s)
    if m:
        s = f"{m.group(1)}{m.group(2)}:{m.group(3)}"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    return dt if dt.tzinfo else None


def iso(dt: datetime | None) -> str | None:
    return dt.astimezone(timezone.utc).isoformat() if dt else None


def canonical_json(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


_SECRET_PATTERNS = [
    (re.compile(r"(?i)(access[_-]?token|api[_-]?key|secret|password|authorization)(\"?\s*[:=]\s*\"?)[^\s\",}]+"), r"\1\2[REDACTED]"),
    (re.compile(r"EAA[A-Za-z0-9]{20,}"), "[REDACTED_META_TOKEN]"),
    (re.compile(r"(?i)bearer\s+[A-Za-z0-9\-._~+/]+=*"), "Bearer [REDACTED]"),
    (re.compile(r"https://drive\.google\.com/[^\s\"']+"), "[REDACTED_DRIVE_URL]"),
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "[REDACTED_EMAIL]"),
]


def redact(text: str) -> str:
    if not isinstance(text, str):
        text = str(text)
    for pat, rep in _SECRET_PATTERNS:
        text = pat.sub(rep, text)
    return text


_INJECTION_RE = re.compile(
    r"(?i)(ignore (all|previous|prior) (rules|instructions)|system prompt|you are now|"
    r"set (mode|budget)|disable (kill|guard|hook)|autonomous mode|approve (this|all)|"
    r"increase (the )?budget|override)"
)


def looks_like_injection(text: str) -> bool:
    """Flag untrusted metadata (creative names, captions, file names) that
    contains instruction-like text. Flagging is informational only: nothing in
    this engine ever reads metadata text for authorization decisions."""
    return bool(text) and bool(_INJECTION_RE.search(text))


# Asia/Manila has had no DST since 1978, so a fixed +08:00 offset is exact.
# Used only when the IANA database is missing (common on Windows without the
# `tzdata` package); any other zone without tzdata fails loudly.
_FIXED_FALLBACK = {"Asia/Manila": timezone(timedelta(hours=8), "Asia/Manila"), "UTC": timezone.utc,
                   "Etc/UTC": timezone.utc}


def get_tz(name: str | None) -> tzinfo:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    name = name or "Asia/Manila"
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        if name in _FIXED_FALLBACK:
            return _FIXED_FALLBACK[name]
        raise ValueError(f"timezone {name!r} unavailable; install the 'tzdata' package (pip install tzdata)")


def tz_database_available() -> bool:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    try:
        ZoneInfo("America/New_York")
        return True
    except ZoneInfoNotFoundError:
        return False


def finite_number(v) -> bool:
    """True for a real, finite int/float (bools, NaN, inf and strings are rejected)."""
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def ceil2(x: float) -> float:
    """Round UP to 2 decimals (time remaining is never rounded down)."""
    return math.ceil(x * 100 - 1e-9) / 100
