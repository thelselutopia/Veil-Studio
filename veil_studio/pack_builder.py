"""Export only the active project's own content. Never follow paths from metadata."""
import io
import json
import os
import re
import stat
import uuid
import zipfile
from contextlib import contextmanager

from scripts.strip_png_metadata import SIGNATURE, strip_png
from . import imports
from .config import MAX_JSON_BYTES
from .files import file_id_for
from .pack_import import MAX_PNG_BYTES
from .packs import IMPORTS_ID, SLUG
from .projects import projects

MAX_EXPORT_BYTES = 250 * 1024 * 1024
GROUPS = ("props", "cast", "materials", "portraits", "scenes")
EXPORT = re.compile(r"([a-f0-9]{32,64})-([a-z0-9_-]{2,48}-v[A-Za-z0-9._-]{1,24}\.zip)")


def strip_png_metadata(data: bytes) -> bytes:
    """Reuse the importer's CRC and structure checks, retaining pixel chunks verbatim."""
    return strip_png(data)[0]


@contextmanager
def _directory(path, create=False):
    # Open each component relative to its pinned parent, including the workspace.
    path = path.absolute()
    fd = os.open(path.anchor, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for i, part in enumerate(path.parts[1:], 1):
            if part == "..":
                raise ValueError("Invalid directory")
            if create and i == len(path.parts) - 1:
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _children(folder):
    try:
        with _directory(folder) as fd:
            return [folder / name for name in sorted(os.listdir(fd))]
    except OSError:
        return []


def _file(path, limit=None):
    with _directory(path.parent) as fd:
        if not stat.S_ISREG(os.stat(path.name, dir_fd=fd, follow_symlinks=False).st_mode):
            raise ValueError("Unsafe export source")
        handle = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(handle, "rb") as stream:
        info = os.fstat(handle)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Unsafe export source")
        if limit is None:
            return info.st_size
        if info.st_size > limit:
            raise ValueError("Export exceeds size limit")
        data = stream.read(info.st_size + 1)
        if len(data) != info.st_size:
            raise ValueError("File changed during export")
        return data


def _json(path):
    doc = json.loads(_file(path, MAX_JSON_BYTES))
    if not isinstance(doc, dict):
        raise ValueError("Invalid document")
    return doc


def _safe_text(value):
    return isinstance(value, str) and not re.search(r"[\\/\x00-\x1f]", value)


def _entries(root, group):
    """Yield public rows plus private source-to-archive mappings."""
    if group == "scenes":
        for path in _children(root / "scenes"):
            if path.suffix == ".json" and SLUG.fullmatch(path.stem):
                yield dict(name=path.stem, title=path.stem), {path: f"templates/{path.name}"}
        return
    if group == "portraits":
        for path in _children(root / "imports/portraits"):
            if path.suffix in imports.KIND_EXTS["portrait"] and SLUG.fullmatch(path.stem):
                try:
                    _file(path)
                    fid = file_id_for(path)
                except (ValueError, OSError, RuntimeError):
                    continue
                yield dict(id=fid, name=path.name, thumb_url=f"../api/media?id={fid}"), {
                    path: f"cast_refs/{path.name}"}
        return
    folder = {"props": "assets/custom", "cast": "assets/cast", "materials": "materials"}[group]
    for base in _children(root / "imports" / folder):
        slug = base.name
        if not imports.SLUG.fullmatch(slug):
            continue
        meta = base / f"{slug}_meta.json"
        try:
            title = _json(meta).get("title")
        except (ValueError, OSError, RecursionError):
            continue
        row = dict(slug=slug, title=title if _safe_text(title) else slug, pack_id=IMPORTS_ID, thumb_url=None)
        if group == "materials":
            maps = base / "maps"
            channels = {"albedo", *imports.DEFAULTS}
            present = set(_children(maps))
            channels.update(c for c in imports.CHANNELS if (maps / f"{slug}_{c}.png") in present)
            paths = [meta, base / f"{slug}_sheet.png", maps / "export.json",
                     *(maps / f"{slug}_{c}.png" for c in sorted(channels))]
            row["thumb_url"] = f"../api/imports/file/{projects.active}/materials/{slug}/{slug}_sheet.png"
            yield row, {p: f"content/materials/{slug}/{p.relative_to(base).as_posix()}" for p in paths}
        else:
            row["category"] = "cast" if group == "cast" else "custom"
            yield row, {p: f"content/assets/{slug}/{p.name}" for p in (meta, base / f"{slug}.glb")}


def _catalog(root, group):
    for row, files in _entries(root, group):
        try:
            row["size_bytes"] = sum(_file(p) for p in files)
        except (OSError, ValueError):
            continue
        yield row, files


def list_export_candidates():
    root = projects.root()
    project = projects.describe(projects.active)
    title = project["title"] if _safe_text(project["title"]) else project["id"]
    return dict(ok=True, project=dict(id=project["id"], title=title),
                **{g: [row for row, _ in _catalog(root, g)] for g in GROUPS})


def _encode(doc):
    return json.dumps(doc, allow_nan=False).encode()


def _document(group, path, row):
    doc = _json(path)
    if group == "scenes":
        if doc.get("name") != row["name"]:
            raise ValueError("Invalid scene")
        doc.pop("_resolved_paths", None)
        doc.pop("battlemap", None)  # Project-local reference image.
        encoded = _encode(dict(id=row["name"], title=row["title"], scene=doc))
        if b"/" in encoded or b"\\\\" in encoded:
            raise ValueError("Unexpected path in scene")
        return encoded
    meta = dict(slug=row["slug"], title=row["title"])
    if group == "materials":
        if path.name == "export.json":
            doc = doc.get("material", {})
        if isinstance(doc, dict) and type(doc.get("tile_size")) in (int, float):
            meta["tile_size"] = doc["tile_size"]
        return _encode({"material": meta} if path.name == "export.json" else meta)
    meta["category"] = row["category"]
    for key in ("cast_group", "rigged", "dimensions_m", "part_count", "vertex_count", "face_count"):
        if key in doc and not re.search(r"[/\\]", json.dumps(doc[key])):
            meta[key] = doc[key]
    return _encode(meta)


def _save(root, filename, data):
    token = uuid.uuid4().hex
    temp = "." + token
    with _directory(root / "exports", create=True) as fd:
        handle = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=fd)
        try:
            with os.fdopen(handle, "wb") as stream:
                os.fchmod(handle, 0o600)
                stream.write(data)
                stream.flush()
                os.fsync(handle)
            os.replace(temp, token + "-" + filename, src_dir_fd=fd, dst_dir_fd=fd)
        except BaseException:
            os.unlink(temp, dir_fd=fd)
            raise
        exports = sorted((os.stat(n, dir_fd=fd, follow_symlinks=False).st_mtime_ns, n)
                         for n in os.listdir(fd) if EXPORT.fullmatch(n))
        for _, name in exports[:-10]:
            os.unlink(name, dir_fd=fd)
        os.fsync(fd)
    return token


class PackInputError(ValueError):
    """Safe, actionable pack form errors for the client."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def build_pack_zip(body):
    # The server holds pack_changes across this check and the entire export.
    project_id = body.get("project_id")
    if not isinstance(project_id, str) or not project_id.strip():
        raise PackInputError("A project_id is required. Reload Pack Builder.")
    if project_id != projects.active:
        raise PackInputError("Active project changed — reload Pack Builder and confirm your selections.", 409)
    slug = body.get("id")
    if not isinstance(slug, str) or not re.fullmatch("[a-z0-9][a-z0-9_-]{1,47}", slug):
        raise PackInputError("Invalid Pack Slug.")
    version = body.get("version")
    if not isinstance(version, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,23}", version.strip()):
        raise PackInputError("Invalid Version. Use a version such as 1.0.0.")
    descriptor = dict(id=slug, schema_version=1, version=version.strip())
    for key, maximum in (("title", 80), ("author", 60), ("description", 400)):
        value = body.get(key, "")
        if not isinstance(value, str):
            raise PackInputError(f"Invalid {key.title()}.")
        if key == "description":
            value = value.replace("\r\n", "\n").replace("\r", "\n")
        checked = value.replace("\n", "") if key == "description" else value
        if (not _safe_text(checked) or re.search(r"[\x7f-\x9f]", checked)
                or len(value) > maximum or (key == "title" and not value.strip())):
            raise PackInputError(f"Invalid {key.title()}.")
        descriptor[key] = value.strip()
    strip = body.get("strip_png_metadata", True)
    if type(strip) is not bool:
        raise ValueError("Invalid metadata option")
    root = projects.root(project_id)
    selected = []
    counts = {}
    for group in GROUPS:
        keys = body.get(group, [])
        if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys) or len(set(keys)) != len(keys):
            raise ValueError("Invalid selection")
        counts[group] = len(keys)
        if not keys:
            continue
        field = {"portraits": "id", "scenes": "name"}.get(group, "slug")
        available = {row[field]: (row, files) for row, files in _catalog(root, group)}
        for key in keys:
            if key not in available:
                raise ValueError("Unknown or unsafe selection")
            selected.append((group, *available[key]))
    if (not selected or sum(len(files) for _, _, files in selected) >= 2000
            or sum(row["size_bytes"] for _, row, _ in selected) > MAX_EXPORT_BYTES):
        raise ValueError("Empty or oversized selection")
    if counts["props"] or counts["cast"] or counts["materials"]:
        descriptor["content_root"] = "content"
    if counts["portraits"]:
        descriptor["cast_refs_dirs"] = ["cast_refs"]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        manifest = _encode(descriptor)
        archive.writestr("pack.json", manifest)
        remaining = MAX_EXPORT_BYTES - len(manifest)
        for group, row, files in selected:
            for path, name in files.items():
                if name in archive.NameToInfo:
                    raise ValueError("Duplicate entry")
                if path.suffix == ".json":
                    data = _document(group, path, row)
                else:
                    limit = min(remaining, MAX_PNG_BYTES) if path.suffix == ".png" else remaining
                    data = _file(path, limit)
                    if path.suffix == ".glb":
                        imports.check_glb(data)
                    elif path.suffix == ".png" or data.startswith(SIGNATURE):
                        if len(data) > MAX_PNG_BYTES:
                            raise ValueError("PNG exceeds import limit")
                        cleaned = strip_png_metadata(data)
                        if strip:
                            data = cleaned
                    else:
                        imports.check_image(data, path.suffix)
                remaining -= len(data)
                if remaining < 0:
                    raise ValueError("Export exceeds size limit")
                archive.writestr(name, data)
    if buffer.tell() > MAX_EXPORT_BYTES:
        raise ValueError("Archive exceeds import limit")
    version = re.sub(r"[^A-Za-z0-9._-]", "_", descriptor["version"])
    filename = f"{slug}-v{version}.zip"
    token = _save(root, filename, buffer.getvalue())
    return dict(ok=True, pack_id=slug, filename=filename, size_bytes=buffer.tell(), counts=counts,
                download_url=f"../api/packs/download-zip?token={token}")


def resolve_export_zip(token: str) -> tuple[bytes, str] | None:
    if not isinstance(token, str) or not re.fullmatch("[0-9a-f]{32,64}", token):
        return None
    for path in _children(projects.root() / "exports"):
        match = EXPORT.fullmatch(path.name)
        if match and match[1] == token:
            try:
                data = _file(path, MAX_EXPORT_BYTES)
                if data.startswith(b"PK\x03\x04") and zipfile.is_zipfile(io.BytesIO(data)):
                    return data, match[2]
            except (OSError, ValueError):
                pass
    return None
