"""Shared ZIP validation and private staging for pack and texture imports."""
import io
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
import zipfile
import zlib

from scripts.strip_png_metadata import METADATA, SIGNATURE, chunks
from .projects import slugify

MIB = 1024 ** 2
MAX_PNG_BYTES = 50 * MIB
ALLOWED = frozenset(".json .glb .gltf .bin .png .jpg .jpeg .webp .pat .blend "
                    ".wav .mp3 .ogg .mp4 .webm .txt .md".split())


def _copy_entry(src, out, info, remaining):
    """Charge every read against both the archive budget and the declared entry size."""
    left = info.file_size

    def read(size):
        nonlocal remaining, left
        block = src.read(min(size, remaining + 1, left + 1))
        remaining -= len(block)
        left -= len(block)
        if remaining < 0 or left < 0:
            raise ValueError("ZIP entry exceeds import limits")
        if not block and left:
            raise ValueError("Incomplete ZIP entry")
        return block

    prefix = bytearray()
    while len(prefix) < len(SIGNATURE) and left:
        prefix.extend(read(len(SIGNATURE) - len(prefix)))
    if info.filename.lower().endswith(".png") or prefix == SIGNATURE:
        if info.file_size > MAX_PNG_BYTES:
            raise ValueError("PNG exceeds import limits")
        while block := read(64 * 1024):
            prefix.extend(block)
        # Validate checksums and write one retained chunk at a time.
        out.write(SIGNATURE)
        for kind, chunk in chunks(prefix):
            if kind not in METADATA:
                out.write(chunk)
    else:
        out.write(prefix)
        while block := read(64 * 1024):
            out.write(block)
    return remaining


def extract(data: bytes, dest: Path, *, material=False):
    """Only write to an empty, caller-owned temporary directory."""
    if len(data) > (100 if material else 250) * MIB or not data.startswith(b"PK\x03\x04"):
        raise ValueError("Invalid ZIP upload")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            remaining = (200 if material else 500) * MIB
            if len(entries) > 2000 or sum(i.file_size for i in entries) > remaining:
                raise ValueError("Archive exceeds import limits")
            for info in entries:
                name = info.orig_filename
                parts = name.rstrip("/").split("/")
                if (any(c in name for c in "\0\\:") or len(parts) > 128
                        or any(p in ("", ".", "..") or p != p.rstrip(" .") for p in parts)
                        or stat.S_ISLNK(info.external_attr >> 16)
                        or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
                    raise ValueError("Unsafe or unsupported ZIP entry")
                if "__MACOSX" in parts or ".DS_Store" in parts:
                    continue
                path = dest.joinpath(*parts)
                if info.is_dir():
                    path.mkdir(parents=True, exist_ok=True)
                    continue
                if path.suffix.lower() not in ALLOWED:
                    raise ValueError("Unsupported ZIP file type")
                path.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as src, path.open("xb") as out:
                    remaining = _copy_entry(src, out, info, remaining)
                if path.suffix.lower() == ".glb":
                    from .imports import check_glb
                    check_glb(path.read_bytes())
    except (zipfile.BadZipFile, OSError, RuntimeError, EOFError, zlib.error, NotImplementedError) as exc:
        raise ValueError("Damaged or unsupported ZIP") from exc


def plain(path: Path):
    if "\0" in str(path) or ".." in path.parts or any(p.is_symlink() for p in (*reversed(path.parents), path)):
        raise ValueError("Unsafe path")
    return path


def validate(path: Path):
    if (not plain(path).is_dir() or path == path.parent or
            not (plain(path / "pack.json").is_file() or
                 any(plain(path / d).is_dir() for d in ("assets", "materials")))):
        raise ValueError("Invalid pack folder")


def install(registry, data, title, override_title=False):
    base = plain(registry.config_dir.absolute() / "imported-packs")
    base.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=base) as tmp:
        root = Path(tmp) / "data"
        root.mkdir()
        extract(data, root)
        children = list(root.iterdir())
        if len(children) == 1 and children[0].is_dir() and children[0].name not in ("assets", "materials"):
            root = children[0]
        validate(root)
        descriptor = root / "pack.json"
        meta = json.loads(descriptor.read_text("utf-8-sig")) if descriptor.exists() else {}
        if not isinstance(meta, dict):
            raise ValueError("Invalid pack descriptor")
        refs = meta.get("cast_refs_dirs", [])
        if not isinstance(refs, list):
            raise ValueError("Invalid cast references")
        for value in [meta.get("content_root", "."), *refs]:
            if not isinstance(value, str) or Path(value).is_absolute() or ".." in Path(value).parts:
                raise ValueError("External content path")
        if override_title or not isinstance(meta.get("title"), str):
            meta["title"] = title
        stem = slugify(str(meta.get("id") or title)) or "pack"
        target = base / stem
        n = 2
        while target.is_symlink() or target.exists():
            target = base / f"{stem[:58]}-{n}"
            n += 1
        meta.setdefault("id", target.name)
        descriptor.write_text(json.dumps(meta, indent=2, allow_nan=False), encoding="utf-8")
        os.rename(root, target)
        try:
            return registry.change("add", {"path": str(target)}, imported=True)
        except Exception:
            shutil.rmtree(target)
            raise
