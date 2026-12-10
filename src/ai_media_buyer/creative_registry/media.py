"""Media validation from file bytes (stdlib only).

Detects the real type from magic bytes (never trusts the file name or the
Drive mimeType alone), reads image dimensions and MP4/MOV duration, and
computes SHA-256. A light container fingerprint for videos (duration +
dimensions) is used only to QUARANTINE possible re-encodes for review.
"""
from __future__ import annotations

import hashlib
import struct
from dataclasses import asdict, dataclass

IMAGE_TYPES = {"image/jpeg", "image/png", "image/gif", "image/webp"}
VIDEO_TYPES = {"video/mp4", "video/quicktime", "video/webm"}
LIMITS = {"image_max_bytes": 30 * 1024 * 1024, "video_max_bytes": 500 * 1024 * 1024,
          "min_side_px": 500, "min_video_s": 3.0, "max_video_s": 600.0}


@dataclass
class MediaInfo:
    ok: bool
    mime_type: str | None
    kind: str | None
    size_bytes: int
    sha256: str
    md5: str
    width: int | None = None
    height: int | None = None
    duration_s: float | None = None
    video_fingerprint: str | None = None
    problems: list | None = None

    def as_dict(self):
        return asdict(self)


def sniff(head: bytes) -> str | None:
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        return "video/quicktime" if brand == b"qt  " else "video/mp4"
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        return "video/webm"
    return None


def _png_dims(b):
    return struct.unpack(">II", b[16:24]) if len(b) >= 24 else (None, None)


def _gif_dims(b):
    return struct.unpack("<HH", b[6:10]) if len(b) >= 10 else (None, None)


def _jpeg_dims(b):
    i = 2
    while i + 9 < len(b):
        if b[i] != 0xFF:
            i += 1
            continue
        marker = b[i + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        seg = struct.unpack(">H", b[i + 2:i + 4])[0]
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            h, w = struct.unpack(">HH", b[i + 5:i + 9])
            return w, h
        i += 2 + seg
    return None, None


def _webp_dims(b):
    chunk = b[12:16]
    if chunk == b"VP8X" and len(b) >= 30:
        return 1 + int.from_bytes(b[24:27], "little"), 1 + int.from_bytes(b[27:30], "little")
    if chunk == b"VP8L" and len(b) >= 25:
        bits = int.from_bytes(b[21:25], "little")
        return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    if chunk == b"VP8 " and len(b) >= 30:
        w, h = struct.unpack("<HH", b[26:30])
        return w & 0x3FFF, h & 0x3FFF
    return None, None


def _mp4_info(path):
    """Walk top-level atoms; read mvhd (duration) and the first tkhd with a
    non-zero size (dimensions). Returns (duration_s, width, height)."""
    dur, w, h = None, None, None

    def walk(f, end, depth):
        nonlocal dur, w, h
        while f.tell() + 8 <= end:
            start = f.tell()
            hdr = f.read(8)
            if len(hdr) < 8:
                return
            size, typ = struct.unpack(">I4s", hdr)
            if size == 1:
                size = struct.unpack(">Q", f.read(8))[0]
            elif size == 0:
                size = end - start
            if size < 8:
                return
            if typ in (b"moov", b"trak") and depth < 3:
                walk(f, start + size, depth + 1)
            elif typ == b"mvhd":
                ver = f.read(1)[0]
                f.read(3)
                if ver == 1:
                    f.read(16)
                    ts, d = struct.unpack(">IQ", f.read(12))
                else:
                    f.read(8)
                    ts, d = struct.unpack(">II", f.read(8))
                dur = d / ts if ts else None
            elif typ == b"tkhd" and w is None:
                body = f.read(size - 8)
                if len(body) >= 8:
                    tw, th = struct.unpack(">II", body[-8:])
                    if tw and th:
                        w, h = tw >> 16, th >> 16
            f.seek(start + size)

    with open(path, "rb") as f:
        f.seek(0, 2)
        end = f.tell()
        f.seek(0)
        walk(f, end, 0)
    return dur, w, h


def inspect_file(path, declared_mime: str | None = None, expected_md5: str | None = None) -> MediaInfo:
    sha, md5, size = hashlib.sha256(), hashlib.md5(usedforsecurity=False), 0
    head = b""
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            if len(head) < 65536:
                head += chunk[: 65536 - len(head)]
            sha.update(chunk)
            md5.update(chunk)
            size += len(chunk)
    problems = []
    mime = sniff(head)
    info = MediaInfo(False, mime, None, size, sha.hexdigest(), md5.hexdigest(), problems=problems)
    if size == 0:
        problems.append("empty file")
    if mime is None:
        problems.append("unrecognised or unsupported media type")
        return info
    info.kind = "image" if mime in IMAGE_TYPES else "video"
    if declared_mime and declared_mime != mime and not (declared_mime.startswith("video/") and info.kind == "video"):
        problems.append(f"declared type {declared_mime} does not match file contents ({mime})")
    if expected_md5 and expected_md5.lower() != info.md5:
        problems.append("checksum mismatch with Drive (download corrupted or file changed)")
    if info.kind == "image":
        dims = {"image/png": _png_dims, "image/gif": _gif_dims, "image/jpeg": _jpeg_dims,
                "image/webp": _webp_dims}[mime](head)
        info.width, info.height = dims
        if size > LIMITS["image_max_bytes"]:
            problems.append("image exceeds 30 MiB")
        if not info.width or not info.height:
            problems.append("image dimensions unreadable (truncated or corrupt)")
        elif min(info.width, info.height) < LIMITS["min_side_px"]:
            problems.append(f"image too small ({info.width}x{info.height}); minimum side {LIMITS['min_side_px']}px")
    else:
        if size > LIMITS["video_max_bytes"]:
            problems.append("video exceeds 500 MiB")
        if mime in ("video/mp4", "video/quicktime"):
            try:
                info.duration_s, info.width, info.height = _mp4_info(path)
            except (struct.error, OSError, IndexError):
                problems.append("video container unreadable")
            if info.duration_s is None:
                problems.append("video duration unreadable (truncated or corrupt)")
            elif not LIMITS["min_video_s"] <= info.duration_s <= LIMITS["max_video_s"]:
                problems.append(f"video duration {info.duration_s:.1f}s outside {LIMITS['min_video_s']}-{LIMITS['max_video_s']}s")
            if info.duration_s:
                info.video_fingerprint = f"{round(info.duration_s, 1)}s:{info.width}x{info.height}"
        else:
            problems.append("WebM duration is not parsed; verify manually or convert to MP4")
    info.ok = not problems
    return info
