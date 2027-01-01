"""Live local settings and write-only provider credentials."""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
import json
import logging
import os
from pathlib import Path
import re
import shutil
import stat
import uuid
import threading
import time
from typing import Sequence
from urllib.parse import parse_qsl, unquote, urlsplit

from .net_guard import check_url

KNOWN_SECRET_KEYS = ("GEMINI_API_KEY", "OPENAI_API_KEY", "ELEVENLABS_API_KEY", "RUNPOD_API_KEY", "COMFYUI_API_KEY")
_SLUG = r"[a-z0-9][a-z0-9_-]{0,63}"
_CUSTOM = re.compile(rf"(custom|plugin):{_SLUG}(:{_SLUG})?")
_LOCK = threading.RLock()
_DEFAULTS = {'schema_version': 1,
 'tools': {'blender': '',
           'ffmpeg': '',
           'bloodshot_dir': '',
           'earshot': '',
           'colab': '',
           'colab_ideogram': '',
           'colab_previs': '',
           'sign_rescue': '',
           'colab_foley': ''},
 'services': {'acestep_url': 'http://127.0.0.1:8085',
              'zonos3_url': 'http://127.0.0.1:1919',
              'comfyui_url': 'http://127.0.0.1:8188',
              'mirli_url': 'http://127.0.0.1:17494',
              'voicestudio_url': 'http://127.0.0.1:3900'},
 'defaults': {'image': 'auto',
              'video': 'auto',
              'voice_lipsync': 'auto',
              'audio': 'local_free',
              'titles': 'local_free'},
 'workspace': {'default_cycles_samples': 32, 'show_colab_strip': 'auto', 'strip_output_metadata': True},
 'providers': {'local_free': {'enabled': True},
               'google_gemini': {'enabled': True,
                                 'video_model': 'gemini-omni-1.2-flash',
                                 'image_model': 'gemini-nano-banana-3',
                                 'imagen_model': 'imagen-3.0-generate-002',
                                 'default_resolution': '1080p',
                                 'default_aspect': '16:9',
                                 'relax_safety': False},
               'openai': {'enabled': True,
                          'image_model': 'gpt-image-2.6-sunburst',
                          'default_quality': 'high',
                          'default_aspect': '16:9'},
               'colab_cli': {'enabled': True, 'r2_bucket': ''},
               'runpod': {'enabled': True,
                          'endpoints': {'image': '', 'video': '', 'voice_lipsync': '', 'audio': ''},
                          'payload_preset': 'wan_i2v_v1'},
               'comfyui': {'enabled': True,
                           'url': 'http://127.0.0.1:8188',
                           'allow_private_network': True,
                           'workflows': {}},
               'elevenlabs': {'enabled': True, 'model_id': 'eleven_flash_v2_5', 'voices': {}},
               'custom_http': []}}
_MODES = {
    "image": {"generate", "relight"},
    "video": {"animate", "edit_turn", "previs_render", "rescue"},
    "audio": {"sfx", "video_foley", "ambience", "score", "mix"},
    "voice_lipsync": {"dialogue", "lipsync"},
    "titles": {"title_card"},
}


def _check(path):
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError("Configuration symlinks are forbidden")
    if path.exists() and not path.is_file():
        raise ValueError("Expected regular configuration file")


@contextmanager
def _directory(path):
    # Keep operations relative to the same directory even if its name is swapped.
    _check(path)
    if os.name == "posix":
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            yield fd, Path(path.name)
        finally:
            os.close(fd)
    else:
        yield None, path


def _read(path):
    try:
        with _directory(path) as (directory, name):
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            fd = os.open(name, flags, dir_fd=directory)
    except FileNotFoundError:
        return {}
    with os.fdopen(fd, encoding="utf-8") as src:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Unsafe configuration file")
        if os.name == "posix" and info.st_mode & 0o077:
            logging.warning("Tightening permissions on %s", path.name)
            os.fchmod(fd, 0o600)
        data = json.load(src)
        if not isinstance(data, dict):
            raise ValueError("Invalid configuration")
        return data


def _write(path, data):
    _check(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with _directory(path) as (directory, name):
        temp = name.with_name(f".{uuid.uuid4().hex}.tmp")
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                if os.name == "posix":
                    os.fchmod(fd, 0o600)
                json.dump(data, out, indent=2, allow_nan=False)
                out.flush()
                os.fsync(fd)
            _check(path)
            os.replace(temp, name, src_dir_fd=directory, dst_dir_fd=directory)
        except BaseException:
            os.unlink(temp, dir_fd=directory)
            raise


def _key(key):
    if not isinstance(key, str) or (key not in KNOWN_SECRET_KEYS and not _CUSTOM.fullmatch(key)):
        raise ValueError("Invalid secret key")
    return key


def read_env(path):
    result = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        key, sep, value = line.strip().removeprefix("export ").partition("=")
        key, value = key.strip(), value.strip()
        if sep and (re.fullmatch("[A-Za-z_][A-Za-z0-9_]*", key) or _CUSTOM.fullmatch(key)):
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                value = value[1:-1]
            result[key] = value
    return result


class SecretStore:
    def __init__(self, config_dir: Path, env_file: Path | None = None, studio_root: Path | None = None):
        self.path = Path(config_dir) / "secrets.json"
        self.env_file = env_file
        self.root = Path(studio_root or Path(__file__).resolve().parents[1])

    def _sources(self):
        data = _read(self.path)
        path = Path(self.env_file or os.getenv("VEIL_STUDIO_ENV_FILE") or self.root / ".env").expanduser()
        try:
            fallback = read_env(path)
        except FileNotFoundError:
            fallback = {}
        return data.get("keys", {}), data.get("updated_at", {}), os.environ, fallback

    @staticmethod
    def _lookup(key, saved, dates, env, fallback):
        _key(key)
        if saved.get(key):
            stamp = dates.get(key)
            return saved[key], "secrets_file", stamp if type(stamp) is int else None
        for source, mapping in (("env", env), ("env_file", fallback)):
            value = mapping.get(key)
            if not value and key == "GEMINI_API_KEY":
                value = mapping.get("GOOGLE_API_KEY")
            if value:
                return value, source, None
        return None, "none", None

    def get(self, key: str) -> str | None:
        return self._lookup(key, *self._sources())[0]

    def set(self, key: str, value: str) -> dict:
        if not isinstance(value, str) or not value.strip() or re.search(r'[\x00\r\n]', value):
            raise ValueError("Invalid secret value")
        return self._change(_key(key), value.strip())

    def clear(self, key: str) -> dict:
        return self._change(_key(key), None)

    def _change(self, key, value):
        with _LOCK:
            data = _read(self.path)
            saved, dates = data.setdefault("keys", {}), data.setdefault("updated_at", {})
            if value is None:
                saved.pop(key, None)
                dates.pop(key, None)
            else:
                saved[key], dates[key] = value, int(time.time())
            data["schema_version"] = 1
            _write(self.path, data)
            return self.status_map([key])[key]

    def status_map(self, extra_keys: Sequence[str] = ()) -> dict[str, dict]:
        sources = self._sources()
        result = {}
        for key in (*KNOWN_SECRET_KEYS, *sources[0], *extra_keys):
            value, source, stamp = self._lookup(key, *sources)
            result[key] = dict(configured=bool(value), source=source, updated_at=stamp)
        return result

    def _values(self):
        saved, _, env, fallback = self._sources()
        return {v for mapping in (saved, env, fallback) for k, v in mapping.items()
                if v and (k in KNOWN_SECRET_KEYS or k == "GOOGLE_API_KEY" or _CUSTOM.fullmatch(k))}

    def check_settings(self, patch):
        values = self._values()

        def visit(item):
            if isinstance(item, dict):
                for key, value in item.items():
                    visit(key)
                    visit(value)
            elif isinstance(item, list):
                for value in item:
                    visit(value)
            elif isinstance(item, str):
                decoded = unquote(item)
                if any(secret in item or secret in decoded for secret in values):
                    raise ValueError("Store credentials separately in Settings")
                for url in re.findall(r"""https?://[^\s"'<>]+""", item.strip(), re.I):
                    _check_credentials(urlsplit(url))

        visit(patch)

    def redact(self, text: str) -> str:
        # Quoted mapping entries end at the matching unescaped quote.
        text = re.sub(r"""(?ix)
            ((["'])(?:authorization|xi-api-key|x-goog-api-key|x-api-key|api-key)\2
             [ \t]*[:=][ \t]*(["']))
            (?:\\[^\r\n]|(?!\3)[^\\\r\n])*(\3|(?=[\r\n]|\Z))
            """, r"\1[REDACTED]\4", text)
        # Raw HTTP fields run through the line ending, including quoted
        # Digest parameters and punctuation that would terminate a mapping.
        text = re.sub(r"""(?ix)
            (?:(authorization[ \t]*:[ \t]*)|(?:xi-api-key|x-goog-api-key|x-api-key|api-key)[ \t]*:)
            [^\r\n]+""", r"\1[REDACTED]", text)
        text = re.sub(r"""(?ix)
            (?<![?&-])(?:\b(?:authorization|xi-api-key|x-goog-api-key|x-api-key|api-key)[ \t]*=[ \t]*
              |\b(?:bearer|basic)[ \t]+
              |\b(?-i:Key)[ \t]+(?=[a-z0-9._~+/=-]{16,}))
            [^\r\n]+""", "[REDACTED]", text)
        for value in sorted(self._values(), key=len, reverse=True):
            text = text.replace(value, "[REDACTED]")

        def redact_query(match):
            return "[REDACTED]" if _credential_name(match[1]) else match[0]

        return re.sub(r"""[?&]([^?&=\s"']+)=[^\s&"']*""", redact_query, text)


def _merge(base, patch):
    if not isinstance(patch, dict):
        raise ValueError("Expected settings object")
    for key, value in patch.items():
        if isinstance(base.get(key), dict) and isinstance(value, dict):
            _merge(base[key], value)
        else:
            base[key] = deepcopy(value)
    return base


def _shape(value, schema):
    if type(value) is not type(schema):
        raise ValueError("Invalid setting type")
    if isinstance(value, dict) and schema:
        for key, child in value.items():
            if key not in schema:
                raise ValueError("Unknown setting")
            _shape(child, schema[key])
    if isinstance(value, str) and re.search(r'[\x00-\x1f\x7f]', value):
        raise ValueError("Invalid control character")


def _credential_name(name):
    # parse_qsl has decoded one layer. Bound further work and fail closed
    # for excessively nested escapes.
    for _ in range(8):
        decoded = unquote(name)
        if decoded == name:
            break
        name = decoded
    else:
        return True
    name = name.strip().lower().replace("-", "").replace("_", "")
    return (name in {"auth", "authorization", "sig", "signature"}
            or name.endswith(("key", "token", "secret", "password", "passwd", "credential")))


def _check_credentials(parts):
    params = parse_qsl(parts.query, keep_blank_values=True)
    if parts.username is not None or any(_credential_name(name) for name, _ in params):
        raise ValueError("Credentials are not allowed in settings URLs")


def _url(url, private=True):
    check_url(url, private)
    parts = urlsplit(url)
    _check_credentials(parts)
    if parts.fragment:
        raise ValueError("Invalid service URL")


def _custom(items):
    seen = set()
    for item in items:
        if not isinstance(item, dict) or set(item) - {
            "id", "title", "enabled", "jobs", "modes", "mode", "submit_url", "health_url",
            "allow_private_network", "auth", "payload_template", "response_mapping",
        }:
            raise ValueError("Invalid custom provider")
        slug = item.get("id")
        if not isinstance(slug, str) or not re.fullmatch(_SLUG, slug) or slug in seen:
            raise ValueError("Invalid provider id")
        seen.add(slug)
        _shape(item.get("title", slug), "")
        _shape(item.get("enabled", True), True)
        private = item.get("allow_private_network", False)
        _shape(private, False)
        jobs = item.get("jobs")
        if not isinstance(jobs, list) or not jobs or any(not isinstance(j, str) or j not in _MODES for j in jobs):
            raise ValueError("Invalid provider jobs")
        modes = item.get("modes", [])
        allowed = set.union(*(_MODES[j] for j in jobs))
        if not isinstance(modes, list) or any(not isinstance(m, str) or m not in allowed for m in modes):
            raise ValueError("Invalid provider modes")
        if item.get("mode", "sync") not in ("sync", "sync_json", "async_poll"):
            raise ValueError("Invalid request mode")
        _url(item.get("submit_url"), private)
        if item.get("health_url", "") != "":
            _url(item["health_url"], private)
        auth = item.get("auth", {})
        _shape(auth, {"header": "", "prefix": "", "secret_key": ""})
        if auth.get("secret_key", f"custom:{slug}") != f"custom:{slug}":
            raise ValueError("Invalid provider secret reference")
        if not re.fullmatch("[A-Za-z0-9_-]+", auth.get("header", "Authorization")):
            raise ValueError("Invalid auth header")
        for field in ("payload_template", "response_mapping"):
            _shape(item.get(field, {}), {})


def _validate(data):
    _shape(data, _DEFAULTS)
    prefs = data["workspace"]
    if (data["schema_version"] != 1 or not 1 <= prefs["default_cycles_samples"] <= 512
            or prefs["show_colab_strip"] not in ("auto", "always", "never")):
        raise ValueError("Invalid workspace settings")
    for url in data["services"].values():
        _url(url)
    for provider in data["defaults"].values():
        if not re.fullmatch(rf"(?:(?:http|plugin):)?{_SLUG}", provider):
            raise ValueError("Invalid default provider")
    comfy = data["providers"]["comfyui"]
    _url(comfy["url"], comfy["allow_private_network"])
    _custom(data["providers"]["custom_http"])
    return data


class SettingsStore:
    def __init__(self, config_dir: Path, env_file: Path | None = None, studio_root: Path | None = None):
        self.config_dir = Path(config_dir)
        self.path = self.config_dir / "settings.json"
        self.secrets = SecretStore(config_dir, env_file, studio_root)
        self.revision = 0

    def get_all(self) -> dict:
        saved = _read(self.path)
        if saved:
            self.secrets.check_settings(saved)
        return _validate(_merge(deepcopy(_DEFAULTS), saved))

    def update(self, patch: dict) -> dict:
        with _LOCK:
            data = _validate(_merge(_merge(deepcopy(_DEFAULTS), _read(self.path)), patch))
            self.secrets.check_settings(data)
            _write(self.path, data)
            self.revision += 1
            return data

    def get_tool_path(self, name: str) -> str | None:
        tools = self.get_all()["tools"]
        if name not in tools:
            raise ValueError("Unknown tool")
        value = tools[name] or os.getenv("VEIL_STUDIO_" + name.upper())
        if value:
            return os.path.expanduser(value)
        binary = shutil.which(name.removesuffix("_dir").replace("_", "-"))
        return str(Path(binary).resolve().parent) if binary and name.endswith("_dir") else binary

    def get_service_url(self, name: str) -> str:
        key = name.removesuffix("_url") + "_url"
        if key not in _DEFAULTS["services"]:
            raise ValueError("Unknown service")
        saved = _read(self.path).get("services", {}).get(key)
        url = saved or os.getenv("VEIL_STUDIO_" + key.upper()) or _DEFAULTS["services"][key]
        _url(url)
        return url.rstrip("/")

    def get_provider_config(self, provider_id: str) -> dict:
        providers = self.get_all()["providers"]
        if provider_id.startswith("http:"):
            return next((p for p in providers["custom_http"] if p["id"] == provider_id[5:]), {})
        return providers.get(provider_id, {})

    def get_default_provider(self, job_type: str) -> str:
        return self.get_all()["defaults"][job_type]

    def public_snapshot(self, extra_secret_keys: Sequence[str] = ()) -> dict:
        return dict(ok=True, settings=self.get_all(), secrets=self.secrets.status_map(extra_secret_keys))
