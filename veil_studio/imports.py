"""Check files dropped into the Studio and store them in the active project.

    <project>/imports/assets/custom/<slug>/<slug>.glb   3D props, with a generated <slug>_meta.json
    <project>/imports/portraits/<slug>.png              cast portraits
    <project>/imports/audio/<slug>.wav                  audio clips

The extension, the content and the declared kind must all agree before anything reaches the disk.
"""
from __future__ import annotations

import base64
import json
import math
import os
import re
import shutil
import struct
import subprocess
import tempfile
import threading
import time
import uuid
import zlib
from pathlib import Path
from urllib.parse import unquote

from scripts.strip_png_metadata import chunks, strip_png

from . import pack_import
from .projects import IMPORTS_DIR, SLUG, plain_dir, projects, remove_tree, slugify

MIB = 1024 * 1024
LIMITS = {"cast": 50 * MIB, "material": 100 * MIB, "prop": 50 * MIB, "portrait": 20 * MIB, "audio": 50 * MIB}
KIND_EXTS = {
    "cast": (".glb",), "material": (".zip",),
    "prop": (".glb",),
    "portrait": (".png", ".jpg", ".jpeg", ".webp"),
    "audio": (".wav", ".mp3", ".ogg"),
}
FOLDERS = {"cast": ("assets", "cast"), "material": ("materials",),
           "prop": ("assets", "custom"), "portrait": ("portraits",), "audio": ("audio",)}
MAX_PIXELS = 100_000_000
GLTF_IMAGES = {"image/png", "image/jpeg", "image/webp"}
# The browser preview ships without these decoders.
UNSUPPORTED = {"KHR_draco_mesh_compression", "EXT_meshopt_compression", "KHR_texture_basisu"}
_lock = threading.Lock()


class ImportRejected(ValueError):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


# ------------------------------------------------------------------ content checks

def _objects(value) -> list:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise ImportRejected("This GLB has a damaged scene description")
    return value


def check_glb(data: bytes) -> dict:
    """Validate a self-contained binary glTF 2.0 file and return its JSON part."""
    if len(data) < 20 or data[:4] != b"glTF":
        raise ImportRejected("This is not a GLB file. Its content does not match its name")
    version, length = struct.unpack_from("<II", data, 4)
    if version != 2:
        raise ImportRejected("Only glTF version 2 GLB files are supported")
    if length != len(data):
        raise ImportRejected("This GLB is incomplete or has extra data at the end")
    at, parts = 12, []
    while at < length:
        if at + 8 > length:
            raise ImportRejected("This GLB is damaged")
        size, kind = struct.unpack_from("<I4s", data, at)
        if at + 8 + size > length:
            raise ImportRejected("This GLB is damaged")
        parts.append((kind, at + 8, size))
        at += 8 + size
    if parts[0][0] != b"JSON" or sum(kind == b"JSON" for kind, _, _ in parts) != 1:
        raise ImportRejected("This GLB is damaged")
    _, start, size = parts[0]
    try:
        doc = json.loads(data[start:start + size].decode("utf-8"))
    except (ValueError, RecursionError):
        raise ImportRejected("This GLB has a damaged scene description") from None
    asset = doc.get("asset") if isinstance(doc, dict) else None
    if not isinstance(asset, dict) or not str(asset.get("version", "")).startswith("2."):
        raise ImportRejected("Only glTF version 2 GLB files are supported")
    # Everything has to be inside the file. A link would make every viewer fetch a remote address.
    for item in (*_objects(doc.get("buffers")), *_objects(doc.get("images"))):
        uri = item.get("uri")
        if uri is not None and not (isinstance(uri, str) and re.match(
                r"data:(application/(octet-stream|gltf-buffer)|image/(png|jpeg|webp));base64,", uri)):
            raise ImportRejected("This GLB links to outside files. Export it again with everything embedded")
        if item.get("mimeType", "image/png") not in GLTF_IMAGES:
            raise ImportRejected("Textures inside a GLB must be PNG, JPEG or WebP")
    required = doc.get("extensionsRequired") or []
    if not isinstance(required, list) or UNSUPPORTED.intersection(map(str, required)):
        raise ImportRejected("This GLB is compressed. Export it again without Draco, Meshopt or KTX2 compression")
    if not any(_objects(mesh.get("primitives")) for mesh in _objects(doc.get("meshes"))):
        raise ImportRejected("This GLB has no 3D mesh in it")
    return doc


def _matrix(node: dict) -> list[list[float]]:
    if "matrix" in node:
        flat = [float(n) for n in node["matrix"]]
        return [[flat[col * 4 + row] for col in range(4)] for row in range(4)]
    x, y, z, w = map(float, node.get("rotation", (0, 0, 0, 1)))
    sx, sy, sz = map(float, node.get("scale", (1, 1, 1)))
    tx, ty, tz = map(float, node.get("translation", (0, 0, 0)))
    return [
        [(1 - 2 * (y * y + z * z)) * sx, 2 * (x * y - z * w) * sy, 2 * (x * z + y * w) * sz, tx],
        [2 * (x * y + z * w) * sx, (1 - 2 * (x * x + z * z)) * sy, 2 * (y * z - x * w) * sz, ty],
        [2 * (x * z - y * w) * sx, 2 * (y * z + x * w) * sy, (1 - 2 * (x * x + y * y)) * sz, tz],
        [0, 0, 0, 1],
    ]


def measure(doc: dict) -> dict:
    """Dimensions (X, Y, Z with Z up) and counts for the inspector. Empty when the file does not say."""
    try:
        nodes, meshes, accessors = doc.get("nodes", []), doc["meshes"], doc.get("accessors", [])
        scene = doc["scenes"][doc.get("scene", 0)]["nodes"] if doc.get("scenes") else range(len(nodes))
        low, high = [float("inf")] * 3, [float("-inf")] * 3
        parts = vertices = faces = 0
        identity = [[float(r == c) for c in range(4)] for r in range(4)]
        stack = [(index, identity) for index in scene]
        seen = set()
        while stack:
            index, parent = stack.pop()
            if index in seen:
                continue
            seen.add(index)
            node = nodes[index]
            local = _matrix(node)
            world = [[sum(parent[r][k] * local[k][c] for k in range(4)) for c in range(4)] for r in range(4)]
            stack.extend((child, world) for child in node.get("children", ()))
            if "mesh" not in node:
                continue
            parts += 1
            for piece in meshes[node["mesh"]]["primitives"]:
                points = accessors[piece["attributes"]["POSITION"]]
                vertices += points["count"]
                if piece.get("mode", 4) == 4:
                    faces += (accessors[piece["indices"]] if "indices" in piece else points)["count"] // 3
                for corner in range(8):
                    point = [points["max" if corner >> axis & 1 else "min"][axis] for axis in range(3)]
                    for row in range(3):
                        value = sum(world[row][axis] * point[axis] for axis in range(3)) + world[row][3]
                        low[row], high[row] = min(low[row], value), max(high[row], value)
        size = [round(high[axis] - low[axis], 4) for axis in (0, 2, 1)]
        if not all(0 <= n < 1e6 for n in size) or not all(type(n) is int for n in (vertices, faces)):
            return {}
        return {"dimensions_m": size, "part_count": parts, "vertex_count": vertices, "face_count": faces}
    except (LookupError, TypeError, ValueError, AttributeError, OverflowError):
        return {}


def check_image(data: bytes, ext: str) -> bytes:
    """Return the image to store. PNG text and EXIF blocks are removed without touching the pixels."""
    if ext == ".png":
        try:
            header = next(chunks(data))[1]
            clean, _ = strip_png(data)
        except (ValueError, StopIteration, struct.error):
            raise ImportRejected("This is not a valid PNG image. Its content does not match its name") from None
        width, height = struct.unpack_from(">II", header, 8) if len(header) == 25 else (0, 0)
        if not 0 < width * height <= MAX_PIXELS:
            raise ImportRejected("This PNG has an unusable size")
        return clean
    if ext in (".jpg", ".jpeg"):
        if len(data) < 64 or data[:3] != b"\xff\xd8\xff" or b"\xff\xd9" not in data[-4096:]:
            raise ImportRejected("This is not a valid JPEG image. Its content does not match its name")
    elif (len(data) < 30 or data[:4] != b"RIFF" or data[8:12] != b"WEBP"
          or data[12:16] not in (b"VP8 ", b"VP8L", b"VP8X")
          or struct.unpack_from("<I", data, 4)[0] + 8 > len(data)):
        raise ImportRejected("This is not a valid WebP image. Its content does not match its name")
    return data


def _mp3_frame(data: bytes, at: int) -> bool:
    if at + 4 > len(data) or data[at] != 0xFF or data[at + 1] & 0xE0 != 0xE0:
        return False
    version, layer = data[at + 1] >> 3 & 3, data[at + 1] >> 1 & 3
    return version != 1 and layer == 1 and data[at + 2] >> 4 not in (0, 15) and data[at + 2] >> 2 & 3 != 3


def check_audio(data: bytes, ext: str) -> None:
    if ext == ".wav":
        ok = len(data) >= 44 and data[:4] == b"RIFF" and data[8:12] == b"WAVE" and b"fmt " in data[12:65536]
    elif ext == ".ogg":
        ok = len(data) >= 32 and data[:5] == b"OggS\0" and any(
            mark in data[27:320] for mark in (b"\x01vorbis", b"OpusHead", b"\x7fFLAC", b"Speex   "))
    else:
        start = 0
        if data[:3] == b"ID3" and len(data) > 10:
            start = 10 + sum((byte & 127) << shift for byte, shift in zip(data[6:10], (21, 14, 7, 0)))
        # Some encoders pad the space after the ID3 tag before the first frame.
        ok = any(_mp3_frame(data, at) for at in range(start, min(start + (8192 if start else 1), len(data))))
    if not ok:
        raise ImportRejected(f"This is not a valid {ext[1:].upper()} file. Its content does not match its name")


# ------------------------------------------------------------------ storage

def check_name(kind, raw_name) -> tuple[str, str]:
    """Return the file stem and lower-case extension, or refuse the name."""
    if kind not in KIND_EXTS:
        raise ImportRejected("Choose prop, cast, material, portrait or audio")
    name = unquote(raw_name) if isinstance(raw_name, str) else ""
    if (not name or len(name) > 255 or not name.isprintable() or name.startswith(".")
            or any(c in name for c in "/\\:")):
        raise ImportRejected("Invalid file name")
    path = Path(name)
    ext = path.suffix.lower()
    if ext not in KIND_EXTS[kind]:
        allowed = ", ".join(e[1:].upper() for e in KIND_EXTS[kind])
        raise ImportRejected(f"A {kind} must be one of these file types: {allowed}")
    return path.stem, ext


def check_size(kind: str, length: int) -> None:
    if length > LIMITS[kind]:
        raise ImportRejected(f"This file is over the {LIMITS[kind] // MIB} MB limit", 413)


def _title(value, stem: str) -> str:
    title = unquote(value).strip() if isinstance(value, str) else ""
    if title and (len(title) > 80 or not title.isprintable()):
        raise ImportRejected("Use up to 80 plain characters for the title")
    return title or re.sub(r"[\s_-]+", " ", stem).strip().title()[:80] or "Imported"


def store(kind: str, raw_name: str, data: bytes, title=None, taken=(), cast_group="named_cast", tile=None) -> tuple[str, Path]:
    """Check and save one file in the active project. Returns its slug and its path."""
    stem, ext = check_name(kind, raw_name)
    check_size(kind, len(data))
    if not data:
        raise ImportRejected("This file is empty")
    title = _title(title, stem)
    doc = None
    if kind in ("prop", "cast"):
        doc = check_glb(data)
        if kind == "cast" and cast_group not in ("pcs", "named_cast", "generic_npcs", "monsters"):
            raise ImportRejected("Invalid cast group")
    elif kind == "material":
        return material_zip(title, data, tile, taken)
    elif kind == "portrait":
        data = check_image(data, ext)
    else:
        check_audio(data, ext)

    base = slugify(title, "_") or slugify(stem, "_") or f"imported_{kind}"
    with _lock:
        root = projects.path(IMPORTS_DIR)
        folder = plain_dir(root.parent, root.name, *FOLDERS[kind], create=True)
        used = {*taken, *(p.name if kind in ("prop", "cast") else p.stem for p in folder.iterdir())}
        if kind in ("cast", "prop"):
            other = folder.parent / ("custom" if kind == "cast" else "cast")
            if not other.is_symlink() and other.is_dir():
                used.update(p.name for p in other.iterdir())
        slug, n = base, 2
        while slug in used or not SLUG.fullmatch(slug):
            slug, n = f"{base[:58]}_{n}", n + 1
        # Dot names are never scanned, so nobody sees a half-written file.
        temp = folder / f".new-{uuid.uuid4().hex}"
        try:
            if kind in ("prop", "cast"):
                meta = {
                    "slug": slug, "title": title, "category": "custom", "source": "import",
                    "summary": "Imported from your own files.", "imported_at": int(time.time()),
                    "glb_bytes": len(data), **measure(doc),
                    "files": {"glb": f"assets/custom/{slug}/{slug}.glb"},
                }
                if kind == "cast":
                    meta.update(category="cast", collection="cast", cast_group=cast_group, imported=True,
                                rigged=bool(_objects(doc.get("skins"))),
                                files={"glb": f"assets/cast/{slug}/{slug}.glb"})
                temp.mkdir()
                (temp / f"{slug}.glb").write_bytes(data)
                (temp / f"{slug}_meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
                temp.rename(folder / slug)
                return slug, folder / slug / f"{slug}.glb"
            temp.write_bytes(data)
            temp.rename(folder / f"{slug}{ext}")
            return slug, folder / f"{slug}{ext}"
        finally:
            if temp.is_dir():
                shutil.rmtree(temp, ignore_errors=True)
            else:
                temp.unlink(missing_ok=True)


FILE_ROUTE = re.compile(
    r"/api/imports/file/(?P<project>[a-z0-9][a-z0-9_-]{0,63})/(?P<path>"
    r"assets/(?:custom|cast)/(?P<slug>[a-z0-9][a-z0-9_-]{0,63})/(?P=slug)\.glb"
    r"|materials/(?P<mat>[a-z0-9][a-z0-9_-]{0,63})/(?:(?P=mat)_sheet\.png|maps/(?:export\.json|"
    r"(?P=mat)_(?:albedo|normal|roughness|metallic|ao|height)\.png))"
    r"|portraits/[a-z0-9][a-z0-9_-]{0,63}\.(?:png|jpe?g|webp)"
    r"|audio/[a-z0-9][a-z0-9_-]{0,63}\.(?:wav|mp3|ogg))")


def served_file(raw: str) -> Path | None:
    """The imported file behind a URL. Only the exact names written by store() can match."""
    match = FILE_ROUTE.fullmatch(unquote(raw))
    if not match or not projects.exists(match["project"]):
        return None
    path = projects.root(match["project"])
    for part in ("imports", *match["path"].split("/")):
        path /= part
        if path.is_symlink():
            return None
    return path if path.is_file() else None


CHANNELS = {"albedo", "normal", "roughness", "metallic", "ao", "height"}
DEFAULTS = {"normal": (128, 128, 255), "roughness": (128,) * 3, "metallic": (0,) * 3}


def solid_png(rgb):
    def chunk(key, payload):
        return struct.pack(">I", len(payload)) + key + payload + struct.pack(">I", zlib.crc32(key + payload))

    header = struct.pack(">IIBBBBB", 16, 16, 8, 2, 0, 0, 0)
    pixels = (b"\0" + bytes(rgb) * 16) * 16
    return pack_import.SIGNATURE + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b"")


def map_png(data):
    if data.startswith(pack_import.SIGNATURE):
        return check_image(data, ".png")
    jpeg = data.startswith(b"\xff\xd8\xff")
    check_image(data, ".jpg" if jpeg else ".webp")
    # Blender expects actual PNG files. Limit decoding to a single image on stdin.
    try:
        executable = shutil.which("ffmpeg") or shutil.which("ffmpeg", path=os.defpath)
        if not executable:
            raise ImportRejected("JPEG and WebP maps require ffmpeg")
        result = subprocess.run([executable, "-v", "error", "-max_pixels", str(MAX_PIXELS),
                                 "-f", "image2pipe", "-c:v", "mjpeg" if jpeg else "webp",
                                 "-i", "pipe:0", "-frames:v", "1", "-f", "image2pipe",
                                 "-c:v", "png", "pipe:1"], input=data, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, check=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        raise ImportRejected("Cannot convert this map to PNG with ffmpeg") from None
    return check_image(result.stdout, ".png")


def material_zip(title, data, tile, taken):
    maps = {}
    with tempfile.TemporaryDirectory(dir=projects.root()) as tmp:
        root = Path(tmp)
        pack_import.extract(data, root, material=True)
        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            if path.name.lower() == "export.json" and tile is None:
                doc = json.loads(path.read_text("utf-8-sig"))
                if not isinstance(doc, dict) or not isinstance(doc.get("material", {}), dict):
                    raise ImportRejected("Invalid material export")
                tile = doc.get("material", {}).get("tile_size", doc.get("tile_size"))
            if path.suffix.lower() in KIND_EXTS["portrait"]:
                stem = re.sub("[^a-z0-9]", "", path.stem.lower())
                if stem.endswith("sheet"):
                    maps.setdefault("sheet", path.read_bytes())
                    continue
                for key in ("albedo", "basecolor", "diffuse", "normal", "roughness", "metallic", "ao", "height", "sheet"):
                    if key in stem:
                        channel = "albedo" if key in ("basecolor", "diffuse") else key
                        if channel not in maps:
                            maps[channel] = path.read_bytes()
                        break
    return save_material(title, tile, maps, taken)


def material_maps(body, taken):
    maps = body.get("maps")
    title = body.get("title")
    if not isinstance(title, str) or not title.strip() or not isinstance(maps, dict) or maps.keys() - CHANNELS:
        raise ImportRejected("Invalid material fields")
    decoded = {}
    total = 0
    for name, value in maps.items():
        if not isinstance(value, str):
            raise ImportRejected("Invalid image")
        raw = re.sub(r"^data:image/(?:png|jpeg|jpg|webp);base64,", "", value)
        decoded[name] = base64.b64decode(raw, validate=True)
        total += len(decoded[name])
        if total > 50 * MIB:
            raise ImportRejected("Material exceeds 50 MiB", 413)
    return save_material(_title(title, title), body.get("tile_size"), decoded, taken)


def save_material(title, tile, maps, taken):
    if "albedo" not in maps:
        raise ImportRejected("An albedo map is required")
    size = 1.0 if tile is None else float(tile)
    if isinstance(tile, bool) or not math.isfinite(size) or size <= 0:
        raise ImportRejected("Invalid tile size")
    images = {key: map_png(value) for key, value in maps.items()}
    sheet = images.pop("sheet", images["albedo"])
    for key, rgb in DEFAULTS.items():
        images.setdefault(key, solid_png(rgb))
    with _lock:
        folder = plain_dir(projects.root(), "imports", "materials", create=True)
        slug = stem = slugify(title, "_") or "material"
        n = 2
        while slug in taken or (folder / slug).exists() or (folder / slug).is_symlink():
            slug = f"{stem[:58]}_{n}"
            n += 1
        with tempfile.TemporaryDirectory(dir=folder, prefix=".new-") as tmp:
            root = Path(tmp) / slug
            dest = root / "maps"
            dest.mkdir(parents=True)
            for key, image in images.items():
                (dest / f"{slug}_{key}.png").write_bytes(image)
            (root / f"{slug}_sheet.png").write_bytes(sheet)
            meta = {"slug": slug, "title": title, "tile_size": size, "imported": True}
            (root / f"{slug}_meta.json").write_text(json.dumps(meta))
            (dest / "export.json").write_text(json.dumps({"material": meta}))
            root.rename(folder / slug)
        return slug, folder / slug


def delete(kind, slug):
    if not isinstance(kind, str) or kind not in FOLDERS or not isinstance(slug, str):
        raise ImportRejected("Invalid import")
    with _lock:
        folder = plain_dir(projects.root(), "imports", *FOLDERS[kind])
        if kind in ("prop", "cast", "material"):
            if not SLUG.fullmatch(slug):
                raise ImportRejected("Invalid slug")
            remove_tree(plain_dir(folder, slug))
            return
        stem, ext = (slug, "") if SLUG.fullmatch(slug) else check_name(kind, slug)
        if not SLUG.fullmatch(stem) or slug != stem + ext:
            raise ImportRejected("Invalid filename")
        matches = [plain_dir(folder, stem + suffix) for suffix in ((ext,) if ext else KIND_EXTS[kind])]
        files = [p for p in matches if p.is_file()]
        if len(files) != 1:
            raise ImportRejected("Unknown import")
        files[0].unlink()
