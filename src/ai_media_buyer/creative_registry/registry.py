"""Creative registry, lifecycle and deduplication (per account, never across).

Identity is separate from testing history:
  * KNOWN      - the same Drive file with the same bytes is already registered.
                 It stays ELIGIBLE while it has not been published/tested.
  * DUPLICATE  - identical bytes (renamed copy), a matching platform asset, or
                 the same file that is already in/after testing. Never re-tested.
  * REVISION   - same Drive file ID but different bytes: a genuinely revised
                 asset, registered as a new revision (eligible).
  * QUARANTINE - perceptual/video-fingerprint/name-only near match, or flagged
                 metadata: held for human review, never auto-tested.
  * NEW        - first time seen.

Lifecycle (only `transition` changes it; every change is logged):
DISCOVERED > REGISTERED > VALIDATED > QUEUED > DOWNLOADING > DOWNLOADED >
UPLOADING > UPLOADED > DRAFT_CREATED > PUBLISH_PENDING > PUBLISHED > TESTING >
TESTED > VALIDATED_WINNER | CONFIRMED_LOSER, plus FAILED_RETRYABLE,
FAILED_PERMANENT, QUARANTINED. A creative becomes TESTING only after a
verified publication AND confirmed delivery.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass

from ai_media_buyer.storage.db import log_event, now_iso, tx
from ai_media_buyer.util import looks_like_injection

STATES = ("DISCOVERED", "REGISTERED", "VALIDATED", "QUEUED", "DOWNLOADING", "DOWNLOADED", "UPLOADING", "UPLOADED",
          "DRAFT_CREATED", "PUBLISH_PENDING", "PUBLISHED", "TESTING", "TESTED", "VALIDATED_WINNER",
          "CONFIRMED_LOSER", "FAILED_RETRYABLE", "FAILED_PERMANENT", "QUARANTINED")
DRAFT_STATES = {"DRAFT_CREATED", "PUBLISH_PENDING"}
TESTED_OR_LIVE = {"PUBLISHED", "TESTING", "TESTED", "VALIDATED_WINNER", "CONFIRMED_LOSER"}

_FAIL = {"FAILED_RETRYABLE", "FAILED_PERMANENT", "QUARANTINED"}
TRANSITIONS = {
    "DISCOVERED": {"REGISTERED"} | _FAIL,
    "REGISTERED": {"VALIDATED", "QUEUED", "DOWNLOADING"} | _FAIL,
    "VALIDATED": {"QUEUED", "DOWNLOADING"} | _FAIL,
    "QUEUED": {"DOWNLOADING", "REGISTERED"} | _FAIL,
    "DOWNLOADING": {"DOWNLOADED"} | _FAIL,
    "DOWNLOADED": {"VALIDATED", "UPLOADING", "QUEUED"} | _FAIL,
    "UPLOADING": {"UPLOADED"} | _FAIL,
    "UPLOADED": {"DRAFT_CREATED", "PUBLISH_PENDING"} | _FAIL,
    "DRAFT_CREATED": {"PUBLISH_PENDING", "PUBLISHED"} | _FAIL,
    "PUBLISH_PENDING": {"PUBLISHED", "DRAFT_CREATED"} | _FAIL,
    "PUBLISHED": {"TESTING", "FAILED_PERMANENT", "QUARANTINED"},
    "TESTING": {"TESTED", "VALIDATED_WINNER", "CONFIRMED_LOSER"},
    "TESTED": {"VALIDATED_WINNER", "CONFIRMED_LOSER"},
    "VALIDATED_WINNER": {"TESTED", "CONFIRMED_LOSER"},
    "CONFIRMED_LOSER": {"TESTED"},
    # a retry resumes from the last durable checkpoint, decided by reconciliation
    "FAILED_RETRYABLE": {"QUEUED", "DOWNLOADING", "DOWNLOADED", "UPLOADING", "UPLOADED", "DRAFT_CREATED",
                         "PUBLISH_PENDING", "PUBLISHED", "FAILED_PERMANENT", "QUARANTINED"},
    "FAILED_PERMANENT": {"QUARANTINED"},
    "QUARANTINED": {"REGISTERED", "FAILED_PERMANENT"},  # REGISTERED only via human release
}
MAX_ATTEMPTS = 3
_V1_STATUS = {"REGISTERED": "registered", "TESTING": "testing", "TESTED": "tested", "VALIDATED_WINNER": "tested",
              "CONFIRMED_LOSER": "tested", "PUBLISHED": "testing", "QUARANTINED": "quarantined",
              "FAILED_PERMANENT": "rejected"}


class CrossAccountError(PermissionError):
    pass


class LifecycleError(ValueError):
    pass


@dataclass
class DedupResult:
    decision: str          # NEW | KNOWN | REVISION | DUPLICATE | QUARANTINE
    creative_uid: str | None
    matched_on: str | None
    detail: str = ""
    eligible: bool = False
    lifecycle: str | None = None

    def as_dict(self):
        return self.__dict__.copy()


def file_sha256(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def hamming(a: str, b: str) -> int:
    if len(a) != len(b):
        return 10**6
    return bin(int(a, 16) ^ int(b, 16)).count("1")


def norm_name(name: str) -> str:
    base = re.sub(r"\.[A-Za-z0-9]{2,4}$", "", (name or "").lower())
    return re.sub(r"(copy|final|v\d+|\(\d+\)|[-_ .]+)", "", base)


def _allowed_folders(account_cfg: dict) -> set:
    src = account_cfg["creative_source"]
    return {src["drive_folder_id"], *src.get("allowed_subfolder_ids", [])}


def _row(conn, uid):
    return conn.execute("SELECT * FROM creatives WHERE creative_uid=?", (uid,)).fetchone()


def _owned(conn, account_key, uid):
    row = _row(conn, uid)
    if not row or row["account_key"] != account_key:
        raise CrossAccountError("creative does not belong to this account")
    return row


_FROM_V1 = {"registered": "REGISTERED", "testing": "TESTING", "tested": "TESTED",
            "quarantined": "QUARANTINED", "rejected": "FAILED_PERMANENT"}


def lifecycle_of(row) -> str:
    # a row written by v1 code (no lifecycle yet) keeps its tested/testing meaning
    return row["lifecycle"] or _FROM_V1.get(row["status"] or "", "REGISTERED")


def _tested_sha(conn, account_key, sha256, exclude_uid=None) -> str | None:
    if not sha256:
        return None
    for r in conn.execute("SELECT creative_uid, lifecycle FROM creatives WHERE account_key=? AND sha256=?",
                          (account_key, sha256)):
        if r["creative_uid"] != exclude_uid and r["lifecycle"] in TESTED_OR_LIVE | DRAFT_STATES:
            return r["creative_uid"]
    return None


def check(conn, account_key: str, account_cfg: dict, *, drive_file_id: str | None, drive_folder_id: str | None,
          sha256: str | None, platform_asset_ids: list | None = None, phash: str | None = None,
          phash_threshold: int = 6, video_fingerprint: str | None = None, file_name: str = "") -> DedupResult:
    if drive_folder_id is not None and drive_folder_id not in _allowed_folders(account_cfg):
        raise CrossAccountError("creative folder is not assigned to this account")
    q = conn.execute
    if drive_file_id:
        rows = q("SELECT * FROM creatives WHERE account_key=? AND drive_file_id=? ORDER BY revision DESC",
                 (account_key, drive_file_id)).fetchall()
        if rows:
            same = next((r for r in rows if sha256 and r["sha256"] == sha256), None)
            if same or not sha256:
                r = same or rows[0]
                lc = lifecycle_of(r)
                ok, why = _eligibility(conn, account_key, r)
                if ok:
                    return DedupResult("KNOWN", r["creative_uid"], "drive_file_id",
                                       "already registered, not yet tested: still eligible", True, lc)
                return DedupResult("DUPLICATE", r["creative_uid"], "drive_file_id", why, False, lc)
            if not _tested_sha(conn, account_key, sha256):
                return DedupResult("REVISION", rows[0]["creative_uid"], "drive_file_id",
                                   f"file content changed since revision {rows[0]['revision']}", True,
                                   lifecycle_of(rows[0]))
    if sha256:
        row = q("SELECT * FROM creatives WHERE account_key=? AND sha256=? ORDER BY created_at", (account_key, sha256)).fetchone()
        if row:
            return DedupResult("DUPLICATE", row["creative_uid"], "sha256", "identical bytes (possibly renamed)",
                               False, lifecycle_of(row))
    for pid in platform_asset_ids or []:
        row = q("SELECT creative_uid FROM creative_platform_assets WHERE account_key=? AND platform_asset_id=?",
                (account_key, str(pid))).fetchone()
        if row:
            return DedupResult("DUPLICATE", row[0], "platform_asset_id")
    if phash:
        for row in q("SELECT creative_uid, phash FROM creatives WHERE account_key=? AND phash IS NOT NULL", (account_key,)):
            d = hamming(phash, row["phash"])
            if d <= phash_threshold:
                return DedupResult("QUARANTINE", row["creative_uid"], "perceptual_hash", f"hamming distance {d}")
    if video_fingerprint:
        row = q("SELECT creative_uid FROM creatives WHERE account_key=? AND video_fingerprint=?",
                (account_key, video_fingerprint)).fetchone()
        if row:
            return DedupResult("QUARANTINE", row[0], "video_fingerprint", "same duration and dimensions; possible re-encode")
    if file_name:
        nn = norm_name(file_name)
        if len(nn) >= 6:
            for row in q("SELECT creative_uid, file_name FROM creatives WHERE account_key=? AND source='platform_history'",
                         (account_key,)):
                if norm_name(row["file_name"] or "") == nn:
                    return DedupResult("QUARANTINE", row[0], "historical_name",
                                       "name matches a historical platform creative; bytes could not be compared")
    return DedupResult("NEW", None, None, eligible=True)


def register(conn, account_key: str, account_cfg: dict, *, drive_file_id: str, drive_folder_id: str, sha256: str,
             file_name: str = "", platform_asset_ids: list | None = None, phash: str | None = None,
             phash_threshold: int = 6, media: dict | None = None, drive_modified_time: str | None = None,
             drive_md5: str | None = None) -> DedupResult:
    media = media or {}
    with tx(conn):
        res = check(conn, account_key, account_cfg, drive_file_id=drive_file_id, drive_folder_id=drive_folder_id,
                    sha256=sha256, platform_asset_ids=platform_asset_ids, phash=phash, phash_threshold=phash_threshold,
                    video_fingerprint=media.get("video_fingerprint"), file_name=file_name)
        if res.decision in ("DUPLICATE", "KNOWN"):
            log_event(conn, "creative_" + res.decision.lower(), f"{res.matched_on} -> {res.creative_uid}", account_key)
            return res
        revision, supersedes = 1, None
        if res.decision == "REVISION":
            prev = _row(conn, res.creative_uid)
            revision, supersedes = (prev["revision"] or 1) + 1, prev["creative_uid"]
        uid = uuid.uuid4().hex
        flags = ["UNTRUSTED_METADATA_INSTRUCTIONS"] if looks_like_injection(file_name) else []
        quarantined = res.decision == "QUARANTINE" or bool(flags)
        lc = "QUARANTINED" if quarantined else ("VALIDATED" if media.get("ok") else "REGISTERED")
        ts = now_iso()
        conn.execute(
            "INSERT INTO creatives(creative_uid,account_key,drive_file_id,drive_folder_id,sha256,phash,file_name,status,"
            "flags,created_at,updated_at,lifecycle,revision,supersedes_uid,duplicate_of_uid,mime_type,size_bytes,width,"
            "height,duration_s,video_fingerprint,drive_modified_time,drive_md5) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (uid, account_key, drive_file_id, drive_folder_id, sha256, phash, file_name[:200],
             _V1_STATUS.get(lc, "registered"), json.dumps(flags), ts, ts, lc, revision, supersedes,
             res.creative_uid if res.decision == "QUARANTINE" else None, media.get("mime_type"), media.get("size_bytes"),
             media.get("width"), media.get("height"), media.get("duration_s"), media.get("video_fingerprint"),
             drive_modified_time, drive_md5))
        for pid in platform_asset_ids or []:
            conn.execute("INSERT OR IGNORE INTO creative_platform_assets VALUES (?,?,?)", (account_key, str(pid), uid))
        _event(conn, uid, account_key, None, lc, None, f"registered ({res.decision})")
        log_event(conn, "creative_registered", f"{uid} lifecycle={lc} revision={revision}", account_key)
        decision = "QUARANTINE" if quarantined else res.decision
        return DedupResult(decision, uid, res.matched_on, res.detail or ("flagged metadata" if flags else ""),
                           not quarantined, lc)


def _event(conn, uid, account_key, frm, to, run_id, detail=""):
    conn.execute("INSERT INTO creative_events(creative_uid,account_key,at,from_state,to_state,run_id,detail) "
                 "VALUES (?,?,?,?,?,?,?)", (uid, account_key, now_iso(), frm, to, run_id, (detail or "")[:500]))


def transition(conn, account_key: str, creative_uid: str, to_state: str, *, run_id: str | None = None,
               detail: str = "", platform_asset_id: str | None = None, upload_token: str | None = None,
               draft_ad_id: str | None = None, published_ad_id: str | None = None,
               publication_verified: bool = False, delivery_confirmed: bool = False,
               human_release: bool = False, error: str | None = None) -> dict:
    if to_state not in STATES:
        raise LifecycleError(f"unknown state {to_state}")
    with tx(conn):
        row = _owned(conn, account_key, creative_uid)
        frm = lifecycle_of(row)
        if to_state == frm:
            return dict(row)
        if to_state not in TRANSITIONS.get(frm, set()):
            raise LifecycleError(f"{frm} -> {to_state} is not allowed")
        if frm == "QUARANTINED" and to_state == "REGISTERED" and not human_release:
            raise LifecycleError("quarantined creatives are released only by a human")
        if to_state == "UPLOADED" and not (platform_asset_id or row["platform_asset_id"]):
            raise LifecycleError("UPLOADED needs the verified platform asset id")
        if to_state == "DRAFT_CREATED" and not (draft_ad_id or row["draft_ad_id"]):
            raise LifecycleError("DRAFT_CREATED needs the draft ad id")
        if to_state == "PUBLISHED" and not (publication_verified
                                            and (published_ad_id or row["published_ad_id"] or row["draft_ad_id"])):
            raise LifecycleError("PUBLISHED needs a verified publication and the ad id")
        if to_state == "TESTING" and not delivery_confirmed:
            raise LifecycleError("TESTING needs confirmed delivery of the published ad")
        attempts = row["attempts"] or 0
        if to_state == "FAILED_RETRYABLE":
            attempts += 1
            if attempts >= MAX_ATTEMPTS:
                to_state = "FAILED_PERMANENT"
                detail = f"{detail}; gave up after {attempts} attempts".strip("; ")
        first_tested = row["first_tested_at"] or (now_iso() if to_state == "TESTING" else None)
        conn.execute(
            "UPDATE creatives SET lifecycle=?, status=?, attempts=?, last_error=COALESCE(?,last_error), "
            "platform_asset_id=COALESCE(?,platform_asset_id), upload_token=COALESCE(?,upload_token), "
            "draft_ad_id=COALESCE(?,draft_ad_id), published_ad_id=COALESCE(?,published_ad_id), first_tested_at=?, "
            "updated_at=? WHERE creative_uid=?",
            (to_state, _V1_STATUS.get(to_state, row["status"]), attempts, error, platform_asset_id, upload_token,
             draft_ad_id, published_ad_id or (row["draft_ad_id"] if to_state == "PUBLISHED" else None), first_tested,
             now_iso(), creative_uid))
        if platform_asset_id:
            conn.execute("INSERT OR IGNORE INTO creative_platform_assets VALUES (?,?,?)",
                         (account_key, str(platform_asset_id), creative_uid))
        _event(conn, creative_uid, account_key, frm, to_state, run_id, detail or error or "")
        return dict(_row(conn, creative_uid))


def _eligibility(conn, account_key, row) -> tuple[bool, str]:
    lc = lifecycle_of(row)
    if lc == "QUARANTINED":
        return False, "quarantined: possible near-duplicate or flagged metadata, needs manual review"
    if lc == "FAILED_PERMANENT":
        return False, "failed permanently"
    if lc in DRAFT_STATES:
        return False, f"{lc}: resume the existing draft, never create another ad"
    if lc in TESTED_OR_LIVE or row["first_tested_at"]:
        return False, "already tested"
    other = _tested_sha(conn, account_key, row["sha256"], row["creative_uid"])
    if other:
        return False, f"identical bytes already published/tested as {other}"
    return True, "ok"


def eligible_for_testing(conn, account_key: str, creative_uid: str) -> tuple[bool, str]:
    row = _row(conn, creative_uid)
    if not row or row["account_key"] != account_key:
        return False, "creative not registered for this account"
    return _eligibility(conn, account_key, row)


def next_step(row) -> str:
    """What a resumed run must do next (never repeats a completed external step)."""
    return {
        "DISCOVERED": "register", "REGISTERED": "download", "VALIDATED": "download", "QUEUED": "download",
        "DOWNLOADING": "reconcile_download", "DOWNLOADED": "upload", "UPLOADING": "reconcile_upload",
        "UPLOADED": "create_draft", "DRAFT_CREATED": "publish_existing_draft", "PUBLISH_PENDING": "reconcile_publish",
        "PUBLISHED": "confirm_delivery", "FAILED_RETRYABLE": "reconcile_then_retry",
    }.get(lifecycle_of(row), "none")


def retry_pending(conn, account_key: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM creatives WHERE account_key=? AND lifecycle IN "
        "('QUEUED','DOWNLOADING','DOWNLOADED','UPLOADING','UPLOADED','DRAFT_CREATED','PUBLISH_PENDING','PUBLISHED',"
        "'FAILED_RETRYABLE') ORDER BY updated_at", (account_key,)).fetchall()
    return [{"creative_uid": r["creative_uid"], "lifecycle": lifecycle_of(r), "next_step": next_step(r),
             "attempts": r["attempts"], "last_error": r["last_error"], "platform_asset_id": r["platform_asset_id"],
             "draft_ad_id": r["draft_ad_id"]} for r in rows]


def import_history(conn, account_key: str, records: list[dict]) -> dict:
    """Register creatives that already ran on the platform as TESTED so Drive
    files matching their asset IDs are never re-tested.
    records: [{platform_asset_id, name?, ad_id?}]."""
    added = skipped = 0
    with tx(conn):
        for rec in records:
            pid = str(rec.get("platform_asset_id") or "")
            if not pid or conn.execute("SELECT 1 FROM creative_platform_assets WHERE account_key=? AND platform_asset_id=?",
                                       (account_key, pid)).fetchone():
                skipped += 1
                continue
            uid = uuid.uuid4().hex
            ts = now_iso()
            conn.execute(
                "INSERT INTO creatives(creative_uid,account_key,file_name,status,flags,created_at,updated_at,lifecycle,"
                "platform_asset_id,published_ad_id,first_tested_at,source) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (uid, account_key, str(rec.get("name") or "")[:200], "tested", "[]", ts, ts, "TESTED", pid,
                 rec.get("ad_id"), ts, "platform_history"))
            conn.execute("INSERT OR IGNORE INTO creative_platform_assets VALUES (?,?,?)", (account_key, pid, uid))
            _event(conn, uid, account_key, None, "TESTED", None, "imported from platform history")
            added += 1
    return {"imported": added, "skipped": skipped,
            "limitation": "historical creatives are matched by platform asset ID; Drive files whose bytes were "
                          "re-encoded by the platform cannot be byte-compared and are quarantined on name match"}


def link_platform_asset(conn, account_key: str, creative_uid: str, platform_asset_id: str):
    with tx(conn):
        _owned(conn, account_key, creative_uid)
        conn.execute("INSERT OR IGNORE INTO creative_platform_assets VALUES (?,?,?)",
                     (account_key, str(platform_asset_id), creative_uid))


_MARK_MAP = {"registered": "REGISTERED", "testing": "TESTING", "tested": "TESTED", "quarantined": "QUARANTINED",
             "rejected": "FAILED_PERMANENT"}


def mark(conn, account_key: str, creative_uid: str, status: str, classification: str | None = None):
    """v1 compatibility: direct status set for manual corrections. New code
    uses `transition`, which enforces the lifecycle."""
    if status not in _MARK_MAP:
        raise ValueError("bad status")
    with tx(conn):
        row = _owned(conn, account_key, creative_uid)
        first = row["first_tested_at"] or (now_iso() if status == "testing" else None)
        conn.execute("UPDATE creatives SET status=?, lifecycle=?, classification=COALESCE(?,classification), "
                     "first_tested_at=?, updated_at=? WHERE creative_uid=?",
                     (status, _MARK_MAP[status], classification, first, now_iso(), creative_uid))
        _event(conn, creative_uid, account_key, lifecycle_of(row), _MARK_MAP[status], None, "manual mark")


def history(conn, account_key: str) -> list[dict]:
    rows = conn.execute("SELECT creative_uid, drive_file_id, file_name, lifecycle, revision, platform_asset_id, "
                        "published_ad_id, first_tested_at, classification, source, flags FROM creatives "
                        "WHERE account_key=? ORDER BY created_at", (account_key,)).fetchall()
    return [dict(r) for r in rows]
