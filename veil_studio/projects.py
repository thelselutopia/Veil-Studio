"""Named projects below one workspace.

The ``default`` project is the workspace itself, so ``scenes/``, ``uploads/`` and ``outputs/`` from
before projects existed stay exactly where they are. Every other project keeps the same folders in
``<workspace>/projects/<slug>/``. ``<workspace>/projects.json`` holds the titles and the active one.
Job history and extracted video frames stay in the shared ``<workspace>/cache/``.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
import unicodedata
import uuid
from contextlib import contextmanager
from pathlib import Path

from .config import (ALLOWED_MEDIA_EXTS, CAST_REFS_DIR, OUTPUTS_DIR, PREVIS_DIR, RENDERS_DIR, SCENES_DIR,
                     UPLOADS_DIR, WORKSPACE)

DEFAULT = "default"
SLUG = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
MAX_TITLE = 80
IMPORTS_DIR = WORKSPACE / "imports"
PROJECT_DIRS = (SCENES_DIR, UPLOADS_DIR, RENDERS_DIR, PREVIS_DIR, OUTPUTS_DIR, CAST_REFS_DIR, IMPORTS_DIR)
# Rendered results are left behind because they can be many gigabytes.
COPIED_DIRS = (SCENES_DIR, UPLOADS_DIR, CAST_REFS_DIR, IMPORTS_DIR)


class ProjectError(ValueError):
    """A problem worth showing to the user word for word."""


def slugify(text: str, separator: str = "-") -> str:
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9_-]+", separator, plain).strip("-_")[:64].rstrip("-_")


def clean_title(value) -> str:
    if not isinstance(value, str):
        raise ProjectError("Enter a project name")
    value = value.strip()
    if not value or len(value) > MAX_TITLE or not value.isprintable() or any(c in value for c in "/\\"):
        raise ProjectError(f"Use 1–{MAX_TITLE} characters for the project name, without slashes")
    return value


def plain_dir(root: Path, *parts: str, create: bool = False) -> Path:
    """A folder below root, refusing any symlink on the way."""
    path = root
    for part in parts:
        if part == ".." or Path(part).name != part:
            raise ProjectError("Invalid project folder")
        path /= part
        if path.is_symlink():
            raise ProjectError("Project folders cannot be symlinks")
        if create:
            path.mkdir(exist_ok=True)
    return path


def visible_files(folder: Path):
    """Regular files below a folder, skipping symlinks and dot folders such as .trash."""
    if folder.is_symlink():
        return
    for here, dirs, files in os.walk(folder, followlinks=False):
        dirs[:] = [d for d in dirs if not d.startswith(".") and not (Path(here) / d).is_symlink()]
        for name in files:
            path = Path(here) / name
            if not name.startswith(".") and not path.is_symlink() and path.is_file():
                yield path


def remove_tree(folder: Path):
    def fail(exc):
        raise exc

    if folder.is_symlink() or not folder.is_dir():
        raise ProjectError("Invalid folder")
    for root, dirs, files in os.walk(folder, onerror=fail):
        if any((Path(root) / name).is_symlink() for name in dirs + files):
            raise ProjectError("Cannot delete folders containing links")
    shutil.rmtree(folder)


class ProjectStore:
    def __init__(self, workspace: Path = WORKSPACE) -> None:
        self.workspace = workspace
        self.index = workspace / "projects.json"
        self._lock = threading.RLock()
        self._pinned = threading.local()
        self._active = DEFAULT
        self._rows: dict[str, dict] = {}

    # ---------------------------------------------------------------- lookups

    @contextmanager
    def pin(self):
        """Keep one project for a whole request, even if another request switches it."""
        self._pinned.slug = self._active if self.exists(self._active) else DEFAULT
        try:
            yield
        finally:
            del self._pinned.slug

    @property
    def active(self) -> str:
        return getattr(self._pinned, "slug", None) or (self._active if self.exists(self._active) else DEFAULT)

    def exists(self, slug) -> bool:
        if slug == DEFAULT:
            return True
        if not isinstance(slug, str) or not SLUG.fullmatch(slug):
            return False
        try:
            return plain_dir(self.workspace, "projects", slug).is_dir()
        except ProjectError:
            return False

    def root(self, slug: str | None = None) -> Path:
        slug = slug or self.active
        if not self.exists(slug):
            raise FileNotFoundError("Unknown project")
        return self.workspace if slug == DEFAULT else self.workspace / "projects" / slug

    def path(self, default: Path, slug: str | None = None) -> Path:
        """The project's own version of a workspace folder. Folders outside the workspace are shared."""
        slug = slug or self.active
        if not default.is_relative_to(self.workspace):
            return default
        folder = self.root(slug) / default.relative_to(self.workspace)
        return self.workspace_dir(folder, create=slug != DEFAULT)

    def workspace_dir(self, folder: Path, *, create: bool = False) -> Path:
        """Check an already located folder, including shared cache and project subfolders."""
        if not folder.is_relative_to(self.workspace):
            # Explicitly configured external folders are independent of project selection.
            if create:
                folder.mkdir(parents=True, exist_ok=True)
            return folder
        return plain_dir(self.workspace, *folder.relative_to(self.workspace).parts, create=create)

    def slugs(self) -> list[str]:
        folder = self.workspace / "projects"
        found = [p.name for p in folder.iterdir() if self.exists(p.name) and p.name != DEFAULT] if (
            folder.is_dir() and not folder.is_symlink()) else []
        return [DEFAULT, *sorted(found)]

    def list(self) -> list[dict]:
        with self._lock:
            return [self.describe(slug) for slug in self.slugs()]

    def summary_list(self) -> list[dict]:
        with self._lock:
            rows = self.list()
            for row in rows:
                saved = self._rows.get(row["id"], {})
                row.update(enabled_packs=self.get_enabled_packs(row["id"]),
                           updated_at=saved.get("updated_at", row["created_at"]))
            return rows

    def battlemaps_dir(self, project_id: str | None = None) -> Path:
        return plain_dir(self.root(project_id), "imports", "battlemaps", create=True)

    @staticmethod
    def _pack_ids(ids, *, recover=False):
        from .packs import SLUG as PACK_SLUG

        if not isinstance(ids, list):
            raise ProjectError("Invalid pack IDs")
        valid = [i for i in ids if isinstance(i, str) and PACK_SLUG.fullmatch(i)]
        if not recover and len(valid) != len(ids):
            raise ProjectError("Invalid pack IDs")
        return list(dict.fromkeys(valid))

    def get_enabled_packs(self, project_id: str | None = None) -> list[str] | None:
        with self._lock:
            slug = self.active if project_id is None else project_id
            if not self.exists(slug):
                raise ProjectError("Unknown project")
            ids = self._rows.get(slug, {}).get("enabled_packs")
            return None if ids is None else ids.copy()

    def set_enabled_packs(self, pack_ids: list[str], project_id: str | None = None) -> list[str]:
        with self._lock:
            slug = self.active if project_id is None else project_id
            if not self.exists(slug):
                raise ProjectError("Unknown project")
            ids = self._pack_ids(pack_ids)
            row = self._rows.setdefault(slug, {})
            row.update(enabled_packs=ids, updated_at=int(time.time()))
            self._save()
            return ids.copy()

    def describe(self, slug: str) -> dict:
        root = self.root(slug)
        row = self._rows.get(slug, {})

        def count(folders, exts):
            return sum(path.suffix.lower() in exts for folder in folders for path in visible_files(root / folder))

        return {
            "id": slug,
            "title": row.get("title") or slug.replace("-", " ").replace("_", " ").title(),
            "created_at": row.get("created_at") or int(root.stat().st_mtime),
            "scenes_count": count(["scenes"], {".json"}),
            "imports_count": sum(
                path.name.endswith("_meta.json") if path.is_relative_to(root / "imports/materials")
                else path.suffix.lower() in ALLOWED_MEDIA_EXTS
                for path in visible_files(root / "imports")
            ),
            "outputs_count": count(["outputs", "renders", "previs"], ALLOWED_MEDIA_EXTS),
        }

    # ---------------------------------------------------------------- changes

    def load(self) -> None:
        """Read the saved titles. Projects are found on disk, so a damaged index loses no work."""
        with self._lock:
            data = None
            if self.index.is_file() and not self.index.is_symlink():
                try:
                    data = json.loads(self.index.read_text(encoding="utf-8"))
                except (OSError, ValueError, RecursionError):
                    pass
                if not isinstance(data, dict):
                    stamp = time.strftime("%Y%m%d_%H%M%S")
                    self.index.replace(self.index.with_name(f"projects.json.{stamp}.{uuid.uuid4().hex}.damaged"))
            data = data if isinstance(data, dict) else {}
            rows = data.get("projects") if isinstance(data.get("projects"), dict) else {}
            self._rows = {}
            for slug in self.slugs():
                row = rows.get(slug) if isinstance(rows.get(slug), dict) else {}
                try:
                    title = clean_title(row.get("title"))
                except ProjectError:
                    title = self.describe(slug)["title"]
                created = row.get("created_at")
                self._rows[slug] = {"title": title, "created_at": created if type(created) is int
                                    else self.describe(slug)["created_at"]}
                updated = row.get("updated_at")
                saved = self._rows[slug]
                saved["updated_at"] = updated if type(updated) is int else saved["created_at"]
                try:
                    saved["enabled_packs"] = self._pack_ids(row.get("enabled_packs"), recover=True)
                except ProjectError:
                    saved["enabled_packs"] = None
            self._active = data.get("active") if self.exists(data.get("active")) else DEFAULT
            self._save()

    def _save(self) -> None:
        temp = self.index.with_name(f".projects.{uuid.uuid4().hex}.tmp")
        try:
            temp.write_text(json.dumps({"schema_version": 1, "active": self._active, "projects": self._rows},
                                       indent=2) + "\n", encoding="utf-8")
            temp.replace(self.index)
        finally:
            temp.unlink(missing_ok=True)

    def _unused_title(self, title: str, ignore: str | None = None) -> None:
        if any(p["title"].casefold() == title.casefold() for p in self.list() if p["id"] != ignore):
            raise ProjectError(f"A project named “{title}” already exists")

    def create(self, title, duplicate_from=None) -> dict:
        title = clean_title(title)
        slug = slugify(title)
        if not SLUG.fullmatch(slug):
            raise ProjectError("Use at least one letter from a to z or a digit in the project name")
        if duplicate_from is not None and not self.exists(duplicate_from):
            raise ProjectError("The project to duplicate does not exist")
        with self._lock:
            self._unused_title(title)
            home = plain_dir(self.workspace, "projects", create=True)
            target = home / slug
            if slug == DEFAULT or os.path.lexists(target):
                raise ProjectError(f"A project with the folder name “{slug}” already exists")
            # Build out of sight, so a failed copy never leaves half a project behind.
            build = home / f".new-{uuid.uuid4().hex}"
            build.mkdir()
            try:
                plain_dir(build, "imports", "battlemaps", create=True)
                for folder in PROJECT_DIRS:
                    if folder.is_relative_to(self.workspace):
                        (build / folder.relative_to(self.workspace)).mkdir(parents=True, exist_ok=True)
                if duplicate_from is not None:
                    source = self.root(duplicate_from)
                    for folder in COPIED_DIRS:
                        if not folder.is_relative_to(self.workspace):
                            continue
                        for path in visible_files(source / folder.relative_to(self.workspace)):
                            copy = build / path.relative_to(source)
                            copy.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copy2(path, copy, follow_symlinks=False)
                build.rename(target)
            except BaseException:
                shutil.rmtree(build, ignore_errors=True)
                raise
            now = int(time.time())
            self._rows[slug] = {"title": title, "created_at": now, "updated_at": now,
                                "enabled_packs": self.get_enabled_packs(duplicate_from) if duplicate_from else None}
            self._save()
            return self.describe(slug)

    def select(self, slug) -> dict:
        with self._lock:
            if not self.exists(slug):
                raise FileNotFoundError("Unknown project")
            self._active = slug
            self._save()
            return self.describe(slug)

    def delete(self, slug):
        with self._lock:
            if slug == DEFAULT or not self.exists(slug):
                raise ProjectError("Invalid project to delete")
            remove_tree(plain_dir(self.workspace, "projects", slug))
            self._rows.pop(slug, None)
            if self._active == slug:
                self._active = DEFAULT
            if self.active == slug:
                self._pinned.slug = self._active
            self._save()
            return {"ok": True, "active": self._active, "projects": self.list()}

    def rename(self, slug, title) -> dict:
        title = clean_title(title)
        with self._lock:
            if not self.exists(slug):
                raise FileNotFoundError("Unknown project")
            self._unused_title(title, ignore=slug)
            self._rows.setdefault(slug, {}).update(title=title, updated_at=int(time.time()),
                                                   created_at=self.describe(slug)["created_at"])
            self._save()
            return self.describe(slug)


# One process serves one workspace, just like the folders in config.py.
projects = ProjectStore()
