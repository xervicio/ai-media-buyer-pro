"""Google Drive folder link parsing and folder verification.

The user pastes the folder link they already use for sharing. This module
extracts the folder ID (and resource key, if present) so the user never has
to. Nothing here contacts Google: `verify_folder_metadata` checks metadata
that was fetched through the connected Drive account or the official API.

Stored form (runtime database only, never the repository):
  creative_source.drive_folder_id   - folder ID
  creative_source.resource_key      - optional; needed for some older links
The original URL is never stored.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

FOLDER_MIME = "application/vnd.google-apps.folder"
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{10,80}$")
_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{4,120}$")
_DRIVE_HOSTS = {"drive.google.com"}


class DriveLinkError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class DriveFolderRef:
    folder_id: str
    resource_key: str | None
    source: str          # "folder_url" | "open_id_url" | "raw_id"

    def as_config(self) -> dict:
        out = {"drive_folder_id": self.folder_id}
        if self.resource_key:
            out["resource_key"] = self.resource_key
        return out


def parse_folder_link(text: str, allow_raw_id: bool = True) -> DriveFolderRef:
    if not isinstance(text, str) or not text.strip():
        raise DriveLinkError("empty", "No Google Drive folder link was given.")
    s = text.strip().strip("<>\"'")
    if "://" not in s and not s.startswith("drive.google.com"):
        if allow_raw_id and _ID_RE.match(s):
            return DriveFolderRef(s, None, "raw_id")
        raise DriveLinkError("not_a_link", "That is not a Google Drive folder link.")
    if s.startswith("drive.google.com"):
        s = "https://" + s
    parts = urlsplit(s)
    if parts.scheme != "https":
        raise DriveLinkError("insecure_scheme", "Drive links must start with https://.")
    host = (parts.hostname or "").lower()
    if parts.username or parts.password or parts.port not in (None, 443):
        raise DriveLinkError("bad_domain", "The link contains credentials or an unusual port; refusing it.")
    if host == "docs.google.com":
        raise DriveLinkError("file_link", "This is a Google Docs/Sheets/Slides file link, not a folder link.")
    if host not in _DRIVE_HOSTS:
        raise DriveLinkError("bad_domain", f"The link is not on drive.google.com (got {host or 'no host'}).")
    q = parse_qs(parts.query)
    resource_key = (q.get("resourcekey") or q.get("resourceKey") or [None])[0]
    if resource_key is not None and not _KEY_RE.match(resource_key):
        raise DriveLinkError("bad_resource_key", "The link's resource key is malformed.")
    path = re.sub(r"/+", "/", parts.path)
    if re.search(r"/file/d/", path):
        raise DriveLinkError("file_link", "This is a link to a single file. Share the folder link instead.")
    m = re.search(r"/folders/([^/?#]+)", path)
    if m:
        fid, source = m.group(1), "folder_url"
    elif path.rstrip("/") in ("/open", "/folderview", "/drive/folderview"):
        ids = q.get("id") or []
        if not ids:
            raise DriveLinkError("missing_id", "The link has no folder id.")
        fid, source = ids[0], "open_id_url"
    elif re.search(r"/drive/(u/\d+/)?(my-drive|shared-with-me|recent|starred|home)\b", path):
        raise DriveLinkError("not_a_folder_link", "This link opens a Drive view, not a specific folder.")
    else:
        raise DriveLinkError("not_a_folder_link", "Could not find a folder in this Drive link.")
    if not _ID_RE.match(fid):
        raise DriveLinkError("bad_id", "The folder id in the link is malformed.")
    return DriveFolderRef(fid, resource_key, source)


def resource_key_header(folder_id: str, resource_key: str | None) -> dict:
    """Header Drive API v3 uses for link-shared items with a resource key."""
    return {"X-Goog-Drive-Resource-Keys": f"{folder_id}/{resource_key}"} if resource_key else {}


def verify_folder_metadata(meta: dict, expected_id: str) -> dict:
    """Check Drive metadata for the folder. Returns {ok, problems, guidance}.
    `meta` is a Drive v3 `files.get` response with fields
    id,name,mimeType,trashed,driveId,capabilities(canListChildren,canDownload)."""
    problems, guidance = [], []
    if not isinstance(meta, dict) or not meta:
        return {"ok": False, "problems": ["no metadata returned (folder not found or no access)"],
                "guidance": ["Share the folder with the Google account connected to Claude (Viewer is enough). "
                             "Do not make it public."]}
    if str(meta.get("id")) != expected_id:
        problems.append("metadata is for a different item than the link")
    if meta.get("mimeType") != FOLDER_MIME:
        problems.append(f"the link points to a {meta.get('mimeType', 'non-folder item')}, not a folder")
        guidance.append("Open the folder in Drive and copy its link (Share > Copy link).")
    if meta.get("trashed"):
        problems.append("the folder is in the trash")
    caps = meta.get("capabilities") or {}
    if caps.get("canListChildren") is False:
        problems.append("the connected account cannot list this folder's files")
        guidance.append("Give the connected Google account at least Viewer access to the folder.")
    if caps.get("canDownload") is False:
        problems.append("downloads are disabled for this folder (owner restricted download/copy)")
        guidance.append("Ask the folder owner to allow viewers to download, or grant the connected account Editor access.")
    if "canListChildren" not in caps or "canDownload" not in caps:
        problems.append("list/download permissions could not be confirmed")
    return {"ok": not problems, "problems": problems, "guidance": guidance,
            "name": meta.get("name"), "shared_drive": bool(meta.get("driveId"))}
