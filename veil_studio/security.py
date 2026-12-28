"""HTTP boundary checks and typed command arguments."""
import math
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def valid_request(headers, host, post):
    for key in ("Host", "Origin", "Sec-Fetch-Site", "Content-Length", "Content-Type"):
        if len(headers.get_all(key, [])) > 1:
            return False
    authority = headers.get("Host", "").lower()
    if not re.fullmatch(r"(?:[a-z0-9._-]+|\[[\da-f:]+\])(?::[0-9]+)?", authority):
        return False
    try:
        target = urlsplit("//" + authority)
        if target.hostname not in LOOPBACK | {host.lower()} or target.port == 0:
            return False
        if not post:
            return True
        if headers.get("Sec-Fetch-Site", "").strip().lower() == "cross-site":
            return False
        if "Origin" not in headers:
            return True
        origin = urlsplit(headers["Origin"])
        return (origin.scheme in ("http", "https") and not origin.path and
                not origin.query and not origin.fragment and origin.username is None and
                origin.port != 0 and (origin.netloc.lower() == authority or
                origin.hostname in LOOPBACK and target.hostname in LOOPBACK))
    except ValueError:
        return False


INLINE_TYPES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
    ".glb": "model/gltf-binary", ".gltf": "model/gltf+json", ".json": "application/json",
    ".mp4": "video/mp4", ".webm": "video/webm", ".wav": "audio/wav", ".mp3": "audio/mpeg",
    ".ogg": "audio/ogg",
}
DOWNLOAD_TYPES = {".svg", ".pat", ".blend", ".txt", ".md", ".sculta"}


def static_path(raw, core, packs):
    decoded = unquote(raw)
    parts = [p for p in decoded.split("/") if p]
    if not parts or any(p.startswith(".") or p.endswith((" ", ".")) or
                        any(c in p for c in ("\\", "\0", ":")) for p in parts):
        return None
    root = core
    if parts[0] == "packs":
        if len(parts) < 4 or parts[2] not in ("assets", "materials", "stage"):
            return None
        try:
            root = packs.get_pack_root(parts[1])
        except (LookupError, ValueError, FileNotFoundError):
            return None
        if not root:
            return None
        parts = parts[2:]
    elif parts[0] not in ("viewer", "assets", "materials", "docs") and parts[:2] != ["stage", "renders"]:
        return None
    if parts[0] in ("assets", "materials", "stage"):
        suffix = Path(parts[-1]).suffix.lower()
        if decoded.endswith("/") or (suffix not in INLINE_TYPES and suffix not in DOWNLOAD_TYPES):
            return None
    root = path = Path(root)
    if any(p.is_symlink() for p in (root, *root.parents)):
        return None
    if root == core and parts[0] == "stage" and parts[:2] != ["stage", "renders"]:
        return None
    for part in parts:
        path /= part
        if path.is_symlink():
            return None
    if path.is_dir():
        if parts[0] not in ("viewer", "docs"):
            return None
        path /= "index.html"
    if not path.is_symlink() and path.is_file() and path.resolve().is_relative_to(root.resolve()):
        return path
    return None


def cli_text(value):
    if not isinstance(value, str) or "\0" in value or value.strip().startswith("-"):
        raise ValueError("Invalid text argument")
    value.encode()
    return value.strip()


def integer(value):
    if type(value) not in (int, str):
        raise ValueError("Expected an integer")
    return int(value)


def number(value):
    if type(value) not in (int, float, str) or not math.isfinite(float(value)):
        raise ValueError("Expected a finite number")
    return float(value)


class MissingTool(Exception):
    pass
