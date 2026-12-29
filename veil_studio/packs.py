"""Discover, merge and resolve the Core starter pack and any external content packs.

A pack is a folder with a ``pack.json`` or simply an ``assets/`` or ``materials/`` directory.
An optional ``content_root`` in pack.json lets a small descriptor folder (pack.json, templates/ and
stage/presets.json) describe assets, materials and stage files that stay where they are.
Packs hold data only: nothing in an external pack is ever imported or executed.

Lowest to highest precedence:
    1. Core (id ``core``), read from ``core_root``
    2. ``<config_dir>/packs.json``: ``{"packs": [{"path": "...", "enabled": true}]}``
    3. ``VEIL_PACK_DIRS`` (split on ``os.pathsep``), then ``extra_pack_dirs``
    4. The open project's own imports (id ``custom-imports``), when ``imports`` is set
Within a source, ``priority`` in pack.json decides and later entries win ties. An item from a
higher pack replaces the lower item with the same slug.
"""
from __future__ import annotations

import base64
import copy
import importlib.util
import json
import logging
import math
import os
import re
import shutil
import struct
import tempfile
import threading
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote

from stage.content_paths import checked_path, material_files

from . import pack_import

SCHEMA_VERSION = 1
CORE_ID = "core"
SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
TINT = re.compile(r"#[0-9a-fA-F]{6}")
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp")
SET_SLUG = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
CONTENT_DIRS = ("sets", "assets", "materials", "templates", "stage")
SPECIAL_BACKDROPS = ("none", "black_void", "green_screen")
SPECIAL_SKYBOXES = ("mood_auto", "black_void", "green_screen")
# Same values as stage/compose_scene.py, which must stay importable inside Blender on its own.
SKYBOX_STRENGTHS = {
    "overcast_day": 1.85, "sunny_day": 2.0, "golden_dusk": 1.15,
    "noir_night": 0.75, "arcane_aurora": 0.95, "blood_eclipse": 0.90,
}
CORE_META: dict[str, Any] = {
    "title": "Veil Studio Starter",
    "version": "2.1.0",
    "branding": {"title": "Veil Studio", "subtitle": "Modular 3D Soundstage"},
    "voices": [
        {"id": "detective", "label": "Lead Detective", "env": "VEIL_VOICE_DETECTIVE"},
        {"id": "witness", "label": "Key Witness", "env": "VEIL_VOICE_WITNESS"},
        {"id": "narrator", "label": "Noir Narrator", "env": "VEIL_VOICE_NARRATOR"},
    ],
    # The gap between alley and architecture is where pack collections usually belong.
    "collections": {
        "vehicles": {"label": "Vehicles", "order": 10},
        "street": {"label": "Street", "order": 20},
        "office": {"label": "Office", "order": 30},
        "apartment": {"label": "Apartment", "order": 40},
        "diner": {"label": "Diner", "order": 50},
        "restaurant": {"label": "Restaurant", "order": 60},
        "precinct": {"label": "Precinct", "order": 70},
        "bodega": {"label": "Bodega", "order": 80},
        "alley": {"label": "Alley", "order": 90},
        "architecture": {"label": "Architecture", "order": 900},
        "organic": {"label": "Organic", "order": 910},
        "wave1_props": {"label": "Hero Props", "order": 920},
        "cast": {"label": "Cast / Actors", "order": 930},
    },
}
DEFAULT_ORDER = 500
IMPORTS_ID = "custom-imports"
IMPORTS_META: dict[str, Any] = {
    "title": "Custom Imports", "version": "1.0.0",
    "collections": {"custom": {"label": "Custom Imports", "order": 5}},
}
STAGE_BLENDS = ("stage/starter_soundstage.blend", "stage/soundstage.blend", "stage/uv_soundstage.blend")


def _title(slug: str) -> str:
    return slug.replace("_", " ").replace("-", " ").title()


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "-", text.lower()).strip("-_")[:64].rstrip("-_")
    return slug or "pack"


def _text(value: Any, default: str) -> str:
    return value.strip() if isinstance(value, str) and value.strip() else default


def _number(value: Any, default: float) -> float:
    return value if type(value) in (int, float) and abs(value) < 1e9 else default


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _label(value: Any, limit: int) -> str | None:
    """One short line of plain text. The viewer shows it with textContent only."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value if value and len(value) <= limit and value.isprintable() else None


def _is_slug(value: Any) -> bool:
    return isinstance(value, str) and SLUG.fullmatch(value) is not None


# Public catalog labels must not carry local paths, even inside prose.
_LOCAL_PATH = re.compile(r"file://|[a-z]:[\\/]|\\\\|(?<![\w])/[^\s]|/(?:home|users|tmp|var|etc|mnt|opt)/", re.I)


def _check_preview(path: Path) -> None:
    """Inspect only the GLB 2 JSON chunk, never allocate the binary mesh payload."""
    with path.open("rb") as stream:
        header = stream.read(20)
        if len(header) != 20:
            raise ValueError
        magic, version, length, size, kind = struct.unpack("<4sIII4s", header)
        if (magic != b"glTF" or version != 2 or length != os.fstat(stream.fileno()).st_size
                or kind != b"JSON" or size % 4 or size > min(length - 20, 16 * 1024 * 1024)):
            raise ValueError
        doc = json.loads(stream.read(size).decode("utf-8"))
        if _dict(_dict(doc).get("asset")).get("version") != "2.0":
            raise ValueError
        # A second JSON chunk could override the checked document in a loader.
        if length > 20 + size:
            chunk = stream.read(8)
            if len(chunk) != 8 or struct.unpack("<I4s", chunk) != (length - 28 - size, b"BIN\0"):
                raise ValueError
    buffers, images = doc.get("buffers", []), doc.get("images", [])
    if not isinstance(buffers, list) or not isinstance(images, list) or len(buffers) > 1:
        raise ValueError
    for buffer in buffers:
        if not isinstance(buffer, dict) or "uri" in buffer or length == 20 + size:
            raise ValueError
    for image in images:
        if not isinstance(image, dict):
            raise ValueError
        if "uri" not in image:
            if type(image.get("bufferView")) is not int or image["bufferView"] < 0:
                raise ValueError
            continue
        uri = image["uri"]
        if not isinstance(uri, str) or not re.match(r"data:image/(?:png|jpeg|webp);base64,", uri):
            raise ValueError
        if not base64.b64decode(uri.partition(",")[2], validate=True):
            raise ValueError


def _set_metadata(data: Any, slug: str) -> dict:
    def text(value, limit=120):
        label = _label(value, limit)
        if not label or label != value or label.startswith(("/", "\\")) or _LOCAL_PATH.search(label):
            raise ValueError
        return label

    def scalar(value, low, high):
        if type(value) not in (int, float) or not low <= value <= high:
            raise ValueError
        return float(value)

    def triple(value, bounds=False):
        if not isinstance(value, list) or len(value) != 3:
            raise ValueError
        return [scalar(v, 0.001 if bounds else -500, 1000 if bounds else 500) for v in value]

    if _dict(data).get("slug") != slug:
        raise ValueError
    rows = data.get("cameras", [])
    if not isinstance(rows, list) or len(rows) > 64:
        raise ValueError
    cameras = []
    ids = set()
    for row in rows:
        key = _dict(row).get("id")
        if not isinstance(key, str) or not SET_SLUG.fullmatch(key) or key in ids:
            raise ValueError
        ids.add(key)
        pos, target = triple(row.get("pos")), triple(row.get("target"))
        if math.dist(pos, target) < 0.2:
            raise ValueError
        cameras.append(dict(id=key, label=text(row.get("label")), pos=pos, target=target,
                            lens_mm=scalar(row.get("lens_mm"), 12, 200)))
    default = data.get("default_camera")
    if default is not None and (not isinstance(default, str) or default not in ids):
        raise ValueError
    description = data.get("description", "")
    return dict(slug=slug, title=text(data.get("title")), category=text(data.get("category", "Set")),
                description="" if description == "" else text(description, 1024),
                bounds_m=triple(data.get("bounds_m"), True), spawn_pos=triple(data.get("spawn_pos", [0, 0, 0])),
                cameras=cameras, default_camera=default)


class _Pack:
    def __init__(self, home: Path, tier: int, meta: dict, pack_id: str, root: Path | None = None) -> None:
        self.home = home            # holds pack.json, templates/ and optionally stage/presets.json
        self.root = root or home    # holds assets/, materials/ and stage/
        self.tier = tier
        self.meta = meta
        self.id = pack_id
        self.title = _text(meta.get("title"), _title(pack_id))
        if _LOCAL_PATH.search(self.title):
            self.title = _title(pack_id)
        self.version = _text(meta.get("version"), "0.0.0")
        self.priority = 0 if tier == 0 else _number(meta.get("priority"), 100)
        self.counts = {"assets": 0, "materials": 0}

    def path(self, rel: Any, *, directory: bool = False, base: Path | None = None) -> Path | None:
        """An existing file or folder inside this pack's content (or `base`), reached without crossing any symlink."""
        if not isinstance(rel, str) or not rel or "\\" in rel or "\0" in rel or ":" in rel:
            return None
        pure = PurePosixPath(rel)
        if pure.is_absolute() or ".." in pure.parts or not pure.parts:
            return None
        path = base or self.root
        for part in pure.parts:
            path = path / part
            if path.is_symlink():
                return None
        return path if (path.is_dir() if directory else path.is_file()) else None

    def rel(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()

    def served(self, rel: str) -> str:
        """Path below the server root, without the leading ``../`` used by the viewer."""
        return quote(rel if self.id == CORE_ID else f"packs/{self.id}/{rel}")

    def url(self, rel: str) -> str:
        return "../" + self.served(rel)

    def walk(self, top: str, base: Path | None = None) -> Iterator[tuple[Path, list[str]]]:
        """Folders and their regular files, sorted, never following symlinks."""
        start = self.path(top, directory=True, base=base)
        if start is None:
            return
        for folder, dirs, files in os.walk(start, followlinks=False):
            here = Path(folder)
            dirs[:] = sorted(d for d in dirs if not d.startswith((".", "__")) and not (here / d).is_symlink())
            yield here, sorted(f for f in files if not f.startswith(".") and not (here / f).is_symlink())


class _Imports(_Pack):
    """Files dropped into one project. They are served by /api/imports/file/, never by /packs/."""

    def __init__(self, project: str, root: Path) -> None:
        super().__init__(root, 3, IMPORTS_META, IMPORTS_ID)
        self.project = project

    def served(self, rel: str) -> str:
        return quote(f"api/imports/file/{self.project}/{rel}")


def _replace_config(config: Path, content: bytes | None) -> None:
    if content is None:
        config.unlink(missing_ok=True)
        return
    fd, name = tempfile.mkstemp(dir=config.parent)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(content)
        os.replace(name, config)
    finally:
        Path(name).unlink(missing_ok=True)


class PackRegistry:
    """Thread-safe view of all enabled packs. Changes on disk are picked up on the next call."""

    def __init__(self, core_root: Path, config_dir: Path | None = None,
                 extra_pack_dirs: Sequence[Path] = (), *, allowed_roots: Sequence[Path] = (), core_only: bool = False) -> None:
        self.core_root = Path(core_root).expanduser().resolve()
        self.config_dir = Path(
            config_dir or os.environ.get("VEIL_STUDIO_CONFIG_DIR") or Path.home() / ".config" / "veil-studio"
        ).expanduser()
        self.extra_pack_dirs = tuple(Path(p) for p in extra_pack_dirs)
        self.entry_roots: dict[Path, tuple[Path, ...]] = {}
        self.allowed_roots = []
        self.root_warnings = []
        for raw in allowed_roots:
            try:
                root = Path(raw).expanduser().resolve(strict=True)
                if not root.is_dir():
                    raise NotADirectoryError
                self.allowed_roots.append(root)
            except (OSError, RuntimeError, ValueError, TypeError):
                self.root_warnings.append(f"Ignored invalid --allow-pack-root {str(raw)!r}")
        self.core_only = core_only
        # Returns (project id, imports folder) for the open project.
        self.imports: Callable[[], tuple[str, Path]] | None = None
        self._lock = threading.RLock()
        self._sources_key: Any = None
        self._content_key: Any = None
        self._discovery_warnings: list[str] = []
        self._warnings: list[str] = []
        self._settings = {}
        self._packs: list[_Pack] = []
        self._manifest: dict = {}
        self._index: dict[str, dict[str, Path]] = {}
        self._index_roots: dict[str, dict[str, Path]] = {}

    # ------------------------------------------------------------- public API

    def rescan(self) -> dict:
        """Drop every cache, rediscover the packs and report what was found."""
        with self._lock:
            self._sources_key = self._content_key = None
            self._refresh()
            return {"ok": True, "packs": self.list_packs(), "warnings": list(self._warnings)}

    def get_manifest(self) -> dict:
        with self._lock:
            self._refresh()
            return copy.deepcopy(self._manifest)

    def list_packs(self) -> list[dict]:
        """Manager inventory includes disabled packs, separate from the merged manifest."""
        with self._lock:
            self._refresh()
            rows = []
            for p in self._inventory:
                source = "core" if not p.tier else "env" if p.tier == 2 else (
                    "imported" if self._settings[p.home].get("source") == "imported" else "linked")
                rows.append({"id": p.id, "title": p.title, "version": p.version, "priority": p.priority,
                             "enabled": p in self._packs, "source": source, "toggleable": True,
                             "removable": source in ("linked", "imported"), "path": str(p.home), **p.counts})
            return rows

    def import_zip(self, data, title, override_title=False):
        with self._lock:
            return pack_import.install(self, data, title, override_title)

    def change(self, action, body, *, imported=False):
        with self._lock:
            rows = self.list_packs()
            config = pack_import.plain(self.config_dir.absolute() / "packs.json")
            previous = config.read_bytes() if config.exists() else None
            data = json.loads(previous.decode("utf-8-sig")) if previous is not None else {}
            if (not isinstance(data, dict) or not isinstance(data.setdefault("packs", []), list)
                    or not isinstance(data.get("env_enabled", {}), dict)):
                raise ValueError("Invalid pack configuration")
            entries = data["packs"]
            delete = None
            if action == "add":
                raw = body.get("path")
                if not isinstance(raw, str) or not raw.strip():
                    raise ValueError("Missing pack path")
                try:
                    home = Path(raw).expanduser().absolute()
                except RuntimeError as exc:
                    raise ValueError("Invalid home directory") from exc
                pack_import.validate(home)
                if any(row["path"] == str(home) for row in rows):
                    raise ValueError("Already registered")
                entries.append({"path": str(home), "enabled": True,
                                "source": "imported" if imported else "linked"})
            else:
                row = next((r for r in rows if r["id"] == body.get("id")), None)
                if row is None:
                    raise ValueError("Unknown pack")
                home = Path(row["path"])
                if action == "toggle":
                    enabled = body.get("enabled")
                    if type(enabled) is not bool:
                        raise ValueError("Expected enabled flag")
                    if row["source"] == "core":
                        data["core_enabled"] = enabled
                    elif row["source"] == "env":
                        data.setdefault("env_enabled", {})[str(home)] = enabled
                    else:
                        index = self._settings[home]["index"]
                        entries[index] = {**_dict(entries[index]), "path": str(home), "enabled": enabled,
                                          "source": row["source"]}
                elif action == "remove" and row["removable"]:
                    if type(body.get("delete_files", False)) is not bool:
                        raise ValueError("Expected delete flag")
                    entry = entries.pop(self._settings[home]["index"])
                    if body.get("delete_files") and row["source"] == "imported":
                        original = pack_import.plain(Path(entry["path"]))
                        if original == home and home.parent == config.parent / "imported-packs":
                            delete = home
                else:
                    raise ValueError("Cannot remove this pack")

            # Verify discovery before publishing, including descriptor schema and approved roots.
            if action == "add":
                probe = PackRegistry(self.core_root, self.config_dir, allowed_roots=self.allowed_roots)
                probe._discover([(home, 1)], [])
                if not any(p.home == home for p in probe._packs):
                    raise ValueError("Invalid pack descriptor")
                probe._build()
                if home == self.core_root:
                    raise ValueError("Cannot register core twice")
            config.parent.mkdir(parents=True, exist_ok=True)
            _replace_config(config, json.dumps(data, indent=2).encode("utf-8"))
            try:
                result = self.rescan()
                result.pop("warnings")
                if action == "add":
                    registered = next((r for r in result["packs"] if r["path"] == str(home)), None)
                    if registered is None:
                        raise ValueError("Pack registration failed")
                    result["pack"] = registered
            except Exception:
                self._sources_key = self._content_key = None
                _replace_config(config, previous)
                raise
            if delete:
                shutil.rmtree(delete)
            return result

    def get_pack_root(self, pack_id: str) -> Path | None:
        """Folder holding the pack's assets/, materials/ and stage/, for the /packs/<id>/ route."""
        with self._lock:
            self._refresh()
            return next((p.root for p in self._packs if p.id == pack_id and not isinstance(p, _Imports)), None)

    def resolve_set_render_source(self, slug: str) -> tuple[Path, Path]:
        with self._lock:
            self._refresh()
            if not isinstance(slug, str) or slug not in self._index["sets"]:
                raise ValueError("Unknown backlot set")
            root = self._index_roots["sets"][slug]
            try:
                return checked_path(self._index["sets"][slug], root), root
            except ValueError:
                raise ValueError("Unavailable backlot source") from None

    def resolve_set_media(self, pack_id: str, slug: str, filename: str) -> Path | None:
        with self._lock:
            root = self.get_pack_root(pack_id)
            if not root or filename not in ("preview.glb", "thumb.png"):
                return None
            if not any(s["pack_id"] == pack_id and s["slug"] == slug for s in self._manifest["sets"]):
                return None
            try:
                return checked_path(root / "sets" / slug / filename, root)
            except ValueError:
                return None

    def resolve_asset_glb(self, slug: str) -> Path | None:
        return self._lookup("assets", slug)

    def resolve_material_dir(self, slug: str) -> Path | None:
        return self._lookup("materials", slug)

    def resolve_skybox_path(self, slug: str) -> Path | None:
        return self._lookup("skyboxes", slug)

    def resolve_backdrop_path(self, slug: str) -> Path | None:
        return self._lookup("backdrops", slug)

    def resolve_stage_blend(self) -> Path | None:
        """The highest pack's soundstage. None means Core's still has to be built (see swap_stage.py)."""
        selected = self.stage_input()
        return selected[0] if selected else None

    def stage_input(self) -> tuple[Path, Path] | None:
        """Bind the winning stage to the same pack root while holding the registry lock."""
        with self._lock:
            self._refresh()
            for pack in reversed(self._packs):
                if blend := self._stage_blend(pack):
                    return checked_path(blend, pack.root), pack.root
            return None

    def resolve_stage_presets_files(self) -> list[Path]:
        """presets.json files, lowest precedence first, for ``swap_stage.py --presets-file``."""
        with self._lock:
            self._refresh()
            return [pair[0] for p in self._packs if (pair := self._presets_file(p))]

    def _directory(self, home: Path, raw: Any) -> Path | None:
        """Descriptors can only select descendants or explicitly approved absolute mounts."""
        if not isinstance(raw, str) or not raw.strip() or raw.startswith("~") or "\0" in raw:
            return None
        try:
            path = Path(raw)
            if ".." in path.parts or (path.anchor and not path.is_absolute()):
                return None
            if path.is_absolute():
                roots = [*self.allowed_roots, *self.entry_roots.get(home, ())]
            else:
                roots = [home]
                path = home / path
            for root in roots:
                if not path.is_relative_to(root):
                    continue
                if any(p.is_symlink() for p in (path, *path.parents)):
                    return None
                canonical = path.resolve(strict=True)
                if canonical.is_relative_to(root) and canonical.is_dir():
                    return canonical
        except (OSError, RuntimeError, ValueError):
            pass
        return None

    def resolve_cast_ref_dirs(self) -> list[Path]:
        with self._lock:
            self._refresh()
            found: list[Path] = []
            for pack in reversed(self._packs):
                for entry in _list(pack.meta.get("cast_refs_dirs")):
                    path = self._directory(pack.home, entry)
                    if path and path not in found:
                        found.append(path)
            return found

    def build_scene_resolved_paths(self, scene: dict) -> dict:
        """Exact disk paths for the job snapshot's ``_resolved_paths``. Unknown slugs raise ValueError.

        A soundstage job (one with a ``preset``) also gets ``presets_files`` for swap_stage.py.
        """
        with self._lock:
            self._refresh()
            shell = _dict(scene.get("shell"))

            roots = {}

            def find(kind: str, label: str, slug: Any) -> str:
                path = self._index[kind].get(slug) if isinstance(slug, str) else None
                if path is None:
                    raise ValueError(f"Unknown {label} '{slug}'")
                root = self._index_roots[kind][slug]
                if kind == "materials":
                    path /= "maps"
                    material_files(slug, path, root)
                else:
                    checked_path(path, root)
                roots[str(path)] = str(root)
                return str(path)

            def image(kind: str, label: str, special: tuple) -> str | None:
                slug = shell.get(label)
                return None if slug is None or slug in special else find(kind, label, slug)

            backlot = {}
            if shell.get("mode") == "backlot":
                source, root = self.resolve_set_render_source(shell.get("backlot_set"))
                backlot["backlot_set"] = str(source)
                roots[str(source)] = str(root)
            slugs = [_dict(item).get("slug") for item in _list(scene.get("items"))]
            slots = [s for s in _dict(shell.get("materials")).values() if s not in (None, "", "native")]
            presets = []
            if "preset" in scene:
                for pack in self._packs:
                    if pair := self._presets_file(pack):
                        path, base = pair
                        presets.append(str(path))
                        roots[str(path)] = str(base)
            return {
                "assets": {s: find("assets", "asset", s) for s in slugs},
                "materials": {s: find("materials", "material", s) for s in slots},
                "skybox": image("skyboxes", "skybox", SPECIAL_SKYBOXES),
                "backdrop": image("backdrops", "backdrop", SPECIAL_BACKDROPS),
                "roots": roots,
                **backlot,
                **({"presets_files": presets} if "preset" in scene else {}),
            }

    # -------------------------------------------------------------- discovery

    def _lookup(self, kind: str, slug: str) -> Path | None:
        with self._lock:
            self._refresh()
            return self._index[kind].get(slug) if isinstance(slug, str) else None

    @staticmethod
    def _stamp(path: Path) -> tuple[int, int] | None:
        try:
            info = path.lstat()
        except OSError:
            return None
        return info.st_mtime_ns, info.st_size

    def _refresh(self) -> None:
        candidates, warnings = self._candidates()
        imports = self._open_imports()
        registry = self.config_dir / "packs.json"
        sources = (
            os.environ.get("VEIL_PACK_DIRS", ""), self._stamp(registry), imports, tuple(self.entry_roots.items()),
            tuple((str(path), self._stamp(path), self._stamp(path / "pack.json"),
                   *(((path / d).is_dir()) for d in CONTENT_DIRS)) for path, _ in candidates),
        )
        if sources != self._sources_key or any(
            "content_root" in p.meta and self._directory(p.home, p.meta["content_root"]) != p.root
            for p in self._packs
        ):
            self._discover(candidates, warnings)
            if imports:
                self._packs.append(_Imports(*imports))
            self._sources_key, self._content_key = sources, None
        content = tuple(self._fingerprint(pack) for pack in self._packs)
        if content != self._content_key:
            self._build()
            self._content_key = content

    def _open_imports(self) -> tuple[str, Path] | None:
        if self.core_only or self.imports is None:
            return None
        project, root = self.imports()
        if root.is_symlink():
            return None
        for folder in (root / "materials", root / "assets/custom", root / "assets/cast"):
            if not folder.parent.is_symlink() and not folder.is_symlink() and folder.is_dir():
                if any(not p.name.startswith(".") for p in folder.iterdir()):
                    return project, root
        return None

    def _fingerprint(self, pack: _Pack) -> tuple:
        """Folder times catch additions and removals, file times catch edits."""
        stamps: list = []
        for base, top in ((b, t) for b in dict.fromkeys((pack.home, pack.root)) for t in CONTENT_DIRS):
            for folder, files in pack.walk(top, base):
                stamps.append((str(folder), self._stamp(folder)))
                stamps.extend((name, self._stamp(folder / name)) for name in files
                              if name.endswith((".json", ".blend", ".glb", "swap_stage.py")))
        return tuple(stamps)

    def _candidates(self) -> tuple[list[tuple[Path, int]], list[str]]:
        """(folder, tier) for every external source, lowest precedence first."""
        warnings = list(self.root_warnings)
        self._settings = {}
        if self.core_only:
            return [], warnings
        found: list[tuple[Path, int]] = []
        self.entry_roots = {}

        def add(raw: Any, tier: int, base: Path | None = None, approvals=(), settings=None) -> None:
            try:
                path = Path(raw).expanduser()
                path = pack_import.plain(((base / path) if base else path).absolute())
                if path != self.core_root:
                    self._settings[path] = settings or {"enabled": env.get(str(path), True)}
            except (OSError, RuntimeError, TypeError, ValueError):
                warnings.append(f"Ignored invalid pack path {str(raw).split('/')[-1]!r}")
                return
            if tier == 1:
                trusted = []
                for value in approvals:
                    try:
                        if not isinstance(value, str) or not value.strip():
                            raise ValueError
                        mount = Path(value).expanduser()
                        if not mount.is_absolute():
                            raise ValueError
                        mount = mount.resolve(strict=True)
                        if not mount.is_dir():
                            raise ValueError
                        trusted.append(mount)
                    except (OSError, RuntimeError, ValueError):
                        warnings.append(f"Ignored invalid allowed_roots entry for '{path.name}'")
                self.entry_roots[path] = tuple(trusted)
            found[:] = [entry for entry in found if entry[0] != path]
            found.append((path, tier))

        registry = self.config_dir / "packs.json"
        env = {}
        if registry.is_file():
            data = self._read_json(registry, warnings)
            env = _dict(_dict(data).get("env_enabled"))
            self._settings[self.core_root] = {"enabled": _dict(data).get("core_enabled", True)}
            for index, entry in enumerate(_list(_dict(data).get("packs"))):
                entry = {"path": entry} if isinstance(entry, str) else _dict(entry)
                if _text(entry.get("path"), ""):
                    add(entry["path"], 1, self.config_dir, _list(entry.get("allowed_roots")), {**entry, "index": index})
        for raw in os.environ.get("VEIL_PACK_DIRS", "").split(os.pathsep):
            if raw.strip():
                add(raw.strip(), 2)
        for raw in self.extra_pack_dirs:
            add(raw, 2)
        return [entry for entry in found if entry[0] != self.core_root], warnings

    def _discover(self, candidates: list[tuple[Path, int]], warnings: list[str]) -> None:
        self._discovery_warnings = warnings
        packs: list[_Pack] = []
        used = {CORE_ID, IMPORTS_ID}
        for root, tier in candidates:
            descriptor = root / "pack.json"
            meta: dict = {}
            if descriptor.is_symlink():
                warnings.append(f"Skipped '{root.name}': symlinked pack.json")
                continue
            if descriptor.is_file():
                data = self._read_json(descriptor, warnings)
                if not isinstance(data, dict):
                    warnings.append(f"Skipped '{root.name}': pack.json is not a valid object")
                    continue
                if data.get("schema_version", SCHEMA_VERSION) != SCHEMA_VERSION:
                    warnings.append(f"Skipped '{root.name}': unsupported pack.json schema_version")
                    continue
                meta = data
            elif not any((root / d).is_dir() for d in ("assets", "materials", "sets")):
                warnings.append(f"Skipped '{root.name}': no pack.json, assets, sets or materials found")
                continue
            content = root
            if "content_root" in meta:
                content = self._directory(root, meta["content_root"])
                if content is None:
                    warnings.append(f"Skipped '{root.name}': invalid or unapproved content_root")
                    continue
            for entry in _list(meta.get("cast_refs_dirs")):
                if self._directory(root, entry) is None:
                    warnings.append(f"Pack '{root.name}': ignored invalid or unapproved cast_refs_dirs entry")
            wanted = meta.get("id")
            pack_id = wanted if _is_slug(wanted) else _slugify(wanted if isinstance(wanted, str) else root.name)
            unique, n = pack_id, 2
            while unique in used:
                unique, n = f"{pack_id[:60]}-{n}", n + 1
            if meta and unique != wanted:
                warnings.append(f"Pack id {wanted!r} is unavailable or invalid. Using '{unique}'")
            used.add(unique)
            packs.append(_Pack(root, tier, meta, unique, content))
        for warning in warnings:
            logging.getLogger(__name__).warning("%s", warning)
        packs.sort(key=lambda p: (p.tier, p.priority))  # stable, so later entries win ties
        self._inventory = [_Pack(self.core_root, 0, CORE_META, CORE_ID), *packs]
        self._packs = [p for p in self._inventory if self._settings.get(p.home, {}).get("enabled", True) is True]
        for p in self._inventory:
            if p not in self._packs:
                assets = list(self._assets(p))
                p.counts = {"assets": len(assets), "cast": sum(a["collection"] == "cast" for a, _ in assets),
                            "materials": len(list(self._materials(p))), "templates": len(list(self._templates(p)))}

    # ---------------------------------------------------------------- content

    @staticmethod
    def _read_json(path: Path, warnings: list[str]) -> Any:
        try:
            return json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError, RecursionError) as exc:
            warnings.append(f"Could not read {path.parent.name}/{path.name}: {type(exc).__name__}")
            return None

    def _build(self) -> None:
        self._warnings = warnings = list(self._discovery_warnings)
        merged: dict[str, dict[str, dict]] = {
            k: {} for k in ("sets", "assets", "materials", "skyboxes", "backdrops", "templates", "presets", "voices")}
        index: dict[str, dict[str, Path]] = {k: {} for k in ("sets", "assets", "materials", "skyboxes", "backdrops")}
        index_roots = {kind: {} for kind in index}
        branding: dict = {}
        delete_modal: dict = {}
        labels: dict[str, dict] = {}
        comparison: tuple[_Pack, str] | None = None

        for pack in self._packs:
            found: dict[str, list[tuple[dict, Path]]] = {
                "sets": list(self._sets(pack)),
                "assets": list(self._assets(pack)), "materials": list(self._materials(pack)),
                "skyboxes": list(self._images(pack, "skyboxes", SPECIAL_SKYBOXES)),
                "backdrops": list(self._images(pack, "backdrops", SPECIAL_BACKDROPS)),
            }
            for kind, entries in found.items():
                for item, path in entries:
                    merged[kind][item["slug"]] = item
                    index[kind][item["slug"]] = path
                    index_roots[kind][item["slug"]] = pack.root
            pack.counts = {k: len({item["slug"] for item, _ in found[k]}) for k in ("assets", "materials")}
            pack.counts["cast"] = sum(a["collection"] == "cast" for a, _ in found["assets"])
            templates = list(self._templates(pack))
            pack.counts["templates"] = len(templates)
            for item in templates:
                merged["templates"][item["id"]] = item
            for item in self._presets(pack):
                merged["presets"][item["slug"]] = item
            for voice in _list(pack.meta.get("voices")):
                if _is_slug(_dict(voice).get("id")):
                    merged["voices"][voice["id"]] = {
                        "id": voice["id"], "label": _text(voice.get("label"), _title(voice["id"])),
                        "env": _text(voice.get("env"), "VEIL_VOICE_" + voice["id"].upper().replace("-", "_")),
                        "pack_id": pack.id,
                    }
            branding.update({k: v for k, v in _dict(pack.meta.get("branding")).items()
                             if isinstance(v, str) and v.strip()})
            # A private pack may reword its own confirmation dialog. Core keeps the plain wording.
            if pack.id != CORE_ID:
                wording = _dict(_dict(pack.meta.get("ui")).get("delete_modal"))
                for key, limit in (("title", 60), ("keep_label", 32), ("confirm_label", 32)):
                    if label := _label(wording.get(key), limit):
                        delete_modal[key] = label
                    elif key in wording:
                        warnings.append(f"{pack.id}: ignored ui.delete_modal.{key}, use up to {limit} plain characters")
                for group, slugs in _dict(pack.meta.get("cast_groups")).items():
                    for slug in _list(slugs):
                        if isinstance(slug, str) and slug in merged["assets"]:
                            merged["assets"][slug]["cast_group"] = group
            for slug, info in _dict(pack.meta.get("collections")).items():
                info = {"label": info} if isinstance(info, str) else _dict(info)
                labels[slug.lower()] = {**labels.get(slug.lower(), {}), **info}
            if sheet := self._comparison(pack):
                comparison = (pack, sheet)

        for template in merged["templates"].values():
            self._check_template(template, merged)
        collections = [
            {"slug": slug, "label": _text(labels.get(slug, {}).get("label"), _title(slug)),
             "order": _number(labels.get(slug, {}).get("order"), DEFAULT_ORDER)}
            for slug in {a["collection"] for a in merged["assets"].values()}
        ]
        presets = list(merged["presets"].values())
        self._index = index
        self._index_roots = index_roots
        self._manifest = {
            "schema_version": SCHEMA_VERSION,
            "branding": branding,
            "ui": {"delete_modal": delete_modal},
            "packs": [{"id": p.id, "title": p.title, "version": p.version, "priority": p.priority, **p.counts}
                      for p in self._packs],
            "collections": sorted(collections, key=lambda c: (c["order"], c["label"])),
            "assets": list(merged["assets"].values()),
            "materials": list(merged["materials"].values()),
            "skyboxes": list(merged["skyboxes"].values()),
            "backdrops": list(merged["backdrops"].values()),
            "sets": list(merged["sets"].values()),
            "templates": list(merged["templates"].values()),
            "stage": {
                "blend_ready": any(self._stage_blend(p) for p in self._packs),
                "renders": [p["render_png"] for p in presets if p["render_png"]],
                "comparison_png": comparison[0].served(comparison[1]) if comparison else None,
                "comparison_url": comparison[0].url(comparison[1]) if comparison else None,
                "presets": presets,
            },
            "voices": list(merged["voices"].values()),
        }

    def _sets(self, pack: _Pack) -> Iterator[tuple[dict, Path]]:
        if isinstance(pack, _Imports):
            return
        try:
            base = checked_path(pack.root / "sets", pack.root, directory=True, optional=True)
            folders = sorted(base.iterdir()) if base else []
        except (OSError, ValueError):
            return
        for folder in folders:
            slug = folder.name
            if not SET_SLUG.fullmatch(slug):
                continue
            try:
                meta = checked_path(folder / "set.json", pack.root)
                if meta.stat().st_size > 65536:
                    raise ValueError
                data = json.loads(meta.read_text(encoding="utf-8-sig"))
                preview = checked_path(folder / "preview.glb", pack.root)
                blend = checked_path(folder / "set.blend", pack.root, optional=True)
                thumb = checked_path(folder / "thumb.png", pack.root, optional=True)
                item = _set_metadata(data, slug)
                _check_preview(preview)
            except (OSError, ValueError, RecursionError):
                self._warnings.append(f"Skipped invalid set '{slug}' in pack '{pack.id}'")
                continue
            url = f"../packs/{pack.id}/sets/{slug}/"
            item.update(pack_id=pack.id, pack_title=pack.title, has_blend=bool(blend),
                        preview_url=url + "preview.glb", thumb_url=url + "thumb.png" if thumb else None)
            yield item, blend or preview

    def _assets(self, pack: _Pack) -> Iterator[tuple[dict, Path]]:
        for folder, files in pack.walk("assets"):
            names = set(files)
            described = [name for name in files if name.endswith("_meta.json")]
            # A bare <slug>/<slug>.glb needs no metadata at all.
            loose = [f"{folder.name}_meta.json"] if f"{folder.name}.glb" in names and not described else []
            for name in described or loose:
                item = self._read_json(folder / name, self._warnings) if described else {}
                if not isinstance(item, dict):
                    continue
                slug = item.get("slug", name.removesuffix("_meta.json"))
                if not _is_slug(slug):
                    self._warnings.append(f"{pack.id}: ignored an asset with an invalid slug in {folder.name}")
                    continue
                if isinstance(pack, _Imports):
                    item["imported"] = True
                here = pack.rel(folder)
                listed = {k: v for k, v in _dict(item.get("files")).items() if isinstance(v, str)}
                for key, suffix in (("glb", ".glb"), ("iso_png", "_iso.png"), ("quad_png", "_quad.png"),
                                    ("blueprint_svg", "_blueprint.svg")):
                    if pack.path(listed.get(key)) is None and slug + suffix in names:
                        listed[key] = f"{here}/{slug}{suffix}"
                listed = {k: v for k, v in listed.items() if v.startswith("assets/") and pack.path(v)}
                glb = pack.path(listed.get("glb"))
                if glb is None:
                    self._warnings.append(f"{pack.id}: asset '{slug}' has no GLB")
                    continue
                group = folder.relative_to(pack.root / "assets").parts[:-1]
                category = _text(item.get("category"), group[-1] if group else "props").lower()
                yield {
                    **item, "slug": slug, "title": _text(item.get("title"), _title(slug)),
                    "category": item.get("category") or category, "summary": _text(item.get("summary"), ""),
                    "pack_id": pack.id,
                    "collection": "wave1_props" if "wave1_props" in group else category,
                    "files": listed, "urls": {k: pack.url(v) for k, v in listed.items()},
                }, glb

    def _materials(self, pack: _Pack) -> Iterator[tuple[dict, Path]]:
        base = pack.path("materials", directory=True)
        for folder in sorted(base.iterdir()) if base else ():
            slug = folder.name
            here = f"materials/{slug}"
            if not _is_slug(slug) or pack.path(here, directory=True) is None:
                continue
            maps_dir = folder / "maps"
            meta_file = pack.path(f"{here}/{slug}_meta.json")
            try:
                material_files(slug, maps_dir, pack.root)
            except ValueError:
                self._warnings.append(f"{pack.id}: skipped unsafe or incomplete material '{slug}'")
                continue
            item = self._read_json(meta_file, self._warnings) if meta_file else {}
            if not isinstance(item, dict):
                continue
            # Blender reads these exact names, so the manifest reports the same files.
            maps = {p.stem.removeprefix(slug + "_"): f"{here}/maps/{p.name}"
                    for p in sorted(maps_dir.glob(f"{slug}_*.png")) if not p.is_symlink()}
            urls: dict[str, Any] = {"maps": {k: pack.url(v) for k, v in maps.items()}}
            for key, rel in (("sheet_png", f"{here}/{slug}_sheet.png"),
                             ("pat_file", f"{here}/{slug}.pat"), ("export_json", f"{here}/maps/export.json")):
                if pack.path(rel):
                    urls[key] = pack.url(rel)
            clean = {k: v for k, v in item.items() if k not in ("sheet_png", "pat_file")}
            for key, name in (("pat_file", f"{slug}.pat"), ("sheet_png", f"{slug}_sheet.png")):
                if pack.path(f"{here}/{name}"):
                    clean[key] = f"{here}/{name}"
            yield {
                **clean, "slug": slug, "title": _text(item.get("title"), _title(slug)),
                "category": _text(item.get("category"), "interior"), "summary": _text(item.get("summary"), ""),
                "maps": maps, "pack_id": pack.id, "folder": here, "urls": urls,
            }, folder

    def _images(self, pack: _Pack, kind: str, special: tuple) -> Iterator[tuple[dict, Path]]:
        base = pack.path(f"assets/{kind}", directory=True)
        seen = set()
        for path in sorted(base.iterdir()) if base else ():
            slug = path.stem
            if (path.suffix.lower() not in IMAGE_EXTS or not _is_slug(slug) or slug in special or slug in seen
                    or path.is_symlink() or not path.is_file()):
                continue
            seen.add(slug)
            item = {"slug": slug, "title": _title(slug), "pack_id": pack.id, "url": pack.url(pack.rel(path))}
            if kind == "skyboxes":
                item["strength"] = SKYBOX_STRENGTHS.get(slug, 0.9)
            yield item, path

    def _templates(self, pack: _Pack) -> Iterator[dict]:
        base = pack.path("templates", directory=True, base=pack.home)
        items = []
        for path in sorted(base.glob("*.json")) if base else ():
            data = None if path.is_symlink() else self._read_json(path, self._warnings)
            scene = _dict(data).get("scene")
            slug = _dict(data).get("id", path.stem)
            if not isinstance(scene, dict) or not _is_slug(slug):
                self._warnings.append(f"{pack.id}: ignored invalid template {path.name}")
                continue
            self._clean_tints(scene, f"{pack.id}: template '{slug}'")
            items.append((_number(data.get("order"), DEFAULT_ORDER), {
                "id": slug, "title": _text(data.get("title"), _title(slug)),
                "group": _text(data.get("group"), pack.title), "pack_id": pack.id,
                # Only the server may add disk paths, and only to a job snapshot.
                "scene": {k: v for k, v in scene.items() if k != "_resolved_paths"},
            }))
        yield from (item for _, item in sorted(items, key=lambda pair: pair[0]))

    def _clean_tints(self, scene: dict, source: str) -> None:
        """Drop malformed tints. The browser uses them in CSS, and Blender would refuse the scene."""
        for item in map(_dict, _list(scene.get("items"))):
            tint, strength = item.get("tint"), item.get("tint_strength")
            if "tint" in item and not (isinstance(tint, str) and TINT.fullmatch(tint)):
                del item["tint"]
                if tint is not None:    # null means no tint
                    self._warnings.append(f"{source} has an invalid tint, use #rrggbb")
            # type() also refuses true and false. NaN fails the comparison.
            if "tint_strength" in item and not (type(strength) in (int, float) and 0 <= strength <= 1):
                del item["tint_strength"]
                self._warnings.append(f"{source} has an invalid tint_strength, use a number from 0 to 1")

    def _check_template(self, template: dict, merged: dict) -> None:
        scene = template["scene"]
        slugs = {_dict(i).get("slug") for i in _list(scene.get("items"))}
        packs = set(_dict(_dict(scene.get("shell")).get("materials")).values()) - {"native"}
        missing = sorted(str(s) for s in (slugs - merged["assets"].keys()) | (packs - merged["materials"].keys()))
        if missing:
            self._warnings.append(f"{template['pack_id']}: template '{template['id']}' needs {', '.join(missing)}")

    # -------------------------------------------------------------- soundstage

    def _stage_blend(self, pack: _Pack) -> Path | None:
        declared = _dict(pack.meta.get("soundstage")).get("blend")
        return next((p for rel in (declared, *STAGE_BLENDS) if (p := pack.path(rel))), None)

    def _presets_file(self, pack: _Pack) -> tuple[Path, Path] | None:
        declared = _dict(pack.meta.get("soundstage")).get("presets_file")
        for base in (pack.home, pack.root):
            for rel in (declared, "stage/presets.json"):
                if path := pack.path(rel, base=base):
                    return checked_path(path, base), base
        return None

    def _comparison(self, pack: _Pack) -> str | None:
        declared = _dict(pack.meta.get("soundstage")).get("comparison_png")
        if isinstance(declared, str) and declared.startswith("stage/") and pack.path(declared):
            return declared
        base = pack.path("stage", directory=True)
        sheets = [(int(m[1]), p) for p in base.iterdir()
                  if (m := re.fullmatch(r"soundstage_(\d+)way_swap\.png", p.name))
                  and not p.is_symlink()] if base else []
        return pack.rel(max(sheets)[1]) if sheets else None

    def _presets(self, pack: _Pack) -> Iterator[dict]:
        presets: dict[str, dict] = {}
        if pack.id == CORE_ID and (script := pack.path("stage/swap_stage.py")):
            presets.update(self._core_presets(script))
        if pair := self._presets_file(pack):
            data = _dict(self._read_json(pair[0], self._warnings))
            presets.update({k: v for k, v in _dict(data.get("presets", data)).items() if isinstance(v, dict)})
        for slug, preset in presets.items():
            if not _is_slug(slug):
                self._warnings.append(f"{pack.id}: ignored a soundstage preset with an invalid name")
                continue
            render = f"stage/renders/preset_{slug}.png"
            ready = pack.path(render) is not None
            yield {
                "slug": slug, "title": _text(preset.get("title"), _title(slug)), "pack_id": pack.id,
                "materials": _dict(preset.get("materials")),
                "render_png": pack.served(render) if ready else None,
                "render_url": pack.url(render) if ready else None,
            }

    def _core_presets(self, script: Path) -> dict:
        """Core's own definitions are Python and need no Blender to read. Packs supply JSON instead."""
        spec = importlib.util.spec_from_file_location("stage._veil_core_swap_stage", script)
        module = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(module)
            return copy.deepcopy(module.PRESETS)
        except Exception as exc:
            self._warnings.append(f"core: could not read soundstage presets ({type(exc).__name__})")
            return {}
