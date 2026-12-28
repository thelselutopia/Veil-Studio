#!/usr/bin/env python3
"""Losslessly remove text and EXIF metadata from PNG files.

    python3 scripts/strip_png_metadata.py --check assets docs     list affected files, exit 1 if any
    python3 scripts/strip_png_metadata.py --in-place assets docs  rewrite them

Only tEXt, iTXt, zTXt and eXIf chunks are removed. Everything else, including the compressed
pixels and colour chunks, is copied byte for byte. Every checksum is verified first, and damaged
files are reported and left alone. Exit codes: 0 clean or cleaned, 1 metadata found by --check,
2 unreadable or damaged files.
"""
from __future__ import annotations

import argparse
import os
import stat
import struct
import sys
import tempfile
import zlib
from collections.abc import Iterator
from pathlib import Path

SIGNATURE = b"\x89PNG\r\n\x1a\n"
METADATA = {b"tEXt", b"iTXt", b"zTXt", b"eXIf"}
SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", "workspace"}


def chunks(data: bytes) -> Iterator[tuple[bytes, bytes]]:
    """Yield (type, whole chunk) and raise ValueError unless the file is structurally sound."""
    if not data.startswith(SIGNATURE):
        raise ValueError("not a PNG file")
    at, first, pixels = len(SIGNATURE), True, False
    while at < len(data):
        if at + 12 > len(data):
            raise ValueError("truncated chunk")
        length, kind = struct.unpack_from(">I4s", data, at)
        end = at + 12 + length
        if end > len(data):
            raise ValueError("truncated chunk")
        if zlib.crc32(data[at + 4:end - 4]) != struct.unpack_from(">I", data, end - 4)[0]:
            raise ValueError(f"bad checksum in {kind.decode('latin-1')} chunk")
        if first != (kind == b"IHDR"):
            raise ValueError("misplaced IHDR chunk")
        first, pixels = False, pixels or kind == b"IDAT"
        yield kind, data[at:end]
        at = end
        if kind == b"IEND":
            if not pixels:
                raise ValueError("no pixel data")
            if at != len(data):
                raise ValueError("unexpected data after the end of the image")
            return
    raise ValueError("missing IEND chunk")


def strip_png(data: bytes) -> tuple[bytes, list[str]]:
    """Return the cleaned file and the names of the removed chunks."""
    kept, removed = [SIGNATURE], []
    for kind, chunk in chunks(data):
        if kind in METADATA:
            removed.append(kind.decode("ascii"))
        else:
            kept.append(chunk)
    return b"".join(kept), removed


def replace_file(path: Path, data: bytes) -> None:
    """Swap in the new content atomically, keeping the file mode."""
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
        os.chmod(name, stat.S_IMODE(path.stat().st_mode))
        os.replace(name, path)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


def find_pngs(paths: list[Path]) -> Iterator[Path]:
    """Files as given, and every PNG below folders. Symlinks are never followed."""
    for path in paths:
        if not path.is_dir():
            yield path
            continue
        for folder, dirs, files in os.walk(path):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
            for name in sorted(files):
                item = Path(folder) / name
                if name.lower().endswith(".png") and not item.is_symlink():
                    yield item


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="only report, change nothing")
    mode.add_argument("--in-place", action="store_true", help="rewrite files that contain metadata")
    ap.add_argument("paths", nargs="+", type=Path, help="PNG files or folders")
    a = ap.parse_args()
    seen = found = failed = saved = 0
    for path in find_pngs(a.paths):
        seen += 1
        try:
            data = path.read_bytes()
            clean, removed = strip_png(data)
            if not removed:
                continue
            if a.in_place:
                replace_file(path, clean)
        except (OSError, ValueError) as exc:
            failed += 1
            print(f"ERROR {path}: {exc}", file=sys.stderr)
            continue
        found += 1
        saved += len(data) - len(clean)
        counts = ", ".join(f"{removed.count(k)} {k}" for k in dict.fromkeys(removed))
        print(f"{'cleaned' if a.in_place else 'found'} {path}: {counts}")
    verb = "Cleaned" if a.in_place else "Found metadata in"
    print(f"{verb} {found} of {seen} PNG files ({saved:,} bytes). {failed} could not be processed.")
    return 2 if failed else int(a.check and found > 0)


if __name__ == "__main__":
    raise SystemExit(main())
