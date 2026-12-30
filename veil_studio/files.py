from __future__ import annotations

import hashlib
import json
import os
import stat
import re
import shutil
import subprocess
import threading
import uuid
import weakref
from pathlib import Path
from typing import Any

from .config import (STUDIO_ROOT, WORKSPACE, CAST_REFS_DIR, OUTPUTS_DIR, RENDERS_DIR,
                     PREVIS_DIR, UPLOADS_DIR, CACHE_DIR, ALLOWED_MEDIA_EXTS, VIDEO_EXTS,
                     AUDIO_EXTS, IMAGE_EXTS, SCENE_EXTS, runtime_env)
from .projects import IMPORTS_DIR, projects, visible_files
from .security import MissingTool

def allowed_roots() -> list[tuple[str, Path]]:
    roots: list[tuple[str, Path]] = [("studio", STUDIO_ROOT.resolve()), ("workspace", WORKSPACE)]
    if CAST_REFS_DIR.is_dir():
        roots.append(("cast_refs", CAST_REFS_DIR.resolve()))
    return roots


def is_within_root(path: Path, root: Path) -> bool:
    try:
        path.resolve(strict=False).relative_to(root.resolve())
        return True
    except (ValueError, OSError, RuntimeError):
        return False


def file_id_for(path: Path) -> str:
    return hashlib.sha256(str(path.resolve()).encode("utf-8")).hexdigest()[:16]


class FileRegistry:
    """Thread-safe index of allowlisted media/scene files by opaque 16-hex ID."""

    def __init__(self, packs=None) -> None:
        self.packs = packs
        self._scan_lock = threading.Lock()
        self._cache = None
        self._project = None
        self._watched = {}
        self._lock = threading.Lock()
        self._by_id: dict[str, Path] = {}

    def _classify(self, path: Path) -> str:
        ext = path.suffix.lower()
        if ext in VIDEO_EXTS:
            return "video"
        if ext in AUDIO_EXTS:
            return "audio"
        if ext in IMAGE_EXTS:
            return "image"
        if ext in SCENE_EXTS:
            return "scene"
        return "other"

    def _entry(self, path: Path, group: str, root: Path) -> dict[str, Any]:
        resolved = path.resolve()
        fid = file_id_for(resolved)
        st = resolved.stat()
        rel = resolved.relative_to(root).as_posix()
        kind = self._classify(resolved)
        return {
            "id": fid,
            "name": resolved.name,
            "label": rel if rel.startswith(group + "/") else f"{group}/{rel}",
            "group": group,
            "rel": rel,
            "ext": resolved.suffix.lower(),
            "kind": kind,
            "size": st.st_size,
            "mtime": int(st.st_mtime),
            "media_url": f"../api/media?id={fid}",
            "frame_url": f"../api/frame?id={fid}&t=0" if kind in ("video", "image") else None,
        }

    def scan(self) -> dict[str, Any]:
        with self._scan_lock:
            if self._cache is not None and self._project == projects.active and all(self._stamp(p) == stamp for p, stamp in self._watched.items()):
                return self._cache
            self._watched = {}
            self._project = projects.active
            self._cache = self._scan()
            return self._cache

    @staticmethod
    def _stamp(path):
        try:
            st = path.lstat()
            return st.st_mtime_ns, st.st_size, st.st_ino
        except OSError:
            return None

    def invalidate(self):
        with self._scan_lock:
            self._cache = None

    def _scan(self):
        entries: list[dict[str, Any]] = []
        mapping: dict[str, Path] = {}
        renders, imports = projects.path(RENDERS_DIR), projects.path(IMPORTS_DIR)
        cast_refs = projects.path(CAST_REFS_DIR)
        # Labels are relative to the open project, so its folders read the same in every project.
        home = projects.root()
        base_root = STUDIO_ROOT if home == WORKSPACE else home
        scan_dirs: list[tuple[str, Path, Path]] = [
            ("workspace", projects.path(OUTPUTS_DIR), base_root),
            ("workspace", renders, base_root),
            ("workspace", projects.path(PREVIS_DIR), base_root),
            ("uploads", projects.path(UPLOADS_DIR), home),
            ("imports", imports / "audio", home),
            ("imports", imports / "assets" / "custom", home),
            ("stage", STUDIO_ROOT / "stage", STUDIO_ROOT),
        ]
        scan_dirs = [(g, p, root if p.is_relative_to(root) else WORKSPACE)
                     for g, p, root in scan_dirs]
        scan_dirs.append(("cast_refs", imports / "portraits", imports / "portraits"))
        if self.packs:
            scan_dirs.extend(("cast_refs", p, p)
                             for p in self.packs.resolve_cast_ref_dirs())
        if cast_refs.is_dir():
            scan_dirs.append(("cast_refs", cast_refs, cast_refs.resolve()))

        seen: set[str] = set()
        for group, base, root in scan_dirs:
            self._watched[base] = self._stamp(base)
            if not base.is_dir() or base.is_symlink() or group == "imports" and imports.is_symlink():
                continue
            for p in base.rglob("*"):
                self._watched[p] = self._stamp(p)
                if not p.is_file() or p.is_symlink():
                    continue
                if group == "cast_refs" and p.suffix.lower() not in IMAGE_EXTS:
                    continue
                if "cache" in p.relative_to(base).parts or any(part.startswith(".") for part in p.relative_to(base).parts):
                    continue
                # Register Foundry sidecars after restart without enabling JSON uploads.
                if p.suffix.lower() not in ALLOWED_MEDIA_EXTS and not (
                    base == renders and p.name.endswith("_foundry.json")
                ):
                    continue
                resolved = p.resolve()
                if not is_within_root(resolved, root):
                    continue
                fid = file_id_for(resolved)
                if fid in seen:
                    continue
                seen.add(fid)
                try:
                    entry = self._entry(resolved, group, root)
                except OSError:
                    continue
                if entry["kind"] == "video" and base == projects.path(OUTPUTS_DIR):
                    sidecar = resolved.with_suffix(".meta.json")
                    try:
                        # Refuse symlinks at open time, and never block scanning on a FIFO.
                        fd = os.open(sidecar, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                        with os.fdopen(fd, "rb") as stream:
                            info = os.fstat(fd)
                            if stat.S_ISREG(info.st_mode) and info.st_size <= 65536:
                                meta = json.loads(stream.read(65537))
                                take = meta.get("interaction_id") if isinstance(meta, dict) else None
                                if isinstance(take, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", take):
                                    entry["interaction_id"] = take
                    except (OSError, ValueError, RecursionError):
                        pass
                mapping[fid] = resolved
                entries.append(entry)

        entries.sort(key=lambda e: (-e["mtime"], e["label"]))
        with self._lock:
            self._by_id.update(mapping)

        return {
            "videos": [e for e in entries if e["kind"] == "video"],
            "audios": [e for e in entries if e["kind"] == "audio"],
            "images": [e for e in entries if e["kind"] == "image"],
            "portraits": [e for e in entries if e["group"] == "cast_refs"],
            "scenes": [e for e in entries if e["kind"] == "scene"],
            "all": entries,
        }

    def _roots(self):
        roots = allowed_roots()
        if self.packs:
            roots.extend(("cast_refs", p) for p in self.packs.resolve_cast_ref_dirs())
        return roots

    def current_media(self, fid: str) -> Path | None:
        """A new operation must use the current catalog, never history fallback."""
        if not any(entry["id"] == fid for entry in self.scan()["all"]):
            return None
        with self._lock:
            return self._by_id.get(fid)

    def _other_project(self, fid):
        """Job history spans projects, so its previews must still open after a restart."""
        for slug in projects.slugs():
            for folder in (OUTPUTS_DIR, RENDERS_DIR, PREVIS_DIR):
                for path in visible_files(projects.root(slug) / folder.relative_to(WORKSPACE)):
                    if path.suffix.lower() in ALLOWED_MEDIA_EXTS and file_id_for(path) == fid:
                        with self._lock:
                            self._by_id[fid] = path.resolve()
                        return path.resolve()
        return None

    def register(self, path: Path, group: str = "workspace") -> dict[str, Any]:
        resolved = path.resolve()
        for _, root in self._roots():
            if is_within_root(resolved, root):
                fid = file_id_for(resolved)
                with self._lock:
                    self._by_id[fid] = resolved
                return self._entry(resolved, group, root)
        raise ValueError("Path outside allowlisted roots")

    def forget(self, fid: str) -> None:
        with self._lock:
            self._by_id.pop(fid, None)

    def resolve_id(self, fid: str) -> Path | None:
        if not isinstance(fid, str) or not re.fullmatch(r"[a-f0-9]{16}", fid):
            return None
        with self._lock:
            path = self._by_id.get(fid)
        if path is None:
            self.scan()
            with self._lock:
                path = self._by_id.get(fid)
        if path is None:
            path = self._other_project(fid)
        if path is None or not path.is_file() or path.is_symlink():
            return None
        for _, root in self._roots():
            if is_within_root(path, root):
                return path
        return None



_frame_guard = threading.Lock()
_frame_locks = weakref.WeakValueDictionary()


def extract_frame_png(path: Path, timestamp: float) -> Path:
    if path.suffix.lower() in IMAGE_EXTS:
        return path
    st = path.stat()
    t_clamped = max(0.0, min(timestamp, 3600.0))
    key = hashlib.sha256(f"{path}:{st.st_mtime_ns}:{t_clamped:.3f}".encode()).hexdigest()[:20]
    with _frame_guard:
        lock = _frame_locks.setdefault(key, threading.Lock())
    with lock:
        return _extract(path, key, t_clamped)


def _extract(path, key, t_clamped):
    cache = projects.workspace_dir(CACHE_DIR)
    out = cache / f"frame_{key}.png"
    if not out.is_symlink() and out.is_file() and out.stat().st_size > 0:
        return out
    env = runtime_env()
    ffmpeg = shutil.which("ffmpeg", path=env["PATH"])
    if not ffmpeg:
        raise MissingTool("Install FFmpeg and add it to PATH.")
    tmp = cache / f"frame_{key}_{uuid.uuid4().hex[:6]}.png"
    cmd = [ffmpeg, "-y", "-ss", f"{t_clamped:.3f}", "-i", str(path), "-frames:v", "1", "-f", "image2", str(tmp)]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=20, env=env)
    if res.returncode != 0 or not tmp.is_file() or tmp.stat().st_size == 0:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"ffmpeg frame extract failed: {res.stderr[-200:]}")
    tmp.replace(out)
    return out
