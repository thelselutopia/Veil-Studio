"""Operator-installed trusted code. Permissions scope the API, not the interpreter."""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import threading
import time
from copy import deepcopy
from pathlib import Path
from types import MappingProxyType
from typing import Callable

from .settings import _read, _write

_SLUG = re.compile(r"[a-z0-9][a-z0-9_-]{0,47}")
_PERMISSIONS = {"routes", "provider", "toolbar", "tab", "jobs", "files_read"}
_TYPES = {".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css",
          ".svg": "image/svg+xml", ".json": "application/json"}
_CHANGED = "Plugin files changed on disk — review and re-approve in Settings."


def _id(value):
    if not isinstance(value, str) or not _SLUG.fullmatch(value):
        raise ValueError("Invalid plugin ID")
    return value


def _relative(name):
    if not isinstance(name, str) or ".." in name or not all(
            re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", part) for part in name.split("/")):
        raise ValueError("Invalid plugin path")
    return name


def _plain(path):
    if path.is_symlink() or any(p.is_symlink() for p in path.parents):
        raise ValueError("Plugin symlinks are forbidden")


def _snapshot(folder):
    """Walk via directory handles and retain the exact approved source for compilation."""
    _plain(folder)
    files = {}

    def walk(fd, prefix):
        for name in os.listdir(fd):
            rel = prefix + name
            mode = os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            if stat.S_ISDIR(mode):
                child = os.open(name, flags | os.O_DIRECTORY, dir_fd=fd)
                try:
                    walk(child, rel + "/")
                finally:
                    os.close(child)
            elif stat.S_ISREG(mode):
                with os.fdopen(os.open(name, flags, dir_fd=fd), "rb") as src:
                    info = os.fstat(src.fileno())
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                        raise ValueError("Unsafe plugin file")
                    files[rel] = src.read()
            else:
                raise ValueError("Plugins require regular files")

    root = os.open(folder, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
    try:
        walk(root, "")
    finally:
        os.close(root)
    digest = hashlib.sha256()
    for name, data in sorted(files.items()):
        digest.update(name.encode() + b"\0" + hashlib.sha256(data).digest())
    return digest.hexdigest(), files


def compute_plugin_hash(plugin_dir: Path) -> str:
    return _snapshot(Path(plugin_dir))[0]


def _manifest(key, files):
    data = json.loads(files["manifest.json"])
    if not isinstance(data, dict) or data.get("id") != key:
        raise ValueError("Manifest ID mismatch")
    for field in ("title", "version", "description", "author"):
        value = data.setdefault(field, "")
        if not isinstance(value, str) or (field in ("title", "version") and not value.strip()):
            raise ValueError("Invalid plugin metadata")
    perms = data.setdefault("permissions", [])
    secrets = data.setdefault("requires_secrets", [])
    if not isinstance(perms, list) or not set(perms) <= _PERMISSIONS:
        raise ValueError("Invalid plugin permissions")
    if not isinstance(secrets, list) or any(
            not isinstance(k, str) or not _SLUG.fullmatch(k) for k in secrets):
        raise ValueError("Invalid plugin secrets")
    for field, extensions in (("backend", {".py"}), ("frontend", {".js", ".mjs"})):
        entry = data.get(field)
        if entry is not None and (_relative(entry) not in files or Path(entry).suffix not in extensions):
            raise ValueError("Invalid plugin entry")
    if data.get("frontend") and not set(perms).intersection({"toolbar", "tab", "provider"}):
        raise ValueError("Frontend permission required")
    return data


class _Files:
    def __init__(self, files):
        self._files = files

    def resolve_id(self, fid):
        return self._files.resolve_id(fid)

    def scan(self):
        return deepcopy(self._files.scan())


class _Secrets:
    def __init__(self, store, key, names):
        self._store = store
        self._prefix = f"plugin:{key}:"
        self._names = frozenset(names)
        self._used = set()

    def get(self, key, default=None):
        if key not in self._names:
            raise PermissionError("Undeclared secret")
        value = self._store.get(self._prefix + key) if self._store is not None else None
        if value:
            self._used.add(value)
        return value or default

    def check(self, payload):
        encoded = json.dumps(payload, allow_nan=False)
        if any(json.dumps(v)[1:-1] in encoded for v in self._used):
            raise ValueError("Private response")


def _readonly(value):
    if isinstance(value, dict):
        return MappingProxyType({key: _readonly(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_readonly(item) for item in value)
    return value


class PluginContext:
    def __init__(self, manager, manifest):
        self.plugin_id = manifest["id"]
        self._permissions = frozenset(manifest["permissions"])
        self._manager = manager
        self._routes = {}
        self._providers = {}
        self._active = True
        settings = manager._settings
        data = settings.get_all() if hasattr(settings, "get_all") else settings or {}
        scoped = data.get("plugins", {}).get(self.plugin_id, {})
        self.settings = _readonly(scoped)
        self.secrets = _Secrets(manager._secrets, self.plugin_id, manifest["requires_secrets"])

    def _require(self, permission):
        if not self._active or permission not in self._permissions:
            raise PermissionError("Plugin permission denied")

    def add_route(self, method: str, subpath: str, handler: Callable[[dict, dict], tuple[int, dict]]) -> None:
        self._require("routes")
        route = method.upper(), _relative(subpath)
        if (route[0] not in ("GET", "POST") or route[1].split("/")[0] == "static"
                or not callable(handler) or route in self._routes):
            raise ValueError("Invalid plugin route")
        self._routes[route] = handler

    def register_provider(self, provider) -> None:
        self._require("provider")
        registry = self._manager._registry
        key = provider.info.id
        if key != "plugin:" + self.plugin_id or key in self._providers:
            raise ValueError("Invalid provider ID")
        registry.register(provider)
        self._providers[key] = getattr(registry, "_providers", {}).get(key, provider)

    def submit_job(self, *args, **kwargs):
        self._require("jobs")
        return self._manager._jobs.submit(*args, **kwargs)

    @property
    def files(self):
        self._require("files_read")
        return _Files(self._manager._files)

    def _close(self):
        self._active = False
        self._routes.clear()
        registry = self._manager._registry
        for key, provider in self._providers.items():
            if hasattr(registry, "unregister"):
                registry.unregister(key)
            elif registry._providers.get(key) is provider:
                # The current ProviderRegistry has no public unregister hook.
                del registry._providers[key]


class PluginManager:
    def __init__(self, config_dir: Path, *, registry=None, jobs=None, files=None, settings=None, secrets=None):
        self.directory = Path(config_dir) / "plugins"
        self._path = Path(config_dir) / "plugins.json"
        self._registry, self._jobs, self._files = registry, jobs, files
        self._settings = settings
        self._secrets = secrets if secrets is not None else getattr(settings, "secrets", None)
        self._lock = threading.RLock()
        self._loaded = {}
        _plain(self.directory)
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.list_plugins()

    def _unload(self, key):
        old = self._loaded.pop(key, None)
        if old:
            old[1]._close()

    def _load(self, key, digest, manifest, files):
        if key in self._loaded and self._loaded[key][0] == digest:
            return
        self._unload(key)
        ctx = PluginContext(self, manifest)
        try:
            backend = manifest.get("backend")
            if backend:
                filename = str(self.directory / key / backend)
                namespace = {"__name__": "studio_plugin_" + key, "__file__": filename}
                exec(compile(files[backend], filename, "exec", dont_inherit=True), namespace)
                namespace["register"](ctx)
            self._loaded[key] = digest, ctx
        except BaseException:
            ctx._close()
            raise

    def _inspect(self, key, toggle=None, approval=None, *, snapshot=None):
        _id(key)
        row = dict(id=key, title=key, version="", description="", author="", permissions=[],
                   enabled=False, status="error", sha256=None, approved_sha256=None,
                   has_frontend=False, frontend_url=None, error="Invalid or unsafe plugin.")
        try:
            _plain(self.directory)
            state = _read(self._path).setdefault("plugins", {})
            pin = state.get(key, {})
            approved = pin.get("approved_sha256")
            if approved is not None and not re.fullmatch(r"[0-9a-f]{64}", approved):
                raise ValueError("Invalid approval")
            row["approved_sha256"] = approved
            try:
                digest, files = _snapshot(self.directory / key)
            except (ValueError, OSError):
                if pin.get("enabled") is True:
                    pin["enabled"] = False
                    _write(self._path, {"plugins": state})
                raise
            row["sha256"] = digest
            mismatch = approved is not None and digest != approved
            if mismatch and pin.get("enabled") is True:
                self._unload(key)
                pin["enabled"] = False
                _write(self._path, {"plugins": state})
            manifest = _manifest(key, files)
            for field in ("title", "version", "description", "author", "permissions"):
                row[field] = manifest[field]
            front = manifest.get("frontend")
            row["has_frontend"] = bool(front)
        except Exception:
            self._unload(key)
            if toggle is not None:
                raise ValueError("Invalid or unsafe plugin") from None
            if row["sha256"] and row["approved_sha256"] and row["sha256"] != row["approved_sha256"]:
                row.update(status="hash_mismatch", error=_CHANGED)
            return row

        if toggle is True:
            if approval is not None and approval != digest:
                raise ValueError("Plugin approval hash does not match")
            pin = state[key] = dict(enabled=True, approved_sha256=digest, approved_at=int(time.time()))
            row["approved_sha256"] = digest
            mismatch = False
        elif toggle is False:
            self._unload(key)
            state[key] = dict(pin, enabled=False)
            pin = state[key]
        if toggle is not None:
            _write(self._path, {"plugins": state})
        if mismatch:
            row.update(status="hash_mismatch", error=_CHANGED)
        elif pin.get("enabled") is True and pin.get("approved_sha256") == digest:
            try:
                self._load(key, digest, manifest, files)
            except (Exception, SystemExit):
                pin["enabled"] = False
                _write(self._path, {"plugins": state})
                row.update(error="Plugin registration failed.")
                return row
            url = f"../api/plugins/{key}/static/{front}" if front else None
            if snapshot is not None:
                snapshot.update(files)
            row.update(enabled=True, status="enabled", error=None, frontend_url=url)
            return row
        else:
            row.update(status="disabled", error=None)
        self._unload(key)
        return row

    def list_plugins(self) -> list[dict]:
        with self._lock:
            try:
                _plain(self.directory)
                keys = sorted(p.name for p in self.directory.iterdir()
                              if _SLUG.fullmatch(p.name) and not p.is_symlink() and p.is_dir())
            except (ValueError, OSError):
                keys = []
            for key in self._loaded.keys() - set(keys):
                self._unload(key)
            return [self._inspect(key) for key in keys]

    def enabled_frontends(self) -> list[dict]:
        return [{k: row[k] for k in ("id", "title", "frontend_url", "permissions")}
                for row in self.list_plugins() if row["frontend_url"]]

    def set_enabled(self, plugin_id: str, enabled: bool, *, approve_hash: str | None = None) -> dict:
        if type(enabled) is not bool:
            raise ValueError("Expected boolean")
        with self._lock:
            return self._inspect(plugin_id, enabled, approve_hash)

    def reapprove(self, plugin_id: str, *, approve_hash: str | None = None) -> dict:
        return self.set_enabled(plugin_id, True, approve_hash=approve_hash)

    def dispatch_route(self, method: str, plugin_id: str, subpath: str, query: dict,
                       body: dict) -> tuple[int, dict] | None:
        with self._lock:
            try:
                route = method.upper(), _relative(subpath)
                if not self._inspect(plugin_id)["enabled"]:
                    return None
            except ValueError:
                return None
            ctx = self._loaded[plugin_id][1]
            handler = ctx._routes.get(route)
            if handler is None:
                return None
            try:
                code, payload = handler(query, body)
                if type(code) is not int or not 200 <= code <= 599 or not isinstance(payload, dict):
                    raise ValueError("Invalid response")
                ctx.secrets.check(payload)
                return code, payload
            except (Exception, SystemExit):
                return 500, {"ok": False, "error": "Plugin request failed."}

    def resolve_static(self, plugin_id: str, relpath: str) -> tuple[bytes, str] | None:
        with self._lock:
            try:
                mime = _TYPES.get(Path(_relative(relpath)).suffix)
                snapshot = {}
                if mime and self._inspect(plugin_id, snapshot=snapshot)["enabled"] and relpath in snapshot:
                    return snapshot[relpath], mime
            except (OSError, ValueError):
                pass
            return None
