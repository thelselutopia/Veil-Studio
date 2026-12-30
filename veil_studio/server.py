from __future__ import annotations

import base64
import json
import mimetypes
import os
import re
import shutil
import subprocess
import socket
import sys
import threading
import time
import urllib.parse
import uuid
from email.parser import BytesParser
from functools import partial
from io import BytesIO
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from scripts import bloodshot_card, colab_lipsync as lipsync, engine_room, sound_dept
from stage.compose_scene import (
    BACKDROPS_DIR, SLUG, battlemap_path, check_slug, list_backdrops, list_skyboxes, render_battlemap, validate_scene,
)

from . import __version__
from .config import (
    ALLOWED_MEDIA_EXTS, ALPHA_GPUS, AUDIO_EXTS, BLOODSHOT_SCRIPT, CACHE_DIR, CAST_REFS_DIR,
    COLAB_CTL, COLAB_H3, COLAB_LIPSYNC,
    COMPOSE_SCRIPT, CONFIG_DIR, ENGINES, IMAGE_EXTS,
    MAX_JSON_BYTES, MAX_UPLOAD_BYTES, OUTPUTS_DIR, PRESETS, PREVIS_DIR,
    PREVIS_GPUS, RENDERS_DIR, SCENES_DIR, SCENE_EXTS,
    SOUND_SCRIPT, STUDIO_ROOT, SWAP_SCRIPT, SWAP_SLOTS,
    UPLOADS_DIR, VIDEO_EXTS, ensure_dirs, runtime_env,
)
from . import imports
from .files import FileRegistry, file_id_for, extract_frame_png, is_within_root
from .jobs import JobManager
from .net_guard import safe_http_request
from .providers.base import JOB_TYPES
from .providers.base import WEBHOOK_TEMPLATES
from .providers.registry import ProviderRegistry
from .settings import SettingsStore
from .security import DOWNLOAD_TYPES, INLINE_TYPES, MissingTool, cli_text, integer, number, static_path, valid_request

from . import pack_builder
from .packs import PackRegistry, SLUG as PACK_SLUG
from .projects import IMPORTS_DIR, ProjectError, plain_dir, projects
from .dungeondraft import (
    ImageRejected, MAX_BATTLEMAP_BYTES, MAX_DD_PACK_BYTES, import_dungeondraft_pack, save_battlemap_image,
)

from .plugins import PluginManager
from .poses_store import PoseStore


def map_folder():
    return plain_dir(projects.path(IMPORTS_DIR), "battlemaps")


def resolve_media(registry, fid):
    target = registry.resolve_id(fid)
    if target is None and isinstance(fid, str) and re.fullmatch("[a-f0-9]{16}", fid):
        # The ordinary file scanner does not index imported floor plans.
        folder = map_folder()
        for path in folder.glob("*"):
            if (not path.is_symlink() and path.is_file() and path.suffix.lower() in IMAGE_EXTS
                    and file_id_for(path) == fid):
                registry.register(path)
                return path
    return target


def resolve_battlemap(scene, registry):
    options = scene.get("battlemap")
    if not render_battlemap(options):
        return
    path = (resolve_media(registry, options["file_id"]) if "file_id" in options
            else Path(options.get("path", "")))
    if not path:
        raise ValueError("Missing battlemap")
    home = projects.root()
    roots = [home / name for name in ("imports", "renders", "outputs", "uploads", "previs", "cast_refs")]
    for pack in registry.packs.list_packs():
        if pack["enabled"]:
            root = registry.packs.get_pack_root(pack["id"])
            if root:
                roots.extend([root / "assets", root / "materials"] if root == STUDIO_ROOT else [root])
    for root in roots:
        if path.is_relative_to(root):
            image = str(battlemap_path(path, root))
            scene["_resolved_paths"]["battlemap"] = image
            scene["_resolved_paths"]["roots"][image] = str(root)
            return
    raise ValueError("Unapproved battlemap")


LEGACY_JOBS = {
    "/api/pipeline/generate": ("image", "generate"),
    "/api/pipeline/relight": ("image", "relight"),
    "/api/pipeline/animate": ("video", "animate"),
    "/api/pipeline/speak": ("voice_lipsync", "lipsync"),
    "/api/pipeline/bloodshot": ("titles", "title_card"),
    "/api/previs/render": ("video", "previs_render"),
    "/api/rescue/patch": ("video", "rescue"),
    "/api/rescue/alpha": ("video", "rescue"),
    "/api/sound/dialogue": ("voice_lipsync", "dialogue"),
    **{f"/api/sound/{mode}": ("audio", mode) for mode in ("sfx", "score", "ambience", "mix")},
}


def tool_status(name, settings, providers):
    if name == "bloodshot":
        if not settings.get_all()["tools"]["bloodshot_dir"]:
            return bloodshot_card.status(runtime_env()["PATH"])
        ready = providers.get("local_free").check_ready(settings, "title_card")["ready"]
        hint = "Check the Bloodshot installation in Settings."
    elif name in ("acestep", "zonos3"):
        suffix = "/props" if name == "acestep" else "/v2/speakers"
        try:
            code, _, raw = safe_http_request(settings.get_service_url(name).rstrip("/") + suffix,
                                            allow_private_network=True, timeout=1, max_bytes=1024 * 1024)
            data = json.loads(raw)
            ready = code == 200 and isinstance(data, dict) and (name == "acestep" or data.get("speakers"))
        except (ValueError, OSError, RecursionError):
            ready = False
        hint = f"Start {name} and check its service URL in Settings."
    elif name == "elevenlabs":
        ready = providers.get(name).check_ready(settings)["ready"]
        hint = "Configure ELEVENLABS_API_KEY in Settings."
    else:
        binary = settings.get_tool_path(name) if name in settings.get_all()["tools"] else name
        ready = binary and shutil.which(binary, path=runtime_env()["PATH"])
        hint = f"Install {name.replace('_', '-')} and add it to PATH."
    return {"ready": bool(ready), "detail": "Ready" if ready else hint}


def require(*names, settings, providers):
    for name in names:
        status = tool_status(name, settings, providers)
        if not status["ready"]:
            raise MissingTool(status["detail"])


def preflight(kind, argv, settings, providers):
    check = partial(require, settings=settings, providers=providers)
    if kind.startswith("bloodshot_"):
        check("bloodshot")
    if kind.startswith("composer_") or kind in ("stage_render", "previs_export"):
        check("blender")
    if kind in ("composer_export", "previs_render", "previs_export"):
        check("colab_previs")
    if kind in ("pipeline_generate", "pipeline_relight"):
        check("colab_ideogram")
    if kind.startswith("pipeline_") or kind in ("rescue_alpha", "sound_foley", "previs_render"):
        check("colab")
    if kind == "pipeline_speak" and "--text" in argv:
        check("elevenlabs")
    if kind.startswith("rescue_"):
        check("sign_rescue")
    if kind.startswith("sound_"):
        if "--engine" in argv:
            check(argv[argv.index("--engine") + 1])
        else:
            check({"sound_mix": "ffmpeg", "sound_score": "acestep", "sound_sfx": "earshot",
                     "sound_foley": "colab_foley"}[kind])
        if kind in ("sound_mix", "sound_ambience"):
            check("ffmpeg", "ffprobe")


class ColabStatus:
    def __init__(self, settings):
        self.settings = settings
        self.lock = threading.Lock()
        self.expires = 0

    def get(self):
        with self.lock:
            if time.monotonic() >= self.expires:
                self.value = parse_colab_status(self.settings)
                self.expires = time.monotonic() + 15
            return self.value

    def invalidate(self):
        with self.lock:
            self.expires = 0


def parse_colab_status(settings) -> dict[str, Any]:
    env = runtime_env()
    colab_bin = settings.get_tool_path("colab")
    if not colab_bin:
        return {
            "ok": False,
            "error": "colab CLI not found in PATH",
            "balance_cu": None,
            "usage_rate": None,
            "active_count": 0,
            "sessions": [],
        }
    usage_out = ""
    sessions_out = ""
    errors: list[str] = []
    try:
        r1 = subprocess.run([colab_bin, "usage"], capture_output=True, text=True, timeout=15, env=env)
        usage_out = (r1.stdout or "") + (r1.stderr or "")
        if r1.returncode != 0:
            errors.append(f"usage rc={r1.returncode}")
    except (OSError, subprocess.SubprocessError) as exc:
        errors.append(f"usage: {exc}")

    try:
        r2 = subprocess.run([colab_bin, "sessions"], capture_output=True, text=True, timeout=15, env=env)
        sessions_out = (r2.stdout or "") + (r2.stderr or "")
        if r2.returncode != 0:
            errors.append(f"sessions rc={r2.returncode}")
    except (OSError, subprocess.SubprocessError) as exc:
        errors.append(f"sessions: {exc}")

    balance = None
    m_bal = re.search(r"Current balance:\s*([0-9]+(?:\.[0-9]+)?)", usage_out)
    if m_bal:
        balance = float(m_bal.group(1))

    rate = None
    m_rate = re.search(r"Usage rate:\s*([0-9]+(?:\.[0-9]+)?)", usage_out)
    if m_rate:
        rate = float(m_rate.group(1))

    active_count = 0
    m_act = re.search(r"Active assignments:\s*([0-9]+)", usage_out)
    if m_act:
        active_count = int(m_act.group(1))

    sessions: list[str] = []
    if "No active sessions" not in sessions_out:
        for line in sessions_out.splitlines():
            clean = line.strip()
            if clean and not clean.startswith("[colab]"):
                sessions.append(clean)

    return {
        "ok": len(errors) == 0,
        "error": "; ".join(errors) if errors else None,
        "balance_cu": balance,
        "usage_rate": rate,
        "active_count": active_count,
        "sessions": sessions,
        "raw_usage": usage_out.strip(),
        "raw_sessions": sessions_out.strip(),
        "checked_at": int(time.time()),
    }


def stop_all_colab(settings) -> dict[str, Any]:
    env = runtime_env()
    colab_bin = settings.get_tool_path("colab")
    messages: list[str] = []
    if colab_bin:
        try:
            res = subprocess.run([colab_bin, "stop", "--all"], capture_output=True, text=True, timeout=30, env=env)
            messages.append((res.stdout + res.stderr).strip())
        except (OSError, subprocess.SubprocessError) as exc:
            messages.append(f"colab stop error: {exc}")
    if COLAB_CTL and COLAB_CTL.is_file():
        try:
            res = subprocess.run(
                [sys.executable or "python3", str(COLAB_CTL), "runtimes"],
                capture_output=True, text=True, timeout=20, env=env,
            )
            if res.returncode == 0 and res.stdout.strip():
                rpc = json.loads(res.stdout)
                if isinstance(rpc, list):
                    rpc = rpc[0] if rpc else {}
                content = ((rpc.get("result") or {}).get("content") or []) if isinstance(rpc, dict) else []
                txt = content[0].get("text", "") if content else ""
                data = json.loads(txt) if txt.strip().startswith("{") else {}
                for rt in data.get("runtimes") or []:
                    rname = rt.get("name")
                    if not rname:
                        continue
                    dres = subprocess.run(
                        [sys.executable or "python3", str(COLAB_CTL), "delete_runtime", json.dumps({"name": rname})],
                        capture_output=True, text=True, timeout=20, env=env,
                    )
                    messages.append(f"deleted {rname} (rc={dres.returncode})")
        except (OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
            messages.append(f"colab-mcp stop error: {exc}")
    state_file = Path.home() / ".cache" / "colab-ideogram" / "state.json"
    try:
        if state_file.is_file():
            state_file.unlink()
    except OSError:
        pass
    status = parse_colab_status(settings)
    status["stop_output"] = "\n".join(m for m in messages if m)
    return status


def load_manifest_counts(packs) -> dict[str, int]:
    try:
        data = packs.get_manifest()
        return {
            "assets": len(data.get("assets", [])),
            "cast": sum(1 for asset in data.get("assets", [])
                        if asset.get("rigged") or asset.get("category") == "cast"),
            "materials": len(data.get("materials", [])),
            "presets": len(data.get("stage", {}).get("presets", [])),
        }
    except (OSError, ValueError):
        return {"assets": 0, "cast": 0, "materials": 0, "presets": 0}


def scene_path(name: str) -> Path:
    folder = projects.path(SCENES_DIR)
    path = folder / (check_slug(name) + ".json")
    if path.is_symlink() or not is_within_root(path, folder):
        raise ValueError("Invalid scene path")
    return path


def load_scene(name: str) -> dict:
    path = scene_path(name)
    if not path.is_file():
        raise FileNotFoundError("Unknown scene")
    if path.stat().st_size > MAX_JSON_BYTES:
        raise ValueError("Scene too large")
    scene = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(scene, dict) or scene.get("name") != name:
        raise ValueError("Scene name must match its filename")
    return scene


def checked_scene(body: dict, packs) -> dict:
    """Accept a scene document or a scene envelope with optional matching name."""
    if body.keys() in ({"scene"}, {"name", "scene"}):
        scene = body["scene"]
        if "name" in body and isinstance(scene, dict):
            if scene.setdefault("name", body["name"]) != body["name"]:
                raise ValueError("Conflicting scene names")
    else:
        scene = body
    return validate_scene(scene, packs.get_manifest())


def composer_job(action: str, body: dict, jobs: JobManager, settings: SettingsStore) -> dict:
    """Queue an immutable snapshot. A later Save cannot change a pending render."""
    samples = body.pop("samples", 24)
    cpu = body.pop("cpu", False)
    if type(samples) is not int or not 1 <= samples <= 256 or type(cpu) is not bool:
        raise ValueError("Expected integer samples (1–256) and boolean cpu")
    scene = checked_scene(load_scene(body["name"]) if body.keys() == {"name"} else body, jobs.registry.packs)
    scene["_resolved_paths"] = jobs.registry.packs.build_scene_resolved_paths(scene)
    resolve_battlemap(scene, jobs.registry)
    name = scene["name"]
    stem = f"{name}_{action}_{uuid.uuid4().hex[:12]}"
    snapshot = projects.workspace_dir(CACHE_DIR) / f"{stem}.json"
    jobs.preflight(f"composer_{action}", [])
    snapshot.write_text(json.dumps(scene), encoding="utf-8")
    blender = settings.get_tool_path("blender") or "blender"
    argv = [
        blender, "-b", "--factory-startup", "--disable-autoexec", "--python-exit-code", "1",
        "-P", str(COMPOSE_SCRIPT), "--", "--scene", str(snapshot), "--samples", str(samples),
    ]
    if cpu:
        argv.append("--cpu")
    then = None
    if action in ("blend", "export"):
        blend = projects.path(OUTPUTS_DIR) / f"{stem}.blend"
        argv.extend(["--save-blend", str(blend)])
        outputs = [("blend", blend)]
        if action == "export":
            passes = projects.path(PREVIS_DIR) / stem
            then = [
                settings.get_tool_path("colab_previs") or "colab-previs", "export-previs", str(blend), "-o", str(passes),
                "--start", "1", "--end", "49", "--width", "768", "--height", "512", "--fps", "24",
            ]
            outputs.extend([("clay", passes / "clay_previs.mp4"), ("depth", passes / "depth_previs.mp4"),
                            ("clean", passes / "clean_plate.mp4")])
    else:
        png = projects.path(RENDERS_DIR) / f"{stem}.png"
        argv.extend([f"--{action}", str(png)])
        outputs = [(action, png)]
        if action == "battlemap":
            outputs.append(("foundry", png.with_name(stem + "_foundry.json")))
    return jobs.submit(kind=f"composer_{action}", title=f"{name} · {action.title()}",
                       argv=argv, then=then, cwd=STUDIO_ROOT, expected_outputs=outputs,
                       step_inputs={1: (blend, projects.path(OUTPUTS_DIR))} if then else None,
                       meta={"name": name, "items": len(scene["items"]), "samples": samples,
                             "lights": len(scene["lights"]), "hide_actors": scene["lighting"]["hide_actors"]})


def pipeline_job(action: str, body: dict, jobs: JobManager, settings: SettingsStore) -> dict:
    """Validate Studio IDs and typed fields before constructing a Colab command."""
    def image(fid: Any, field: str) -> str:
        path = jobs.registry.resolve_id(fid)
        if path is None or path.suffix.lower() not in IMAGE_EXTS:
            raise ValueError(f"Select a valid image for {field}")
        return str(path)

    def flag(field: str, default: bool = False) -> bool:
        value = body.get(field, default)
        if type(value) is not bool:
            raise ValueError(f"{field} must be a boolean")
        return value

    prompt = body.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip() or "\0" in prompt or len(prompt.encode()) >= 131072:
        raise ValueError("Enter a valid prompt")
    prompt = cli_text(prompt)
    keep = flag("keep_session")
    common = {"prompt", "keep_session", "gpu"}
    stamp = time.strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
    ref_paths: list[str] = []
    if action == "generate":
        if body.keys() - common - {"aspect", "save_as", "filename", "ref_ids", "steps", "lora"}:
            raise ValueError("Unexpected generate field")
        aspect_sizes = {
            "16:9": (1344, 768),
            "3:2": (1248, 832),
            "1:1": (1024, 1024),
            "3:4": (896, 1152),
            "21:9": (1664, 768),
        }
        aspect = body.get("aspect", "16:9")
        if aspect not in aspect_sizes:
            raise ValueError("Invalid aspect ratio")
        save_as = body.get("save_as", "output")
        if save_as not in ("output", "cast_ref", "backdrop"):
            raise ValueError("Invalid save_as destination")
        filename = body.get("filename", "")
        if save_as in ("cast_ref", "backdrop"):
            slug = check_slug(filename, "filename")
        else:
            slug = check_slug(filename, "filename") if filename else ""
        refs = body.get("ref_ids", [])
        if not isinstance(refs, list) or len(refs) > 3:
            raise ValueError("ref_ids must be a list of up to three image IDs")
        ref_paths = [image(fid, "ref_ids") for fid in refs]
        gpu = body.get("gpu", "L4")
        lora = body.get("lora", "realism-engine")
        steps = body.get("steps", 12)
        if gpu not in ("L4", "A100") or lora not in ("", "realism-engine"):
            raise ValueError("Invalid Ideogram GPU or LoRA")
        if type(steps) is not int or not 4 <= steps <= 30:
            raise ValueError("Steps must be an integer from 4 to 30")
        w, h = aspect_sizes[aspect]
        if save_as == "cast_ref":
            folder = projects.path(CAST_REFS_DIR)
            folder.mkdir(parents=True, exist_ok=True)
            output = folder / f"{slug}.png"
            if output.exists():
                output = folder / f"{slug}_{uuid.uuid4().hex[:4]}.png"
        elif save_as == "backdrop":
            BACKDROPS_DIR.mkdir(parents=True, exist_ok=True)
            output = BACKDROPS_DIR / f"{slug}.png"
            if output.exists():
                output = BACKDROPS_DIR / f"{slug}_{uuid.uuid4().hex[:4]}.png"
        else:
            prefix = f"gen_{slug}_" if slug else "gen_"
            output = projects.path(OUTPUTS_DIR) / f"{prefix}{stamp}.png"

        if ref_paths:
            argv = [settings.get_tool_path("colab_ideogram") or "colab-ideogram", "edit", ref_paths[0], prompt]
            for extra in ref_paths[1:]:
                argv.extend(["--ref", extra])
            argv.append("--no-snapback")
        else:
            argv = [settings.get_tool_path("colab_ideogram") or "colab-ideogram", "t2i", prompt, "--width", str(w), "--height", str(h)]
        if lora:
            argv.extend(["--lora", lora])
        argv.extend(["--steps", str(steps), "--gpu", gpu])
        title = f"Generate {save_as.replace('_', ' ').title()} · Ideogram 4.6 ({gpu})"
        role = "image"
        meta = {"gpu": gpu, "aspect": aspect, "save_as": save_as, "steps": steps, "lora": lora, "ref_ids": refs}
    elif action == "relight":
        if body.keys() - common - {"source_id", "ref_ids", "no_snapback", "lora", "steps"}:
            raise ValueError("Unexpected relight field")
        source = image(body.get("source_id"), "source_id")
        refs = body.get("ref_ids", [])
        if not isinstance(refs, list) or len(refs) > 4:
            raise ValueError("ref_ids must be a list of up to four image IDs")
        gpu = body.get("gpu", "L4")
        lora = body.get("lora", "")
        steps = body.get("steps", 12)
        if gpu not in ("L4", "A100") or lora not in ("", "realism-engine"):
            raise ValueError("Invalid Ideogram GPU or LoRA")
        if type(steps) is not int or not 4 <= steps <= 30:
            raise ValueError("Steps must be an integer from 4 to 30")
        output = projects.path(OUTPUTS_DIR) / f"relight_{stamp}.png"
        argv = [settings.get_tool_path("colab_ideogram") or "colab-ideogram", "edit", source, prompt]
        for fid in refs:
            argv.extend(["--ref", image(fid, "ref_ids")])
        if flag("no_snapback", True):
            argv.append("--no-snapback")
        if lora:
            argv.extend(["--lora", lora])
        argv.extend(["--steps", str(steps), "--gpu", gpu])
        title = f"Photoreal 35mm · Ideogram 4.6 ({gpu})"
        role = "image"
        meta = {"gpu": gpu, "source_id": body["source_id"], "ref_ids": refs, "steps": steps, "lora": lora}
    elif action == "speak":
        if body.keys() - common - {"image_id", "audio_id", "text", "voice", "custom_voice_id",
                                   "stability", "seed", "reuse_session"}:
            raise ValueError("Unexpected lip-sync field")
        still = image(body.get("image_id"), "image_id")
        audio_id = body.get("audio_id")
        text = body.get("text", "")
        if not isinstance(text, str) or "\0" in text or len(text.encode()) >= 131072:
            raise ValueError("Enter a valid dialogue line")
        text = cli_text(text)
        if (audio_id not in (None, "")) == bool(text):
            raise ValueError("Choose either a recording or a dialogue line")
        voice = body.get("voice", "detective" if not text else None)
        custom = body.get("custom_voice_id")
        stability = body.get("stability", 0.5)
        lipsync.voice_id(voice, custom, stability)
        gpu = body.get("gpu", "A100")
        seed = body.get("seed")
        if gpu not in lipsync.GPUS:
            raise ValueError("Invalid lip-sync GPU")
        if seed is not None and (type(seed) is not int or not 0 <= seed <= 2**64 - 2):
            raise ValueError("Invalid lip-sync seed")
        output = projects.path(OUTPUTS_DIR) / f"lipsync_{stamp}.mp4"
        argv = [sys.executable, str(COLAB_LIPSYNC), "--image", still]
        if text:
            argv.extend(["--text", text])
            argv.extend(["--voice", voice, "--stability", str(stability)])
            if voice == "custom":
                argv.extend(["--custom-voice-id", custom])
        else:
            audio = jobs.registry.resolve_id(audio_id)
            if audio is None or audio.suffix.lower() not in AUDIO_EXTS:
                raise ValueError("Select a valid recording for audio_id")
            argv.extend(["--audio", str(audio)])
        argv.extend(["--prompt", prompt, "--gpu", gpu])
        if seed is not None:
            argv.extend(["--seed", str(seed)])
        if flag("reuse_session"):
            argv.append("--reuse-session")
        title = f"Voice + Lip-Sync · LTX-2.5 ({gpu})"
        role = "video"
        meta = {"gpu": gpu, "image_id": body["image_id"], "voice": voice if text else "audio"}
    else:
        if body.keys() - common - {"first_frame_id", "last_frame_id", "engine", "duration", "seed", "reuse_session"}:
            raise ValueError("Unexpected animation field")
        first = image(body.get("first_frame_id"), "first_frame_id")
        last = body.get("last_frame_id")
        engine = body.get("engine", "turbo8")
        duration = body.get("duration", 4.5)
        gpu = body.get("gpu", "A100")
        seed = body.get("seed")
        if engine not in ("turbo8", "turbo4", "dwd") or gpu not in ("A100", "G4", "H100"):
            raise ValueError("Invalid MiniMax H3 engine or GPU")
        if type(duration) not in (float, int) or not 2 <= duration <= 8:
            raise ValueError("Duration must be between 2 and 8 seconds")
        if seed is not None and (type(seed) is not int or not 0 <= seed <= 2**64 - 1 - (engine == "dwd")):
            raise ValueError("Invalid H3 seed")
        output = projects.path(OUTPUTS_DIR) / f"h3_i2v_{stamp}.mp4"
        argv = [sys.executable, str(COLAB_H3), "--first-frame", first]
        if last not in (None, ""):
            argv.extend(["--last-frame", image(last, "last_frame_id")])
        argv.extend(["--prompt", prompt, "--engine", engine, "--duration", str(duration), "--gpu", gpu])
        if seed is not None:
            argv.extend(["--seed", str(seed)])
        if flag("reuse_session"):
            argv.append("--reuse-session")
        title = f"MiniMax H3 · {engine} ({gpu})"
        role = "video"
        meta = {"gpu": gpu, "engine": engine, "duration": duration, "first_frame_id": body["first_frame_id"]}
    if keep:
        argv.append("--keep-session")
    argv.extend(["-o", str(output)])
    return jobs.submit(kind=f"pipeline_{action}", title=title, argv=argv, cwd=STUDIO_ROOT,
                       expected_outputs=[(role, output)], meta=meta)


def bloodshot_job(body: dict, jobs: JobManager) -> dict:
    """Queue a local title card. It shares the Blender lane, so the two never compete for GPU memory."""
    plan = bloodshot_card.make_plan(body)
    slug = re.sub(r"[^a-z0-9]+", "_", plan["title"].lower()).strip("_")[:32].strip("_")
    stamp = time.strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
    folder = projects.path(OUTPUTS_DIR)
    work = projects.workspace_dir(CACHE_DIR / "bloodshot")
    output = folder / ("_".join(filter(None, ("title", slug, plan["preset"], stamp))) + plan["ext"])
    # Values join their flag with "=", so none of them can be read as another option.
    argv = [sys.executable, str(BLOODSHOT_SCRIPT), f"--preset={plan['preset']}", f"--title={plan['title']}",
            f"--accent-color={plan['accent_color']}", f"--duration={plan['duration']}", f"--fps={plan['fps']}"]
    argv.extend(f"--{field.replace('_', '-')}={plan[field]}" for field in ("subtitle", "case_id") if plan.get(field))
    argv.extend(f"--set={name}={value}" for name, value in plan["set"].items())
    argv.extend([f"--work-dir={work}", f"--out={output}"])
    return jobs.submit(kind="bloodshot_card", title=f"{plan['label']} · {plan['title']} ($0)", argv=argv,
                       cwd=STUDIO_ROOT, expected_outputs=[("video", output)],
                       meta={k: plan[k] for k in ("preset", "duration", "fps", "accent_color")})


class StudioServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], registry: FileRegistry,
                 jobs: JobManager, settings: SettingsStore, providers: ProviderRegistry) -> None:
        self.registry = registry
        self.jobs = jobs
        self.host = server_address[0]
        self.packs = registry.packs
        self.settings = settings
        self.providers = providers
        config = self.packs.config_dir
        self.poses = PoseStore(config)
        self.plugins = PluginManager(config, registry=providers, jobs=jobs, files=registry,
                                     settings=settings, secrets=settings.secrets)
        self.pack_changes = threading.RLock()
        self.colab = ColabStatus(settings)
        jobs.on_cloud_end = self.colab.invalidate
        if ":" in self.host:
            self.address_family = socket.AF_INET6
        super().__init__(server_address, StudioHandler)

    def server_close(self):
        super().server_close()
        self.jobs.shutdown()


class StudioHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: StudioServer  # type: ignore[assignment]

    def log_message(self, fmt: str, *args: Any) -> None:
        super().log_message("%s", self.server.settings.secrets.redact(fmt % args))

    def _send_json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=True).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_error_json(self, status: int, message: str) -> None:
        self._send_json(status, {"ok": False, "error": self.server.settings.secrets.redact(message)})

    def _read_json(self, limit=MAX_JSON_BYTES) -> dict[str, Any]:
        raw_len = self.headers.get("Content-Length", "0")
        if not raw_len.isdigit():
            raise ValueError("Invalid Content-Length")
        length = integer(raw_len)
        if length > limit:
            raise ValueError("JSON body too large")
        if length == 0:
            return {}
        data = self.rfile.read(length)
        if len(data) != length:
            raise ValueError("Truncated request")
        parsed = json.loads(data.decode("utf-8"), parse_float=number, parse_constant=number)
        if not isinstance(parsed, dict):
            raise ValueError("Expected JSON object")
        return parsed

    def _serve_file(self, path: Path, cache_control: str = "no-cache", *, viewer=False) -> None:
        if not path.is_file():
            self._send_error_json(404, "File not found")
            return
        size = path.stat().st_size
        ctype, _ = mimetypes.guess_type(path.name)
        download = path.suffix.lower() in DOWNLOAD_TYPES and not viewer
        if download:
            ctype = "application/octet-stream"
        elif path.suffix.lower() in INLINE_TYPES:
            ctype = INLINE_TYPES[path.suffix.lower()]
            # Native material discovery uses a PNG suffix even when the
            # original Dungeondraft tile is encoded as JPEG or WebP.
            if path.name.startswith("dd-") and path.name.endswith("_albedo.png"):
                with path.open("rb") as stream:
                    header = stream.read(12)
                if header.startswith(b"\xff\xd8\xff"):
                    ctype = "image/jpeg"
                elif header.startswith(b"RIFF") and header[8:] == b"WEBP":
                    ctype = "image/webp"
        elif path.suffix.lower() == ".mjs" or path.suffix.lower() == ".js":
            ctype = "application/javascript; charset=utf-8"
        elif path.suffix.lower() == ".svg":
            ctype = "image/svg+xml"
        elif path.suffix.lower() == ".woff2":
            ctype = "font/woff2"
        ctype = ctype or "application/octet-stream"

        self._serve_content(size, ctype, cache_control, path=path, viewer=viewer, download=download)

    def _serve_content(self, size, ctype, cache_control, *, path=None, data=None, viewer=False, download=False):
        start, end = 0, size - 1
        status = 200
        range_hdr = self.headers.get("Range")
        if range_hdr and size > 0:
            m = re.fullmatch(r"bytes=(\d*)-(\d*)", range_hdr.strip())
            if m and (m.group(1) or m.group(2)):
                if m.group(1):
                    start = integer(m.group(1))
                    if m.group(2):
                        end = min(end, integer(m.group(2)))
                else:
                    suffix_len = integer(m.group(2))
                    start = max(0, size - suffix_len)
                if start > end or start >= size:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                status = 206

        length = max(0, end - start + 1) if size > 0 else 0
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        if viewer and ctype == "image/svg+xml":
            self.send_header("Content-Security-Policy", "sandbox")
        if download:
            self.send_header("Content-Disposition", "attachment")
            self.send_header("Content-Security-Policy", "sandbox")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", cache_control)
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()

        if self.command == "HEAD" or length == 0:
            return
        try:
            if data is not None:
                self.wfile.write(memoryview(data)[start:start + length])
                return
            with path.open("rb") as fh:
                fh.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = fh.read(min(remaining, 256 * 1024))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        super().end_headers()

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        self._dispatch(False)

    def do_POST(self):
        # Short-circuit responses may leave a body unread.
        self.close_connection = True
        self._dispatch(True)

    def _dispatch(self, post):
        if not valid_request(self.headers, self.server.host, post):
            self.close_connection = True
            return self._send_error_json(403, "Invalid host or origin")
        if post and self.path.startswith(("/api/projects", "/api/packs/")):
            # Project selection must rescan with the newly selected imports.
            with self.server.pack_changes:
                self._route(post)
            return
        with projects.pin():
            self._route(post)

    def _route(self, post):
        pack_error = None
        try:
            if ("Transfer-Encoding" in self.headers or not self.path.startswith("/") or
                    not post and self.headers.get("Content-Length", "0") != "0"):
                self.close_connection = True
                return self._send_error_json(400, "Unsupported request framing")
            parsed = urllib.parse.urlsplit(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            if post:
                mime = self.headers.get_content_type()
                if parsed.path == "/api/packs/add":
                    pack_error = ("Choose a readable pack folder containing pack.json, assets or materials. "
                                  "Avoid symbolic links and folders already added.")
                if parsed.path == "/api/packs/import-dungeondraft" and mime == "application/octet-stream":
                    length = integer(self.headers.get("Content-Length"))
                    if length > MAX_DD_PACK_BYTES:
                        return self._send_error_json(413, "Pack exceeds 250 MiB")
                    if length <= 0 or len(data := self.rfile.read(length)) != length:
                        raise ValueError("Incomplete pack")
                    return self._import_dd(data, self.headers.get("X-Filename"), self.headers.get("X-Pack-Title"))
                if parsed.path == "/api/packs/import-zip":
                    pack_error = "Could not import this ZIP. Check that it contains a valid pack with no unsafe paths."
                    length = integer(self.headers.get("Content-Length"))
                    if length > MAX_UPLOAD_BYTES:
                        return self._send_error_json(413, "Pack exceeds 250 MiB")
                    if length <= 0:
                        raise ValueError("Empty ZIP")
                    try:
                        stem, _ = imports.check_name("material", self.headers.get("X-Filename"))
                    except imports.ImportRejected:
                        return self._send_error_json(400, "Choose a pack file with a valid .zip filename.")
                    title = imports._title(self.headers.get("X-Title"), stem)
                    data = self.rfile.read(length)
                    if len(data) != length:
                        raise ValueError("Incomplete upload")
                    result = self.server.packs.import_zip(data, title, bool(self.headers.get("X-Title")))
                    self._remember()
                    self.server.registry.invalidate()
                    return self._send_json(200, result)
                if parsed.path in ("/api/upload", "/api/imports/upload"):
                    if not (mime in ("application/octet-stream", "multipart/form-data") or
                            parsed.path == "/api/imports/upload" and mime in ("application/zip", "application/x-zip-compressed") or
                            mime.startswith(("image/", "video/", "audio/", "model/"))):
                        return self._send_error_json(415, "Expected binary upload")
                    if parsed.path == "/api/imports/upload":
                        return self._handle_import(qs)
                    return self._handle_upload(qs)
                bodyless = parsed.path in ("/api/colab/stop", "/api/packs/rescan") or re.fullmatch(
                    r"/api/jobs/[a-f0-9]{12}/cancel", parsed.path)
                if bodyless and "Content-Type" not in self.headers and self.headers.get("Content-Length", "0") == "0":
                    return self._post(parsed.path, {})
                if mime != "application/json":
                    return self._send_error_json(415, "Expected application/json")
                limit = 68 * imports.MIB if parsed.path == "/api/imports/material-maps" else MAX_JSON_BYTES
                if parsed.path == "/api/imports/battlemap":
                    return self._import_battlemap()
                if parsed.path == "/api/packs/import-dungeondraft":
                    body = self._read_json(4 * ((MAX_DD_PACK_BYTES + 2) // 3) + 4096)
                    data = base64.b64decode(body["data"], validate=True)
                    if len(data) > MAX_DD_PACK_BYTES:
                        return self._send_error_json(413, "Upload too large")
                    return self._import_dd(data, body["name"], body.get("title"))
                body = self._read_json(limit)
                if parsed.path.startswith("/api/plugins/"):
                    return self._plugin(parsed.path, qs, body)
                self._post(parsed.path, body)
            else:
                self._get(parsed.path, qs)
        except MissingTool as exc:
            self._send_error_json(503, str(exc))
        except (imports.ImportRejected, pack_builder.PackInputError) as exc:
            self._send_error_json(exc.status, str(exc))
        except OSError:
            self._send_error_json(400, pack_error or "Unable to access the requested files")
        except (ValueError, TypeError, OverflowError, RecursionError, KeyError):
            self._send_error_json(400, pack_error or "Invalid request parameters")

    def _import_battlemap(self):
        # Allow base64 expansion and room for escaped metadata and a data URL.
        limit = 4 * ((MAX_BATTLEMAP_BYTES + 2) // 3) + 8192
        too_large = "Battlemap exceeds 50 MiB limit"
        try:
            body = self._read_json(limit)
        except (ValueError, OverflowError, RecursionError) as exc:
            self.close_connection = True
            if str(exc) == "JSON body too large":
                return self._send_error_json(413, too_large)
            if str(exc) in ("Invalid Content-Length", "Truncated request", "Expected JSON object"):
                return self._send_error_json(400, str(exc))
            return self._send_error_json(400, "Invalid battlemap JSON")
        encoded = body.get("data")
        if not isinstance(encoded, str) or not encoded:
            return self._send_error_json(400, "Missing base64 battlemap data")
        if encoded[:5].lower() == "data:":
            prefix = re.match(r"data:image/(png|jpeg|webp);base64,", encoded, re.I | re.ASCII)
            if not prefix:
                return self._send_error_json(400, "Expected a base64 PNG, JPEG or WebP data URL")
            encoded = encoded[prefix.end():]
        try:
            data = base64.b64decode(encoded, validate=True)
        except ValueError:
            return self._send_error_json(400, "Invalid base64 battlemap data")
        if len(data) > MAX_BATTLEMAP_BYTES:
            return self._send_error_json(413, too_large)
        try:
            result = save_battlemap_image(data, body.get("name"), directory=map_folder(), title=body.get("title"))
            entry = self.server.registry.register(result.pop("path"))
        except ImageRejected as exc:
            return self._send_error_json(400, str(exc))
        except (OSError, ValueError, KeyError, TypeError):
            return self._send_error_json(400, "Cannot save battlemap. Check project folder permissions and symlinks.")
        result.update(id=entry["id"], url=entry["media_url"])
        return self._send_json(200, {"ok": True, "battlemap": result})

    def _enabled(self):
        return [p["id"] for p in self.server.packs.list_packs() if p["enabled"]]

    def _remember(self):
        projects.set_enabled_packs(self._enabled())

    def _restore_packs(self, project_id):
        packs = self.server.packs
        installed = packs.list_packs()
        target = projects.get_enabled_packs(project_id)
        if target is None:
            # First use starts with all installed packs, independent of the last project.
            target = projects.set_enabled_packs([p["id"] for p in installed], project_id)
        wanted = {key for key in target if isinstance(key, str) and PACK_SLUG.fullmatch(key)}
        for pack in installed:
            enabled = pack["id"] in wanted
            if pack["enabled"] != enabled:
                packs.change("toggle", dict(id=pack["id"], enabled=enabled))
        packs.rescan()

    def _import_dd(self, data, name, title):
        packs = self.server.packs
        info = import_dungeondraft_pack(data, name, packs_dir=packs.config_dir / "packs", title_override=title)
        try:
            result = packs.change("add", {"path": str(info["path"])}, imported=True)
        except Exception:
            # PackRegistry restores packs.json if verification or discovery fails.
            shutil.rmtree(info["path"])
            return self._send_error_json(400, "Pack registration failed")
        self.server.registry.invalidate()
        self._remember()
        self._send_json(200, {**result, "ok": True, "materials_count": info["materials_count"],
                              "decals_count": info["decals_count"]})

    def _home(self):
        rows = projects.summary_list()
        packs = self.server.packs.list_packs()
        enabled = [p["title"] for p in packs if p["enabled"]]
        providers = self.server.providers.list_providers()
        ready = [p["title"] for p in providers if p["ready"]]
        plugins = self.server.plugins.list_plugins()
        daily = [e for e in self.server.registry.scan()["all"]
                 if e["group"] == "workspace" and e["kind"] in ("video", "audio", "image")]
        self._send_json(200, dict(
            ok=True, active_project=next(p for p in rows if p["id"] == projects.active), projects=rows,
            packs=dict(total=len(packs), enabled=len(enabled), enabled_titles=enabled),
            providers=dict(total=len(providers), ready=len(ready), ready_titles=ready),
            plugins=dict(discovered=len(plugins), enabled=sum(bool(p["enabled"]) for p in plugins)),
            recent_dailies=daily[:8]))

    def _plugin(self, path, qs, body=None):
        manager = self.server.plugins
        if body is None and path == "/api/plugins":
            return self._send_json(200, dict(ok=True, plugins=manager.list_plugins(),
                                             plugins_dir_hint="~/.config/veil-studio/plugins"))
        if body is None and path == "/api/plugins/enabled":
            return self._send_json(200, dict(ok=True, plugins=manager.enabled_frontends()))
        if body is not None and path in ("/api/plugins/toggle", "/api/plugins/reapprove"):
            approval = body.get("approve_hash")
            if path.endswith("/toggle"):
                if type(body["enabled"]) is not bool:
                    raise ValueError("Expected enabled flag")
                row = manager.set_enabled(body["id"], body["enabled"], approve_hash=approval)
            else:
                row = manager.reapprove(body["id"], approve_hash=approval)
            return self._send_json(200, dict(ok=True, plugin=row, plugins=manager.list_plugins()))
        match = re.fullmatch(r"/api/plugins/([a-z0-9][a-z0-9_-]{0,47})/(.+)", path)
        if match:
            pid, sub = match.groups()
            sub = urllib.parse.unquote(sub)
            if any(p in ("", ".", "..") for p in sub.split("/")) or "\\" in sub or "\0" in sub:
                raise ValueError("Unsafe plugin route")
            if sub.startswith("static/"):
                if body is None and (asset := manager.resolve_static(pid, sub[7:])):
                    data, mime = asset
                    return self._serve_content(len(data), mime, "no-store", data=data, viewer=True)
            else:
                response = manager.dispatch_route("GET" if body is None else "POST", pid, sub, qs, body or {})
                if response is not None:
                    return self._send_json(*response)
        self._send_error_json(404, "Unknown plugin route")

    def _snapshot(self, providers):
        keys = {key for provider in providers for key in provider["secret_keys"]}
        return self.server.settings.public_snapshot(sorted(keys))

    def _get(self, path, qs):
        settings = self.server.settings
        registry = self.server.providers
        if path == "/api/settings":
            result = self._snapshot(registry.list_providers())
            result["tool_probes"] = {
                name: tool_status("bloodshot" if name == "bloodshot_dir" else name, settings, registry)
                for name in result["settings"]["tools"]
            }
            return self._send_json(200, result)
        if path == "/api/providers":
            config = settings.get_all()
            strip = config["workspace"]["show_colab_strip"]
            visible = strip == "always" or (
                strip == "auto" and config["providers"]["colab_cli"]["enabled"]
                and tool_status("colab", settings, registry)["ready"]
            )
            return self._send_json(200, {"ok": True, "defaults": config["defaults"],
                                         "providers": registry.list_providers(),
                                         "colab_strip_visible": visible, "webhook_templates": WEBHOOK_TEMPLATES})
        packs = self.server.packs
        if path == "/api/sets":
            return self._send_json(200, {"ok": True, "sets": packs.get_manifest()["sets"]})
        if path == "/api/manifest":
            return self._send_json(200, packs.get_manifest())
        if path == "/api/home":
            return self._home()
        if path == "/api/poses":
            poses = self.server.poses.list_poses()
            return self._send_json(200, dict(ok=True, custom_poses=poses))
        if path == "/api/plugins" or path.startswith("/api/plugins/"):
            return self._plugin(path, qs)
        if path == "/api/projects":
            rows = projects.summary_list()
            return self._send_json(200, {"ok": True, "active": projects.active, "projects": rows})
        if path.startswith("/api/imports/file/"):
            target = imports.served_file(path)
            if target is None:
                return self._send_error_json(404, "Not found")
            return self._serve_file(target, cache_control="private, no-cache")
        if path == "/api/packs/export-candidates":
            return self._send_json(200, pack_builder.list_export_candidates())
        if path == "/api/packs/download-zip":
            tokens = qs.get("token", [])
            result = pack_builder.resolve_export_zip(tokens[0]) if len(tokens) == 1 else None
            if result is None:
                return self._send_error_json(404, "Unknown or expired export")
            data, filename = result
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)
            return
        if path == "/api/packs":
            return self._send_json(200, {"ok": True, "packs": packs.list_packs()})
        if path == "/api/capabilities":
            names = ("blender", "ffmpeg", "earshot", "acestep", "zonos3", "elevenlabs",
                     "colab", "colab_ideogram", "colab_previs", "sign_rescue", "colab_foley", "bloodshot")
            voices = packs.get_manifest().get("voices") or [
                {"id": v, "label": v.title()} for v in sound_dept.ELEVENLABS_VOICES]
            return self._send_json(200, {"ok": True, "tools": {n: tool_status(n, settings, registry) for n in names},
                                         "voices": voices})
        if path == "/" or path == "":
            self.send_response(302)
            self.send_header("Location", "viewer/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if path == "/api/health":
            counts = load_manifest_counts(packs)
            active_id, queued = self.server.jobs.counts()
            self._send_json(200, {
                "ok": True,
                "service": "veil-studio", "version": __version__, "packs": len(packs.list_packs()),
                "port": self.server.server_address[1],
                "assets": counts["assets"],
                "cast": counts["cast"],
                "materials": counts["materials"],
                "presets": counts["presets"],
                "active_job": active_id,
                "queued_jobs": queued,
            })
            return

        if path == "/api/composer/scenes":
            names = sorted(p.stem for p in projects.path(SCENES_DIR).glob("*.json")
                           if p.is_file() and not p.is_symlink()
                           and SLUG.fullmatch(p.stem))
            self._send_json(200, {"ok": True, "scenes": names})
            return

        if path == "/api/composer/load":
            try:
                if set(qs) != {"name"} or len(qs["name"]) != 1:
                    raise ValueError("Expected one scene name")
                scene = checked_scene(load_scene(qs["name"][0]), packs)
                self._send_json(200, {"ok": True, "scene": scene})
            except FileNotFoundError:
                self._send_error_json(404, "Scene not found")
            except (ValueError, RecursionError) as exc:
                self._send_error_json(400, str(exc))
            except OSError:
                self._send_error_json(500, "Cannot read scene")
            return

        if path == "/api/colab/status":
            self._send_json(200, self.server.colab.get())
            return

        if path == "/api/system/engines":
            live_hf = (qs.get("live_hf") or ["0"])[0] in ("1", "true", "yes")
            self._send_json(200, engine_room.get_system_report(STUDIO_ROOT, live_hf=live_hf))
            return

        if path == "/api/sound/catalog":
            self._send_json(200, sound_dept.get_sound_catalog())
            return

        if path == "/api/files":
            self._send_json(200, self.server.registry.scan())
            return

        if path == "/api/backdrops":
            manifest = packs.get_manifest()
            self._send_json(200, {"ok": True, "backdrops": manifest.get("backdrops") or list_backdrops(),
                                  "skyboxes": manifest.get("skyboxes") or list_skyboxes()})
            return

        if path == "/api/skyboxes":
            self._send_json(200, {"ok": True, "skyboxes": packs.get_manifest().get("skyboxes") or list_skyboxes()})
            return

        if path == "/api/media":
            fid = (qs.get("id") or [""])[0]
            target = resolve_media(self.server.registry, fid)
            if target is None:
                self._send_error_json(404, "Unknown or disallowed file id")
                return
            self._serve_file(target, cache_control="private, no-cache")
            return

        if path == "/api/frame":
            fid = (qs.get("id") or [""])[0]
            target = resolve_media(self.server.registry, fid)
            if target is None:
                self._send_error_json(404, "Unknown file id")
                return
            t_val = number((qs.get("t") or ["0"])[0])
            try:
                png = extract_frame_png(target, t_val)
            except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
                self._send_error_json(500, str(exc))
                return
            self._serve_file(png, cache_control="private, max-age=60")
            return

        if path == "/api/jobs":
            self._send_json(200, {"jobs": self.server.jobs.list_jobs()})
            return

        m_job = re.fullmatch(r"/api/jobs/([a-f0-9]{12})", path)
        if m_job:
            snap = self.server.jobs.snapshot(m_job.group(1), include_logs=True)
            if not snap:
                self._send_error_json(404, "Job not found")
                return
            self._send_json(200, snap)
            return

        if path.startswith("/api/"):
            self._send_error_json(404, "Unknown API route")
            return

        media = re.fullmatch(r"/packs/([^/]+)/sets/([^/]+)/(preview[.]glb|thumb[.]png)",
                             urllib.parse.unquote(path))
        target = packs.resolve_set_media(*media.groups()) if media else static_path(path, STUDIO_ROOT, packs)
        if target is None:
            self._send_error_json(404, "Not found")
            return
        self._serve_file(target, viewer=path.startswith("/viewer/"))


    def _execute(self, body, *, status=200):
        job_type, mode = body.get("job_type"), body.get("mode")
        provider_id = body.get("provider")
        inputs, options = body.get("inputs", {}), body.get("options", {})
        if (job_type not in JOB_TYPES or not isinstance(mode, str) or not mode.strip()
                or not isinstance(inputs, dict) or not isinstance(options, dict)
                or provider_id is not None and (not isinstance(provider_id, str) or not provider_id)):
            raise ValueError("Invalid job")
        registry = self.server.providers
        selected = None
        if provider_id not in (None, "auto"):
            selected = registry.get(provider_id)
            if selected is None:
                return self._send_error_json(400, "Unknown provider")
            if mode not in selected.info.modes.get(job_type, ()):
                return self._send_error_json(400, "Unsupported provider mode")
        try:
            provider = registry.resolve(job_type, provider_id, mode)
        except ValueError:
            if selected is not None and not selected.check_ready(self.server.settings, mode)["ready"]:
                return self._send_error_json(503, "Provider not ready")
            raise
        except LookupError:
            return self._send_error_json(503, "No available provider")
        ready = provider.check_ready(self.server.settings, mode)
        if not ready["ready"]:
            return self._send_error_json(503, ready.get("detail") or "Provider not ready")
        params = provider.validate_params(job_type, mode, {**inputs, **options}, self.server.registry)
        lane_for = getattr(provider, "lane_for", None)
        lane = lane_for(job_type, mode) if callable(lane_for) else provider.info.lane

        def run(ctx):
            return provider.execute(job_type, mode, params, ctx)

        job = self.server.jobs.submit(
            kind=f"provider_{job_type}", title=f"{provider.info.title} · {mode}",
            lane=lane, runner=run, output_dir=projects.path(OUTPUTS_DIR),
            meta={"provider": provider.info.id, "job_type": job_type, "mode": mode},
        )
        return self._send_json(status, {"ok": True, "job": job})

    def _post(self, path, body):
        settings = self.server.settings
        registry = self.server.providers
        if path == "/api/settings":
            settings.update(body)
            registry.refresh_custom_providers()
            self.server.colab.invalidate()
            providers = registry.list_providers()
            return self._send_json(200, {**self._snapshot(providers), "providers": providers})
        if path == "/api/settings/secrets":
            key = body.get("key")
            if not isinstance(key, str):
                raise ValueError("Missing secret key")
            if set(body) == {"key", "clear"} and body["clear"] is True:
                status = settings.secrets.clear(key)
            elif set(body) == {"key", "value"} and isinstance(body["value"], str) and body["value"].strip():
                status = settings.secrets.set(key, body["value"])
            else:
                raise ValueError("Invalid secret operation")
            self.server.colab.invalidate()
            return self._send_json(200, {"ok": True, "key": key, "status": {
                field: status[field] for field in ("configured", "source", "updated_at")
            }})
        if path == "/api/providers/test":
            provider_id, draft = body.get("provider"), body.get("draft")
            if not isinstance(provider_id, str) or registry.get(provider_id) is None:
                return self._send_error_json(400, "Unknown provider")
            if "draft" in body and not isinstance(draft, dict):
                raise ValueError("Invalid draft")
            result = registry.test_provider(provider_id, draft)
            return self._send_json(200, {"ok": result["ok"], "provider": provider_id,
                                         "detail": settings.secrets.redact(result["detail"]),
                                         "latency_ms": result["latency_ms"]})
        if path == "/api/jobs/execute":
            return self._execute(body)
        if path in LEGACY_JOBS and ("provider" in body or "provider_options" in body):
            job_type, mode = LEGACY_JOBS[path]
            inputs = {k: v for k, v in body.items() if k not in ("provider", "provider_options")}
            if mode == "rescue":
                inputs["action"] = path.rsplit("/", 1)[1]
            elif mode == "sfx" and inputs.get("mode") == "video_foley":
                mode = "video_foley"
            return self._execute({"job_type": job_type, "mode": mode, "provider": body.get("provider"),
                                  "inputs": inputs, "options": body.get("provider_options", {})}, status=202)
        packs = self.server.packs
        if path in ("/api/poses/save", "/api/poses/delete"):
            store = self.server.poses
            result = {"ok": True}
            if path.endswith("/save"):
                result["pose"] = store.save_pose(body["title"], base_pose=body.get("base_pose", "standing"),
                                                 bone_rotations=body.get("bone_rotations"),
                                                 hand_grips=body.get("hand_grips"), pose_id=body.get("id"))
            else:
                store.delete_pose(body["id"])
            return self._send_json(200, {**result, "custom_poses": store.list_poses()})
        if path == "/api/packs/build-zip":
            return self._send_json(200, pack_builder.build_pack_zip(body))
        if path in ("/api/packs/add", "/api/packs/remove", "/api/packs/toggle"):
            result = packs.change(path.split("/")[-1], body)
            self._remember()
            self.server.registry.invalidate()
            return self._send_json(200, result)
        if path == "/api/imports/delete":
            imports.delete(body.get("kind"), body.get("slug"))
            self.server.registry.invalidate()
            packs.rescan()
            return self._send_json(200, {"ok": True})
        if path == "/api/imports/material-maps":
            taken = {m["slug"] for m in packs.get_manifest()["materials"]}
            slug, _ = imports.material_maps(body, taken)
            self.server.registry.invalidate()
            item = next(m for m in packs.get_manifest()["materials"] if m["slug"] == slug)
            return self._send_json(200, {"ok": True, "item": item})
        if path == "/api/packs/rescan":
            packs = self.server.packs
            packs.rescan()
            self.server.registry.invalidate()
            counts = load_manifest_counts(packs)
            return self._send_json(200, {"ok": True, "packs": packs.list_packs(),
                                         "assets": counts["assets"], "materials": counts["materials"]})
        if path == "/api/projects" or path.startswith("/api/projects/"):
            return self._handle_projects(path.removeprefix("/api/projects").lstrip("/"), body)
        if path == "/api/colab/stop":
            if not COLAB_CTL or not COLAB_CTL.is_file():
                require("colab", settings=settings, providers=registry)
            status = stop_all_colab(settings)
            self.server.colab.invalidate()
            return self._send_json(200, status)


        m_cancel = re.fullmatch(r"/api/jobs/([a-f0-9]{12})/cancel", path)
        if m_cancel:
            snap = self.server.jobs.cancel(m_cancel.group(1))
            if not snap:
                self._send_error_json(404, "Job not found")
                return
            self._send_json(200, snap)
            return
        if path.startswith("/api/composer/"):
            self._handle_composer(path.removeprefix("/api/composer/"), body)
        elif path == "/api/files/delete":
            self._handle_file_delete(body)
        elif path in ("/api/pipeline/generate", "/api/pipeline/relight", "/api/pipeline/animate", "/api/pipeline/speak"):
            try:
                job = pipeline_job(path.rsplit("/", 1)[1], body, self.server.jobs, settings)
            except ValueError as exc:
                self._send_error_json(400, str(exc))
                return
            self._send_json(202, {"ok": True, "job": job})
        elif path == "/api/pipeline/bloodshot":
            try:
                job = bloodshot_job(body, self.server.jobs)
            except ValueError as exc:
                self._send_error_json(400, str(exc))
                return
            self._send_json(202, {"ok": True, "job": job})
        elif path == "/api/stage/render":
            self._handle_stage_render(body)
        elif path == "/api/previs/export":
            self._handle_previs_export(body)
        elif path == "/api/previs/render":
            self._handle_previs_render(body)
        elif path == "/api/rescue/patch":
            self._handle_rescue_patch(body)
        elif path == "/api/rescue/alpha":
            self._handle_rescue_alpha(body)
        elif path == "/api/cam-finish":
            self._handle_cam_finish(body)
        elif path == "/api/photo-ruler":
            self._handle_photo_ruler(body)
        elif path.startswith("/api/sound/"):
            self._handle_sound(path.removeprefix("/api/sound/"), body)
        else:
            self._send_error_json(404, "Unknown API route")

    def _handle_projects(self, action: str, body: dict[str, Any]) -> None:
        if action == "switch":
            action = "select"
        fields = {"delete": {"id"}, "": {"title", "duplicate_from"}, "select": {"id"}, "rename": {"id", "title"}}.get(action)
        if fields is None:
            return self._send_error_json(404, "Unknown API route")
        try:
            if body.keys() - fields:
                raise ProjectError("Unexpected project field")
            if action == "delete":
                previous = projects.active
                result = projects.delete(body.get("id"))
                if projects.active != previous:
                    self._restore_packs(projects.active)
                else:
                    self.server.packs.rescan()
                self.server.registry.invalidate()
                return self._send_json(200, result)
            if action == "select":
                if projects.get_enabled_packs() is None:
                    self._remember()
                project = projects.select(body.get("id"))
                self._restore_packs(project["id"])
                self.server.registry.invalidate()
            elif action == "rename":
                project = projects.rename(body.get("id"), body.get("title"))
            else:
                project = projects.create(body.get("title"), body.get("duplicate_from"))
        except ProjectError as exc:
            return self._send_error_json(400, str(exc))
        except FileNotFoundError:
            return self._send_error_json(404, "Project not found")
        except OSError:
            return self._send_error_json(500, "Cannot write the project folder")
        # A switch reports the selected project even if the caller pinned a request.
        active = project["id"] if action == "select" else projects.active
        result = dict(ok=True, active=active, project=project)
        if action == "select":
            result.update(projects=projects.summary_list(), packs_switched=True, enabled_packs=self._enabled())
        self._send_json(200 if action else 201, result)

    def _handle_import(self, qs: dict[str, list[str]]) -> None:
        def field(header: str, key: str) -> str | None:
            # A proxy may drop unknown headers, so the same values are accepted in the query.
            return self.headers.get(header) or (qs.get(key) or [None])[0]

        kind = (field("X-Import-Kind", "kind") or "").strip().lower()
        raw_len = self.headers.get("Content-Length", "")
        if not raw_len.isdigit():
            return self._send_error_json(411, "Content-Length required")
        try:
            if kind not in imports.LIMITS:
                raise imports.ImportRejected("Choose prop, cast, material, portrait or audio")
            length = integer(raw_len)
            multipart = self.headers.get_content_type() == "multipart/form-data"
            # Form boundaries and part headers need a little room on top of the file.
            imports.check_size(kind, length - (65536 if multipart else 0))
            name = field("X-Filename", "name")
            if not multipart:
                imports.check_name(kind, name)
            data = self.rfile.read(length)
            if len(data) != length:
                raise imports.ImportRejected("The upload was cut short. Try again")
            if multipart:
                form_name, data = self._multipart_file(data)
                name = form_name or name
            packs = self.server.packs
            group = "materials" if kind == "material" else "assets"
            taken = {item["slug"] for item in packs.get_manifest()[group]} if kind in ("prop", "cast", "material") else ()
            slug, path = imports.store(kind, name, data, field("X-Title", "title"), taken,
                                       self.headers.get("X-Cast-Group", "named_cast"), self.headers.get("X-Tile-Size"))
        except (imports.ImportRejected, ProjectError) as exc:
            return self._send_error_json(getattr(exc, "status", 400), str(exc))
        except OSError:
            return self._send_error_json(500, "Cannot write to the project folder")
        self.server.registry.invalidate()
        result: dict[str, Any] = {"ok": True, "kind": kind, "project": projects.active, "slug": slug}
        if kind in ("prop", "cast", "material"):
            item = next((a for a in packs.get_manifest()[group] if a["slug"] == slug), None)
            result["material" if kind == "material" else "asset"] = item
            if kind != "prop":
                result["item"] = item
        else:
            files = self.server.registry.scan()["all"]
            result["file"] = next((f for f in files if f["id"] == file_id_for(path)), None)
        self._send_json(201, result)

    def _multipart_file(self, body: bytes) -> tuple[str | None, bytes]:
        header = f"Content-Type: {self.headers['Content-Type']}\r\n\r\n".encode()
        message = BytesParser().parsebytes(header + body)
        parts = [part for part in message.walk() if part.get_filename()]
        if message.defects or len(parts) != 1:
            raise ValueError("Expected one multipart file")
        payload = parts[0].get_payload(decode=True)
        if not payload:
            raise ValueError("Empty file")
        return parts[0].get_filename(), payload

    def _handle_file_delete(self, body: dict[str, Any]) -> None:
        fid = body.get("id")
        if not isinstance(fid, str) or not re.fullmatch(r"[a-f0-9]{16}", fid):
            self._send_error_json(400, "Invalid file id")
            return
        target = self.server.registry.resolve_id(fid)
        if target is None:
            self._send_error_json(404, "File not found")
            return
        projects.workspace_dir(target.parent)
        deletable_roots = [
            projects.path(CAST_REFS_DIR).resolve(),
            projects.path(RENDERS_DIR).resolve(),
            projects.path(OUTPUTS_DIR).resolve(),
            projects.path(UPLOADS_DIR).resolve(),
            projects.path(PREVIS_DIR).resolve(),
            projects.workspace_dir(projects.path(IMPORTS_DIR) / "portraits"),
            projects.workspace_dir(projects.path(IMPORTS_DIR) / "audio"),
        ]
        matched_root = next((r for r in deletable_roots if is_within_root(target, r)), None)
        if matched_root is None:
            self._send_error_json(403, "Protected studio asset cannot be deleted")
            return
        try:
            trash_dir = plain_dir(matched_root, ".trash", create=True)
            dest = trash_dir / f"{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}_{target.name}"
            shutil.move(str(target), str(dest))
        except OSError as exc:
            self._send_error_json(500, f"Could not remove file: {exc}")
            return
        self.server.registry.forget(fid)
        self._send_json(200, {"ok": True, "deleted": target.name, "trashed": dest.name})

    def _handle_composer(self, action: str, body: dict) -> None:
        try:
            if action == "save":
                scene = checked_scene(body, self.server.packs)
                path = scene_path(scene["name"])
                temp = path.with_suffix(f".{uuid.uuid4().hex}.tmp")
                try:
                    temp.write_text(json.dumps(scene, indent=2) + "\n", encoding="utf-8")
                    temp.replace(path)
                finally:
                    temp.unlink(missing_ok=True)
                self._send_json(200, {"ok": True, "name": scene["name"], "scene": scene})
            elif action in ("render", "battlemap", "blend", "export"):
                job = composer_job(action, body, self.server.jobs, self.server.settings)
                self._send_json(202, {"ok": True, "job": job})
            else:
                self._send_error_json(404, "Unknown composer action")
        except FileNotFoundError:
            self._send_error_json(404, "Scene not found")
        except (ValueError, RecursionError) as exc:
            self._send_error_json(400, str(exc))
        except OSError:
            self._send_error_json(500, "Cannot access composer workspace")

    def _handle_upload(self, qs: dict[str, list[str]]) -> None:
        raw_len = self.headers.get("Content-Length", "")
        if not raw_len.isdigit():
            self._send_error_json(411, "Content-Length required")
            return
        length = integer(raw_len)
        if length <= 0:
            self._send_error_json(400, "Empty upload")
            return
        if length > MAX_UPLOAD_BYTES:
            self._send_error_json(413, f"File exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit")
            return

        stream = self.rfile
        multipart_name = None
        if self.headers.get_content_type() == "multipart/form-data":
            multipart_name, payload = self._multipart_file(stream.read(length))
            stream, length = BytesIO(payload), len(payload)
        raw_name = multipart_name or self.headers.get("X-Filename") or (qs.get("name") or ["upload.bin"])[0]
        raw_name = urllib.parse.unquote(raw_name)
        base = Path(raw_name).name
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", base).strip("._") or "upload.bin"
        ext = Path(safe).suffix.lower()
        if ext not in ALLOWED_MEDIA_EXTS:
            self._send_error_json(400, f"Unsupported file type '{ext}'. Allowed: {', '.join(sorted(ALLOWED_MEDIA_EXTS))}")
            return

        stamp = time.strftime("%Y%m%d_%H%M%S")
        dest = projects.path(UPLOADS_DIR) / f"{stamp}_{uuid.uuid4().hex[:6]}_{safe}"
        remaining = length
        try:
            with dest.open("xb") as fh:
                while remaining > 0:
                    chunk = stream.read(min(remaining, 256 * 1024))
                    if not chunk:
                        break
                    fh.write(chunk)
                    remaining -= len(chunk)
            if remaining != 0:
                dest.unlink(missing_ok=True)
                self._send_error_json(400, "Truncated upload")
                return
        except OSError as exc:
            dest.unlink(missing_ok=True)
            self._send_error_json(500, f"Upload write failed: {exc}")
            return

        entry = self.server.registry.register(dest, "uploads")
        self._send_json(201, {"ok": True, "file": entry})

    def _handle_stage_render(self, body: dict[str, Any]) -> None:
        preset = str(body.get("preset", "office")).strip().lower()
        packs = self.server.packs
        manifest = packs.get_manifest()
        presets = {p["slug"]: p for p in manifest.get("stage", {}).get("presets", [])}
        if preset not in (presets or PRESETS) or not SLUG.fullmatch(preset):
            self._send_error_json(400, f"Invalid preset '{preset}'")
            return
        try:
            samples = integer(body.get("samples", 24))
        except (TypeError, ValueError):
            self._send_error_json(400, "samples must be an integer")
            return
        if not 4 <= samples <= 256:
            self._send_error_json(400, "samples must be between 4 and 256")
            return
        force_cpu = bool(body.get("cpu", False))
        overrides = body.get("overrides") or {}
        if not isinstance(overrides, dict):
            self._send_error_json(400, "overrides must be an object")
            return
        slugs = {m["slug"] for m in manifest.get("materials", [])}
        override_args: list[str] = []
        clean_overrides: dict[str, str] = {}
        for slot, slug in overrides.items():
            if slot not in SWAP_SLOTS:
                self._send_error_json(400, f"Unknown slot '{slot}'")
                return
            val = cli_text(slug or "native")
            if val != "native" and val not in slugs:
                self._send_error_json(400, f"Unknown Patina material '{val}'")
                return
            override_args.extend(["--override", f"{slot}={val}"])
            clean_overrides[slot] = val

        blender = str(self.server.settings.get_tool_path("blender") or "blender")
        out_name = f"stage_{preset}_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:5]}.png"
        out_path = projects.path(RENDERS_DIR) / out_name
        require("blender", settings=self.server.settings, providers=self.server.providers)
        selected = packs.stage_input()
        materials = {**presets.get(preset, {}).get("materials", {}), **clean_overrides}
        scene = {"preset": preset, "overrides": clean_overrides, "shell": {"materials": materials}, "items": []}
        scene["_resolved_paths"] = packs.build_scene_resolved_paths(scene)
        snapshot = projects.workspace_dir(CACHE_DIR) / (out_path.stem + ".json")
        snapshot.write_text(json.dumps(scene), encoding="utf-8")
        argv = [
            blender, "-b", "--disable-autoexec", str(selected[0]) if selected else "--factory-startup", "--python-exit-code", "1",
            "-P", str(SWAP_SCRIPT), "--",
            "--preset", preset, "--scene", str(snapshot),
            *override_args,
            "--samples", str(samples),
            "--render", str(out_path),
        ]
        if force_cpu:
            argv.append("--cpu")
        job = self.server.jobs.submit(
            kind="stage_render",
            step_inputs={0: selected} if selected else None,
            title=f"Render {preset.title()} still ({samples} spp)",
            argv=argv,
            cwd=STUDIO_ROOT,
            expected_outputs=[("render", out_path)],
            meta={"preset": preset, "samples": samples, "overrides": clean_overrides},
        )
        self._send_json(202, {"ok": True, "job": job})

    def _handle_previs_export(self, body: dict[str, Any]) -> None:
        scene_id = str(body.get("scene_id", "")).strip()
        if scene_id:
            scene_path = self.server.registry.resolve_id(scene_id)
            if scene_path is None or scene_path.suffix.lower() not in SCENE_EXTS:
                self._send_error_json(400, "Invalid scene_id")
                return
            scene_root = scene_path.parent
        else:
            selected = self.server.packs.stage_input()
            scene_path, scene_root = selected or (None, STUDIO_ROOT)
        start = max(1, min(integer(body.get("start", 1)), 10000))
        end = max(start, min(integer(body.get("end", start + 48)), start + 240))
        width = max(256, min(integer(body.get("width", 768)), 1920))
        height = max(256, min(integer(body.get("height", 512)), 1088))
        fps = max(8, min(integer(body.get("fps", 24)), 60))

        build = None
        if scene_path is None:
            # Keep first-use construction on the serialized Blender queue.
            from stage.swap_stage import STAGE_BLEND as starter
            scene_path = starter
            build = [sys.executable, "-c",
                     "import sys; from stage.swap_stage import ensure_stage_blend; "
                     "ensure_stage_blend(sys.argv[1], sys.argv[2])",
                     str(self.server.settings.get_tool_path("blender") or "blender"), str(starter)]
        out_dir = projects.path(PREVIS_DIR) / f"previs_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:5]}"
        preflight("previs_export", [], self.server.settings, self.server.providers)
        projects.workspace_dir(out_dir, create=True)
        argv = [
            str(self.server.settings.get_tool_path("colab_previs") or "colab-previs"), "export-previs", str(scene_path),
            "--start", str(start), "--end", str(end),
            "--width", str(width), "--height", str(height),
            "--fps", str(fps), "-o", str(out_dir),
        ]
        job = self.server.jobs.submit(
            kind="previs_export",
            step_inputs={1 if build else 0: (scene_path, scene_root)},
            title=f"Export Previs Passes ({scene_path.name}, f{start}-{end})",
            argv=build or argv,
            then=argv if build else None,
            cwd=STUDIO_ROOT,
            expected_outputs=[("passes", out_dir)],
            meta={"scene": scene_path.name, "start": start, "end": end, "width": width, "height": height, "fps": fps},
        )
        self._send_json(202, {"ok": True, "job": job})

    def _handle_previs_render(self, body: dict[str, Any]) -> None:
        ctrl_id = str(body.get("control_video_id", "")).strip()
        ctrl_path = self.server.registry.resolve_id(ctrl_id)
        if ctrl_path is None or ctrl_path.suffix.lower() not in VIDEO_EXTS:
            self._send_error_json(400, "Select a valid control video (clay/depth MP4)")
            return
        engine = str(body.get("engine", "ltx-layout")).strip()
        if engine not in ENGINES:
            self._send_error_json(400, f"Invalid engine '{engine}'")
            return
        gpu = str(body.get("gpu", "L4")).strip().upper()
        if gpu not in PREVIS_GPUS:
            self._send_error_json(400, f"Invalid GPU '{gpu}'")
            return
        prompt = cli_text(body.get("prompt", ""))
        if not prompt:
            self._send_error_json(400, "Prompt is required")
            return

        out_path = projects.path(OUTPUTS_DIR) / f"previs_{engine}_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:5]}.mp4"
        argv = [
            str(self.server.settings.get_tool_path("colab_previs") or "colab-previs"), "render",
            "--engine", engine,
            "--control-video", str(ctrl_path),
            "--prompt", prompt,
            "--gpu", gpu,
            "-o", str(out_path),
        ]
        ff_id = str(body.get("first_frame_id", "")).strip()
        if ff_id:
            ff_path = self.server.registry.resolve_id(ff_id)
            if ff_path is None or ff_path.suffix.lower() not in IMAGE_EXTS:
                self._send_error_json(400, "Invalid first_frame_id")
                return
            argv.extend(["--first-frame", str(ff_path)])
        if body.get("negative"):
            argv.extend(["--negative", cli_text(body["negative"])])
        if body.get("frames") not in (None, ""):
            argv.extend(["--frames", str(max(9, min(integer(body["frames"]), 241)))])
        if body.get("steps") not in (None, ""):
            argv.extend(["--steps", str(max(4, min(integer(body["steps"]), 60)))])
        if body.get("seed") not in (None, ""):
            argv.extend(["--seed", str(integer(body["seed"]))])
        if body.get("keep_session"):
            argv.append("--keep-session")
        if body.get("reuse_session"):
            argv.append("--reuse-session")

        job = self.server.jobs.submit(
            kind="previs_render",
            title=f"Colab Previs ({engine} on {gpu})",
            argv=argv,
            cwd=STUDIO_ROOT,
            expected_outputs=[("video", out_path)],
            meta={"engine": engine, "gpu": gpu, "control_video": ctrl_path.name},
        )
        self._send_json(202, {"ok": True, "job": job})

    def _handle_rescue_patch(self, body: dict[str, Any]) -> None:
        ai_path = self.server.registry.resolve_id(str(body.get("ai_video_id", "")).strip())
        clean_path = self.server.registry.resolve_id(str(body.get("clean_plate_id", "")).strip())
        if ai_path is None or ai_path.suffix.lower() not in VIDEO_EXTS:
            self._send_error_json(400, "Select a valid AI video")
            return
        if clean_path is None or clean_path.suffix.lower() not in VIDEO_EXTS:
            self._send_error_json(400, "Select a valid clean 3D plate video")
            return
        roi = str(body.get("roi", "")).strip()
        if not re.fullmatch(r"\d+,\d+,\d+,\d+", roi):
            self._send_error_json(400, "roi must be 'x,y,w,h' integers")
            return
        x, y, w, h = (integer(v) for v in roi.split(","))
        if w < 4 or h < 4:
            self._send_error_json(400, "roi width and height must be at least 4 px")
            return
        feather = max(0, min(integer(body.get("feather", 6)), 64))
        smooth_alpha = max(0.0, min(number(body.get("smooth_alpha", 0.7)), 1.0))
        color_match = bool(body.get("color_match", True))

        out_path = projects.path(OUTPUTS_DIR) / f"rescue_patch_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:5]}.mp4"
        argv = [
            self.server.settings.get_tool_path("sign_rescue") or "sign-rescue", "patch",
            "--ai-video", str(ai_path),
            "--clean-plate", str(clean_path),
            "--roi", f"{x},{y},{w},{h}",
            "--feather", str(feather),
            "--smooth-alpha", f"{smooth_alpha:.2f}",
            "-o", str(out_path),
        ]
        if color_match:
            argv.append("--color-match")

        job = self.server.jobs.submit(
            kind="rescue_patch",
            title=f"Sign-Rescue Patch ({x},{y},{w},{h})",
            argv=argv,
            cwd=STUDIO_ROOT,
            expected_outputs=[("video", out_path)],
            meta={
                "ai_video_id": file_id_for(ai_path),
                "clean_plate_id": file_id_for(clean_path),
                "roi": f"{x},{y},{w},{h}",
                "feather": feather,
                "color_match": color_match,
            },
        )
        self._send_json(202, {"ok": True, "job": job})

    @staticmethod
    def _resolve_scene_craft_bin(name: str, env_var: str) -> str | None:
        override = os.environ.get(env_var, "").strip()
        if override and Path(override).is_file():
            return override
        found = shutil.which(name, path=runtime_env().get("PATH", ""))
        if found:
            return found
        local_bin = Path.home() / ".local" / "bin" / name
        if local_bin.is_file():
            return str(local_bin)
        return None

    def _handle_cam_finish(self, body: dict[str, Any]) -> None:
        cam_bin = self._resolve_scene_craft_bin("cam-finish", "VEIL_STUDIO_CAM_FINISH")
        if not cam_bin:
            self._send_error_json(400, "cam-finish CLI not found on PATH (install scene-craft or set VEIL_STUDIO_CAM_FINISH)")
            return
        src_path = self.server.registry.resolve_id(str(body.get("source_id", "")).strip())
        if src_path is None or src_path.suffix.lower() not in (IMAGE_EXTS | VIDEO_EXTS):
            self._send_error_json(400, "Select a valid image or video source")
            return
        preset = str(body.get("preset", "bodycam-noir")).strip()
        if preset not in {"phone-handheld", "bodycam-noir", "cctv-grain", "calm-only"}:
            self._send_error_json(400, f"Invalid cam-finish preset: {preset}")
            return
        iso = max(50, min(integer(body.get("iso", 800)), 6400))
        ev = max(-4.0, min(number(body.get("ev", 0.0)), 4.0))
        stamp = "".join(ch for ch in str(body.get("stamp", "")).strip() if 32 <= ord(ch) <= 126)[:80]
        use_calm = bool(body.get("calm", False))
        use_ae = bool(body.get("ae", False))

        is_video = src_path.suffix.lower() in VIDEO_EXTS
        tag = f"cam_{preset.replace('-', '_')}_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:5]}"
        out_dir = projects.path(OUTPUTS_DIR)
        if is_video:
            out_path = out_dir / f"{tag}.mp4"
            argv = [
                cam_bin, "seq", str(src_path), str(out_path),
                "--preset", preset, "--iso", str(iso), "--ev", f"{ev:.2f}",
            ]
            if use_calm:
                argv.append("--calm")
            if use_ae:
                argv.append("--ae")
            if stamp:
                argv += ["--stamp", stamp]
            ffprobe = shutil.which("ffprobe", path=runtime_env().get("PATH", ""))
            if ffprobe:
                try:
                    probe = subprocess.run(
                        [ffprobe, "-v", "error", "-select_streams", "a", "-show_entries", "stream=index", "-of", "csv=p=0", str(src_path)],
                        capture_output=True, text=True, timeout=5,
                    )
                    if probe.returncode == 0 and probe.stdout.strip():
                        argv += ["--audio", str(src_path)]
                except Exception:
                    pass
            expected = [("video", out_path)]
        else:
            out_path = out_dir / f"{tag}.jpg"
            argv = [
                cam_bin, "still", str(src_path), str(out_path),
                "--preset", preset, "--iso", str(iso), "--ev", f"{ev:.2f}",
            ]
            if stamp:
                argv += ["--stamp", stamp]
            expected = [("image", out_path)]

        job = self.server.jobs.submit(
            kind="cam_finish",
            title=f"Cam-Finish ({preset}) · {src_path.name}",
            argv=argv,
            cwd=STUDIO_ROOT,
            expected_outputs=expected,
            meta={
                "source_id": file_id_for(src_path),
                "preset": preset,
                "iso": iso,
                "ev": ev,
                "stamp": stamp,
                "calm": use_calm,
                "ae": use_ae,
            },
        )
        self._send_json(202, {"ok": True, "job": job})

    def _handle_photo_ruler(self, body: dict[str, Any]) -> None:
        ruler_bin = self._resolve_scene_craft_bin("photo-ruler", "VEIL_STUDIO_PHOTO_RULER")
        if not ruler_bin:
            self._send_error_json(400, "photo-ruler CLI not found on PATH (install scene-craft or set VEIL_STUDIO_PHOTO_RULER)")
            return
        src_path = self.server.registry.resolve_id(str(body.get("source_id", "")).strip())
        if src_path is None or src_path.suffix.lower() not in IMAGE_EXTS:
            self._send_error_json(400, "Select a valid image still for Photo Ruler")
            return
        profile = str(body.get("profile", "noir-interior")).strip()
        if profile not in {"noir-interior", "noir-street", "daylight-ext", "backlit-door", "closeup-prop"}:
            self._send_error_json(400, f"Invalid Photo Ruler profile: {profile}")
            return
        try:
            proc = subprocess.run(
                [ruler_bin, "stats", "--profile", profile, "--json", str(src_path)],
                capture_output=True, text=True, timeout=15,
            )
            if proc.returncode != 0:
                self._send_error_json(500, proc.stderr.strip() or "photo-ruler failed")
                return
            data = json.loads(proc.stdout)
            self._send_json(200, {"ok": True, "profile": profile, "result": data[0]})
        except Exception as exc:
            self._send_error_json(500, f"Photo Ruler error: {exc}")

    def _handle_rescue_alpha(self, body: dict[str, Any]) -> None:
        ai_path = self.server.registry.resolve_id(str(body.get("ai_video_id", "")).strip())
        clean_path = self.server.registry.resolve_id(str(body.get("clean_plate_id", "")).strip())
        if ai_path is None or ai_path.suffix.lower() not in VIDEO_EXTS:
            self._send_error_json(400, "Select a valid AI video")
            return
        if clean_path is None or clean_path.suffix.lower() not in VIDEO_EXTS:
            self._send_error_json(400, "Select a valid clean 3D plate video")
            return
        gpu = str(body.get("gpu", "L4")).strip().upper()
        if gpu not in ALPHA_GPUS:
            self._send_error_json(400, f"Invalid GPU '{gpu}'")
            return
        feather = max(0, min(integer(body.get("feather", 4)), 64))
        shadow_band = max(0, min(integer(body.get("shadow_band", 12)), 128))
        out_path = projects.path(OUTPUTS_DIR) / f"rescue_alpha_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:5]}.mp4"
        matte_path = projects.path(OUTPUTS_DIR) / f"rescue_matte_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:5]}.mp4"
        argv = [
            self.server.settings.get_tool_path("sign_rescue") or "sign-rescue", "alpha-comp",
            "--ai-video", str(ai_path),
            "--clean-plate", str(clean_path),
            "--gpu", gpu,
            "--feather", str(feather),
            "--shadow-band", str(shadow_band),
            "--matte-out", str(matte_path),
            "-o", str(out_path),
        ]
        if body.get("keep_session"):
            argv.append("--keep-session")
        if body.get("reuse_session"):
            argv.append("--reuse-session")

        job = self.server.jobs.submit(
            kind="rescue_alpha",
            title=f"Sign-Rescue Alpha-Comp ({gpu})",
            argv=argv,
            cwd=STUDIO_ROOT,
            expected_outputs=[("video", out_path), ("matte", matte_path)],
            meta={
                "ai_video_id": file_id_for(ai_path),
                "clean_plate_id": file_id_for(clean_path),
                "gpu": gpu,
                "feather": feather,
                "shadow_band": shadow_band,
            },
        )
        self._send_json(202, {"ok": True, "job": job})

    def _handle_sound(self, action: str, body: dict[str, Any]) -> None:
        stamp = f"{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        py = sys.executable or "python3"

        def safe_str(val: Any, default: str = "") -> str:
            if val is None:
                return default
            if not isinstance(val, str) or "\0" in val:
                raise ValueError("Invalid text input")
            return cli_text(val)

        def safe_float(val: Any, lo: float, hi: float, default: float) -> float:
            if val in (None, ""):
                return default
            try:
                f = number(val)
            except (TypeError, ValueError):
                raise ValueError("Invalid numeric value") from None
            if not lo <= f <= hi:
                raise ValueError(f"Value must be between {lo} and {hi}")
            return f

        try:
            if action == "sfx":
                mode = safe_str(body.get("mode"), "bank")
                if mode == "bank":
                    sound_id = safe_str(body.get("sound_id"))
                    if not sound_id or not re.fullmatch(r"[a-zA-Z0-9_./-]+", sound_id):
                        raise ValueError("Select a valid earshot SFX ID")
                    slug = re.sub(r"[^a-zA-Z0-9]+", "_", sound_id).strip("_")[:40]
                    out_path = projects.path(OUTPUTS_DIR) / f"sfx_{slug}_{stamp}.wav"
                    argv = [py, str(SOUND_SCRIPT), "sfx-bank", "--sound", sound_id, "--out", str(out_path)]
                    if body.get("duration") not in (None, ""):
                        dur = safe_float(body.get("duration"), 0.05, 30.0, 0.0)
                        if dur > 0:
                            argv.extend(["--dur", str(dur)])
                    job = self.server.jobs.submit(
                        kind="sound_sfx",
                        title=f"SFX Bank · {sound_id} ($0)",
                        argv=argv,
                        cwd=STUDIO_ROOT,
                        expected_outputs=[("audio", out_path)],
                        meta={"mode": "bank", "sound_id": sound_id},
                    )
                elif mode == "video_foley":
                    vid_id = safe_str(body.get("video_id"))
                    vid_path = self.server.registry.resolve_id(vid_id)
                    if vid_path is None or vid_path.suffix.lower() not in VIDEO_EXTS:
                        raise ValueError("Select a valid video clip for Watch-Video Foley")
                    prompt = safe_str(body.get("prompt"))
                    gpu = safe_str(body.get("gpu"), "L4")
                    if gpu not in ("L4", "A100"):
                        raise ValueError("GPU must be L4 or A100")
                    out_wav = projects.path(OUTPUTS_DIR) / f"foley_{stamp}.wav"
                    out_mp4 = projects.path(OUTPUTS_DIR) / f"foley_{stamp}.mp4"
                    argv = [
                        py, str(SOUND_SCRIPT), "video-foley",
                        "--video", str(vid_path), "--out-wav", str(out_wav),
                        "--out-mp4", str(out_mp4), "--gpu", gpu,
                    ]
                    if prompt:
                        argv.extend(["--prompt", prompt])
                    if body.get("xl"):
                        argv.append("--xl")
                    if body.get("keep_alive"):
                        argv.append("--keep-alive")
                    job = self.server.jobs.submit(
                        kind="sound_foley",
                        title=f"Video Foley · HunyuanVideo ({gpu})",
                        argv=argv,
                        cwd=STUDIO_ROOT,
                        expected_outputs=[("video", out_mp4), ("audio", out_wav)],
                        meta={"mode": "video_foley", "gpu": gpu},
                    )
                elif mode == "prompt":
                    prompt = safe_str(body.get("prompt"))
                    if not prompt:
                        raise ValueError("Enter an SFX description prompt")
                    dur = safe_float(body.get("duration"), 0.5, 22.0, 5.0)
                    out_path = projects.path(OUTPUTS_DIR) / f"sfx_{stamp}.mp3"
                    argv = [
                        py, str(SOUND_SCRIPT), "sfx-gen",
                        "--engine", "elevenlabs", "--prompt", prompt,
                        "--duration", str(dur), "--out", str(out_path),
                    ]
                    job = self.server.jobs.submit(
                        kind="sound_sfx",
                        title=f"Prompt SFX · ElevenLabs ({dur:.0f}s)",
                        argv=argv,
                        cwd=STUDIO_ROOT,
                        expected_outputs=[("audio", out_path)],
                        meta={"mode": "prompt", "duration": dur},
                    )
                else:
                    raise ValueError("Invalid SFX mode")

            elif action == "ambience":
                engine = safe_str(body.get("engine"), "acestep")
                if engine not in ("acestep", "elevenlabs"):
                    raise ValueError("Engine must be acestep or elevenlabs")
                prompt = safe_str(body.get("prompt"))
                if not prompt:
                    raise ValueError("Enter an ambience description")
                dur = safe_float(body.get("duration"), 5.0, 60.0, 20.0)
                out_path = projects.path(OUTPUTS_DIR) / f"ambience_{stamp}.wav"
                argv = [
                    py, str(SOUND_SCRIPT), "sfx-gen",
                    "--engine", engine, "--prompt", prompt,
                    "--duration", str(dur), "--loop", "--out", str(out_path),
                ]
                lbl = "ACE-Step Local ($0)" if engine == "acestep" else "ElevenLabs"
                job = self.server.jobs.submit(
                    kind="sound_ambience",
                    title=f"Ambience Loop · {lbl} ({dur:.0f}s)",
                    argv=argv,
                    cwd=STUDIO_ROOT,
                    expected_outputs=[("audio", out_path)],
                    meta={"engine": engine, "duration": dur},
                )

            elif action == "score":
                prompt = safe_str(body.get("prompt"))
                if not prompt:
                    raise ValueError("Enter a musical score prompt")
                dur = safe_float(body.get("duration"), 8.0, 180.0, 30.0)
                bpm = int(safe_float(body.get("bpm"), 0, 240, 0))
                steps = int(safe_float(body.get("steps"), 4, 32, 8))
                instrumental = bool(body.get("instrumental", True))
                lyrics = safe_str(body.get("lyrics"))
                adapter = safe_str(body.get("adapter"))
                out_path = projects.path(OUTPUTS_DIR) / f"score_{stamp}.mp3"
                argv = [
                    py, str(SOUND_SCRIPT), "score",
                    "--prompt", prompt, "--out", str(out_path),
                    "--duration", str(dur), "--bpm", str(bpm), "--steps", str(steps),
                ]
                if instrumental:
                    argv.append("--instrumental")
                elif lyrics:
                    argv.extend(["--lyrics", lyrics])
                if adapter:
                    argv.extend(["--adapter", adapter])
                job = self.server.jobs.submit(
                    kind="sound_score",
                    title=f"Original Score · ACE-Step Local ({dur:.0f}s, $0)",
                    argv=argv,
                    cwd=STUDIO_ROOT,
                    expected_outputs=[("audio", out_path)],
                    meta={"duration": dur, "bpm": bpm, "instrumental": instrumental},
                )

            elif action == "dialogue":
                engine = safe_str(body.get("engine"), "zonos3")
                if engine not in ("zonos3", "elevenlabs"):
                    raise ValueError("Engine must be zonos3 or elevenlabs")
                text = safe_str(body.get("text"))
                if not text:
                    raise ValueError("Enter a dialogue line")
                voice = safe_str(body.get("voice"))
                custom = safe_str(body.get("custom_voice_id"))
                stability = safe_float(body.get("stability"), 0.2, 0.9, 0.5)
                ext = "wav" if engine == "zonos3" else "mp3"
                out_path = projects.path(OUTPUTS_DIR) / f"dialogue_{stamp}.{ext}"
                argv = [
                    py, str(SOUND_SCRIPT), "dialogue",
                    "--engine", engine, "--text", text, "--out", str(out_path),
                    "--stability", str(stability),
                ]
                if voice:
                    argv.extend(["--voice", voice])
                if custom:
                    argv.extend(["--custom-voice-id", custom])
                lbl = "ZONOS3 Local ($0)" if engine == "zonos3" else "ElevenLabs v4"
                job = self.server.jobs.submit(
                    kind="sound_dialogue",
                    title=f"Dialogue · {lbl}",
                    argv=argv,
                    cwd=STUDIO_ROOT,
                    expected_outputs=[("audio", out_path)],
                    meta={"engine": engine, "voice": voice or "default"},
                )

            elif action == "mix":
                vid_id = safe_str(body.get("video_id"))
                vid_path = None
                if vid_id:
                    vid_path = self.server.registry.resolve_id(vid_id)
                    if vid_path is None or vid_path.suffix.lower() not in VIDEO_EXTS:
                        raise ValueError("Invalid video_id for mix")

                def resolve_audio(field: str) -> Path | None:
                    aid = safe_str(body.get(field))
                    if not aid:
                        return None
                    p = self.server.registry.resolve_id(aid)
                    if p is None or p.suffix.lower() not in AUDIO_EXTS:
                        raise ValueError(f"Invalid audio file for {field}")
                    return p

                dlg = resolve_audio("dialogue_id")
                fol = resolve_audio("foley_id")
                amb = resolve_audio("ambience_id")
                sco = resolve_audio("score_id")
                if not any((dlg, fol, amb, sco)):
                    raise ValueError("Select at least one audio track to mix")

                ext = "mp4" if vid_path else "wav"
                out_path = projects.path(OUTPUTS_DIR) / f"mix_{stamp}.{ext}"
                argv = [py, str(SOUND_SCRIPT), "mix", "--out", str(out_path)]
                if vid_path:
                    argv.extend(["--video", str(vid_path)])
                    if body.get("keep_video_audio"):
                        argv.append("--keep-video-audio")
                if dlg:
                    argv.extend(["--dialogue", str(dlg), "--dialogue-db", str(safe_float(body.get("dialogue_db"), -36, 12, 0.0))])
                if fol:
                    argv.extend(["--foley", str(fol), "--foley-db", str(safe_float(body.get("foley_db"), -36, 12, -2.0))])
                if amb:
                    argv.extend(["--ambience", str(amb), "--ambience-db", str(safe_float(body.get("ambience_db"), -36, 12, -14.0))])
                if sco:
                    argv.extend(["--score", str(sco), "--score-db", str(safe_float(body.get("score_db"), -36, 12, -12.0))])

                role = "video" if vid_path else "audio"
                title = "4-Track Mix & Mux ($0)" if vid_path else "4-Track Audio Mixdown ($0)"
                job = self.server.jobs.submit(
                    kind="sound_mix",
                    title=title,
                    argv=argv,
                    cwd=STUDIO_ROOT,
                    expected_outputs=[(role, out_path)],
                    meta={"has_video": bool(vid_path)},
                )
            else:
                self._send_error_json(404, "Unknown sound action")
                return
        except ValueError as exc:
            self._send_error_json(400, str(exc))
            return

        self._send_json(202, {"ok": True, "job": job})



def create_server(host="127.0.0.1", port=4329, *, config_dir=CONFIG_DIR, extra_pack_dirs=(), allowed_roots=()):
    ensure_dirs()
    packs = PackRegistry(STUDIO_ROOT, config_dir=config_dir, extra_pack_dirs=extra_pack_dirs, allowed_roots=allowed_roots)
    projects.load()
    packs.imports = lambda: (projects.active, projects.path(IMPORTS_DIR))
    registry = FileRegistry(packs)
    registry.scan()
    env_file = os.getenv("VEIL_STUDIO_ENV_FILE")
    settings = SettingsStore(config_dir, env_file=Path(env_file) if env_file else None, studio_root=STUDIO_ROOT)
    providers = ProviderRegistry(settings, STUDIO_ROOT)
    jobs = JobManager(registry, secret_store=settings.secrets,
                      preflight=lambda kind, argv: preflight(kind, argv, settings, providers))
    try:
        return StudioServer((host, port), registry, jobs, settings, providers)
    except Exception:
        jobs.shutdown()
        raise
