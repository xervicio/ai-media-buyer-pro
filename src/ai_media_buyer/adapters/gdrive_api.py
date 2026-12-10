"""Read-only Google Drive API v3 adapter (stdlib urllib).

Used when the installed Google Drive MCP connector exposes no list/download
tools (verified 2026-12-10: the connector in the development session offered
only metadata-of-shared-drives, revisions, share, update and trash tools).

Credentials are read from the runtime directory, never the repository:
  $AMB_HOME/credentials/gdrive.json  (0600) one of:
    {"access_token": "..."}                                   short-lived
    {"client_id", "client_secret", "refresh_token"}           OAuth refresh
  or environment variable AMB_GDRIVE_ACCESS_TOKEN.
Scope required: https://www.googleapis.com/auth/drive.readonly
This adapter only issues GET requests (plus the OAuth token refresh POST);
it cannot modify, share or trash anything.

`transport(method, url, headers, data) -> (status, headers, body_bytes)` is
injectable so tests never touch the network.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from ai_media_buyer.creative_registry.drive_link import FOLDER_MIME, resource_key_header

API = "https://www.googleapis.com/drive/v3"
TOKEN_URL = "https://oauth2.googleapis.com/token"
FIELDS = "id,name,mimeType,trashed,driveId,parents,md5Checksum,size,modifiedTime,resourceKey," \
         "capabilities(canListChildren,canDownload),imageMediaMetadata(width,height),videoMediaMetadata(width,height,durationMillis)"
MEDIA_MIMES = ("image/", "video/")


class DriveApiError(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(f"Drive API {status}: {message}")
        self.status = status


def _default_transport(method, url, headers, data=None):
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {}), e.read()


def credentials_path() -> Path:
    from ai_media_buyer.storage.db import runtime_dir

    return runtime_dir() / "credentials" / "gdrive.json"


def credentials_configured() -> bool:
    return bool(os.environ.get("AMB_GDRIVE_ACCESS_TOKEN")) or credentials_path().exists()


class DriveClient:
    def __init__(self, transport=None, token: str | None = None):
        self.transport = transport or _default_transport
        self._token = token

    # ---------------------------------------------------------------- auth
    def token(self) -> str:
        if self._token:
            return self._token
        env = os.environ.get("AMB_GDRIVE_ACCESS_TOKEN")
        if env:
            self._token = env
            return env
        p = credentials_path()
        if not p.exists():
            raise DriveApiError(401, "no Drive credentials configured (see references/google-drive-setup.md)")
        creds = json.loads(p.read_text())
        if creds.get("access_token"):
            self._token = creds["access_token"]
            return self._token
        if not all(creds.get(k) for k in ("client_id", "client_secret", "refresh_token")):
            raise DriveApiError(401, "credentials file needs access_token or client_id/client_secret/refresh_token")
        body = urllib.parse.urlencode({"client_id": creds["client_id"], "client_secret": creds["client_secret"],
                                       "refresh_token": creds["refresh_token"], "grant_type": "refresh_token"}).encode()
        st, _, raw = self.transport("POST", TOKEN_URL, {"Content-Type": "application/x-www-form-urlencoded"}, body)
        if st != 200:
            raise DriveApiError(st, "token refresh failed")
        self._token = json.loads(raw)["access_token"]
        return self._token

    def _get(self, path, params=None, extra_headers=None, raw=False):
        url = f"{API}/{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        headers = {"Authorization": f"Bearer {self.token()}", **(extra_headers or {})}
        st, hdrs, body = self.transport("GET", url, headers, None)
        if st != 200:
            msg = ""
            try:
                msg = json.loads(body).get("error", {}).get("message", "")
            except (ValueError, AttributeError):
                pass
            raise DriveApiError(st, msg or "request failed")
        return body if raw else json.loads(body)

    # ---------------------------------------------------------------- reads
    def get_metadata(self, file_id: str, resource_key: str | None = None) -> dict:
        return self._get(f"files/{urllib.parse.quote(file_id)}", {"fields": FIELDS, "supportsAllDrives": "true"},
                         resource_key_header(file_id, resource_key))

    def ancestry(self, folder_id: str, resource_key: str | None = None, max_depth: int = 20) -> list[str]:
        """Parent chain of a folder (nearest first). Stops at the root or at
        a parent the account cannot read."""
        out, cur, rk = [], folder_id, resource_key
        for _ in range(max_depth):
            try:
                meta = self._get(f"files/{urllib.parse.quote(cur)}", {"fields": "id,parents", "supportsAllDrives": "true"},
                                 resource_key_header(cur, rk))
            except DriveApiError:
                break
            parents = meta.get("parents") or []
            if not parents:
                break
            cur, rk = parents[0], None
            out.append(cur)
        return out

    def list_children(self, folder_id: str, resource_key: str | None = None, recursive: bool = True,
                      allowed_subfolders: set | None = None, max_depth: int = 5) -> list[dict]:
        """All media files under the folder, following pagination. Subfolders
        are entered only when `recursive` and (if given) listed in
        `allowed_subfolders`. Each file dict gets `_folder_id` (its parent)."""
        files, queue, seen = [], [(folder_id, resource_key, 0)], set()
        while queue:
            fid, rk, depth = queue.pop(0)
            if fid in seen:
                continue
            seen.add(fid)
            token = None
            while True:
                params = {"q": f"'{fid}' in parents and trashed=false", "pageSize": "200",
                          "fields": f"nextPageToken,files({FIELDS})", "supportsAllDrives": "true",
                          "includeItemsFromAllDrives": "true", "corpora": "allDrives"}
                if token:
                    params["pageToken"] = token
                page = self._get("files", params, resource_key_header(fid, rk))
                for f in page.get("files", []):
                    if f.get("mimeType") == FOLDER_MIME:
                        if recursive and depth < max_depth and (allowed_subfolders is None or f["id"] in allowed_subfolders):
                            queue.append((f["id"], f.get("resourceKey"), depth + 1))
                    elif str(f.get("mimeType", "")).startswith(MEDIA_MIMES):
                        files.append({**f, "_folder_id": fid})
                token = page.get("nextPageToken")
                if not token:
                    break
        return files

    def download(self, file_id: str, dest: Path, resource_key: str | None = None) -> Path:
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        body = self._get(f"files/{urllib.parse.quote(file_id)}", {"alt": "media", "supportsAllDrives": "true"},
                         resource_key_header(file_id, resource_key), raw=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        tmp.write_bytes(body)
        tmp.replace(dest)
        return dest
