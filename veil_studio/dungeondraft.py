"""Bounded Godot PCK reader. Archive names are never used as filesystem paths."""
import json
import os
import re
import struct
import tempfile
import uuid
import zlib
from io import BytesIO
from pathlib import Path

try:
    from PIL import Image
except ImportError:
    Image = None

from .pack_import import plain

MAX_DD_PACK_BYTES = 250 * 1024 * 1024
MAX_BATTLEMAP_BYTES = 50 * 1024 * 1024
MAX_ENTRY = 25 * 1024 * 1024
MAX_TOTAL = 300 * 1024 * 1024
PNG = b"\x89PNG\r\n\x1a\n"
EXTS = {".png", ".jpg", ".jpeg", ".webp"}


def _entries(data, narrow=False):
    pos = 0

    def take(n):
        nonlocal pos
        if pos + n > len(data):
            raise ValueError("Truncated pack")
        pos += n
        return data[pos-n:pos]

    def uint(n=4):
        return int.from_bytes(take(n), "little")

    if take(4) != b"GDPC" or (version := uint()) not in (1, 2):
        raise ValueError("Unsupported pack")
    take(12)
    base = 0
    if version == 2:
        if uint():
            raise ValueError("Unsupported pack flags")
        base = uint(8)
    take(64)
    count = uint()
    if not 0 < count <= 5000:
        raise ValueError("Invalid entry count")
    rows = []
    for _ in range(count):
        length = uint()
        if not 0 < length <= 4096:
            raise ValueError("Invalid path length")
        raw = take(length)
        # Godot pads the UTF-8 name to a four-byte boundary.
        name = raw.rstrip(b"\0")
        if len(raw) != len(name) and (length % 4 or length - len(name) > 3):
            raise ValueError("Invalid padding")
        path = name.decode().removeprefix("res://")
        if not path.isprintable() or any(c in path for c in ("\0", "\\", ":")) or any(
                p in ("", ".", "..") for p in path.split("/")):
            raise ValueError("Unsafe pack path")
        width = 4 if narrow else 8
        offset, size = base + uint(width), uint(width)
        take(16)
        if version == 2 and uint():
            raise ValueError("Unsupported file flags")
        if size > MAX_ENTRY or offset + size > len(data):
            raise ValueError("Invalid file bounds")
        rows.append((offset, offset + size, path))
    for start, end, _ in sorted(rows):
        if start < pos:
            raise ValueError("Overlapping pack entries")
        pos = end
    return rows


class ImageRejected(ValueError):
    """Static validation messages safe to show to uploaders."""


def _magic(data, ext):
    if ext == ".png":
        return data.startswith(PNG)
    if ext in (".jpg", ".jpeg"):
        return data.startswith(b"\xff\xd8\xff")
    return ext == ".webp" and data[:4] == b"RIFF" and data[8:12] == b"WEBP"


def _dimensions(data, ext):
    if ext == ".png" and data[8:16] == b"\0\0\0\rIHDR" and len(data) >= 24:
        return struct.unpack(">II", data[16:24])
    if ext == ".webp":
        kind = data[12:16]
        if kind == b"VP8X" and len(data) >= 30:
            return tuple(1 + int.from_bytes(data[i:i+3], "little") for i in (24, 27))
        if kind == b"VP8L" and len(data) >= 25 and data[20] == 47:
            bits = int.from_bytes(data[21:25], "little")
            return (bits & 16383) + 1, ((bits >> 14) & 16383) + 1
        if kind == b"VP8 " and data[23:26] == b"\x9d\x01\x2a" and len(data) >= 30:
            return tuple(n & 16383 for n in struct.unpack("<HH", data[26:30]))
    if ext in (".jpg", ".jpeg"):
        i = 2
        while i + 4 <= len(data) and data[i] == 255:
            if data[i+1] == 255:
                i += 1
                continue
            marker = data[i+1]
            size = int.from_bytes(data[i+2:i+4], "big")
            if size < 2 or i + size + 2 > len(data) or marker in (217, 218):
                break
            if 192 <= marker <= 207 and marker not in (196, 200, 204) and size >= 8:
                h, w = struct.unpack(">HH", data[i+5:i+9])
                return w, h
            i += size + 2
    raise ImageRejected("Invalid image header")


# Each pass starts at (x, y) and advances by (dx, dy).
_ADAM7 = ((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4),
          (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2))
_DEPTHS = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}


def _png_rows(width, height, depth, color, interlace):
    bits = depth * {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color]
    for x, y, dx, dy in _ADAM7 if interlace else ((0, 0, 1, 1),):
        columns = len(range(x, width, dx))
        if columns:
            stride = 1 + (columns * bits + 7) // 8
            for _ in range(y, height, dy):
                yield stride


def _png_idat(data, color, depth):
    """Check the entire chunk sequence, yielding only consecutive IDAT payloads."""
    pos = len(PNG)
    palette = started = ended = False
    while pos + 12 <= len(data):
        size, tag = struct.unpack_from(">I4s", data, pos)
        end = pos + 8 + size
        if end + 4 > len(data) or not re.fullmatch(rb"[A-Za-z]{2}[A-Z][A-Za-z]", tag):
            raise ImageRejected("Invalid PNG chunk")
        if zlib.crc32(data[pos+4:end]) != struct.unpack_from(">I", data, end)[0]:
            raise ImageRejected("Invalid PNG checksum")
        if tag == b"IHDR":
            if pos != len(PNG) or size != 13:
                raise ImageRejected("Invalid PNG header")
        elif tag == b"PLTE":
            if (palette or started or color in (0, 4) or not 0 < size <= 768 or size % 3
                    or (color == 3 and size // 3 > 1 << depth)):
                raise ImageRejected("Invalid PNG palette")
            palette = True
        elif tag == b"IDAT":
            if ended or (color == 3 and not palette):
                raise ImageRejected("Invalid PNG data order")
            started = True
            yield data[pos+8:end]
        elif tag == b"IEND":
            if started and not size and end + 4 == len(data):
                return
            break
        elif tag[:1].isupper() or tag in (b"acTL", b"fcTL", b"fdAT"):
            raise ImageRejected("Unsupported PNG chunk")
        elif started:
            ended = True
        pos = end + 4
    raise ImageRejected("Incomplete PNG")


def _verify_png(data, width, height):
    if len(data) < 33:
        raise ImageRejected("Incomplete PNG header")
    depth, color, compression, method, interlace = data[24:29]
    if depth not in _DEPTHS.get(color, ()) or compression or method or interlace > 1:
        raise ImageRejected("Invalid PNG header")
    rows = list(_png_rows(width, height, depth, color, interlace))
    max_bytes = sum(rows)
    stream = zlib.decompressobj()
    offset = next_filter = row = 0
    try:
        for payload in _png_idat(memoryview(data), color, depth):
            for start in range(0, len(payload), 65536):
                pending = payload[start:start+65536]
                while pending:
                    # One extra byte detects overflow without allocating the full raster.
                    block = stream.decompress(pending, min(65536, max_bytes - offset + 1))
                    if stream.unused_data or offset + len(block) > max_bytes:
                        raise ImageRejected("Excess PNG data")
                    while next_filter < offset + len(block):
                        if block[next_filter - offset] > 4:
                            raise ImageRejected("Invalid PNG scanline filter")
                        next_filter += rows[row]
                        row += 1
                    offset += len(block)
                    pending = stream.unconsumed_tail
    except zlib.error as exc:
        raise ImageRejected("Invalid PNG pixel stream") from exc
    if not stream.eof or offset != max_bytes:
        raise ImageRejected("Incomplete PNG pixel stream")


def _check_container(data, ext):
    """Reject incomplete JPEG and WebP containers before invoking Pillow."""
    if ext == ".webp":
        if int.from_bytes(data[4:8], "little") + 8 == len(data):
            pos = 12
            pixels = False
            while pos + 8 <= len(data):
                tag, size = struct.unpack_from("<4sI", data, pos)
                if tag in (b"VP8 ", b"VP8L") and size > (10 if tag == b"VP8 " else 5):
                    pixels = True
                pos += 8 + size + size % 2
            if pixels and pos == len(data):
                return
    else:
        scan = data.find(b"\xff\xda")
        if scan >= 0 and data.endswith(b"\xff\xd9"):
            size = int.from_bytes(data[scan+2:scan+4], "big")
            if size >= 6 and scan + 2 + size < len(data) - 2:
                return
    raise ImageRejected("Incomplete image")


def _validate_image(data, ext):
    if ext not in EXTS:
        raise ImageRejected("Unsupported image format. Choose PNG, JPEG or WebP.")
    if not _magic(data, ext):
        raise ImageRejected("Invalid image signature")
    if ext != ".png" and Image is None:
        raise ImageRejected("Pillow is required to validate JPEG/WebP images. Install Pillow or convert to PNG.")
    width, height = _dimensions(data, ext)
    if not (1 <= width <= 16384 and 1 <= height <= 16384 and width * height <= 64_000_000):
        raise ImageRejected("Image dimensions exceed the pixel budget (16,384 per side and 64 million pixels total)")
    if ext == ".png":
        _verify_png(data, width, height)
    else:
        _check_container(data, ext)
    if Image is not None:
        # Bound dimensions before opening. Avoid changing Pillow globals in a threaded server.
        try:
            for verify in (True, False):
                with Image.open(BytesIO(data)) as image:
                    if image.size != (width, height) or getattr(image, "is_animated", False):
                        raise ImageRejected("Expected a single image")
                    if verify:
                        image.verify()
                    else:
                        image.load()
        except (OSError, SyntaxError, ValueError, IndexError, struct.error, Image.DecompressionBombError) as exc:
            raise ImageRejected("Invalid image data") from exc
    return width, height


def _name(filename, title):
    if (not isinstance(filename, str) or not filename.isprintable() or
            re.search(r"[/\\:]", filename) or not 1 <= len(filename) <= 255):
        raise ImageRejected("Invalid filename")
    title = title or Path(filename).stem
    if not isinstance(title, str) or not title.strip() or not title.isprintable() or len(title) > 255:
        raise ImageRejected("Invalid title")
    return title.strip()


def save_battlemap_image(data, filename, *, directory, title=None):
    title = _name(filename, title)
    ext = Path(filename).suffix.lower()
    if len(data) > MAX_BATTLEMAP_BYTES:
        raise ImageRejected("Battlemap exceeds 50 MiB limit")
    width, height = _validate_image(data, ext)
    folder = plain(Path(directory).absolute())
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (uuid.uuid4().hex + ext)
    with tempfile.NamedTemporaryFile(dir=folder) as tmp:
        tmp.write(data)
        tmp.flush()
        os.fsync(tmp.fileno())
        os.link(tmp.name, path, follow_symlinks=False)
    return dict(path=path, title=title, name=filename, width=width, height=height)


def _pixel(rgb):
    def chunk(tag, payload):
        return (struct.pack(">I", len(payload)) + tag + payload +
                struct.pack(">I", zlib.crc32(tag + payload)))
    return (PNG + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)) +
            chunk(b"IDAT", zlib.compress(bytes([0, *rgb]))) + chunk(b"IEND", b""))


def _slug(text):
    return re.sub("[^a-z0-9]+", "-", text.lower()).strip("-") or "tile"


def import_dungeondraft_pack(data: bytes, filename: str, *, packs_dir: Path,
                             title_override: str | None = None) -> dict:
    title = _name(filename, title_override)
    if len(data) > MAX_DD_PACK_BYTES:
        raise ValueError("Pack too large")
    try:
        rows = _entries(data)
    except ValueError:
        if data[4:8] != b"\x01\0\0\0":
            raise
        rows = _entries(data, narrow=True)
    pack_id = "dd-" + _slug(title)[:28]
    parent = plain(Path(packs_dir).absolute())
    parent.mkdir(parents=True, exist_ok=True)
    dest = plain(parent / pack_id)
    if dest.exists():
        raise ValueError("Pack already installed")
    materials = decals = total = 0

    def write(path, payload):
        nonlocal total
        total += len(payload)
        if total > MAX_TOTAL:
            raise ValueError("Extracted textures too large")
        path.write_bytes(payload)

    with tempfile.TemporaryDirectory(dir=parent) as tmp:
        root = Path(tmp) / "pack"
        root.mkdir()
        write(root / "pack.json", json.dumps(dict(schema_version=1, id=pack_id, title=title)).encode())
        for index, (start, end, name) in enumerate(rows):
            parts = name.split("/")
            ext = Path(name).suffix.lower()
            if (len(parts) < 3 or parts[0] != "textures" or
                    parts[1] not in ("objects", "walls", "terrain", "tilesets") or ext not in EXTS):
                continue
            image = data[start:end]
            _validate_image(image, ext)
            label = Path(name).stem
            slug = f"{pack_id}-{index}-{_slug(label)[:26]}"
            if parts[1] == "objects":
                (root / "decals").mkdir(exist_ok=True)
                write(root / "decals" / (slug + ext), image)
                decals += 1
                continue
            folder = root / "materials" / slug
            maps = folder / "maps"
            maps.mkdir(parents=True)
            original = maps / ("albedo" + ext)
            write(original, image)
            write(folder / ("preview" + ext), image)
            # The native loader requires these four names. Preserve original
            # encoding for format-sniffing decoders, without another copy.
            os.link(original, maps / f"{slug}_albedo.png")
            for channel, rgb in (("roughness", (180,)*3), ("metallic", (0,)*3), ("normal", (128, 128, 255))):
                write(maps / f"{slug}_{channel}.png", _pixel(rgb))
            meta = json.dumps(dict(title=label, slug=slug, category=parts[1])).encode()
            write(folder / "material.json", meta)
            write(folder / f"{slug}_meta.json", meta)
            materials += 1
        if not materials + decals:
            raise ValueError("Invalid texture collection")
        root.rename(dest)
    return dict(pack_id=pack_id, title=title, path=dest, materials_count=materials,
                decals_count=decals, skipped_count=len(rows)-materials-decals)
