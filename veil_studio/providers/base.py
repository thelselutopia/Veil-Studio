"""Shared provider contract, typed parameters and media handling. Standard library only."""
from __future__ import annotations

import base64
import binascii
import json
import math
import os
import re
import shutil
import socket
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable

from veil_studio import net_guard
from veil_studio.config import AUDIO_EXTS, CAST_REFS_DIR, IMAGE_EXTS, SCENE_EXTS, STUDIO_ROOT, VIDEO_EXTS, WORKSPACE, runtime_env
from veil_studio.security import LOOPBACK, cli_text

JOB_TYPES = ("image", "video", "voice_lipsync", "audio", "titles")
JOB_MODES = {
    "image": ("generate", "relight", "stage_render"),
    "video": ("animate", "edit_turn", "previs_render", "previs_export", "rescue"),
    "voice_lipsync": ("dialogue", "lipsync"),
    "audio": ("sfx", "video_foley", "ambience", "score", "mix"),
    "titles": ("title_card",),
}
MODE_JOB = {mode: job for job, modes in JOB_MODES.items() for mode in modes}
OUTPUT_KIND = {"image": "image", "video": "video", "audio": "audio", "titles": "video"}

MIB = 1024 * 1024
MAX_MEDIA_BYTES = 250 * MIB
MAX_JSON_MEDIA_BYTES = 350 * MIB        # the same media, base64 encoded in JSON
MAX_INPUT_BYTES = 60 * MIB
POLL_FAILURES = 5
KIND_EXTS = {"image": IMAGE_EXTS, "video": VIDEO_EXTS, "audio": AUDIO_EXTS, "scene": SCENE_EXTS}

# Controls of other providers that a shared form may still carry. They never reach a request.
FOREIGN_OPTIONS = {"gpu", "lora", "steps", "engine", "no_snapback", "keep_session", "reuse_session",
                   "voice", "custom_voice_id", "stability"}


class ProviderError(RuntimeError):
    """A failed provider call. The message is safe to show and never holds a credential."""

    def __init__(self, message: str, status: int | None = None, retriable: bool = False):
        super().__init__(message)
        self.status = status
        self.retriable = retriable


class JobCancelled(ProviderError):
    pass


# ------------------------------------------------------------------ Typed parameters

@dataclass(frozen=True)
class Field:
    """One parameter. The same definition validates requests and describes the form control."""
    key: str
    label: str
    type: str = "text"          # text, textarea, integer, number, select, boolean, file, files, color, token, json
    default: Any = None
    required: bool = False
    options: tuple = ()
    min: float | None = None
    max: float | None = None
    kind: str = "image"         # media kind for file and files
    input: bool = False         # supplied by the card itself, so left out of option_schema
    aliases: tuple[str, ...] = ()
    help: str = ""
    max_length: int = 20000

    def schema(self) -> dict:
        out = {"key": self.key, "label": self.label, "type": self.type}
        if self.default is not None:
            out["default"] = self.default
        if self.options:
            out["options"] = list(self.options)
        for name in ("min", "max"):
            if getattr(self, name) is not None:
                out[name] = getattr(self, name)
        if self.required:
            out["required"] = True
        if self.type in ("file", "files"):
            out["kind"] = self.kind
        if self.help:
            out["help"] = self.help
        return out

    def _file(self, value, files):
        if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{16}", value):
            raise ValueError(f"Select a valid {self.kind} for {self.label}")
        if files is not None:
            path = files.resolve_id(value)
            if path is None or Path(path).suffix.lower() not in KIND_EXTS[self.kind]:
                raise ValueError(f"Select a valid {self.kind} for {self.label}")
        return value

    def clean(self, value, files, cli=False):
        if self.type == "file":
            return self._file(value, files)
        if self.type == "files":
            if not isinstance(value, list) or len(value) > (self.max or 4):
                raise ValueError(f"{self.label} must be a list of up to {int(self.max or 4)} files")
            return [self._file(v, files) for v in value]
        if self.type == "boolean":
            if type(value) is not bool:
                raise ValueError(f"{self.label} must be true or false")
            return value
        if self.type in ("integer", "number"):
            if type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError(f"{self.label} must be a number")
            if self.type == "integer":
                if value != int(value):
                    raise ValueError(f"{self.label} must be a whole number")
                value = int(value)
            if (self.min is not None and value < self.min) or (self.max is not None and value > self.max):
                raise ValueError(f"{self.label} must be from {self.min:g} to {self.max:g}")
            return value
        if self.type == "select":
            if type(value) not in (str, int) or value not in self.options:
                raise ValueError(f"{self.label} must be one of: {', '.join(map(str, self.options))}")
            return value
        if self.type == "json":
            if isinstance(value, str) and len(value) <= 256 * 1024:
                try:
                    value = json.loads(value)
                except (ValueError, RecursionError):
                    raise ValueError(f"{self.label} is not valid JSON") from None
            if not isinstance(value, dict):
                raise ValueError(f"{self.label} must be a JSON object")
            return value
        if not isinstance(value, str) or "\0" in value or len(value) > self.max_length:
            raise ValueError(f"Enter valid text for {self.label}")
        if self.type == "color" and not re.fullmatch(r"#[0-9A-Fa-f]{6}", value):
            raise ValueError(f"{self.label} must be a 6-digit hex color such as #efbc6f")
        if self.type == "token" and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:=/-]{0,255}", value):
            raise ValueError(f"{self.label} contains unsupported characters")
        try:
            return cli_text(value) if cli else value.strip()
        except ValueError:      # includes unpaired surrogates
            raise ValueError(f"Enter valid text for {self.label}") from None


def clean_params(fields: list[Field], params: dict, files, *, cli=False, ignore=()) -> dict:
    if not isinstance(params, dict):
        raise ValueError("Expected a parameters object")
    given = {k: v for k, v in params.items() if v is not None and v != ""}
    clean = {}
    for item in fields:
        value = None
        for name in (item.key, *item.aliases):
            found = given.pop(name, None)
            value = found if value is None else value
        if value is None:
            value = item.default
        if value is not None:
            value = item.clean(value, files, cli)
        if item.required and value in (None, "", [], {}):
            raise ValueError(f"{item.label} is required")
        if value not in (None, ""):
            clean[item.key] = value
    unknown = given.keys() - set(ignore)
    if unknown:
        raise ValueError("Unexpected field: " + ", ".join(sorted(str(k)[:40] for k in unknown)))
    return clean


def defaults(fields: list[Field], **values) -> list[Field]:
    """The same fields with live defaults filled in from settings."""
    return [replace(f, default=values[f.key]) if values.get(f.key) is not None else f for f in fields]


PROMPT = Field("prompt", "Prompt", "textarea", required=True, input=True)
SEED = Field("seed", "Seed", "integer", min=0, max=2**32 - 1)
SAVE_AS = Field("save_as", "Save as", "select", "output", options=("output", "cast_ref", "backdrop"), input=True)
FILENAME = Field("filename", "Name", input=True, max_length=64)


def check_destination(params: dict) -> dict:
    name = params.get("filename")
    if name is not None and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", name):
        raise ValueError("Invalid name. Use 1-64 letters, digits, underscores or hyphens.")
    if params.get("save_as", "output") != "output" and not name:
        raise ValueError("Name is required for cast references and backdrops")
    return params


# ------------------------------------------------------------------ Provider contract

@dataclass(frozen=True)
class ProviderInfo:
    id: str
    title: str
    jobs: tuple[str, ...]
    modes: dict[str, tuple[str, ...]]
    pricing_tier: str           # free_local, byo_gpu or byo_api
    lane: str
    secret_keys: tuple[str, ...] = ()
    config_schema: list[dict] = field(default_factory=list)
    option_schema: dict[str, list[dict]] = field(default_factory=dict)


class BaseProvider:
    info: ProviderInfo
    mode_aliases: dict[str, str] = {}
    cli = False                 # text values become command arguments

    def __init__(self, settings=None, studio_root: Path | None = None):
        self.bind(settings, studio_root)

    def bind(self, settings, studio_root: Path | None = None) -> "BaseProvider":
        self.settings = settings
        self.studio_root = Path(studio_root or STUDIO_ROOT)
        return self

    # -- description

    def canonical_mode(self, mode: str | None) -> str | None:
        return self.mode_aliases.get(mode, mode)

    def supports(self, job_type: str, mode: str | None = None) -> bool:
        modes = self.info.modes.get(job_type, ())
        return job_type in self.info.jobs and (mode is None or self.canonical_mode(mode) in modes)

    def lane_for(self, job_type: str, mode: str | None = None) -> str:
        """Queue for one job. Local renders override this so two never share the GPU."""
        return self.info.lane

    def fields(self, job_type: str, mode: str) -> list[Field]:
        return []

    def option_schema(self) -> dict[str, list[dict]]:
        """Live form controls per mode, including defaults from the current settings."""
        if self.info.option_schema:
            return self.info.option_schema
        return {mode: [f.schema() for f in self.fields(job, mode) if not f.input]
                for job, modes in self.info.modes.items() for mode in modes}

    # -- contract

    def check_ready(self, settings, mode: str | None = None) -> dict:
        return readiness([])

    def test_connection(self, settings, draft: dict | None = None) -> dict:
        ready = self.check_ready(settings)
        return {"ok": ready["ready"], "detail": ready["detail"], "latency_ms": 0}

    def validate_params(self, job_type: str, mode: str, params: dict, files) -> dict:
        mode = self.require(job_type, mode)
        return clean_params(self.fields(job_type, mode), params, files, cli=self.cli, ignore=FOREIGN_OPTIONS)

    def execute(self, job_type: str, mode: str, params: dict, ctx) -> list[tuple[str, Path]]:
        raise NotImplementedError

    # -- helpers

    def require(self, job_type: str, mode: str) -> str:
        if not self.supports(job_type, mode) or mode is None:
            raise ValueError(f"{self.info.title} does not support {job_type} / {mode}")
        return self.canonical_mode(mode)

    def config(self, settings=None, draft: dict | None = None) -> dict:
        settings = settings or self.settings
        return {**(settings.get_provider_config(self.info.id) or {}), **(draft or {})}

    def output_stem(self, prefix: str) -> str:
        return f"{prefix}_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"

    def strip_metadata(self) -> bool:
        try:
            return bool(self.settings.get_all()["workspace"]["strip_output_metadata"])
        except (KeyError, TypeError, AttributeError):
            return True

    def save_media(self, data: bytes, folder: Path, stem: str, kind: str) -> Path:
        """Verify the container, then publish with the matching extension in one rename."""
        found = sniff(data)
        if not found or found[0] != kind:
            raise ProviderError(f"{self.info.title} returned something other than {kind} media")
        if found[1] == ".png" and self.strip_metadata():
            data = clean_png(data)
        fd, tmp = tempfile.mkstemp(dir=folder, prefix=".veil-", suffix=".part")
        try:
            with os.fdopen(fd, "wb") as out:
                out.write(data)
            os.chmod(tmp, 0o644)
            target = Path(folder) / (stem + found[1])
            if target.exists():
                target = target.with_name(f"{stem}_{uuid.uuid4().hex[:4]}{found[1]}")
            os.replace(tmp, target)
        finally:
            Path(tmp).unlink(missing_ok=True)
        return target

    def download(self, url: str, folder: Path, stem: str, kind: str, **options) -> Path:
        part = Path(folder) / f".veil-{uuid.uuid4().hex}.part"
        options.setdefault("max_bytes", MAX_MEDIA_BYTES)
        try:
            try:
                net_guard.safe_download_media(url, part, **options)
            except (net_guard.NetworkPolicyError, OSError) as exc:
                raise ProviderError(f"Could not download the finished {kind}: {reason(exc)}") from None
            return self.save_media(part.read_bytes(), folder, stem, kind)
        finally:
            part.unlink(missing_ok=True)

    def run_cli(self, ctx, argv: list, outputs: list[tuple[str, Path]], env: dict | None = None):
        code = ctx.run_subprocess([str(a) for a in argv], cwd=self.studio_root, extra_env=env or {})
        check_cancelled(ctx)
        if code != 0:
            raise ProviderError(f"Process exited with code {code}")
        found = [(role, path) for role, path in outputs if path.is_file() and path.stat().st_size]
        if not found:
            raise ProviderError("The tool finished without producing a file")
        return found


def readiness(missing: list[str], detail: str = "Ready") -> dict:
    return {"ready": not missing, "detail": "; ".join(missing) if missing else detail, "missing": list(missing)}


# ------------------------------------------------------------------ Local tools and services

def tool_path(settings, name: str) -> str | None:
    """Executable for one tool: Settings first, then the environment, then PATH."""
    path = runtime_env()["PATH"]
    saved = (settings.get_all().get("tools") or {}).get(name)
    if not saved and name == "blender":
        saved = os.environ.get("BLENDER_BIN")
    value = saved or settings.get_tool_path(name)
    # The Colab controller script is a different tool from the `colab` command.
    if not saved and name == "colab" and value and value == os.environ.get("VEIL_STUDIO_COLAB_CTL"):
        value = None
    return shutil.which(os.path.expanduser(value or name.replace("_", "-")), path=path)


def script_env(settings) -> dict[str, str]:
    """Live settings for Studio's own scripts. The marker says these values are already resolved."""
    env = {"VEIL_STUDIO_SETTINGS_RESOLVED": "1"}
    tools = settings.get_all().get("tools") or {}
    for name in ("acestep", "zonos3", "mirli", "voicestudio"):
        env[f"VEIL_STUDIO_{name.upper()}_URL"] = settings.get_service_url(name)
    for name in ("earshot", "ffmpeg", "colab_previs", "colab_ideogram", "colab_foley", "sign_rescue"):
        if value := tool_path(settings, name):
            env[f"VEIL_STUDIO_{name.upper()}"] = value
    if value := tool_path(settings, "blender"):
        env["BLENDER_BIN"] = value
    if tools.get("bloodshot_dir"):
        env["VEIL_STUDIO_BLOODSHOT_DIR"] = tools["bloodshot_dir"]
    # Scripts that call ffmpeg or colab by name should find the configured copy first.
    folders = [str(Path(p).parent) for key in ("ffmpeg", "colab") if tools.get(key) and (p := tool_path(settings, key))]
    if folders:
        env["PATH"] = os.pathsep.join([*dict.fromkeys(folders), runtime_env()["PATH"]])
    return env


_PROBES: dict[str, tuple[float, bool]] = {}


def service_up(url: str) -> bool:
    """Cheap loopback check. Remote services are assumed up, so readiness never uses the network."""
    parts = urllib.parse.urlsplit(url)
    if (parts.hostname or "") not in LOOPBACK:
        return True
    now = time.monotonic()
    known = _PROBES.get(url)
    if known and now - known[0] < 3:
        return known[1]
    try:
        with socket.create_connection((parts.hostname, parts.port or 80), timeout=0.25):
            up = True
    except OSError:
        up = False
    _PROBES[url] = (now, up)
    return up


# ------------------------------------------------------------------ Outbound JSON

def reason(exc: BaseException) -> str:
    text = str(getattr(exc, "reason", None) or exc) or type(exc).__name__
    return re.sub(r"https?://\S+", "[URL]", text)


OPENAI_ERROR_LIMIT = 16 * 1024


_OPENAI_ERRORS = {
    "unknown_parameter": "Unsupported parameter",
    "invalid_value": "Invalid parameter value",
    "invalid_image": "Check the input image format and size",
    "content_policy_violation": "The request was blocked by the content policy",
    "moderation_blocked": "The request was blocked by moderation",
    "billing_hard_limit_reached": "Check your OpenAI billing limit",
    "insufficient_quota": "Check your OpenAI quota",
    "rate_limit_exceeded": "Rate limit reached. Try again later",
    "model_not_found": "Check the model name and account access",
    "invalid_api_key": "Check the OpenAI key in Settings",
}
_OPENAI_PARAMS = frozenset(("input_fidelity", "image", "image[]", "model", "prompt", "n", "size",
                            "quality", "output_format", "background", "moderation", "response_format"))


def _openai_error_hint(raw: bytes) -> str:
    """Only display local diagnostics. Any remote field can contain private prompt text."""
    if len(raw) >= OPENAI_ERROR_LIMIT:
        return ""
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        return ""
    error = data.get("error") if isinstance(data, dict) else None
    if not isinstance(error, dict):
        return ""
    code, param = error.get("code"), error.get("param")
    known = isinstance(code, str) and code in _OPENAI_ERRORS
    field = isinstance(param, str) and param in _OPENAI_PARAMS
    if not known and not field:
        return ""
    message = _OPENAI_ERRORS[code] if known else "Check request parameter"
    if field:
        message += f" (param={param})"
    if known:
        message += f" (code={code})"
    return ": " + message


def http_call(url: str, *, label: str, method: str = "GET", payload: Any = None, body: bytes | None = None,
              secret_headers: dict | None = None, headers: dict | None = None, timeout: float = 30.0,
              max_bytes: int = 25 * MIB, allow_private_network: bool = False, allowed_hosts=None):
    """One guarded request. Returns (headers, bytes) and raises ProviderError for any failure."""
    headers = {"User-Agent": "VeilStudio/2.0", **(headers or {})}
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    openai = label == "OpenAI" and url.startswith("https://api.openai.com/")
    try:
        status, fields, raw = net_guard.safe_http_request(
            url, method=method, headers=headers, unredirected_headers=secret_headers or {}, body=body,
            timeout=timeout, max_bytes=max_bytes, allow_private_network=allow_private_network,
            allowed_hosts=allowed_hosts, **({"error_limit": OPENAI_ERROR_LIMIT} if openai else {}))
    except net_guard.NetworkPolicyError as exc:
        raise ProviderError(f"{label} request blocked: {reason(exc)}") from None
    except (OSError, ValueError, EOFError):
        raise ProviderError(f"Could not reach {label}", retriable=True) from None
    except Exception as exc:  # http.client protocol errors
        raise ProviderError(f"Could not reach {label} ({type(exc).__name__})", retriable=True) from None
    if not 200 <= status < 300:
        # Never expose a raw remote error body.
        background = (label == "Gemini" and status == 400
                      and b"background is not supported" in raw.lower())
        hint = ": background is not supported" if background else ""
        if openai:
            hint = _openai_error_hint(raw)
        message = f"{label} returned HTTP {status}{hint}"
        raise ProviderError(message if len(message) <= 240 else message[:239] + "…", status,
                            status in (408, 425, 429) or status >= 500)
    return {k.lower(): v for k, v in fields.items()}, raw


def http_json(url: str, **options) -> Any:
    _, raw = http_call(url, **options)
    try:
        return json.loads(raw) if raw.strip() else {}
    except (ValueError, RecursionError):
        raise ProviderError(f"{options['label']} did not return JSON") from None


def http_object(url: str, **options) -> dict:
    data = http_json(url, **options)
    if not isinstance(data, dict):
        raise ProviderError(f"{options['label']} returned an unexpected response")
    return data


def check_cancelled(ctx) -> None:
    if ctx.is_cancelled():
        raise JobCancelled("Cancelled by user")


def poll(ctx, fetch: Callable[[], Any], *, every: float, limit: float, label: str):
    """Call fetch until it returns a value. Short outages do not abandon work already paid for."""
    deadline = time.monotonic() + limit
    failures = 0
    while True:
        check_cancelled(ctx)
        try:
            result = fetch()
            failures = 0
            if result is not None:
                return result
        except ProviderError as exc:
            failures += 1
            if not exc.retriable or failures >= POLL_FAILURES:
                raise
            ctx.log(f"{label}: {exc}. Retrying")
        if time.monotonic() >= deadline:
            raise ProviderError(f"{label} did not finish within {int(limit // 60)} minutes")
        if ctx.cancel_event.wait(every):
            raise JobCancelled("Cancelled by user")


class RemoteCancel:
    """Stops a remote job at most once, from the Cancel button or when Studio gives up on it."""

    def __init__(self, ctx, stop: Callable[[], Any]):
        self.ctx, self.stop, self.done = ctx, stop, False

    def __enter__(self):
        self.ctx.register_cancel_hook(self)
        if self.ctx.is_cancelled():     # cancelled while the submit request was in flight
            self()
        return self

    def __exit__(self, kind, exc, tb):
        if kind is not None:
            self()
        self.done = True

    def finished(self):
        self.done = True

    def __call__(self):
        if self.done:
            return
        self.done = True
        try:
            self.stop()
            self.ctx.log("Asked the provider to stop the job")
        except (ProviderError, ValueError, OSError) as exc:
            self.ctx.log(f"Could not stop the remote job: {reason(exc)}")


# ------------------------------------------------------------------ Media

def sniff(data: bytes) -> tuple[str, str, str] | None:
    """(kind, extension, MIME type) from magic bytes."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image", ".png", "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image", ".jpg", "image/jpeg"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image", ".webp", "image/webp"
    if data.startswith(b"RIFF") and data[8:12] == b"WAVE":
        return "audio", ".wav", "audio/wav"
    if data[4:8] == b"ftyp":
        return ("audio", ".m4a", "audio/mp4") if data[8:11] == b"M4A" else ("video", ".mp4", "video/mp4")
    if data.startswith(b"\x1aE\xdf\xa3"):
        return "video", ".webm", "video/webm"
    if data.startswith(b"OggS"):
        return "audio", ".ogg", "audio/ogg"
    if data.startswith(b"fLaC"):
        return "audio", ".flac", "audio/flac"
    if data.startswith(b"ID3") or (len(data) > 2 and data[0] == 0xFF and data[1] & 0xE6 == 0xE2):
        return "audio", ".mp3", "audio/mpeg"
    return None


def clean_png(data: bytes) -> bytes:
    from scripts.strip_png_metadata import strip_png
    try:
        return strip_png(data)[0]
    except ValueError:
        return data


def decode_media(value: str) -> bytes:
    if value.startswith("data:"):
        value = value.partition(",")[2]
    if len(value) > MAX_JSON_MEDIA_BYTES:
        raise ProviderError("The returned media is too large")
    try:
        return base64.b64decode(re.sub(r"\s+", "", value), validate=True)
    except (binascii.Error, ValueError):
        raise ProviderError("The provider returned damaged media") from None


def read_input(ctx, file_id: str, *, image_only: bool = False) -> tuple[bytes, str, str]:
    """(bytes, MIME type, extension) for an input the registry already allows."""
    path = Path(ctx.resolve_file(file_id))
    if path.stat().st_size > MAX_INPUT_BYTES:
        raise ProviderError(f"{path.name} is too large to send ({MAX_INPUT_BYTES // MIB} MB limit)")
    data = path.read_bytes()
    found = sniff(data)
    if image_only and (not found or found[2] not in ("image/png", "image/jpeg", "image/webp")):
        raise ProviderError("Expected a PNG, JPEG or WebP image")
    if not found:
        raise ProviderError(f"{path.name} is not a supported media file")
    return data, found[2], found[1]


def image_folder(ctx, params: dict) -> tuple[Path, str | None]:
    """(folder, file stem) honoring Save as. Cast references follow the job's own project."""
    target, name = params.get("save_as", "output"), params.get("filename")
    folder = Path(ctx.output_dir)
    if target == "backdrop":
        from stage.compose_scene import BACKDROPS_DIR
        folder = BACKDROPS_DIR
    elif target == "cast_ref":
        inside = folder.is_relative_to(WORKSPACE) and CAST_REFS_DIR.is_relative_to(WORKSPACE)
        folder = folder.parent / CAST_REFS_DIR.relative_to(WORKSPACE) if inside else CAST_REFS_DIR
    else:
        return folder, None
    if folder.is_symlink():
        raise ProviderError("The destination folder cannot be a symbolic link")
    folder.mkdir(parents=True, exist_ok=True)
    return folder, name


def python() -> str:
    return sys.executable or "python3"


# ------------------------------------------------------------------ URLs named by a remote API

def origin(url: str) -> tuple:
    try:
        parts = urllib.parse.urlsplit(url)
        return parts.scheme, (parts.hostname or "").lower(), parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        raise ProviderError("The provider returned an invalid URL") from None


def remote_url(url: Any, base: str, allow_private_network: bool = False) -> str:
    """Resolve a URL from a response. A public API may not point Studio at this computer."""
    if not isinstance(url, str) or not url:
        raise ProviderError("The provider response has no usable URL")
    url = urllib.parse.urljoin(base, url)
    here, there = origin(base), origin(url)
    if there[1] in LOOPBACK and here[1] not in LOOPBACK and not allow_private_network:
        raise ProviderError("The provider returned a URL on this computer, which is not allowed")
    if there[0] != "https" and here[0] == "https" and not allow_private_network:
        raise ProviderError("The provider returned an insecure URL")
    return url


# ------------------------------------------------------------------ Templates

_MISSING = object()


def template_tokens(node: Any, pattern: re.Pattern, depth: int = 0) -> set[str]:
    if depth > 64:
        raise ValueError("The template is nested too deeply")
    if isinstance(node, str):
        match = pattern.fullmatch(node)
        return {match.group(1)} if match else set()
    children = node.values() if isinstance(node, dict) else node if isinstance(node, list) else ()
    return set().union(*(template_tokens(c, pattern, depth + 1) for c in children))


def substitute(node: Any, pattern: re.Pattern, value_of: Callable[[str], Any], depth: int = 0) -> Any:
    """Replace strings that are exactly one token, keeping the value's type. Text is never evaluated.

    An entry whose token has no value is left out. Replaced values are not scanned again, so
    a prompt that happens to contain a token stays a prompt.
    """
    if depth > 64:
        raise ValueError("The template is nested too deeply")
    if isinstance(node, str):
        match = pattern.fullmatch(node)
        if not match:
            return node
        value = value_of(match.group(1))
        return _MISSING if value is None else value
    if isinstance(node, dict):
        done = {k: substitute(v, pattern, value_of, depth + 1) for k, v in node.items()}
        return {k: v for k, v in done.items() if v is not _MISSING}
    if isinstance(node, list):
        done = [substitute(v, pattern, value_of, depth + 1) for v in node]
        return [v for v in done if v is not _MISSING]
    return node


def dotted(data: Any, path: str) -> Any:
    """Read `images.0.url` style paths. Returns None when any step is absent."""
    for part in path.split("."):
        if isinstance(data, dict):
            data = data.get(part)
        elif isinstance(data, list) and re.fullmatch(r"\d{1,6}", part) and int(part) < len(data):
            data = data[int(part)]
        else:
            return None
    return data


ASPECTS = ("16:9", "9:16", "1:1", "4:3", "3:4", "3:2", "2:3", "21:9")


def generic_fields(job_type: str, mode: str) -> list[Field]:
    """Inputs for providers that accept any model: RunPod, ComfyUI and custom HTTP."""
    image = lambda key, label, required=False, aliases=(): Field(  # noqa: E731
        key, label, "file", required=required, input=True, aliases=aliases)
    refs = Field("ref_ids", "Reference images", "files", max=4, input=True)
    video = Field("video_id", "Video", "file", kind="video", required=True, input=True,
                  aliases=("control_video_id", "ai_video_id"))
    negative = Field("negative", "Negative prompt", aliases=("negative_prompt",))
    size = [Field("width", "Width", "integer", min=64, max=4096), Field("height", "Height", "integer", min=64, max=4096)]
    tune = [Field("steps", "Steps", "integer", min=1, max=150), SEED]
    aspect = Field("aspect", "Aspect", "select", options=ASPECTS, aliases=("aspect_ratio",))
    duration = Field("duration", "Duration (s)", "number", 5, min=0.5, max=300)
    clip = [aspect, Field("resolution", "Resolution", "select", options=("360p", "480p", "720p", "1080p", "4k"))]
    text = Field("text", "Line", "textarea", input=True)
    direction = replace(PROMPT, required=False)
    if mode == "generate":
        return [PROMPT, refs, SAVE_AS, FILENAME, aspect, negative, *size, *tune]
    if mode == "relight":
        return [PROMPT, image("source_id", "Source render", True), refs, aspect, negative, *size, *tune]
    if mode == "animate":
        return [PROMPT, image("first_frame_id", "First frame"), image("last_frame_id", "Last frame"), refs,
                duration, *clip, negative, *size, *tune]
    if mode in ("edit_turn", "previs_render", "rescue"):
        plate = Field("clean_plate_id", "Clean plate", "file", kind="video", input=True)
        return [direction if mode == "rescue" else PROMPT, video, plate, image("first_frame_id", "First frame"),
                replace(duration, default=None), *clip, negative, *tune]
    if mode == "dialogue":
        return [replace(text, required=True), direction, Field("voice", "Voice"), SEED]
    if mode == "lipsync":
        return [image("image_id", "Speaker still", True), text, direction, Field("voice", "Voice"),
                Field("audio_id", "Recording", "file", kind="audio", input=True), *clip, *size, *tune]
    if mode == "title_card":
        return [Field("title", "Title", required=True, input=True), Field("subtitle", "Subtitle", input=True),
                direction, Field("accent_color", "Accent color", "color"), duration, *clip]
    if mode == "mix":
        return [Field(f"{n}_id", n.title(), "file", kind="audio", input=True)
                for n in ("dialogue", "foley", "ambience", "score")] + [replace(video, required=False)]
    if mode == "video_foley":
        return [video, direction, SEED]
    return [PROMPT, duration, SEED]     # sfx, ambience, score


def primary_image(params: dict) -> str | None:
    return (params.get("first_frame_id") or params.get("source_id") or params.get("image_id")
            or next(iter(params.get("ref_ids") or []), None))


MEDIA_TOKENS = {
    "image": primary_image, "first_frame": primary_image, "source": primary_image,
    "last_frame": lambda p: p.get("last_frame_id"), "end_image": lambda p: p.get("last_frame_id"),
    "audio": lambda p: p.get("audio_id"), "video": lambda p: p.get("video_id"),
    "clean_plate": lambda p: p.get("clean_plate_id"),
    **{f"ref_{i + 1}": lambda p, i=i: next(iter((p.get("ref_ids") or [])[i:i + 1]), None) for i in range(4)},
}
SCALAR_TOKENS = {"prompt", "negative", "negative_prompt", "seed", "steps", "width", "height", "duration", "aspect",
                 "aspect_ratio", "resolution", "text", "voice", "title", "subtitle", "accent_color", "job_type", "mode"}


def scalar_token(name: str, params: dict) -> Any:
    name = {"negative_prompt": "negative", "aspect_ratio": "aspect"}.get(name, name)
    return params.get(name)


def data_uri(ctx, file_id: str) -> str:
    data, mime, _ = read_input(ctx, file_id)
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


TOKEN = re.compile(r"\$([a-z][a-z0-9_]*)")
_MEDIA_SUFFIX = re.compile(r"([a-z0-9_]+?)_(data_uri|base64|mime)")


def check_template(template: Any) -> set[str]:
    """Reject misspelled $tokens before a job is queued."""
    names = template_tokens(template, TOKEN)
    for name in names:
        media = _MEDIA_SUFFIX.fullmatch(name)
        if not (name in SCALAR_TOKENS or name in ("ref_data_uris", "ref_base64s")
                or name.removesuffix("_str") in SCALAR_TOKENS or media and media.group(1) in MEDIA_TOKENS):
            raise ValueError(f"Unknown template placeholder ${name}")
    return names


def fill_template(template: Any, params: dict, ctx, job_type: str, mode: str) -> Any:
    """Fill `$prompt`, `$image_data_uri` and similar tokens. Files are read only when a token asks."""
    check_template(template)
    values = {**params, "job_type": job_type, "mode": mode}

    def value_of(name):
        if name in ("ref_data_uris", "ref_base64s"):
            uris = [data_uri(ctx, fid) for fid in params.get("ref_ids") or []]
            return (uris if name == "ref_data_uris" else [u.partition(",")[2] for u in uris]) or None
        media = _MEDIA_SUFFIX.fullmatch(name)
        if media and media.group(1) in MEDIA_TOKENS:
            fid = MEDIA_TOKENS[media.group(1)](params)
            if not fid:
                return None
            uri = data_uri(ctx, fid)
            return {"data_uri": uri, "base64": uri.partition(",")[2],
                    "mime": uri[5:].partition(";")[0]}[media.group(2)]
        if name.endswith("_str"):
            value = scalar_token(name.removesuffix("_str"), values)
            return None if value is None else f"{value:g}" if isinstance(value, float) else str(value)
        return scalar_token(name, values)

    return substitute(template, TOKEN, value_of)


# ------------------------------------------------------------------ Custom HTTP starters

# Each entry is a complete `custom_http` item. Keys are pasted separately into the secret store.
WEBHOOK_TEMPLATES: list[dict] = [
    {
        "id": "fal_kling", "title": "fal.ai (Kling image to video)", "jobs": ["video"], "modes": ["animate"],
        "mode": "async_poll",
        "submit_url": "https://queue.fal.run/fal-ai/kling-video/v2/master/image-to-video",
        "health_url": "", "allow_private_network": False,
        "auth": {"header": "Authorization", "prefix": "Key ", "secret_key": "custom:fal_kling"},
        "payload_template": {"prompt": "$prompt", "image_url": "$image_data_uri", "duration": "$duration_str",
                             "negative_prompt": "$negative"},
        "response_mapping": {"status_url_path": "status_url", "result_url_path": "response_url",
                             "cancel_url_path": "cancel_url", "cancel_method": "PUT", "status_path": "status",
                             "done_values": ["COMPLETED"], "fail_values": ["FAILED", "CANCELLED", "ERROR"],
                             "output_url_path": "video.url", "output_base64_path": "", "output_ext": ".mp4"},
    },
    {
        "id": "replicate_flux", "title": "Replicate (FLUX image)", "jobs": ["image"], "modes": ["generate"],
        "mode": "async_poll",
        "submit_url": "https://api.replicate.com/v1/models/black-forest-labs/flux-1.1-pro/predictions",
        "health_url": "https://api.replicate.com/v1/account", "allow_private_network": False,
        "auth": {"header": "Authorization", "prefix": "Bearer ", "secret_key": "custom:replicate_flux"},
        "payload_template": {"input": {"prompt": "$prompt", "aspect_ratio": "$aspect", "seed": "$seed"}},
        "response_mapping": {"status_url_path": "urls.get", "result_url_path": "", "cancel_url_path": "urls.cancel",
                             "status_path": "status", "done_values": ["succeeded"],
                             "fail_values": ["failed", "canceled"], "output_url_path": "output",
                             "output_base64_path": "", "output_ext": ".png"},
    },
    {
        "id": "higgsfield", "title": "Higgsfield (image to video)", "jobs": ["video"], "modes": ["animate"],
        "mode": "async_poll",
        "submit_url": "https://platform.higgsfield.ai/higgsfield-ai/dop/standard",
        "health_url": "", "allow_private_network": False,
        "auth": {"header": "Authorization", "prefix": "Key ", "secret_key": "custom:higgsfield"},
        "payload_template": {"prompt": "$prompt", "image_url": "$image_data_uri", "duration": "$duration"},
        "response_mapping": {"status_url_path": "status_url", "result_url_path": "", "cancel_url_path": "cancel_url",
                             "status_path": "status", "done_values": ["completed"],
                             "fail_values": ["failed", "nsfw", "canceled", "cancelled"],
                             "output_url_path": "video.url", "output_base64_path": "", "output_ext": ".mp4"},
    },
    {
        "id": "generic_json", "title": "Generic Sync JSON API", "jobs": ["image"], "modes": ["generate"],
        "mode": "sync", "submit_url": "https://api.example.com/v1/generate",
        "health_url": "", "allow_private_network": False,
        "auth": {"header": "Authorization", "prefix": "Bearer ", "secret_key": "custom:generic_json"},
        "payload_template": {"prompt": "$prompt", "width": "$width", "height": "$height", "seed": "$seed"},
        "response_mapping": {"output_url_path": "output.url", "output_base64_path": "output.base64",
                             "output_ext": ".png"},
    },
]
