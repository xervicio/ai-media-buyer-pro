"""Creative registry and deduplication (per account, never across accounts).

Identity checks, strongest first:
  1. Drive file ID already registered for this account
  2. SHA-256 of file bytes already registered (catches renamed copies)
  3. Platform asset ID (Meta image hash / video id, TikTok material id)
  4. Perceptual hash within the Hamming threshold -> QUARANTINE for review
A creative is only ever accepted from the account's own Drive folder(s).
"""
from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass

from ai_media_buyer.storage.db import log_event, now_iso, tx
from ai_media_buyer.util import looks_like_injection


class CrossAccountError(PermissionError):
    pass


@dataclass
class DedupResult:
    decision: str          # NEW | DUPLICATE | QUARANTINE
    creative_uid: str | None
    matched_on: str | None
    detail: str = ""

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


def _allowed_folders(account_cfg: dict) -> set:
    src = account_cfg["creative_source"]
    return {src["drive_folder_id"], *src.get("allowed_subfolder_ids", [])}


def check(conn, account_key: str, account_cfg: dict, *, drive_file_id: str | None, drive_folder_id: str | None,
          sha256: str | None, platform_asset_ids: list | None = None, phash: str | None = None,
          phash_threshold: int = 6) -> DedupResult:
    if drive_folder_id is not None and drive_folder_id not in _allowed_folders(account_cfg):
        raise CrossAccountError("creative folder is not assigned to this account")
    q = conn.execute
    if drive_file_id:
        row = q("SELECT creative_uid FROM creatives WHERE account_key=? AND drive_file_id=?",
                (account_key, drive_file_id)).fetchone()
        if row:
            return DedupResult("DUPLICATE", row[0], "drive_file_id")
    if sha256:
        row = q("SELECT creative_uid FROM creatives WHERE account_key=? AND sha256=?", (account_key, sha256)).fetchone()
        if row:
            return DedupResult("DUPLICATE", row[0], "sha256", "identical bytes (possibly renamed)")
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
    return DedupResult("NEW", None, None)


def register(conn, account_key: str, account_cfg: dict, *, drive_file_id: str, drive_folder_id: str, sha256: str,
             file_name: str = "", platform_asset_ids: list | None = None, phash: str | None = None,
             phash_threshold: int = 6) -> DedupResult:
    with tx(conn):
        res = check(conn, account_key, account_cfg, drive_file_id=drive_file_id, drive_folder_id=drive_folder_id,
                    sha256=sha256, platform_asset_ids=platform_asset_ids, phash=phash, phash_threshold=phash_threshold)
        if res.decision == "DUPLICATE":
            log_event(conn, "creative_duplicate", f"{res.matched_on} -> {res.creative_uid}", account_key)
            return res
        uid = uuid.uuid4().hex
        flags = ["UNTRUSTED_METADATA_INSTRUCTIONS"] if looks_like_injection(file_name) else []
        status = "quarantined" if res.decision == "QUARANTINE" else "registered"
        ts = now_iso()
        conn.execute(
            "INSERT INTO creatives(creative_uid,account_key,drive_file_id,drive_folder_id,sha256,phash,file_name,status,"
            "flags,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (uid, account_key, drive_file_id, drive_folder_id, sha256, phash, file_name[:200], status,
             json.dumps(flags), ts, ts),
        )
        for pid in platform_asset_ids or []:
            conn.execute("INSERT OR IGNORE INTO creative_platform_assets VALUES (?,?,?)", (account_key, str(pid), uid))
        log_event(conn, "creative_registered", f"{uid} status={status}", account_key)
        return DedupResult("QUARANTINE" if status == "quarantined" else "NEW", uid, res.matched_on, res.detail)


def link_platform_asset(conn, account_key: str, creative_uid: str, platform_asset_id: str):
    with tx(conn):
        row = conn.execute("SELECT account_key FROM creatives WHERE creative_uid=?", (creative_uid,)).fetchone()
        if not row or row[0] != account_key:
            raise CrossAccountError("creative does not belong to this account")
        conn.execute("INSERT OR IGNORE INTO creative_platform_assets VALUES (?,?,?)",
                     (account_key, str(platform_asset_id), creative_uid))


def mark(conn, account_key: str, creative_uid: str, status: str, classification: str | None = None):
    if status not in ("registered", "testing", "tested", "quarantined", "rejected"):
        raise ValueError("bad status")
    with tx(conn):
        row = conn.execute("SELECT account_key, first_tested_at FROM creatives WHERE creative_uid=?", (creative_uid,)).fetchone()
        if not row or row[0] != account_key:
            raise CrossAccountError("creative does not belong to this account")
        first = row[1] or (now_iso() if status == "testing" else None)
        conn.execute("UPDATE creatives SET status=?, classification=COALESCE(?,classification), first_tested_at=?, "
                     "updated_at=? WHERE creative_uid=?", (status, classification, first, now_iso(), creative_uid))


def eligible_for_testing(conn, account_key: str, creative_uid: str) -> tuple[bool, str]:
    row = conn.execute("SELECT account_key, status, first_tested_at FROM creatives WHERE creative_uid=?",
                       (creative_uid,)).fetchone()
    if not row or row["account_key"] != account_key:
        return False, "creative not registered for this account"
    if row["status"] == "quarantined":
        return False, "quarantined: possible near-duplicate, needs manual review"
    if row["first_tested_at"] or row["status"] in ("testing", "tested"):
        return False, "already tested"
    if row["status"] == "rejected":
        return False, "rejected"
    return True, "ok"
