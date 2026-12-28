#!/usr/bin/env python3
"""Hardware auto-checker, local AI engine probe, and Hugging Face model recommender.

Uses only the Python standard library so it works out of the box on Linux, macOS,
and Windows without extra dependencies.
"""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

STUDIO_ROOT = Path(__file__).resolve().parent.parent
try:
    from scripts import sound_dept
except ImportError:  # run as a plain script
    import sound_dept


def __getattr__(name: str) -> str:
    """Addresses and commands are looked up on every access, so Settings apply without a restart."""
    if name in ("ACESTEP_URL", "ZONOS3_URL", "MIRLI_URL", "VOICESTUDIO_URL"):
        return sound_dept.service_url(name.removesuffix("_URL").lower())
    if name == "COLAB_FOLEY_BIN":
        return sound_dept.tool_setting("colab_foley")
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


_HF_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_HF_TTL_SECONDS = 900.0

MODEL_CATALOG: list[dict[str, Any]] = [
    {
        "id": "acestep_1_5",
        "name": "ACE-Step 1.5 Turbo",
        "department": "Score",
        "hf_repo": "ACE-Step/Ace-Step1.5",
        "min_vram_gb": 6,
        "recommended_vram_gb": 12,
        "license": "MIT",
        "gated": False,
        "local_engine": "acestep",
        "summary": "Fast open-weight original scores, instrumental beds, and full songs on 8–16 GB Vulkan/CUDA GPUs.",
    },
    {
        "id": "zonos_v01",
        "name": "Zonos v0.1 / ZONOS3-Mini",
        "department": "Voice",
        "hf_repo": "Zyphra/Zonos-v0.1-transformer",
        "min_vram_gb": 4,
        "recommended_vram_gb": 8,
        "license": "Apache-2.0",
        "gated": False,
        "local_engine": "zonos3",
        "summary": "Expressive zero-shot voice cloning & TTS — runs 5x+ real-time locally via ZONOS3-Mini.",
    },
    {
        "id": "kokoro_82m",
        "name": "Kokoro-82M",
        "department": "Voice",
        "hf_repo": "hexgrad/Kokoro-82M",
        "min_vram_gb": 1,
        "recommended_vram_gb": 2,
        "license": "Apache-2.0",
        "gated": False,
        "local_engine": None,
        "summary": "Ultra-lightweight 82M neural TTS — runs fast even on CPU-only laptops or small GPUs.",
    },
    {
        "id": "hunyuan_foley",
        "name": "HunyuanVideo-Foley",
        "department": "Foley & SFX",
        "hf_repo": "tencent/HunyuanVideo-Foley",
        "min_vram_gb": 16,
        "recommended_vram_gb": 24,
        "license": "Tencent Community",
        "gated": False,
        "local_engine": "colab_foley",
        "summary": "48 kHz video-synchronized foley from silent video clips — ideal via colab-foley on Colab L4/A100.",
    },
    {
        "id": "stable_audio_open",
        "name": "Stable Audio Open 1.0",
        "department": "Foley & SFX",
        "hf_repo": "stabilityai/stable-audio-open-1.0",
        "min_vram_gb": 6,
        "recommended_vram_gb": 8,
        "license": "Stability Community",
        "gated": True,
        "local_engine": "mirli",
        "summary": "44.1 kHz stereo sound effects, foley, and seamless ambience loops up to 47 seconds.",
    },
    {
        "id": "tangoflux",
        "name": "TangoFlux",
        "department": "Foley & SFX",
        "hf_repo": "declare-lab/TangoFlux",
        "min_vram_gb": 8,
        "recommended_vram_gb": 12,
        "license": "See Model Card",
        "gated": False,
        "local_engine": None,
        "summary": "Fast rectified-flow text-to-audio SFX and foley generator for 8–16 GB local GPUs.",
    },
    {
        "id": "flux_schnell",
        "name": "FLUX.1-schnell",
        "department": "Stills",
        "hf_repo": "black-forest-labs/FLUX.1-schnell",
        "min_vram_gb": 8,
        "recommended_vram_gb": 16,
        "license": "Apache-2.0",
        "gated": True,
        "local_engine": None,
        "summary": "4-step fast photoreal still generation (GGUF Q4/Q8 quants fit comfortably on 8–16 GB VRAM).",
    },
    {
        "id": "qwen_image",
        "name": "Qwen-Image",
        "department": "Stills",
        "hf_repo": "Qwen/Qwen-Image",
        "min_vram_gb": 16,
        "recommended_vram_gb": 24,
        "license": "Apache-2.0",
        "gated": False,
        "local_engine": None,
        "summary": "High-fidelity text rendering & image editing; strong on 16 GB+ quantized or Colab L4.",
    },
    {
        "id": "ltx_2",
        "name": "LTX-2 (Video & Audio-to-Video)",
        "department": "Video",
        "hf_repo": "Lightricks/LTX-2",
        "min_vram_gb": 20,
        "recommended_vram_gb": 24,
        "license": "LTX Community",
        "gated": False,
        "local_engine": None,
        "summary": "Audio-to-video lip-sync & Layout-To-Render previs — recommended on Colab L4/A100.",
    },
    {
        "id": "wan22_i2v",
        "name": "Wan 2.2 I2V A14B",
        "department": "Video",
        "hf_repo": "Wan-AI/Wan2.2-I2V-A14B",
        "min_vram_gb": 24,
        "recommended_vram_gb": 40,
        "license": "Apache-2.0",
        "gated": False,
        "local_engine": None,
        "summary": "14B MoE image-to-video model — recommended on Colab A100 or RunPod.",
    },
]


def _extra_path() -> str:
    extra = [str(Path.home() / ".local" / "bin")]
    if os.name == "posix":      # desktop launchers often start with a minimal PATH
        extra += ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"]
    cur = [p for p in os.environ.get("PATH", "").split(os.pathsep) if p]
    for b in reversed(extra):
        if b not in cur:
            cur.insert(0, b)
    return os.pathsep.join(cur)


def _which(name: str) -> str | None:
    p = Path(name).expanduser()
    if p.is_absolute() and p.is_file() and os.access(p, os.X_OK):
        return str(p)
    return shutil.which(name, path=_extra_path())


def _http_json(url: str, timeout: float = 0.8) -> tuple[bool, Any]:
    req = urllib.request.Request(url, headers={"User-Agent": "VeilStudio/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status >= 400:
                return False, None
            raw = resp.read()
            try:
                return True, json.loads(raw.decode("utf-8"))
            except Exception:
                return True, raw.decode("utf-8", errors="replace")[:200]
    except Exception:
        return False, None


def _tcp_open(url: str, timeout: float = 0.5) -> bool:
    parsed = urllib.parse.urlparse(url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def has_elevenlabs_key(studio_root: Path = STUDIO_ROOT) -> bool:
    if sound_dept._elevenlabs_key():
        return True
    if os.environ.get("ELEVENLABS_API_KEY", "").strip():
        return True
    candidates = []
    if os.environ.get("VEIL_STUDIO_ENV_FILE"):
        candidates.append(Path(os.environ["VEIL_STUDIO_ENV_FILE"]).expanduser())
    candidates.append(studio_root / ".env")
    for env_path in candidates:
        if not env_path.is_file():
            continue
        try:
            for line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = line.strip()
                if line.startswith("ELEVENLABS_API_KEY=") and line.split("=", 1)[1].strip().strip('"\''):
                    return True
        except OSError:
            continue
    return False


def _total_memory_bytes() -> int:
    """Installed memory on macOS, Windows or any POSIX system. Raises when it cannot be read."""
    if sys.platform == "darwin":
        return int(subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True, timeout=1.5).strip())
    if sys.platform == "win32":
        import ctypes
        kilobytes = ctypes.c_ulonglong()
        if not ctypes.windll.kernel32.GetPhysicallyInstalledSystemMemory(ctypes.byref(kilobytes)):
            raise OSError("Could not read installed memory")
        return kilobytes.value * 1024
    return os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")


def detect_hardware(studio_root: Path = STUDIO_ROOT) -> dict[str, Any]:
    gpu_name = "CPU Only / Unknown GPU"
    vram_gb = 0.0
    vendor = "cpu"

    # 1. NVIDIA via nvidia-smi
    nv = _which("nvidia-smi")
    if nv:
        try:
            out = subprocess.check_output(
                [nv, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                text=True, timeout=2.0, stderr=subprocess.DEVNULL,
            ).strip()
            if out:
                first = out.splitlines()[0].split(",")
                gpu_name = first[0].strip()
                vram_gb = round(float(first[1].strip()) / 1024.0, 1)
                vendor = "nvidia"
        except Exception:
            pass

    # 2. Linux AMD/Intel via DRM sysfs + lspci
    if vendor == "cpu" and sys.platform.startswith("linux"):
        best_bytes = 0
        for p in sorted(Path("/sys/class/drm").glob("card*/device/mem_info_vram_total")):
            try:
                val = int(p.read_text(encoding="utf-8").strip())
                if val > best_bytes:
                    best_bytes = val
            except Exception:
                continue
        if best_bytes > 0:
            vram_gb = round(best_bytes / (1024 ** 3), 1)
            vendor = "amd"
            gpu_name = f"AMD Radeon GPU ({vram_gb:.0f} GB VRAM)"
            lspci = _which("lspci")
            if lspci:
                try:
                    out = subprocess.check_output([lspci], text=True, timeout=2.0, stderr=subprocess.DEVNULL)
                    for line in out.splitlines():
                        if re.search(r"VGA compatible controller|3D controller|Display controller", line, re.I):
                            if "AMD" in line or "ATI" in line or "Radeon" in line:
                                desc = line.split(":", 2)[-1].strip()
                                desc = re.sub(r"\(rev [^)]+\)$", "", desc).strip()
                                desc = desc.replace("Advanced Micro Devices, Inc. [AMD/ATI] ", "AMD ")
                                gpu_name = desc
                                vendor = "amd"
                                break
                            if "Intel" in line:
                                desc = line.split(":", 2)[-1].strip()
                                gpu_name = re.sub(r"\(rev [^)]+\)$", "", desc).strip()
                                vendor = "intel"
                except Exception:
                    pass

    # 3. macOS Apple Silicon unified memory. Intel Macs share no memory with a GPU.
    if vendor == "cpu" and sys.platform == "darwin" and platform.machine() == "arm64":
        try:
            total_mac_gb = round(_total_memory_bytes() / (1024 ** 3), 1)
            gpu_name = f"Apple Silicon Unified ({total_mac_gb:.0f} GB)"
            vram_gb = round(total_mac_gb * 0.70, 1)
            vendor = "apple"
        except Exception:
            pass

    # System RAM
    ram_total_gb = 0.0
    ram_avail_gb = 0.0
    if sys.platform.startswith("linux") and Path("/proc/meminfo").is_file():
        try:
            info = {}
            for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
                parts = line.split()
                if len(parts) >= 2:
                    info[parts[0].rstrip(":")] = int(parts[1])
            ram_total_gb = round(info.get("MemTotal", 0) / (1024 ** 2), 1)
            ram_avail_gb = round(info.get("MemAvailable", 0) / (1024 ** 2), 1)
        except Exception:
            pass
    if ram_total_gb == 0.0:
        try:
            ram_total_gb = round(_total_memory_bytes() / (1024 ** 3), 1)
        except Exception:
            pass

    try:
        disk_free_gb = round(shutil.disk_usage(studio_root).free / (1024 ** 3), 1)
    except OSError:
        disk_free_gb = 0.0

    return {
        "gpu_name": gpu_name,
        "vendor": vendor,
        "vram_gb": vram_gb,
        "ram_total_gb": ram_total_gb,
        "ram_avail_gb": ram_avail_gb,
        "cpu_cores": os.cpu_count() or 1,
        "disk_free_gb": disk_free_gb,
        "os": f"{platform.system()} {platform.machine()}",
    }


def _probe_single_engine(engine_id: str, studio_root: Path) -> dict[str, Any]:
    if engine_id == "blender":
        saved = sound_dept.tool_setting("blender")
        b = (_which(saved) if saved != "blender" else os.environ.get("BLENDER_BIN")) or _which("blender")
        if b and Path(b).is_file():
            detail = "Installed (local $0 Cycles)"
            try:
                out = subprocess.check_output([b, "--version"], text=True, timeout=1.5, stderr=subprocess.DEVNULL)
                first = out.splitlines()[0].strip() if out else ""
                if first:
                    detail = first
            except Exception:
                pass
            return {"id": "blender", "name": "Blender Cycles", "department": "3D & Render",
                    "status": "online", "detail": detail, "endpoint": b}
        return {"id": "blender", "name": "Blender Cycles", "department": "3D & Render",
                "status": "offline", "detail": "Install Blender 4.2+ for local renders", "endpoint": ""}

    if engine_id == "ffmpeg":
        f = sound_dept.find_tool("ffmpeg")
        return {
            "id": "ffmpeg", "name": "FFmpeg Mixer", "department": "Sound & Video",
            "status": "online" if f else "offline",
            "detail": "Local $0 4-track audio mix & video mux" if f else "Install ffmpeg for audio mixing",
            "endpoint": f or "",
        }

    if engine_id == "bloodshot":
        ready = sound_dept.bloodshot_status()
        return {
            "id": "bloodshot", "name": "Bloodshot Titles", "department": "Motion Graphics",
            "status": "online" if ready["ready"] else "offline",
            "detail": "Local $0 title cards, dossiers & lower-thirds" if ready["ready"] else ready["detail"],
            "endpoint": "",
        }

    if engine_id == "acestep":
        base = sound_dept.service_url("acestep")
        ok, props = _http_json(f"{base}/props", timeout=0.8)
        if ok and isinstance(props, dict):
            dit = (props.get("models", {}).get("dit") or ["ACE-Step 1.5"])[0]
            adapters = props.get("adapters") or []
            extra = f" · {len(adapters)} LoRA" if adapters else ""
            return {"id": "acestep", "name": "ACE-Step 1.5", "department": "Score",
                    "status": "online", "detail": f"{dit}{extra}", "endpoint": base}
        return {"id": "acestep", "name": "ACE-Step 1.5", "department": "Score",
                "status": "offline", "detail": f"Not reachable at {base}", "endpoint": base}

    if engine_id == "zonos3":
        base = sound_dept.service_url("zonos3")
        ok, models = _http_json(f"{base}/v1/models", timeout=0.8)
        if ok:
            ok_sp, sp_data = _http_json(f"{base}/v2/speakers", timeout=0.8)
            count = len(sp_data.get("speakers", [])) if ok_sp and isinstance(sp_data, dict) else 0
            detail = f"Local TTS · {count} voices ready" if count else "Local TTS online"
            return {"id": "zonos3", "name": "ZONOS3-Mini", "department": "Voice",
                    "status": "online", "detail": detail, "endpoint": base}
        return {"id": "zonos3", "name": "ZONOS3-Mini", "department": "Voice",
                "status": "offline", "detail": f"Not reachable at {base}", "endpoint": base}

    if engine_id == "mirli":
        base = sound_dept.service_url("mirli")
        if _tcp_open(base, timeout=0.4):
            return {"id": "mirli", "name": "Mirli Sound Studio", "department": "Foley & SFX",
                    "status": "online", "detail": "Local SFX / Foley / Ambience MCP live", "endpoint": base}
        mbin = _which("mirli")
        if mbin:
            return {"id": "mirli", "name": "Mirli Sound Studio", "department": "Foley & SFX",
                    "status": "installed", "detail": "Installed (launch `mirli` to enable live server)", "endpoint": mbin}
        return {"id": "mirli", "name": "Mirli Sound Studio", "department": "Foley & SFX",
                "status": "offline", "detail": "Optional local SFX & ambience studio", "endpoint": base}

    if engine_id == "voicestudio":
        base = sound_dept.service_url("voicestudio")
        if _tcp_open(base, timeout=0.4):
            return {"id": "voicestudio", "name": "VoiceStudio (IndexTTS)", "department": "Voice",
                    "status": "online", "detail": "Local emotional TTS server live", "endpoint": base}
        return {"id": "voicestudio", "name": "VoiceStudio (IndexTTS)", "department": "Voice",
                "status": "offline", "detail": f"Optional local TTS ({base})", "endpoint": base}

    if engine_id == "earshot":
        e = sound_dept.find_tool("earshot")
        return {
            "id": "earshot", "name": "earshot SFX Bank", "department": "Foley & SFX",
            "status": "online" if e else "offline",
            "detail": "252 built-in 48 kHz SFX + audio QA ($0)" if e else "Optional local SFX bank",
            "endpoint": e or "",
        }

    if engine_id == "colab_foley":
        cf = sound_dept.find_tool("colab_foley")
        return {
            "id": "colab_foley", "name": "colab-foley (HunyuanVideo)", "department": "Foley & SFX",
            "status": "installed" if cf else "offline",
            "detail": "Watch-the-video 48 kHz foley on Colab L4/A100" if cf else "Set VEIL_STUDIO_COLAB_FOLEY to enable",
            "endpoint": cf or "",
        }

    if engine_id == "elevenlabs":
        configured = has_elevenlabs_key(studio_root)
        return {
            "id": "elevenlabs", "name": "ElevenLabs API", "department": "Voice & SFX",
            "status": "online" if configured else "offline",
            "detail": "API key configured (TTS + Sound Gen)" if configured else "Set ELEVENLABS_API_KEY in .env",
            "endpoint": "https://api.elevenlabs.io",
        }

    return {"id": engine_id, "name": engine_id, "department": "Other", "status": "offline", "detail": "", "endpoint": ""}


def probe_local_engines(studio_root: Path = STUDIO_ROOT) -> list[dict[str, Any]]:
    ids = ["blender", "ffmpeg", "bloodshot", "acestep", "zonos3", "earshot", "mirli", "colab_foley", "voicestudio", "elevenlabs"]
    with ThreadPoolExecutor(max_workers=len(ids)) as pool:
        results = list(pool.map(lambda eid: _probe_single_engine(eid, studio_root), ids))
    return results


def _fetch_hf_meta(repo: str) -> dict[str, Any]:
    now = time.time()
    cached = _HF_CACHE.get(repo)
    if cached and (now - cached[0]) < _HF_TTL_SECONDS:
        return cached[1]
    url = f"https://huggingface.co/api/models/{urllib.parse.quote(repo, safe='/')}"
    ok, data = _http_json(url, timeout=3.0)
    if ok and isinstance(data, dict):
        card = data.get("cardData") if isinstance(data.get("cardData"), dict) else {}
        meta = {
            "hf_ok": True,
            "hf_downloads": int(data.get("downloads") or 0),
            "hf_likes": int(data.get("likes") or 0),
            "hf_gated": bool(data.get("gated")),
            "hf_license": str(card.get("license") or ""),
            "hf_last_modified": str(data.get("lastModified") or "")[:10],
        }
    else:
        meta = {"hf_ok": False}
    _HF_CACHE[repo] = (now, meta)
    return meta


def recommend_models(
    hw: dict[str, Any],
    engines: list[dict[str, Any]],
    live_hf: bool = False,
) -> list[dict[str, Any]]:
    eng_map = {e["id"]: e["status"] for e in engines}
    vram = float(hw.get("vram_gb") or 0.0)

    hf_meta_map: dict[str, dict[str, Any]] = {}
    if live_hf:
        repos = [m["hf_repo"] for m in MODEL_CATALOG]
        with ThreadPoolExecutor(max_workers=6) as pool:
            for repo, meta in zip(repos, pool.map(_fetch_hf_meta, repos)):
                hf_meta_map[repo] = meta

    recs: list[dict[str, Any]] = []
    for m in MODEL_CATALOG:
        eng_id = m.get("local_engine")
        eng_status = eng_map.get(eng_id, "offline") if eng_id else "offline"
        if eng_status == "online":
            fit, fit_label = "installed", "Installed & Live Locally"
        elif eng_status == "installed" and eng_id == "colab_foley":
            fit, fit_label = "installed", "Ready via Colab Foley"
        elif vram >= m["recommended_vram_gb"]:
            fit, fit_label = "fits", "Fits Your GPU Locally"
        elif vram >= m["min_vram_gb"]:
            fit, fit_label = "tight", "Tight Fit (Use Quant)"
        else:
            fit, fit_label = "colab", "Use Colab L4 / A100"

        entry = {
            **m,
            "hf_url": f"https://huggingface.co/{m['hf_repo']}",
            "fit": fit,
            "fit_label": fit_label,
            "engine_status": eng_status,
        }
        if live_hf:
            meta = hf_meta_map.get(m["hf_repo"], {"hf_ok": False})
            entry.update(meta)
            if meta.get("hf_ok") and meta.get("hf_license") and meta["hf_license"] != "other":
                entry["license"] = meta["hf_license"]
        recs.append(entry)
    return recs


def get_system_report(studio_root: Path = STUDIO_ROOT, live_hf: bool = False) -> dict[str, Any]:
    hw = detect_hardware(studio_root)
    engines = probe_local_engines(studio_root)
    recommendations = recommend_models(hw, engines, live_hf=live_hf)
    online_count = sum(1 for e in engines if e["status"] == "online")
    return {
        "ok": True,
        "hardware": hw,
        "engines": engines,
        "online_count": online_count,
        "recommendations": recommendations,
        "hf_checked": live_hf,
    }


if __name__ == "__main__":
    live = "--live-hf" in sys.argv
    print(json.dumps(get_system_report(STUDIO_ROOT, live_hf=live), indent=2))
