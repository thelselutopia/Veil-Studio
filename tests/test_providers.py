"""Provider adapters against a recorded transport. Nothing here opens a socket or starts a real tool."""
import base64
import copy
import importlib.util
import io
import json
import re
import struct
import subprocess
import sys
import threading
import types
import zlib
from pathlib import Path

import pytest

import veil_studio

if importlib.util.find_spec("veil_studio.net_guard") is None:
    # This branch may be tested before the network guard is merged. Only its names are needed here.
    stub = types.ModuleType("veil_studio.net_guard")
    stub.NetworkPolicyError = type("NetworkPolicyError", (ValueError,), {})
    stub.validate_outbound_url = stub.safe_http_request = stub.safe_download_media = None
    sys.modules["veil_studio.net_guard"] = veil_studio.net_guard = stub

from scripts import engine_room, sound_dept  # noqa: E402
from veil_studio import net_guard  # noqa: E402
from veil_studio.providers import WEBHOOK_TEMPLATES, JobCancelled, ProviderError, ProviderRegistry, base  # noqa: E402
from veil_studio.providers import google_gemini, http_webhook  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
MP4 = b"\0\0\0\x18ftypmp42" + b"\0" * 64
WAV = b"RIFF\x24\0\0\0WAVEfmt " + b"\0" * 32
MP3 = b"ID3\x04" + b"\0" * 64
JPG = b"\xff\xd8\xff\xe0" + b"\0" * 32


def png(*extra):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + b"".join(chunk(*e) for e in extra) + chunk(b"IDAT", zlib.compress(b"\0\0\0\0")) + chunk(b"IEND", b""))


def b64(data):
    return base64.b64encode(data).decode()


SECRETS = {"GEMINI_API_KEY": "gem-secret-123", "OPENAI_API_KEY": "oa-secret-123", "ELEVENLABS_API_KEY": "el-secret-123",
           "RUNPOD_API_KEY": "rp-secret-123", "COMFYUI_API_KEY": "cf-secret-123", "custom:hook": "hook-secret-123"}
SETTINGS = {
    "tools": {n: "" for n in ("blender", "ffmpeg", "bloodshot_dir", "earshot", "colab", "colab_ideogram", "colab_previs",
                              "sign_rescue", "colab_foley")},
    "services": {"acestep": "http://127.0.0.1:8001", "zonos3": "http://127.0.0.1:8002", "comfyui": "http://127.0.0.1:8188",
                 "mirli": "http://127.0.0.1:17494", "voicestudio": "http://127.0.0.1:7860"},
    "defaults": {"image": "auto", "video": "auto", "voice_lipsync": "auto", "audio": "local_free", "titles": "local_free"},
    "workspace": {"default_cycles_samples": 32, "strip_output_metadata": True},
    "providers": {
        "local_free": {"enabled": True},
        "google_gemini": {"enabled": True, "video_model": "gemini-omni-1.2-flash", "image_model": "gemini-2.5-flash-image",
                          "imagen_model": "imagen-3.0-generate-002", "default_resolution": "1080p",
                          "default_aspect": "16:9", "relax_safety": False},
        "openai": {"enabled": True, "image_model": "gpt-image-2.6-sunburst", "default_quality": "high",
                   "default_aspect": "16:9"},
        "colab_cli": {"enabled": True, "r2_bucket": ""},
        "runpod": {"enabled": True, "endpoints": {"image": "", "video": "ep1", "voice_lipsync": "", "audio": ""},
                   "payload_preset": "wan_i2v_v1"},
        "comfyui": {"enabled": True, "url": "http://127.0.0.1:8188", "allow_private_network": True, "workflows": {}},
        "elevenlabs": {"enabled": True, "model_id": "eleven_flash_v2_5", "voices": {}},
        "custom_http": [],
    },
}


class Settings:
    """The pinned SettingsStore interface, held in memory."""

    def __init__(self, config_dir):
        self.data = copy.deepcopy(SETTINGS)
        self.config_dir = config_dir
        self.keys = dict(SECRETS)
        self.tools = {}
        self.secrets = types.SimpleNamespace(get=lambda key: self.keys.get(key), redact=self.redact)

    def redact(self, text):
        for value in self.keys.values():
            text = text.replace(value, "[REDACTED]")
        return text

    def get_all(self):
        return copy.deepcopy(self.data)

    def get_tool_path(self, name):
        return self.data["tools"].get(name) or self.tools.get(name)

    def get_service_url(self, name):
        return self.data["services"][name]

    def get_provider_config(self, pid):
        if pid.startswith("http:"):
            return next((c for c in self.data["providers"]["custom_http"] if c["id"] == pid[5:]), {})
        return self.data["providers"].get(pid, {})

    def get_default_provider(self, job):
        return self.data["defaults"][job]


class Files:
    def __init__(self, folder):
        self.paths = {}
        for number, (name, data) in enumerate((("still.png", png()), ("end.jpg", JPG), ("ref.png", png()),
                                               ("line.wav", WAV), ("clip.mp4", MP4), ("set.blend", b"BLENDER"))):
            path = folder / name
            path.write_bytes(data)
            self.paths[f"{number:016x}"] = path

    def resolve_id(self, fid):
        return self.paths.get(fid)


STILL, END, REF, LINE, CLIP, SCENE = (f"{n:016x}" for n in range(6))


class Clock(threading.Event):
    """A cancel event whose waits are instant. `cancel_after` presses Cancel during the nth wait."""

    waits = 0
    cancel_after = None
    on_cancel = None

    def wait(self, timeout=None):
        self.waits += 1
        if self.waits == self.cancel_after:
            self.on_cancel()
        return self.is_set()


class Ctx:
    def __init__(self, settings, files, out):
        self.job_id, self.output_dir, self.cancel_event = "job1", out, Clock()
        self.cancel_event.on_cancel = self.cancel
        self.settings, self.files = settings, files
        self.logs, self.meta, self.hooks, self.runs = [], {}, [], []
        self.returncode, self.writes = 0, MP4

    def is_cancelled(self):
        return self.cancel_event.is_set()

    def cancel(self):
        self.cancel_event.set()
        for hook in self.hooks:
            hook()

    def log(self, message):
        self.logs.append(message)

    def update_meta(self, patch):
        self.meta.update(patch)

    def register_cancel_hook(self, hook):
        self.hooks.append(hook)

    def resolve_file(self, fid):
        return self.files.paths[fid]

    def get_secret(self, key):
        return self.settings.secrets.get(key)

    def run_subprocess(self, argv, *, cwd=None, extra_env=None):
        assert all(isinstance(a, str) for a in argv)
        self.runs.append((argv, extra_env or {}))
        if self.returncode == 0:
            for item in argv:
                item = Path(item.partition("=")[2] if item.startswith("--out=") else item)
                if item.is_dir() and item.parent == self.output_dir:
                    (item / "clay_previs.mp4").write_bytes(MP4)
                elif item.parent == self.output_dir and item.suffix:
                    item.write_bytes(self.writes)
        return self.returncode


REAL_DOWNLOAD = net_guard.safe_download_media


class Net:
    """Scripted transport. Each reply is (status, body), an exception, or a function of the call."""

    def __init__(self, monkeypatch):
        self.calls, self.routes = [], []
        monkeypatch.setattr(net_guard, "safe_http_request", self.request)
        monkeypatch.setattr(net_guard, "safe_download_media", self.fetch)
        monkeypatch.setattr(net_guard, "validate_outbound_url", self.validate)

    def on(self, method, pattern, *replies):
        self.routes.append((method, pattern, list(replies)))
        return self

    def _reply(self, call):
        self.calls.append(call)
        # Secrets belong in the unredirected headers only.
        for secret in SECRETS.values():
            assert secret not in call["url"] and secret not in json.dumps(call["headers"])
            assert secret.encode() not in (call["body"] or b"")
        for method, pattern, replies in self.routes:
            if method == call["method"] and re.search(pattern, call["url"]):
                reply = replies.pop(0) if len(replies) > 1 else replies[0]
                reply = reply(call) if callable(reply) else reply
                if isinstance(reply, Exception):
                    raise reply
                return reply if isinstance(reply, tuple) else (200, reply)
        raise AssertionError(f"Unexpected request: {call['method']} {call['url']}")

    def request(self, url, *, method="GET", headers=None, unredirected_headers=None, body=None, timeout=30.0,
                max_bytes=0, allow_private_network=False, allowed_hosts=None, error_limit=None):
        status, data = self._reply(dict(url=url, method=method, headers=headers or {}, secret=unredirected_headers or {},
                                        body=body, private=allow_private_network, hosts=allowed_hosts))
        return status, {}, data if isinstance(data, bytes) else json.dumps(data).encode()

    def fetch(self, url, dest, *, headers=None, unredirected_headers=None, timeout=0, max_bytes=0,
              allow_private_network=False, allowed_hosts=None, allowed_kinds=None):
        _, data = self._reply(dict(url=url, method="DOWNLOAD", headers=headers or {}, secret=unredirected_headers or {},
                                   body=None, private=allow_private_network, hosts=allowed_hosts))
        dest.write_bytes(data)
        return dest

    def validate(self, url, *, allow_private_network=False, allowed_hosts=None):
        if "169.254." in url:
            raise net_guard.NetworkPolicyError("Disallowed network address")
        return url

    def sent(self, index=0, method="POST"):
        return json.loads([c for c in self.calls if c["method"] == method][index]["body"])


@pytest.fixture
def settings(tmp_path):
    return Settings(tmp_path / "config")


@pytest.fixture
def files(tmp_path):
    (tmp_path / "in").mkdir()
    return Files(tmp_path / "in")


@pytest.fixture
def net(monkeypatch):
    return Net(monkeypatch)


@pytest.fixture
def ctx(settings, files, tmp_path):
    (tmp_path / "out").mkdir()
    return Ctx(settings, files, tmp_path / "out")


@pytest.fixture
def registry(settings, net, monkeypatch, tmp_path):
    for name in ("VEIL_STUDIO_COLAB_CTL", "BLENDER_BIN", "VEIL_STUDIO_SETTINGS_RESOLVED"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(base, "runtime_env", lambda: {"PATH": str(tmp_path / "no-tools")})
    monkeypatch.setattr(base, "_PROBES", {})
    monkeypatch.setattr(base.socket, "create_connection", lambda *a, **k: (_ for _ in ()).throw(OSError("refused")))
    yield ProviderRegistry(settings, ROOT)
    sound_dept.use_settings(None)


@pytest.fixture
def run(registry, files, ctx):
    def go(pid, job, mode, **params):
        provider = registry.get(pid)
        clean = provider.validate_params(job, mode, params, files)
        assert provider.validate_params(job, mode, clean, files) == clean, "validation must be repeatable"
        assert json.loads(json.dumps(clean)) == clean and str(files.paths[STILL].parent) not in json.dumps(clean)
        return provider.execute(job, mode, clean, ctx)
    return go


def install_tools(settings, tmp_path, *names):
    folder = tmp_path / "tools"
    folder.mkdir(exist_ok=True)
    for name in names:
        path = folder / name
        path.write_text("#!/bin/sh\n")
        path.chmod(0o755)
        settings.data["tools"][name] = str(path)
    return folder


def flag(argv, name):
    return argv[argv.index(name) + 1]


def test_no_leftovers_after_a_job(run, net, ctx):
    net.on("POST", "text-to-speech", MP3)
    run("elevenlabs", "voice_lipsync", "dialogue", text="Hello")
    assert [p.suffix for p in ctx.output_dir.iterdir()] == [".mp3"]


# ---- Registry ----

def test_list_providers_shape(registry):
    rows = registry.list_providers()
    assert [r["id"] for r in rows] == ["local_free", "google_gemini", "openai", "colab_cli", "runpod", "comfyui", "elevenlabs"]
    for row in rows:
        assert set(row) == {"id", "title", "jobs", "modes", "pricing_tier", "lane", "enabled", "ready", "detail", "missing",
                            "secret_keys", "config_schema", "option_schema"}
        assert row["pricing_tier"] in ("free_local", "byo_gpu", "byo_api")
        assert row["lane"] in ("local_fast", "local_blender", "cloud_colab", "cloud_api")
        assert set(row["option_schema"]) == {m for modes in row["modes"].values() for m in modes}
    text = json.dumps(rows)
    assert not any(secret in text for secret in SECRETS.values())


def test_gemini_option_schema_uses_live_settings(registry, settings):
    settings.data["providers"]["google_gemini"]["default_resolution"] = "4k"
    schema = {f["key"]: f for f in registry.get("google_gemini").option_schema()["animate"]}
    assert (schema["duration"]["min"], schema["duration"]["max"]) == (3, 15)
    assert schema["resolution"]["options"] == ["360p", "720p", "1080p", "4k"] and schema["resolution"]["default"] == "4k"
    assert "prompt" not in schema


def test_auto_refuses_cloud_even_when_ready(registry, settings):
    with pytest.raises(LookupError, match="No provider is ready"):
        registry.resolve("video", mode="animate")
    with pytest.raises(LookupError, match="No provider is ready"):
        registry.resolve("video", "auto", "animate")
    del settings.keys["GEMINI_API_KEY"]
    with pytest.raises(LookupError, match="No provider is ready"):
        registry.resolve("video", mode="animate")


def test_auto_skips_disabled(registry, settings):
    settings.data["providers"]["google_gemini"]["enabled"] = False
    with pytest.raises(LookupError, match="No provider is ready"):
        registry.resolve("video", mode="animate")
    row = next(r for r in registry.list_providers() if r["id"] == "google_gemini")
    assert row["enabled"] is False and row["ready"] is False
    with pytest.raises(LookupError, match="disabled"):
        registry.resolve("video", "google_gemini", "animate")


def test_auto_prefers_local_for_audio_and_titles(registry, settings, tmp_path, monkeypatch):
    install_tools(settings, tmp_path, "earshot")
    settings.data["defaults"]["audio"] = settings.data["defaults"]["titles"] = "auto"
    monkeypatch.setattr(sound_dept, "bloodshot_status", lambda: {"ready": True, "detail": "Ready"})
    assert registry.resolve("audio", mode="sfx").info.id == "local_free"
    assert registry.resolve("titles").info.id == "local_free"
    settings.data["tools"]["earshot"] = ""
    with pytest.raises(LookupError, match="No provider is ready"):
        registry.resolve("audio", mode="sfx")


def test_default_that_lacks_the_mode_falls_back(registry, settings, tmp_path):
    install_tools(settings, tmp_path, "colab", "colab_foley")
    with pytest.raises(LookupError, match="No provider is ready"):
        registry.resolve("audio", mode="video_foley")


def test_default_provider_is_returned_even_when_not_ready(registry, settings):
    provider = registry.resolve("audio", mode="score")
    assert provider.info.id == "local_free" and not provider.check_ready(settings, "score")["ready"]


def test_resolve_errors(registry, settings):
    settings.keys.clear()
    with pytest.raises(LookupError, match="No provider is ready for video.*local only"):
        registry.resolve("video", mode="animate")
    with pytest.raises(LookupError, match="Unknown provider"):
        registry.resolve("video", "nope")
    with pytest.raises(ValueError, match="does not support"):
        registry.resolve("audio", "google_gemini")
    with pytest.raises(ValueError, match="Unknown job type"):
        registry.resolve("poetry")
    with pytest.raises(ValueError, match="No provider supports"):
        registry.resolve("video", mode="teleport")


def test_rescue_modes_pick_the_right_tool(registry, settings, tmp_path):
    install_tools(settings, tmp_path, "colab", "sign_rescue")
    assert registry.resolve("video", mode="rescue").info.id == "local_free"
    assert registry.resolve("video", mode="rescue_patch").info.id == "local_free"
    with pytest.raises(LookupError, match="No provider is ready"):
        registry.resolve("video", mode="rescue_alpha")


def test_test_provider_redacts_and_never_raises(registry, net):
    net.on("GET", "models", (400, {"error": {"message": "API key gem-secret-123 not valid"}}))
    result = registry.test_provider("google_gemini")
    assert result["ok"] is False and "gem-secret" not in result["detail"] and "400" in result["detail"]
    assert set(result) == {"ok", "provider", "detail", "latency_ms"} and type(result["latency_ms"]) is int
    with pytest.raises(LookupError):
        registry.test_provider("nope")


def test_custom_providers_refresh_without_restart(registry, settings):
    assert registry.get("http:hook") is None
    settings.data["providers"]["custom_http"] = [hook(), {"id": "Bad Id!", "jobs": ["image"]}]
    assert registry.get("http:hook").info.title == "Hook"
    assert "http:hook" in [r["id"] for r in registry.list_providers()]
    settings.data["providers"]["custom_http"] = []
    assert registry.get("http:hook") is None


def test_custom_provider_cannot_name_another_secret():
    with pytest.raises(ValueError, match="own key"):
        http_webhook.HttpWebhookProvider(hook(auth={"header": "X", "prefix": "", "secret_key": "GEMINI_API_KEY"}))


# ---- Shared validation ----

@pytest.mark.parametrize("pid,job,mode,params,message", [
    ("google_gemini", "video", "animate", {}, "Prompt is required"),
    ("google_gemini", "video", "animate", {"prompt": "x", "duration": 2}, "from 3 to 15"),
    ("google_gemini", "video", "animate", {"prompt": "x", "duration": 16}, "from 3 to 15"),
    ("google_gemini", "video", "animate", {"prompt": "x", "duration": 4.5}, "whole number"),
    ("google_gemini", "video", "animate", {"prompt": "x", "duration": True}, "must be a number"),
    ("google_gemini", "video", "animate", {"prompt": "x", "duration": float("nan")}, "must be a number"),
    ("google_gemini", "video", "animate", {"prompt": "x", "resolution": "8k"}, "Resolution must be one of"),
    ("google_gemini", "video", "animate", {"prompt": "x", "aspect": "1:1"}, "Aspect must be one of"),
    ("google_gemini", "video", "animate", {"prompt": "x", "first_frame_id": "../../etc/passwd"}, "valid image"),
    ("google_gemini", "video", "animate", {"prompt": "x", "first_frame_id": "f" * 16}, "valid image"),
    ("google_gemini", "video", "animate", {"prompt": "x", "first_frame_id": CLIP}, "valid image"),
    ("google_gemini", "video", "animate", {"prompt": "x", "last_frame_id": END}, "first frame"),
    ("google_gemini", "video", "animate",
     {"prompt": "x", "first_frame_id": STILL, "last_frame_id": END, "duration": 12}, "3 to 10"),
    ("google_gemini", "video", "animate", {"prompt": "x", "ref_ids": [REF] * 5}, "up to 4"),
    ("google_gemini", "video", "animate", {"prompt": "x", "model": "../models/evil"}, "model name"),
    ("google_gemini", "video", "animate", {"prompt": "x\0"}, "valid text"),
    ("google_gemini", "video", "animate", {"prompt": "x", "bogus": 1}, "Unexpected field: bogus"),
    ("google_gemini", "video", "edit_turn", {"prompt": "x"}, "previous Gemini take"),
    ("google_gemini", "video", "edit_turn", {"prompt": "x", "previous_interaction_id": "a b"}, "unsupported"),
    ("google_gemini", "video", "edit_turn", {"prompt": "x", "previous_interaction_id": "a/../b"}, "previous Gemini take"),
    ("google_gemini", "voice_lipsync", "lipsync", {"image_id": STILL, "audio_id": LINE}, "cannot use a recording"),
    ("google_gemini", "image", "generate", {"prompt": "x", "image_engine": "imagen", "ref_ids": [REF]}, "text only"),
    ("google_gemini", "image", "generate", {"prompt": "x", "save_as": "backdrop"}, "Name is required"),
    ("google_gemini", "image", "generate", {"prompt": "x", "filename": "../up"}, "Invalid name"),
    ("google_gemini", "audio", "sfx", {}, "does not support"),
    ("runpod", "video", "animate", {"prompt": "x"}, "First frame is required"),
    ("runpod", "video", "animate", {"prompt": "x", "first_frame_id": STILL, "width": 1000}, "multiples of 16"),
    ("runpod", "video", "animate", {"prompt": "x", "payload_preset": "custom_json"}, "Input JSON is required"),
    ("runpod", "video", "animate",
     {"prompt": "x", "payload_preset": "custom_json", "payload_template": {"p": "$promt"}}, "placeholder \\$promt"),
    ("runpod", "video", "animate", {"prompt": "x", "payload_preset": "custom_json", "payload_template": "{"}, "valid JSON"),
    ("comfyui", "image", "generate", {"prompt": "x"}, "Add a ComfyUI workflow"),
    ("elevenlabs", "voice_lipsync", "dialogue", {"text": "x", "voice": "nobody"}, "valid ElevenLabs voice"),
    ("elevenlabs", "voice_lipsync", "dialogue", {"text": "x", "custom_voice_id": "../user"}, "valid ElevenLabs voice"),
    ("elevenlabs", "voice_lipsync", "dialogue", {"text": "x", "voice": "custom"}, "Custom voice ID is required"),
    ("elevenlabs", "audio", "sfx", {"prompt": "x", "duration": 60}, "from 0.5 to 22"),
    ("local_free", "titles", "title_card", {"title": "x", "accent_color": "#12345g"}, "6-digit hex"),
    ("local_free", "titles", "title_card", {"title": "x", "accent_color": "red"}, "6-digit hex"),
    ("local_free", "titles", "title_card", {"title": "a/../b"}, "file path"),
    ("local_free", "audio", "sfx", {"sound_id": "../../x"}, "valid sound"),
    ("local_free", "audio", "score", {"prompt": "--help"}, "valid text"),
    ("local_free", "audio", "mix", {}, "at least one audio track"),
    ("local_free", "video", "rescue", {"ai_video_id": CLIP, "clean_plate_id": CLIP, "roi": "1,2,3"}, "x,y,w,h"),
    ("local_free", "video", "previs_export", {"scene_id": SCENE, "start": 10, "end": 5}, "Last frame"),
    ("local_free", "image", "stage_render", {"preset": "moon"}, "Set must be one of"),
    ("local_free", "image", "stage_render", {"overrides": {"floor_main": "../x"}}, "material override"),
    ("colab_cli", "video", "animate", {"prompt": "x", "first_frame_id": STILL, "duration": 9}, "from 2 to 8"),
    ("colab_cli", "video", "animate", {"prompt": "-x", "first_frame_id": STILL}, "valid text"),
    ("colab_cli", "video", "animate", {"prompt": "x", "first_frame_id": STILL, "gpu": "T4"}, "GPU must be one of"),
    ("colab_cli", "voice_lipsync", "lipsync", {"prompt": "x", "image_id": STILL}, "either a recording"),
    ("colab_cli", "voice_lipsync", "lipsync",
     {"prompt": "x", "image_id": STILL, "text": "Hi", "voice": "nobody"}, "valid voice"),
    ("openai", "image", "generate", {}, "Prompt is required"),
    ("openai", "image", "generate", {"prompt": "x", "model": "bad model!"}, "Invalid OpenAI model name"),
    ("openai", "image", "generate", {"prompt": "x", "model": "oa-secret-123"}, "cannot contain credentials"),
    ("openai", "image", "generate", {"prompt": "x", "quality": "ultra"}, "Quality must be one of"),
    ("openai", "image", "generate", {"prompt": "x", "aspect": "5:4"}, "Aspect must be one of"),
    ("openai", "image", "relight", {"prompt": "x"}, "Source render is required"),
    ("openai", "image", "relight", {"prompt": "x", "source_id": STILL, "input_fidelity": "ultra"}, "Input fidelity must be one of"),
])
def test_invalid_params(registry, files, net, pid, job, mode, params, message):
    with pytest.raises(ValueError, match=message):
        registry.get(pid).validate_params(job, mode, params, files)
    assert not net.calls


def test_foreign_controls_are_dropped(registry, files):
    clean = registry.get("google_gemini").validate_params(
        "image", "relight", {"prompt": "x", "source_id": STILL, "gpu": "L4", "lora": "", "no_snapback": True}, files)
    assert not {"gpu", "lora", "no_snapback"} & clean.keys()


# ---- Google Gemini ----

def omni(status="completed", **extra):
    return {"id": "v1_abc-123=", "status": status, **extra}


def clip_step(**item):
    return {"steps": [{"type": "user_input", "content": [{"type": "video", "data": b64(b"not this one")}]},
                      {"type": "model_output", "content": [{"type": "text", "text": "ok"}, {"type": "video", **item}]}]}


def test_gemini_ready_and_test_connection(registry, settings, net):
    provider = registry.get("google_gemini")
    net.on("GET", r"/v1beta/models\?pageSize=1$", {"models": []})
    assert provider.check_ready(settings)["ready"]
    assert registry.test_provider("google_gemini")["ok"]
    call = net.calls[0]
    assert call["secret"] == {"x-goog-api-key": SECRETS["GEMINI_API_KEY"]}
    assert "key=" not in call["url"] and tuple(call["hosts"]) == ("generativelanguage.googleapis.com",)
    settings.keys.clear()
    assert not provider.check_ready(settings)["ready"] and not registry.test_provider("google_gemini")["ok"]


def test_gemini_omni_first_last_and_refs(run, net, ctx):
    net.on("POST", "/v1beta/interactions$", omni("in_progress"))
    net.on("GET", "/v1beta/interactions/v1_abc-123%3D$", omni("in_progress"), (503, {}), omni(**clip_step(data=b64(MP4))))
    [(role, path)] = run("google_gemini", "video", "animate", prompt="Rain falls", first_frame_id=STILL, last_frame_id=END,
                         ref_ids=[REF], duration=8, resolution="4k", aspect="9:16", relax_safety=True)
    body = net.sent()
    assert body["model"] == "gemini-omni-1.2-flash" and body["background"] is True
    assert body["response_format"] == {"type": "video", "delivery": "uri", "aspect_ratio": "9:16", "duration": "8s",
                                       "resolution": "4k"}
    assert [i["type"] for i in body["input"]] == ["image"] * 3 + ["text"]
    assert body["input"][1] == {"type": "image", "data": b64(JPG), "mime_type": "image/jpeg"}
    text = body["input"][3]["text"]
    assert "Image 1 is the first frame" in text and "Image 2 is the last frame" in text and "Image 3 is the character" in text
    assert body["safety_settings"] == [{"type": t, "threshold": "off"} for t in
                                       ("hate_speech", "dangerous_content", "harassment", "sexually_explicit")]
    assert role == "video" and path.read_bytes() == MP4 and path.suffix == ".mp4"
    assert ctx.meta["interaction_id"] == "v1_abc-123="
    saved = path.with_name(path.stem + ".meta.json").read_text()
    assert path.with_suffix(".meta.json").stat().st_mode & 0o777 == 0o600
    assert json.loads(saved)["interaction_id"] == "v1_abc-123=" and "secret" not in saved
    assert not any("cancel" in c["url"] for c in net.calls)
    assert all(c["secret"] == {"x-goog-api-key": SECRETS["GEMINI_API_KEY"]} for c in net.calls)


def test_gemini_safety_is_off_by_default(run, net):
    net.on("POST", "interactions$", omni(**clip_step(data=b64(MP4))))
    run("google_gemini", "video", "animate", prompt="x")
    assert "safety_settings" not in net.sent() and len(net.calls) == 1


# ---- OpenAI GPT Image ----

def test_openai_ready_and_test_connection(registry, settings, net):
    provider = registry.get("openai")
    net.on("GET", r"/v1/models$", {"data": []})
    assert provider.check_ready(settings)["ready"]
    assert registry.test_provider("openai")["ok"]
    call = net.calls[0]
    assert call["secret"] == {"Authorization": f"Bearer {SECRETS['OPENAI_API_KEY']}"}
    assert tuple(call["hosts"]) == ("api.openai.com",)
    net.routes.clear()
    net.on("GET", r"/v1/models$", (401, {"error": {"message": f"Invalid key {SECRETS['OPENAI_API_KEY']}"}}))
    res = registry.test_provider("openai")
    assert res["ok"] is False and "oa-secret" not in res["detail"] and "401" in res["detail"]
    settings.keys.pop("OPENAI_API_KEY", None)
    assert not provider.check_ready(settings)["ready"] and not registry.test_provider("openai")["ok"]


def test_openai_generate_text_only_and_destinations(run, net, ctx, monkeypatch, tmp_path):
    monkeypatch.setattr("stage.compose_scene.BACKDROPS_DIR", tmp_path / "backdrops")
    net.on("POST", r"/v1/images/generations$", {"data": [{"b64_json": b64(png())}]})
    [(role, path)] = run("openai", "image", "generate", prompt="Rainy alley", aspect="16:9", quality="medium")
    body = net.sent()
    assert body == {
        "model": "gpt-image-2.6-sunburst",
        "prompt": "Rainy alley",
        "n": 1,
        "size": "1536x1024",
        "quality": "medium",
        "output_format": "png",
    }
    assert "response_format" not in body
    assert role == "image" and path.suffix == ".png" and path.name.startswith("openai_generate_")
    assert ctx.meta["model"] == "gpt-image-2.6-sunburst"
    assert net.calls[0]["secret"] == {"Authorization": f"Bearer {SECRETS['OPENAI_API_KEY']}"}
    run("openai", "image", "generate", prompt="Wide skyline", aspect="21:9", save_as="backdrop", filename="night_sky")
    assert net.sent(1)["size"] == "1536x1024"


@pytest.mark.parametrize("disguised", [STILL, REF], ids=["source", "reference"])
@pytest.mark.parametrize("content", [WAV, b"plain text", MP4], ids=["wave", "text", "video"])
def test_openai_rejects_disguised_images_before_upload(run, files, net, disguised, content):
    path = files.paths[disguised].with_name("example.png")
    path.write_bytes(content)
    files.paths[disguised] = path
    with pytest.raises(ProviderError, match="PNG, JPEG or WebP"):
        run("openai", "image", "relight", prompt="Rain", source_id=STILL, ref_ids=[REF])
    assert net.calls == []


@pytest.mark.parametrize("mode", ["generate", "relight"])
def test_openai_effective_sizes(registry, mode):
    fields = registry.get("openai").option_schema()[mode]
    hint = next(field["help"] for field in fields if field["key"] == "aspect")
    for text in ("16:9", "4:3", "21:9", "1536×1024 (3:2)", "1024×1536 (2:3)", "1024×1024 (1:1)"):
        assert text in hint


def test_openai_generate_with_refs_uses_multipart_edits(run, net):
    net.on("POST", r"/v1/images/edits$", {"data": [{"b64_json": b64(png())}]})
    [(role, path)] = run("openai", "image", "generate", prompt="Match this lighting", ref_ids=[REF], aspect="3:4")
    call = net.calls[0]
    assert call["headers"]["Content-Type"].startswith("multipart/form-data; boundary=----VeilStudio")
    raw = call["body"]
    assert b'name="image[]"; filename="input_1.png"' in raw
    assert b'name="size"\r\n\r\n1024x1536' in raw
    assert b'name="output_format"\r\n\r\npng' in raw
    assert b'name="response_format"' not in raw
    assert role == "image" and path.suffix == ".png"


def test_openai_relight_source_and_cast_refs(run, net):
    net.on("POST", r"/v1/images/edits$", {"data": [{"b64_json": b64(png())}]})
    [(role, path)] = run("openai", "image", "relight", prompt="Wet sodium streetlamp", source_id=STILL,
                         ref_ids=[END], input_fidelity="high")
    call = net.calls[0]
    assert call["url"] == "https://api.openai.com/v1/images/edits"
    raw = call["body"]
    assert b'name="image[]"; filename="input_1.png"' in raw
    assert b'name="image[]"; filename="input_2.jpg"' in raw
    assert raw.index(b'input_1.png') < raw.index(b'input_2.jpg')
    assert b'name="size"\r\n\r\nauto' in raw
    assert b'name="input_fidelity"' not in raw
    assert b"Image 1 is a 3D render." in raw and b"The other images show the cast." in raw
    assert role == "image" and path.name.startswith("openai_relight_")


@pytest.mark.parametrize("model", ["gpt-image-2.6-sunburst", "gpt-image-2", "gpt-image-3", "unknown"])
def test_openai_modern_edits_omit_fidelity(run, net, model):
    net.on("POST", r"/v1/images/edits$", {"data": [{"b64_json": b64(png())}]})
    run("openai", "image", "relight", prompt="Rain", source_id=STILL, model=model, input_fidelity="low")
    assert b'name="input_fidelity"' not in net.calls[0]["body"]


@pytest.mark.parametrize("model", ["gpt-image-1", "gpt-image-1.5"])
def test_openai_legacy_edits_preserve_fidelity(run, net, model):
    net.on("POST", r"/v1/images/edits$", {"data": [{"b64_json": b64(png())}]})
    run("openai", "image", "relight", prompt="Rain", source_id=STILL, model=model, input_fidelity="low")
    assert b'name="input_fidelity"\r\n\r\nlow' in net.calls[0]["body"]


def test_openai_fidelity_schema(registry, settings):
    settings.data["providers"]["openai"]["image_model"] = "gpt-image-1"
    fields = registry.get("openai").option_schema()["relight"]
    rule = next(f for f in fields if f["key"] == "input_fidelity")
    assert rule["configured_model"] == "gpt-image-1"
    assert rule["supported_models"] == ["gpt-image-1", "gpt-image-1.5"]


@pytest.mark.parametrize("status,retry", [(400, False), (429, True), (503, True)])
def test_openai_edit_error(run, net, status, retry):
    error = {"message": "Unsupported parameter", "param": "input_fidelity",
             "code": "unknown_parameter", "other": "private"}
    net.on("POST", r"/v1/images/edits$", (status, {"error": error}))
    with pytest.raises(ProviderError) as exc:
        run("openai", "image", "relight", prompt="Rain", source_id=STILL)
    assert str(exc.value) == (f"OpenAI returned HTTP {status}: Unsupported parameter"
                              " (param=input_fidelity) (code=unknown_parameter)")
    assert exc.value.status == status and exc.value.retriable is retry


@pytest.mark.parametrize("body", [
    b"", b"<html>bad gateway</html>", b"not JSON", b'{"error":', b'{"error": []}',
    {"error": {"message": "bad sk-synthetic-test"}},
    {"error": {"message": "bad " + SECRETS["OPENAI_API_KEY"]}},
    {"error": {"message": "Invalid", "code": "sk-synthetic-test"}},
    {"error": {"message": "token=private"}},
    {"error": {"message": "Prompt rejected: Meeting with Pat", "code": "Meeting", "param": "Pat"}},
    {"error": {"code": [], "param": {}}},
    {"error": {"message": "Bad /home/example/picture.png"}},
    {"error": {"message": r"Bad C:\Users\example"}},
    {"error": {"message": "Bad\ninjection"}},
])
def test_openai_unsafe_diagnostic_falls_back(run, net, body):
    net.on("POST", r"/v1/images/edits$", (400, body))
    with pytest.raises(ProviderError) as exc:
        run("openai", "image", "relight", prompt="Rain", source_id=STILL)
    assert str(exc.value) == "OpenAI returned HTTP 400"


@pytest.mark.parametrize("code", ["unknown_parameter", "invalid_value", "content_policy_violation",
                                  "moderation_blocked", "billing_hard_limit_reached",
                                  "rate_limit_exceeded", "model_not_found", "unrecognized_code"])
def test_openai_diagnostics_do_not_echo_prompt(net, code):
    error = {"message": "Prompt rejected: Meeting with Pat", "code": code, "param": "prompt"}
    net.on("GET", "/models$", (400, {"error": error}))
    with pytest.raises(ProviderError) as exc:
        base.http_call("https://api.openai.com/v1/models", label="OpenAI")
    text = str(exc.value)
    assert "Meeting with Pat" not in text and "HTTP 400" in text and "param=prompt" in text
    assert (code in text) == (code != "unrecognized_code")


def test_openai_error_display_limit(net):
    net.on("GET", "/models$", (400, {"error": {"message": "Invalid option " * 100}}))
    with pytest.raises(ProviderError) as exc:
        base.http_call("https://api.openai.com/v1/models", label="OpenAI")
    assert str(exc.value) == "OpenAI returned HTTP 400"


def test_openai_error_read_limit(monkeypatch):
    reads = []

    class Response(io.BytesIO):
        status = 400
        headers = {}

        def read(self, size=-1):
            reads.append(size)
            return super().read(size)

    response = Response(b'{"error":{"message":"private"}}' + b" " * 20000)
    monkeypatch.setattr(net_guard, "_open", lambda *args: response)
    with pytest.raises(ProviderError) as exc:
        base.http_call("https://api.openai.com/v1/models", label="OpenAI")
    assert str(exc.value) == "OpenAI returned HTTP 400"
    assert reads == [16384] and response.closed


def test_openai_downloads_url_when_no_b64(run, net):
    net.on("POST", r"/v1/images/generations$", {"data": [{"url": "https://oaidalleapiprodscus.blob.core.windows.net/out.png"}]})
    net.on("DOWNLOAD", r"oaidalleapiprodscus\.blob\.core\.windows\.net/out\.png", png())
    [(role, path)] = run("openai", "image", "generate", prompt="Foggy dock", aspect="1:1")
    assert net.sent()["size"] == "1024x1024"
    assert net.calls[-1]["hosts"] == ("api.openai.com", "oaidalleapiprodscus.blob.core.windows.net")
    assert not net.calls[-1]["secret"]
    assert role == "image" and path.suffix == ".png"


@pytest.mark.parametrize("host", ["example.org", "other.blob.core.windows.net"])
def test_openai_rejects_unapproved_download_before_dns(run, net, monkeypatch, host):
    net.on("POST", r"/v1/images/generations$", {"data": [{"url": f"https://{host}/output.png"}]})
    # Exercise the real download policy offline, keeping generation mocked.
    monkeypatch.setattr(net_guard, "safe_download_media", REAL_DOWNLOAD)
    monkeypatch.setattr(net_guard.socket, "getaddrinfo", lambda *a, **kw: pytest.fail("Unexpected DNS"))
    with pytest.raises(ProviderError, match="Disallowed URL"):
        run("openai", "image", "generate", prompt="Fog")
    assert [call["method"] for call in net.calls] == ["POST"]


@pytest.mark.parametrize("mode,extra", [("edit_turn", {}), ("animate", {"first_frame_id": STILL})])
def test_gemini_multi_turn(run, net, ctx, mode, extra):
    net.on("POST", "interactions$", omni(**clip_step(data=b64(MP4))))
    [(_, path)] = run("google_gemini", "video", mode, prompt="Make it night", previous_interaction_id="v1_prev", **extra)
    body = net.sent()
    assert body["previous_interaction_id"] == "v1_prev"
    assert body["input"] == [{"type": "text", "text": "Make it night"}], "earlier images are not sent again"
    assert "duration" not in body["response_format"]
    meta = json.loads(path.with_name(path.stem + ".meta.json").read_text())
    assert meta["previous_interaction_id"] == "v1_prev" and meta["interaction_id"] == "v1_abc-123="


def test_gemini_multi_turn_from_a_saved_clip(run, net, files):
    files.paths[CLIP].with_name("clip.meta.json").write_text('{"interaction_id": "v1_saved"}')
    net.on("POST", "interactions$", omni(**clip_step(data=b64(MP4))))
    run("google_gemini", "video", "edit_turn", prompt="x", video_id=CLIP)
    assert net.sent()["previous_interaction_id"] == "v1_saved"


def test_gemini_uri_download_waits_and_stays_on_google(run, net):
    uri = "https://generativelanguage.googleapis.com/v1beta/files/abc:download?alt=media"
    net.on("POST", "interactions$", omni(**clip_step(uri=uri)))
    net.on("GET", "/files/abc$", {"state": "PROCESSING"}, {"state": "ACTIVE"}).on("DOWNLOAD", "files/abc:download", MP4)
    run("google_gemini", "video", "animate", prompt="x")
    assert tuple(net.calls[-1]["hosts"]) == ("generativelanguage.googleapis.com",)


@pytest.mark.parametrize("uri", ["https://evil.example/v1beta/files/abc", "http://127.0.0.1/v1beta/files/a",
                                 "https://generativelanguage.googleapis.com.evil.example/v1beta/files/a"])
def test_gemini_rejects_foreign_video_urls(run, net, uri):
    net.on("POST", "interactions$", omni(**clip_step(uri=uri)))
    with pytest.raises(ProviderError, match="no usable video"):
        run("google_gemini", "video", "animate", prompt="x")
    assert len(net.calls) == 1


def test_gemini_cancel_stops_the_interaction(run, net, ctx):
    net.on("POST", "interactions$", omni("in_progress")).on("GET", "interactions/", omni("in_progress"))
    net.on("POST", "interactions/v1_abc-123%3D/cancel$", {})
    ctx.cancel_event.cancel_after = 3
    with pytest.raises(JobCancelled):
        run("google_gemini", "video", "animate", prompt="x")
    assert sum("cancel" in c["url"] for c in net.calls) == 1 and not list(ctx.output_dir.iterdir())


def test_gemini_falls_back_when_background_is_refused(run, net):
    net.on("POST", "interactions$", (400, {"error": {"message": "background is not supported for this model"}}),
           omni(**clip_step(data=b64(MP4))))
    run("google_gemini", "video", "animate", prompt="x")
    assert [net.sent(i)["background"] for i in (0, 1)] == [True, False]


@pytest.mark.parametrize("status", [400, 429, 500])
def test_gemini_never_repeats_a_failed_submit(run, net, status):
    net.on("POST", "interactions$", (status, {"error": {"message": "nope gem-secret-123"}}))
    with pytest.raises(ProviderError) as err:
        run("google_gemini", "video", "animate", prompt="x")
    assert len(net.calls) == 1 and str(status) in str(err.value) and "gem-secret" not in str(err.value)


def test_gemini_reports_failure_and_missing_video(run, net):
    net.on("POST", "interactions$", omni("failed", errors=[{"message": "blocked"}]), omni(steps=[]))
    with pytest.raises(ProviderError, match="failed: blocked"):
        run("google_gemini", "video", "animate", prompt="x")
    with pytest.raises(ProviderError, match="without a video"):
        run("google_gemini", "video", "animate", prompt="x")


def test_gemini_talking_clip(run, net):
    net.on("POST", "interactions$", omni(**clip_step(data=b64(MP4))))
    [(role, _)] = run("google_gemini", "voice_lipsync", "lipsync", image_id=STILL, text="Nobody saw a thing.", voice="witness")
    body = net.sent()
    assert role == "video" and body["input"][0]["type"] == "image"
    assert 'They say exactly: "Nobody saw a thing."' in body["input"][1]["text"]
    assert body["response_format"]["duration"] == "3s"


def test_gemini_relight_sends_render_and_cast(run, net):
    net.on("POST", "/models/gemini-2.5-flash-image:generateContent$", {"candidates": [{"content": {"parts": [
        {"thought": True, "inlineData": {"data": b64(JPG)}}, {"text": "done"},
        {"inlineData": {"mimeType": "image/png", "data": b64(png((b"tEXt", b"prompt\0private")))}}]}}]})
    [(role, path)] = run("google_gemini", "image", "relight", prompt="Tungsten", source_id=STILL, ref_ids=[REF, END],
                         aspect="21:9")
    body = net.sent()
    parts = body["contents"][0]["parts"]
    assert [p["inlineData"]["mimeType"] for p in parts[:3]] == ["image/png", "image/png", "image/jpeg"]
    assert "Tungsten" in parts[3]["text"]
    assert body["generationConfig"] == {"responseModalities": ["IMAGE"], "imageConfig": {"aspectRatio": "21:9"}}
    assert role == "image" and path.suffix == ".png" and b"private" not in path.read_bytes()


def test_png_metadata_can_be_kept(run, net, settings):
    settings.data["workspace"]["strip_output_metadata"] = False
    net.on("POST", "generateContent", {"candidates": [{"content": {"parts": [
        {"inlineData": {"data": b64(png((b"tEXt", b"prompt\0keep")))}}]}}]})
    assert b"keep" in run("google_gemini", "image", "generate", prompt="x")[0][1].read_bytes()


def test_gemini_imagen_and_retired_model(run, net):
    net.on("POST", "/models/imagen-3.0-generate-002:predict$", {"predictions": [{"bytesBase64Encoded": b64(png())}]},
           (404, {"error": {"message": "not found"}}))
    run("google_gemini", "image", "generate", prompt="Alley", image_engine="imagen", aspect="4:3")
    assert net.sent() == {"instances": [{"prompt": "Alley"}], "parameters": {"sampleCount": 1, "aspectRatio": "4:3"}}
    with pytest.raises(ProviderError, match="no longer offers"):
        run("google_gemini", "image", "generate", prompt="Alley", image_engine="imagen")


def test_gemini_image_refusal(run, net):
    net.on("POST", "generateContent", {"promptFeedback": {"blockReason": "SAFETY"}})
    with pytest.raises(ProviderError, match="declined"):
        run("google_gemini", "image", "generate", prompt="x")


def test_cast_reference_goes_to_the_jobs_project(run, net, ctx, monkeypatch, tmp_path):
    monkeypatch.setattr(base, "WORKSPACE", tmp_path)
    monkeypatch.setattr(base, "CAST_REFS_DIR", tmp_path / "cast_refs")
    net.on("POST", "generateContent", {"candidates": [{"content": {"parts": [{"inlineData": {"data": b64(png())}}]}}]})
    first = run("google_gemini", "image", "generate", prompt="x", save_as="cast_ref", filename="mara")[0][1]
    second = run("google_gemini", "image", "generate", prompt="x", save_as="cast_ref", filename="mara")[0][1]
    assert first == tmp_path / "cast_refs/mara.png" and second != first and second.parent == first.parent


# ---- RunPod ----

def test_runpod_ready_and_health(registry, settings, net):
    provider = registry.get("runpod")
    assert provider.check_ready(settings, "animate")["ready"]
    assert not provider.check_ready(settings, "generate")["ready"], "that job has no endpoint"
    net.on("GET", "https://api.runpod.ai/v2/ep1/health$", {"workers": {"idle": 1, "ready": 2}})
    result = registry.test_provider("runpod")
    assert result["ok"] and "2 ready, 1 idle" in result["detail"]
    assert net.calls[0]["secret"] == {"Authorization": "Bearer rp-secret-123"}
    assert not registry.test_provider("runpod", {"endpoint_id": "../x"})["ok"]


def test_runpod_wan(run, net, ctx):
    net.on("POST", "/ep1/run$", {"id": "j1", "status": "IN_QUEUE"})
    net.on("GET", "/ep1/status/j1$", {"status": "IN_PROGRESS"}, OSError("reset"),
           {"status": "COMPLETED", "output": {"video": "data:video/mp4;base64," + b64(MP4)}})
    [(role, path)] = run("runpod", "video", "animate", prompt="Rain", first_frame_id=STILL, last_frame_id=END, duration=5, seed=7)
    body = net.sent()["input"]
    assert (body["length"], body["width"], body["height"], body["seed"], body["cfg"]) == (81, 1280, 720, 7, 2.0)
    assert body["image_base64"] == b64(png()) and body["end_image_base64"] == b64(JPG) and body["lora_pairs"] == []
    assert role == "video" and path.read_bytes() == MP4 and ctx.meta == {"runpod_job_id": "j1"}
    assert not any("cancel" in c["url"] for c in net.calls)


def test_runpod_cancel_hook(run, net, ctx):
    net.on("POST", "/run$", {"id": "j1"}).on("GET", "/status/", {"status": "IN_PROGRESS"}).on("POST", "/ep1/cancel/j1$", {})
    ctx.cancel_event.cancel_after = 2
    with pytest.raises(JobCancelled):
        run("runpod", "video", "animate", prompt="x", first_frame_id=STILL)
    cancels = [c for c in net.calls if c["url"].endswith("/cancel/j1")]
    assert len(cancels) == 1 and cancels[0]["secret"] == {"Authorization": "Bearer rp-secret-123"}


def test_runpod_gives_up_without_leaving_the_job_running(run, net):
    net.on("POST", "/run$", {"id": "j1"}).on("GET", "/status/", OSError("down")).on("POST", "/cancel/j1$", {})
    with pytest.raises(ProviderError, match="Could not reach RunPod"):
        run("runpod", "video", "animate", prompt="x", first_frame_id=STILL)
    assert net.calls[-1]["url"].endswith("/cancel/j1")


def test_runpod_failed_job(run, net):
    net.on("POST", "/run$", {"id": "j1"}).on("GET", "/status/", {"status": "FAILED", "error": "CUDA out of memory"})
    with pytest.raises(ProviderError, match="CUDA"):
        run("runpod", "video", "animate", prompt="x", first_frame_id=STILL)
    assert not any("cancel" in c["url"] for c in net.calls)


def test_runpod_custom_json_and_output_url(run, net):
    net.on("POST", "/run$", {"id": "j1"})
    net.on("GET", "/status/", {"status": "COMPLETED", "output": {"result": {"video_url": "https://cdn.example/a.mp4"}}})
    net.on("DOWNLOAD", "cdn.example", MP4)
    run("runpod", "video", "animate", prompt="say $seed", seed=3, payload_preset="custom_json", first_frame_id=STILL,
        payload_template={"p": "$prompt", "n": "$seed", "end": "$last_frame_base64", "img": ["$image_base64"], "k": "a $prompt"})
    assert net.sent()["input"] == {"p": "say $seed", "n": 3, "img": [b64(png())], "k": "a $prompt"}
    assert net.calls[-1]["secret"] == {}, "the key must not reach the CDN"


@pytest.mark.parametrize("url", ["http://127.0.0.1:8188/x.mp4", "https://localhost/x.mp4", "http://cdn.example/x.mp4"])
def test_runpod_rejects_local_or_insecure_output(run, net, url):
    net.on("POST", "/run$", {"id": "j1"}).on("GET", "/status/", {"status": "COMPLETED", "output": {"video": url}})
    with pytest.raises(ProviderError, match="not allowed|insecure"):
        run("runpod", "video", "animate", prompt="x", first_frame_id=STILL)


def test_runpod_comfyui_worker(run, net, settings):
    settings.data["providers"]["runpod"]["endpoints"]["image"] = "ep2"
    settings.data["providers"]["comfyui"]["workflows"] = {"image.relight": WORKFLOW}
    net.on("POST", "/ep2/run$", {"id": "j1"})
    net.on("GET", "/status/", {"status": "COMPLETED", "output": {"images": [{"type": "base64", "data": b64(png())}]}})
    [(role, _)] = run("runpod", "image", "relight", prompt="x", source_id=STILL)
    body = net.sent()["input"]
    assert body["images"] == [{"name": "input_1.png", "image": "data:image/png;base64," + b64(png())}]
    assert body["workflow"]["2"]["inputs"]["image"] == "input_1.png" and role == "image"


# ---- ComfyUI ----

WORKFLOW = {
    "1": {"class_type": "KSampler", "inputs": {"seed": "{{seed}}", "steps": "{{steps}}", "cfg": "{{cfg}}", "model": ["4", 0]}},
    "2": {"class_type": "LoadImage", "inputs": {"image": "{{first_frame}}"}},
    "3": {"class_type": "CLIPTextEncode", "inputs": {"text": "{{prompt}}", "note": "not {{prompt}} here"}},
}


@pytest.fixture
def comfy(settings, net):
    settings.data["providers"]["comfyui"]["workflows"] = {"image": WORKFLOW, "video": WORKFLOW}
    net.on("POST", "/upload/image$", {"name": "in.png", "subfolder": "veil", "type": "input"})
    net.on("POST", "/prompt$", {"prompt_id": "p-1"})
    return net


def history(**outputs):
    return {"p-1": {"status": {"status_str": "success", "completed": True}, "outputs": outputs}}


def test_comfyui_placeholders_keep_types(run, comfy, ctx):
    comfy.on("GET", "/history/p-1$", {}, history(
        a={"images": [{"filename": "tmp.png", "subfolder": "", "type": "temp"}]},
        b={"images": [{"filename": "out 1.png", "subfolder": "x&y", "type": "output"}]}))
    comfy.on("DOWNLOAD", "/view", png())
    prompt = "{{seed}} {0} {prompt.__class__}"
    [(role, path)] = run("comfyui", "image", "relight", prompt=prompt, source_id=STILL, seed=42, cfg=3.5)
    graph = comfy.sent(1)["prompt"]
    assert graph["1"]["inputs"] == {"seed": 42, "steps": 20, "cfg": 3.5, "model": ["4", 0]}
    assert type(graph["1"]["inputs"]["seed"]) is int
    assert graph["2"]["inputs"]["image"] == "veil/in.png"
    assert graph["3"]["inputs"] == {"text": prompt, "note": "not {{prompt}} here"}
    assert comfy.calls[-1]["url"].endswith("/view?filename=out+1.png&subfolder=x%26y&type=output")
    upload = comfy.calls[0]
    assert b'name="image"; filename="veil_' in upload["body"] and png() in upload["body"]
    assert upload["private"] is True and upload["secret"]["X-API-Key"] == "cf-secret-123"
    assert role == "image" and path.exists() and WORKFLOW["1"]["inputs"]["seed"] == "{{seed}}"


def test_comfyui_exact_prompt_token_is_not_expanded_twice(run, comfy):
    comfy.on("GET", "/history/", history(a={"images": [{"filename": "o.png", "type": "output"}]})).on("DOWNLOAD", "/view", png())
    run("comfyui", "image", "relight", prompt="{{seed}}", source_id=STILL, seed=9)
    assert comfy.sent(1)["prompt"]["3"]["inputs"]["text"] == "{{seed}}"


@pytest.mark.parametrize("running,interrupts", [([[0, "p-1"]], 1), ([[0, "someone-else"]], 0)])
def test_comfyui_cancel_interrupts_only_its_own_job(run, comfy, ctx, running, interrupts):
    comfy.on("GET", "/history/", {}).on("POST", "/queue$", b"").on("GET", "/queue$", {"queue_running": running})
    comfy.on("POST", "/interrupt$", b"")
    ctx.cancel_event.cancel_after = 2
    with pytest.raises(JobCancelled):
        run("comfyui", "image", "relight", prompt="x", source_id=STILL)
    assert sum(c["url"].endswith("/interrupt") for c in comfy.calls) == interrupts


def test_comfyui_error_and_wrong_output(run, comfy):
    comfy.on("GET", "/history/", {"p-1": {"status": {"status_str": "error", "messages": [
        ["execution_error", {"node_type": "KSampler", "exception_message": "no model"}]]}}}, history(a={"text": ["hi"]}))
    with pytest.raises(ProviderError, match="KSampler: no model"):
        run("comfyui", "image", "relight", prompt="x", source_id=STILL)
    with pytest.raises(ProviderError, match="without image output"):
        run("comfyui", "image", "relight", prompt="x", source_id=STILL)


def test_comfyui_workflow_checks(registry, settings, files):
    provider = registry.get("comfyui")
    flows = settings.data["providers"]["comfyui"]["workflows"]

    def check(value, message, params=None):
        flows["image"] = value
        with pytest.raises(ValueError, match=message):
            provider.validate_params("image", "generate", {"prompt": "x", **(params or {})}, files)

    check(WORKFLOW, "needs a file for first frame")
    check({"nodes": [], "links": []}, "Export")
    check({"1": {"class_type": "X", "inputs": {"a": "{{oops}}"}}}, "placeholder oops")
    check("../secrets.json", "regular .json")
    check("missing.json", "Cannot read")
    folder = settings.config_dir / "workflows"
    folder.mkdir(parents=True)
    (folder / "real.json").write_text(json.dumps(WORKFLOW))
    (folder / "link.json").symlink_to(folder / "real.json")
    check("link.json", "regular .json")
    flows["image"] = "real.json"
    assert provider.validate_params("image", "relight", {"prompt": "x", "source_id": STILL}, files)


def test_comfyui_ready_and_stats(registry, settings, net, monkeypatch):
    provider = registry.get("comfyui")
    state = provider.check_ready(settings, "generate")
    assert not state["ready"] and len(state["missing"]) == 2
    settings.data["providers"]["comfyui"]["workflows"] = {"image": WORKFLOW}
    monkeypatch.setattr(sys.modules["veil_studio.providers.comfyui"], "service_up", lambda url: True)
    assert provider.check_ready(settings, "generate")["ready"] and not provider.check_ready(settings, "animate")["ready"]
    net.on("GET", "/system_stats$", {"system": {"comfyui_version": "0.9"}, "devices": [{"name": "GPU X", "vram_total": 16 * 1024 ** 3}]})
    assert registry.test_provider("comfyui")["detail"] == "ComfyUI 0.9, GPU X (16 GB)"
    registry.test_provider("comfyui", {"url": "https://elsewhere.example"})
    assert net.calls[0]["secret"] and not net.calls[1]["secret"], "an unsaved address must not receive the saved key"


# ---- ElevenLabs ----

def test_elevenlabs_dialogue_uses_live_voices(run, net, settings, monkeypatch):
    net.on("POST", "text-to-speech", MP3)
    monkeypatch.setenv("VEIL_VOICE_WITNESS", "envVoice")
    run("elevenlabs", "voice_lipsync", "dialogue", text="Hello", voice="witness")
    settings.data["providers"]["elevenlabs"]["voices"] = {"witness": "savedVoice"}
    [(role, path)] = run("elevenlabs", "voice_lipsync", "dialogue", text="Hello", voice="witness", stability=0.3)
    run("elevenlabs", "voice_lipsync", "dialogue", text="Hello", voice="custom", custom_voice_id="mine")
    assert [re.search(r"text-to-speech/(\w+)", c["url"])[1] for c in net.calls] == ["envVoice", "savedVoice", "mine"]
    assert net.sent(1)["model_id"] == "eleven_flash_v2_5" and net.sent(1)["voice_settings"]["stability"] == 0.3
    assert net.calls[0]["secret"] == {"xi-api-key": "el-secret-123"} and role == "audio" and path.read_bytes() == MP3


def test_elevenlabs_effects(run, net):
    net.on("POST", "/v1/sound-generation$", MP3)
    run("elevenlabs", "audio", "sfx", prompt="Door", duration=2)
    run("elevenlabs", "audio", "ambience", prompt="Rain")
    assert net.sent(0) == {"text": "Door", "duration_seconds": 2, "prompt_influence": 0.35}
    assert net.sent(1)["loop"] is True


def test_elevenlabs_rejects_an_html_reply(run, net, ctx):
    net.on("POST", "text-to-speech", b"<html>oops</html>")
    with pytest.raises(ProviderError, match="other than audio"):
        run("elevenlabs", "voice_lipsync", "dialogue", text="Hello")
    assert not list(ctx.output_dir.iterdir())


def test_elevenlabs_connection(registry, settings, net):
    net.on("GET", "/v1/user/subscription$", {"character_count": 1000, "character_limit": 11000})
    assert registry.test_provider("elevenlabs")["detail"] == "10,000 characters left"
    settings.keys.clear()
    assert not registry.get("elevenlabs").check_ready(settings)["ready"]


# ---- Custom HTTP ----

def hook(**changes):
    return {
        "id": "hook", "title": "Hook", "jobs": ["video"], "modes": ["animate"], "mode": "async_poll",
        "submit_url": "https://api.hook.example/run", "health_url": "", "allow_private_network": False,
        "auth": {"header": "Authorization", "prefix": "Key ", "secret_key": "custom:hook"},
        "payload_template": {"prompt": "$prompt", "image_url": "$image_data_uri", "duration": "$duration",
                             "text_duration": "$duration_str", "tail": "$last_frame_data_uri"},
        "response_mapping": {"status_url_path": "urls.status", "result_url_path": "urls.result",
                             "cancel_url_path": "urls.cancel", "status_path": "state", "done_values": ["DONE"],
                             "fail_values": ["BROKEN"], "output_url_path": "videos.0.url"}, **changes}


SUBMITTED = {"urls": {"status": "https://api.hook.example/s/1", "result": "/r/1", "cancel": "https://api.hook.example/c/1"}}
KEY = {"Authorization": "Key hook-secret-123"}


@pytest.fixture
def webhook(settings):
    def add(**changes):
        settings.data["providers"]["custom_http"] = [hook(**changes)]
    add()
    return add


def test_webhook_async_poll_strips_auth_for_cdn(webhook, run, net):
    net.on("POST", "/run$", SUBMITTED).on("GET", "/s/1$", {"state": "waiting"}, {"state": "done"})
    net.on("GET", "/r/1$", {"videos": [{"url": "https://cdn.example/v.mp4?sig=1"}]}).on("DOWNLOAD", "cdn.example", MP4)
    [(role, path)] = run("http:hook", "video", "animate", prompt="Go $seed", first_frame_id=STILL, duration=5)
    assert net.sent() == {"prompt": "Go $seed", "image_url": "data:image/png;base64," + b64(png()), "duration": 5,
                          "text_duration": "5"}
    assert [c["secret"] for c in net.calls] == [KEY, KEY, KEY, KEY, {}]
    assert role == "video" and path.name.startswith("hook_animate_")


def test_webhook_auth_never_follows_to_another_host(webhook, run, net):
    net.on("POST", "/run$", {"urls": {"status": "https://other.example/s", "result": "https://api.hook.example:8443/r"}})
    net.on("GET", "other.example", {"state": "DONE"})
    net.on("GET", ":8443/r", {"videos": [{"url": "https://api.hook.example/v.mp4"}]}).on("DOWNLOAD", "/v.mp4", MP4)
    run("http:hook", "video", "animate", prompt="x", first_frame_id=STILL)
    assert [c["secret"] for c in net.calls] == [KEY, {}, {}, KEY]


@pytest.mark.parametrize("where", ["status", "result", "output"])
@pytest.mark.parametrize("target", ["http://127.0.0.1:4329/api", "https://localhost/x", "http://plain.example/x"])
def test_webhook_blocks_local_and_insecure_response_urls(webhook, run, net, where, target):
    urls = {"status": "https://api.hook.example/s/1", "result": "https://api.hook.example/r/1"}
    urls.update({where: target} if where != "output" else {})
    net.on("POST", "/run$", {"urls": urls}).on("GET", "/s/1$", {"state": "DONE"})
    net.on("GET", "/r/1$", {"videos": [{"url": target}]})
    with pytest.raises(ProviderError, match="not allowed|insecure"):
        run("http:hook", "video", "animate", prompt="x", first_frame_id=STILL)
    assert not any(c["url"] == target for c in net.calls)


def test_webhook_policy_error_is_a_clean_failure(webhook, run, net):
    net.on("POST", "/run$", net_guard.NetworkPolicyError("Disallowed network address"))
    with pytest.raises(ProviderError, match="blocked: Disallowed"):
        run("http:hook", "video", "animate", prompt="x", first_frame_id=STILL)


def test_webhook_failure_and_cancel(webhook, run, net, ctx):
    net.on("POST", "/run$", SUBMITTED).on("GET", "/s/1$", {"state": "BROKEN", "error": "bad image"}, {"state": "waiting"})
    net.on("POST", "/c/1$", {})
    with pytest.raises(ProviderError, match="bad image"):
        run("http:hook", "video", "animate", prompt="x", first_frame_id=STILL)
    assert not any(c["url"].endswith("/c/1") for c in net.calls)
    ctx.cancel_event.cancel_after = ctx.cancel_event.waits + 1
    with pytest.raises(JobCancelled):
        run("http:hook", "video", "animate", prompt="x", first_frame_id=STILL)
    assert sum(c["url"].endswith("/c/1") for c in net.calls) == 1


@pytest.mark.parametrize("reply", [png(), {"out": {"b64": b64(png())}}, {"out": {"url": "data:image/png;base64," + b64(png())}}])
def test_webhook_sync(webhook, run, net, reply):
    webhook(mode="sync", jobs=["image"], modes=[], payload_template={"q": "$prompt"},
            response_mapping={"output_url_path": "out.url", "output_base64_path": "out.b64"})
    net.on("POST", "/run$", reply)
    [(role, path)] = run("http:hook", "image", "generate", prompt="x")
    assert role == "image" and path.suffix == ".png"


def test_webhook_readiness_and_tests_never_submit(webhook, registry, settings, net):
    provider = registry.get("http:hook")
    assert provider.check_ready(settings)["ready"]
    assert registry.test_provider("http:hook")["ok"] and not net.calls
    net.on("GET", "/health$", {})
    webhook(health_url="https://api.hook.example/health")
    assert registry.test_provider("http:hook")["ok"] and net.calls[-1]["secret"] == KEY
    registry.test_provider("http:hook", {"submit_url": "https://evil.example/run", "health_url": "https://evil.example/health"})
    assert net.calls[-1]["url"].startswith("https://evil.example") and net.calls[-1]["secret"] == {}
    assert not registry.test_provider("http:hook", {"submit_url": "http://169.254.169.254/"})["ok"]
    assert all(c["method"] == "GET" for c in net.calls)
    draft = registry.test_provider("http:new", hook(id="new", auth={}))
    assert draft["ok"] and draft["provider"] == "http:new"
    settings.keys.clear()
    assert not registry.get("http:hook").check_ready(settings)["ready"]


def test_webhook_starters_are_complete(registry, settings, files):
    assert [t["title"].split(" ")[0] for t in WEBHOOK_TEMPLATES] == ["fal.ai", "Replicate", "Higgsfield", "Generic"]
    settings.data["providers"]["custom_http"] = copy.deepcopy(WEBHOOK_TEMPLATES)
    for item in WEBHOOK_TEMPLATES:
        provider = registry.get("http:" + item["id"])
        assert item["submit_url"].startswith("https://") and provider.info.secret_keys == (f"custom:{item['id']}",)
        assert provider.validate_params(item["jobs"][0], item["modes"][0], {"prompt": "x", "ref_ids": [STILL]}, files)


# ---- Local tools ----

def test_local_ready_follows_settings(registry, settings, tmp_path):
    provider = registry.get("local_free")
    assert not provider.check_ready(settings, "sfx")["ready"]
    install_tools(settings, tmp_path, "earshot")
    assert provider.check_ready(settings, "sfx")["ready"] and provider.check_ready(settings)["ready"]
    assert not provider.check_ready(settings, "score")["ready"]


def test_local_connection(registry, settings, net, tmp_path):
    net.on("GET", "8001/props$", {}).on("GET", "8002/v1/models$", OSError("down"))
    install_tools(settings, tmp_path, "ffmpeg")
    assert registry.test_provider("local_free")["detail"] == "Found: ffmpeg, acestep"


def test_local_scripts_receive_live_settings(run, ctx, settings):
    settings.data["services"]["zonos3"] = "http://127.0.0.1:5555"
    ctx.writes = WAV
    run("local_free", "voice_lipsync", "dialogue", text="Hello there", voice="mara")
    argv, env = ctx.runs[0]
    assert flag(argv, "--engine") == "zonos3" and flag(argv, "--text") == "Hello there"
    assert env["VEIL_STUDIO_ZONOS3_URL"] == "http://127.0.0.1:5555" and env["VEIL_STUDIO_SETTINGS_RESOLVED"] == "1"
    assert not any(secret in json.dumps([argv, env]) for secret in SECRETS.values())


def test_local_service_url_is_guarded(run, settings, ctx):
    settings.data["services"]["acestep"] = "http://169.254.169.254"
    with pytest.raises(ProviderError, match="blocked"):
        run("local_free", "audio", "score", prompt="x")
    assert not ctx.runs


def test_local_modes_build_their_commands(run, ctx, settings, tmp_path, monkeypatch):
    install_tools(settings, tmp_path, "blender", "ffmpeg", "earshot", "sign_rescue", "colab_previs")
    run("local_free", "audio", "sfx", sound_id="door/slam", duration=1.5)
    run("local_free", "audio", "ambience", prompt="Rain")
    run("local_free", "audio", "score", prompt="Slow jazz", instrumental=False, lyrics="la la")
    [(role, _)] = run("local_free", "audio", "mix", video_id=CLIP, dialogue_id=LINE, dialogue_db=-3)
    assert role == "video" and flag(ctx.runs[-1][0], "--dialogue-db") == "-3"
    assert flag(ctx.runs[2][0], "--lyrics") == "la la" and "--instrumental" not in ctx.runs[2][0]
    run("local_free", "video", "rescue_patch", ai_video_id=CLIP, clean_plate_id=CLIP, roi="1,2,30,40")
    assert ctx.runs[-1][0][0].endswith("sign_rescue") and "--color-match" in ctx.runs[-1][0]
    run("local_free", "image", "stage_render", preset="diner", overrides={"floor_main": "native"})
    assert flag(ctx.runs[-1][0], "--override") == "floor_main=native" and flag(ctx.runs[-1][0], "--samples") == "32"
    [(role, _)] = run("local_free", "video", "previs_export", scene_id=SCENE)
    assert role == "clay" and flag(ctx.runs[-1][0], "--end") == "49"


def test_local_title_card(run, ctx, monkeypatch, tmp_path):
    from veil_studio.projects import projects
    monkeypatch.setattr(projects, "workspace_dir", lambda folder, create=False: tmp_path / "work")
    [(role, path)] = run("local_free", "titles", "title_card", title="The Long Night", accent_color="#AABBCC")
    argv = ctx.runs[0][0]
    assert role == "video" and "--title=The Long Night" in argv and "--accent-color=#aabbcc" in argv
    assert "the_long_night" in path.name


def test_local_failure_and_lanes(run, ctx, registry):
    ctx.returncode = 2
    with pytest.raises(ProviderError, match="code 2"):
        run("local_free", "audio", "score", prompt="x")
    provider = registry.get("local_free")
    assert provider.lane_for("titles", "title_card") == provider.lane_for("image", "stage_render") == "local_blender"
    assert provider.lane_for("audio", "mix") == "local_fast"


# ---- Colab ----

def test_colab_readiness_and_usage(registry, settings, tmp_path, monkeypatch):
    provider = registry.get("colab_cli")
    assert not provider.check_ready(settings)["ready"] and not registry.test_provider("colab_cli")["ok"]
    install_tools(settings, tmp_path, "colab")
    assert provider.check_ready(settings, "animate")["ready"] and not provider.check_ready(settings, "generate")["ready"]
    seen = []

    def usage(argv, **kwargs):
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0, "Current balance: 412.5\nActive assignments: 1\n", "")
    monkeypatch.setattr(subprocess, "run", usage)
    assert registry.test_provider("colab_cli")["detail"] == "412.5 compute units left, 1 GPUs active"
    assert [a[1:] for a in seen] == [["usage"]]


def test_colab_controller_is_not_the_colab_command(settings, registry, monkeypatch, tmp_path):
    folder = install_tools(settings, tmp_path, "colab")
    script = str(folder / "colab")
    settings.data["tools"]["colab"] = ""
    settings.tools["colab"] = script
    monkeypatch.setenv("VEIL_STUDIO_COLAB_CTL", script)
    assert base.tool_path(settings, "colab") is None


def test_colab_commands_match_the_existing_runners(run, ctx, settings, tmp_path, files):
    install_tools(settings, tmp_path, "colab", "colab_ideogram", "colab_previs", "sign_rescue", "colab_foley")
    settings.data["providers"]["colab_cli"]["r2_bucket"] = "bucket"
    ctx.writes = png()
    run("colab_cli", "image", "generate", prompt="Alley", aspect="21:9")
    argv, env = ctx.runs[-1]
    assert argv[1:-1] == ["t2i", "Alley", "--width", "1664", "--height", "768", "--lora", "realism-engine", "--steps", "12",
                          "--gpu", "L4", "-o"]
    assert env["VEIL_STUDIO_R2_BUCKET"] == "bucket" and env["VEIL_STUDIO_COLAB_PREVIS"].endswith("colab_previs")
    run("colab_cli", "image", "relight", prompt="Night", source_id=STILL, ref_ids=[REF], lora="", keep_session=True)
    assert ctx.runs[-1][0][1:-1] == ["edit", str(files.paths[STILL]), "Night", "--ref", str(files.paths[REF]), "--no-snapback",
                                     "--steps", "12", "--gpu", "L4", "--keep-session", "-o"]
    ctx.writes = MP4
    run("colab_cli", "video", "animate", prompt="Go", first_frame_id=STILL, last_frame_id=END, seed=5, reuse_session=True)
    assert ctx.runs[-1][0][2:-1] == ["--first-frame", str(files.paths[STILL]), "--last-frame", str(files.paths[END]),
                                     "--prompt", "Go", "--engine", "turbo8", "--duration", "4.5", "--gpu", "A100", "--seed", "5",
                                     "--reuse-session", "-o"]
    run("colab_cli", "video", "previs_render", prompt="Lit", control_video_id=CLIP, negative="blur")
    assert flag(ctx.runs[-1][0], "--negative") == "blur"
    assert [r for r, _ in run("colab_cli", "video", "rescue_alpha", ai_video_id=CLIP, clean_plate_id=CLIP)] == ["video", "matte"]
    assert [r for r, _ in run("colab_cli", "audio", "video_foley", video_id=CLIP, xl=True)] == ["video", "audio"]


def test_colab_speech_key_stays_out_of_arguments(run, ctx, settings):
    run("colab_cli", "voice_lipsync", "lipsync", prompt="Calm", image_id=STILL, text="Hello", voice="witness")
    argv, env = ctx.runs[-1]
    assert env["ELEVENLABS_API_KEY"] == SECRETS["ELEVENLABS_API_KEY"] and SECRETS["ELEVENLABS_API_KEY"] not in " ".join(argv)
    run("colab_cli", "voice_lipsync", "lipsync", prompt="Calm", image_id=STILL, audio_id=LINE)
    assert "ELEVENLABS_API_KEY" not in ctx.runs[-1][1] and "--voice" not in ctx.runs[-1][0]
    settings.keys.clear()
    with pytest.raises(ValueError, match="needs an ElevenLabs API key"):
        run("colab_cli", "voice_lipsync", "lipsync", prompt="Calm", image_id=STILL, text="Hello")


# ---- Shared helpers ----

def test_template_depth_and_paths():
    deep = node = {}
    for _ in range(80):
        node["a"] = node = {}
    with pytest.raises(ValueError, match="deeply"):
        base.check_template(deep)
    data = {"a": [{"b": 1}], "c": None}
    assert base.dotted(data, "a.0.b") == 1
    assert base.dotted(data, "a.9.b") is base.dotted(data, "c.d") is base.dotted(data, "a.__class__") is None


def test_no_dynamic_evaluation_in_adapters():
    for path in (ROOT / "veil_studio/providers").glob("*.py"):
        source = path.read_text()
        assert not re.search(r"\b(eval|exec)\(|\.format\(|urlopen|import requests", source), path.name


def test_gemini_ignores_a_linked_sidecar(tmp_path):
    (tmp_path / "real.json").write_text('{"interaction_id": "x"}')
    (tmp_path / "clip.meta.json").symlink_to(tmp_path / "real.json")
    assert google_gemini.saved_interaction(tmp_path / "clip.mp4") is None


# ---- Live settings in the scripts ----

@pytest.fixture
def scripts_env(monkeypatch, tmp_path):
    monkeypatch.setenv("VEIL_STUDIO_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("VEIL_STUDIO_SETTINGS_RESOLVED", "1")
    sound_dept.use_settings(None)
    yield monkeypatch
    sound_dept.use_settings(None)


def test_scripts_read_the_environment_live(scripts_env):
    from scripts import colab_lipsync
    for port in ("1111", "2222"):
        scripts_env.setenv("VEIL_STUDIO_ACESTEP_URL", f"http://127.0.0.1:{port}/")
        scripts_env.setenv("VEIL_STUDIO_COLAB_FOLEY", f"/opt/foley-{port}")
        scripts_env.setenv("VEIL_VOICE_NEWCOMER", f"voice{port}")
        assert sound_dept.ACESTEP_URL == engine_room.ACESTEP_URL == f"http://127.0.0.1:{port}"
        assert sound_dept.COLAB_FOLEY_BIN == engine_room.COLAB_FOLEY_BIN == f"/opt/foley-{port}"
        assert sound_dept.ELEVENLABS_VOICES["newcomer"] == colab_lipsync.VOICES["newcomer"] == f"voice{port}"
    with pytest.raises(AttributeError):
        sound_dept.NOPE


def test_scripts_follow_settings_changes(scripts_env, settings, tmp_path):
    scripts_env.setenv("VEIL_STUDIO_ZONOS3_URL", "http://127.0.0.1:1")
    scripts_env.setenv("ELEVENLABS_API_KEY", "from-environment")
    sound_dept.use_settings(settings)
    assert sound_dept.ZONOS3_URL == "http://127.0.0.1:8002"
    settings.data["services"]["zonos3"] = "http://127.0.0.1:9999"
    settings.data["providers"]["elevenlabs"]["voices"] = {"Old-Man": "oldId"}
    folder = install_tools(settings, tmp_path, "earshot", "ffmpeg", "ffprobe")
    assert engine_room.ZONOS3_URL == "http://127.0.0.1:9999"
    assert sound_dept.ELEVENLABS_VOICES["old_man"] == "oldId" and sound_dept._elevenlabs_key() == "el-secret-123"
    assert sound_dept.find_tool("earshot") == str(folder / "earshot") and sound_dept._ffprobe() == str(folder / "ffprobe")
    settings.data["tools"]["bloodshot_dir"] = str(tmp_path)
    assert "in Settings" in sound_dept.bloodshot_status()["detail"]


def test_damaged_settings_fall_back_to_the_environment(scripts_env):
    class Broken:
        def __getattr__(self, name):
            raise ValueError("damaged")
    scripts_env.setenv("VEIL_STUDIO_ACESTEP_URL", "http://127.0.0.1:3")
    sound_dept.use_settings(Broken())
    assert sound_dept.ACESTEP_URL == "http://127.0.0.1:3" and "detective" in sound_dept.ELEVENLABS_VOICES


def test_engine_room_probes_the_current_address(scripts_env, settings):
    sound_dept.use_settings(settings)
    seen = []
    scripts_env.setattr(engine_room, "_http_json", lambda url, timeout=0: (seen.append(url), (False, None))[1])
    settings.data["services"]["acestep"] = "http://127.0.0.1:4444"
    assert engine_room._probe_single_engine("acestep", ROOT)["endpoint"] == "http://127.0.0.1:4444"
    assert seen == ["http://127.0.0.1:4444/props"]


@pytest.mark.parametrize("secret", ["synthetic-secret-123456", "Q7z"])
def test_http_failure_does_not_include_partial_credentials(net, secret):
    from veil_studio.providers.base import http_call
    net.on("GET", "check$", (400, {"error": {"message": "a" * 285 + secret}}))
    with pytest.raises(ProviderError) as err:
        http_call("https://example.test/check", label="Test", secret_headers={"X-API-Key": secret})
    assert str(err.value) == "Test returned HTTP 400"


def test_provider_detail_redacted_before_limit(registry, settings, monkeypatch):
    settings.keys["custom:demo"] = "synthetic-secret-123456"

    def echo(*args):
        raise ValueError("a" * 285 + settings.keys["custom:demo"])

    monkeypatch.setattr(registry.get("google_gemini"), "test_connection", echo)
    detail = registry.test_provider("google_gemini")["detail"]
    assert detail == "a" * 285 + "[REDACTED]"


@pytest.mark.parametrize("field", ["id", "model", "previous_interaction_id"])
def test_gemini_rejects_echoed_secret(run, net, ctx, field):
    secret = SECRETS["GEMINI_API_KEY"]
    net.on("POST", "interactions$", omni(**{field: secret}, **clip_step(data=b64(MP4))))
    with pytest.raises(ProviderError, match="credentials"):
        run("google_gemini", "video", "animate", prompt="x")
    assert len(net.calls) == 1 and not ctx.meta and not list(ctx.output_dir.glob("*.meta.json"))


@pytest.mark.parametrize("field", ["model", "previous_interaction_id"])
def test_gemini_rejects_secret_before_submit(run, net, field):
    with pytest.raises(ProviderError, match="credentials"):
        run("google_gemini", "video", "animate", prompt="x", **{field: SECRETS["ELEVENLABS_API_KEY"]})
    assert not net.calls


def test_gemini_sidecar_descriptor_operations(tmp_path):
    import os
    from unittest.mock import patch

    video = tmp_path / "take.mp4"
    meta = video.with_suffix(".meta.json")
    with patch.object(os, "fchmod", wraps=os.fchmod) as permissions, \
            patch.object(os, "fsync", wraps=os.fsync) as sync, \
            patch.object(os, "chmod", side_effect=AssertionError("path chmod")):
        google_gemini.sidecar(video, {"interaction_id": "take123"})
        permissions.assert_called_once()
        fd, mode = permissions.call_args.args
        assert mode == 0o600
        sync.assert_called_once_with(fd)
    assert meta.stat().st_mode & 0o777 == 0o600
    with patch.object(os, "open", wraps=os.open) as opened, patch.object(os, "fstat", wraps=os.fstat) as checked:
        assert google_gemini.saved_interaction(video) == "take123"
        opened.assert_called_once()
        assert opened.call_args.args[1] & os.O_NOFOLLOW
        checked.assert_called_once()
    meta.unlink()
    os.mkfifo(meta)
    assert google_gemini.saved_interaction(video) is None
