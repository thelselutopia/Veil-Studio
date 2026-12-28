#!/usr/bin/env python3
"""Sound Department CLI & helpers for Veil Studio.

Handles:
  - sfx-bank    : Render any of the 252 built-in 48 kHz earshot SFX ($0 local)
  - sfx-gen     : Generate SFX or seamless ambience loops (local ACE-Step $0 or ElevenLabs)
  - video-foley : Watch-the-video 48 kHz synced foley via colab-foley (HunyuanVideo-Foley)
  - score       : Local $0 original scores & music via ACE-Step 1.5 (async /lm + /synth)
  - dialogue    : Clean voice assets via local ZONOS3-Mini ($0) or ElevenLabs v4
  - mix         : Local $0 4-track audio mix & video mux via FFmpeg
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

STUDIO_ROOT = Path(__file__).resolve().parent.parent

DEFAULT_SERVICES = {
    "acestep": "http://127.0.0.1:8085",
    "zonos3": "http://127.0.0.1:1919",
    "mirli": "http://127.0.0.1:17494",
    "voicestudio": "http://127.0.0.1:3900",
}

DEFAULT_VOICES = {
    "detective": "21m00Tcm4TlvDq8ikWAM",
    "witness": "EXAVITQu4vr4xnSDxMaL",
    "narrator": "pNInz6obpgDQGcFmaJgB",
}


# ------------------------------------------------------------------ Live settings

_STORE: Any = None


def use_settings(store: Any) -> None:
    """Share the running server's settings. Pass None to go back to the configuration folder."""
    global _STORE
    _STORE = store


def settings_store() -> Any:
    """The saved Studio settings, or None when there are none to read.

    VEIL_STUDIO_SETTINGS_RESOLVED marks a child whose environment already holds the live values.
    """
    if _STORE is not None:
        return _STORE
    if os.environ.get("VEIL_STUDIO_SETTINGS_RESOLVED"):
        return None
    if str(STUDIO_ROOT) not in sys.path:    # run as a plain script
        sys.path.append(str(STUDIO_ROOT))
    try:
        from veil_studio.settings import SettingsStore
        folder = os.environ.get("VEIL_STUDIO_CONFIG_DIR") or Path.home() / ".config" / "veil-studio"
        return SettingsStore(Path(folder).expanduser(), studio_root=STUDIO_ROOT)
    except (ImportError, OSError, RuntimeError, ValueError):
        return None


def _saved(read: Any) -> Any:
    """One value from the settings. A damaged file must not take the sound tools down."""
    store = settings_store()
    try:
        return read(store) if store is not None else None
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        return None


def service_url(name: str) -> str:
    """Current address of a local service: Settings, then the environment, then the usual port."""
    url = (_saved(lambda store: store.get_service_url(name))
           or os.environ.get(f"VEIL_STUDIO_{name.upper()}_URL") or DEFAULT_SERVICES[name])
    return url.rstrip("/")


def tool_setting(name: str) -> str:
    """Configured command or path for a tool. Falls back to its usual command name."""
    return (_saved(lambda store: store.get_all()["tools"].get(name))
            or os.environ.get(f"VEIL_STUDIO_{name.upper()}") or name.replace("_", "-"))


def find_tool(name: str) -> str | None:
    return _which(tool_setting(name))


def _ffprobe() -> str | None:
    """The ffprobe beside a configured ffmpeg, so both come from the same build."""
    ffmpeg = Path(tool_setting("ffmpeg")).expanduser()
    beside = ffmpeg.with_name("ffprobe" + ffmpeg.suffix)
    return (_which(str(beside)) if ffmpeg.is_absolute() else None) or _which("ffprobe")


def bloodshot_status() -> dict[str, Any]:
    """Title card readiness, using the Bloodshot folder from Settings when one is saved."""
    try:
        from scripts import bloodshot_card
    except ImportError:     # run as a plain script
        import bloodshot_card
    folder = _saved(lambda store: store.get_all()["tools"].get("bloodshot_dir"))
    if not folder:
        return bloodshot_card.status(_extra_path())
    root = Path(folder).expanduser()
    if not bloodshot_card.is_project(root):
        detail = "The Bloodshot folder in Settings is not a Bloodshot project."
    elif not (root / "pkg").is_dir() or not bloodshot_card.has_compiler(root, _extra_path()):
        detail = "Finish the Bloodshot install: run its scripts/bloodshot setup command."
    elif os.name != "posix" or not _which("bash"):
        detail = "Title cards need Linux or macOS with bash."
    elif not find_tool("ffmpeg"):
        detail = "Install ffmpeg so Bloodshot can save video."
    else:
        return {"ready": True, "detail": "Ready"}
    return {"ready": False, "detail": detail}


def __getattr__(name: str) -> str:
    """Older callers read these as constants. They are now looked up on every access."""
    if name in ("ACESTEP_URL", "ZONOS3_URL"):
        return service_url(name.removesuffix("_URL").lower())
    if name == "COLAB_FOLEY_BIN":
        return tool_setting("colab_foley")
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def studio_settings() -> dict[str, str]:
    """The studio's .env file, overridden by the environment, then by a key saved in Settings.

    Empty values are ignored.
    """
    settings: dict[str, str] = {}
    # A file named by VEIL_STUDIO_ENV_FILE wins over the .env beside the studio.
    for name in (str(STUDIO_ROOT / ".env"), os.environ.get("VEIL_STUDIO_ENV_FILE", "")):
        path = Path(name).expanduser()
        if not name or not path.is_file():
            continue
        try:
            lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            continue
        for line in lines:
            key, sep, value = line.strip().removeprefix("export ").partition("=")
            value = value.strip().strip("\"'")
            if sep and value and not key.startswith("#"):
                settings[key.strip()] = value
    settings.update({key: value.strip() for key, value in os.environ.items() if value.strip()})
    key = _saved(lambda store: store.secrets.get("ELEVENLABS_API_KEY"))
    if key:
        settings["ELEVENLABS_API_KEY"] = key
    return settings


def environment_voices() -> dict[str, str]:
    """{voice name: ElevenLabs id}. VEIL_VOICE_<NAME> wins over ELEVENLABS_VOICE_<NAME>.

    Any other <NAME> adds a voice, which is how external packs bring their own.
    """
    voices = dict(DEFAULT_VOICES)
    settings = studio_settings()
    for prefix in ("ELEVENLABS_VOICE_", "VEIL_VOICE_"):
        for key, value in settings.items():
            name = key.removeprefix(prefix).lower()
            if key.startswith(prefix) and name and name != "custom":
                voices[name] = value
    return voices


def elevenlabs_voices() -> dict[str, str]:
    """Voices from the environment, overridden by the ones saved in Settings."""
    saved = _saved(lambda store: store.get_provider_config("elevenlabs").get("voices"))
    saved = saved if isinstance(saved, dict) else {}
    return {**environment_voices(), **{voice_name(k): v for k, v in saved.items() if isinstance(v, str) and v}}


def voice_name(voice: str) -> str:
    """Pack voice ids may contain hyphens, which environment variable names cannot."""
    return voice.lower().replace("-", "_")


class _LiveVoices(Mapping):
    """A dictionary view that is always current, because other modules keep a reference to it."""

    def __getitem__(self, name: str) -> str:
        return elevenlabs_voices()[name]

    def __iter__(self) -> Iterator[str]:
        return iter(elevenlabs_voices())

    def __len__(self) -> int:
        return len(elevenlabs_voices())


ELEVENLABS_VOICES: Mapping[str, str] = _LiveVoices()

# {earshot path: sounds}, so pointing Settings at another copy lists that copy's bank.
_EARSHOT_CACHE: dict[str, list[dict[str, Any]]] = {}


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


def _elevenlabs_key() -> str:
    return studio_settings().get("ELEVENLABS_API_KEY", "")


# ------------------------------------------------------------------ Catalog helpers

def list_earshot_sfx() -> list[dict[str, Any]]:
    bin_path = find_tool("earshot")
    if not bin_path:
        return []
    if bin_path in _EARSHOT_CACHE:
        return _EARSHOT_CACHE[bin_path]
    try:
        out = subprocess.check_output([bin_path, "sfx", "list"], text=True, timeout=5.0, stderr=subprocess.DEVNULL)
    except Exception:
        return []
    items: list[dict[str, Any]] = []
    for line in out.splitlines():
        m = re.match(r"^([a-z0-9_./-]+)\s+([0-9.]+)\s+([0-9.]+)\s+(.*)$", line.strip())
        if not m or m.group(1) == "id":
            continue
        sid, dur, peak, rest = m.groups()
        kinds = rest.split("|", 1)[0].strip()
        items.append({"id": sid, "dur_s": float(dur), "peak_s": float(peak), "kinds": kinds})
    _EARSHOT_CACHE[bin_path] = items
    return items


def list_zonos_voices() -> list[dict[str, Any]]:
    req = urllib.request.Request(f"{service_url('zonos3')}/v2/speakers", headers={"User-Agent": "VeilStudio/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=1.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return []
    raw = data.get("speakers", []) if isinstance(data, dict) else []
    voices = []
    for sp in raw:
        vid = sp.get("id")
        if not vid:
            continue
        label = str(sp.get("label") or sp.get("original_name") or vid)
        scope = str(sp.get("scope") or "default")
        voices.append({"id": vid, "label": label, "scope": scope})
    # Put user/custom voices first, then English, then alphabetical
    def sort_key(v: dict[str, Any]) -> tuple[int, int, str]:
        is_custom = 0 if v["scope"] != "default" else 1
        is_en = 0 if re.search(r"\ben\b|english", v["label"], re.I) else 1
        return (is_custom, is_en, v["label"].lower())
    voices.sort(key=sort_key)
    return voices


def get_acestep_info() -> dict[str, Any]:
    base = service_url("acestep")
    req = urllib.request.Request(f"{base}/props", headers={"User-Agent": "VeilStudio/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=1.0) as resp:
            props = json.loads(resp.read().decode("utf-8"))
        models = props.get("models") or {}
        return {
            "online": True,
            "lm_model": (models.get("lm") or [""])[0],
            "dit_model": (models.get("dit") or [""])[0],
            "adapters": list(props.get("adapters") or []),
            "url": base,
        }
    except Exception:
        return {"online": False, "lm_model": "", "dit_model": "", "adapters": [], "url": base}


def get_sound_catalog() -> dict[str, Any]:
    return {
        "ok": True,
        "earshot_sfx": list_earshot_sfx(),
        "zonos_voices": list_zonos_voices(),
        "acestep": get_acestep_info(),
        "elevenlabs_configured": bool(_elevenlabs_key()),
        "colab_foley_available": bool(find_tool("colab_foley")),
    }


# ------------------------------------------------------------------ ACE-Step async client

def _ace_request(path: str, payload: Any | None = None, timeout: float = 30.0) -> tuple[bytes, str]:
    url = f"{service_url('acestep')}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"User-Agent": "VeilStudio/1.0"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read(), resp.headers.get("Content-Type", "")


def _ace_poll(job_id: str, label: str) -> None:
    t0 = time.time()
    last_print = 0.0
    while True:
        raw, _ = _ace_request(f"/job?id={urllib.parse.quote(job_id)}", timeout=15.0)
        info = json.loads(raw.decode("utf-8"))
        status = str(info.get("status") or "").lower()
        if status == "done":
            print(f"[acestep] {label} finished in {time.time() - t0:.1f}s", flush=True)
            return
        if status in ("failed", "error", "cancelled"):
            err = info.get("error") or status
            raise RuntimeError(f"ACE-Step {label} {status}: {err}")
        if time.time() - last_print >= 3.0:
            print(f"[acestep] {label}: {status or 'running'} ({time.time() - t0:.0f}s)...", flush=True)
            last_print = time.time()
        time.sleep(0.8)


def _extract_audio_from_multipart(body: bytes, content_type: str) -> bytes:
    if not content_type.lower().startswith("multipart/"):
        return body
    m = re.search(r"boundary=([^\s;]+)", content_type, re.I)
    if not m:
        raise RuntimeError("Missing multipart boundary from ACE-Step /synth response")
    boundary = m.group(1).strip('"').encode("ascii")
    delim = b"--" + boundary
    for chunk in body.split(delim):
        if not chunk or chunk.startswith(b"--"):
            continue
        chunk = chunk.lstrip(b"\r\n")
        sep = chunk.find(b"\r\n\r\n")
        if sep < 0:
            continue
        hdr_text = chunk[:sep].decode("utf-8", errors="ignore").lower()
        part_body = chunk[sep + 4:]
        if part_body.endswith(b"\r\n"):
            part_body = part_body[:-2]
        if "content-type: audio/" in hdr_text:
            return part_body
    raise RuntimeError("ACE-Step /synth returned no audio/* part")


def run_acestep_score(
    prompt: str,
    out_path: Path,
    *,
    lyrics: str = "",
    instrumental: bool = True,
    duration: float = 30.0,
    bpm: int = 0,
    adapter: str = "",
    steps: int = 8,
) -> None:
    info = get_acestep_info()
    if not info["online"]:
        raise RuntimeError(f"ACE-Step server is not running at {info['url']}")
    out_fmt = "wav" if out_path.suffix.lower() == ".wav" else "mp3"
    req_body: dict[str, Any] = {
        "caption": prompt,
        "lyrics": "[Instrumental]" if instrumental else (lyrics or ""),
        "duration": float(duration),
        "lm_batch_size": 1,
        "inference_steps": int(steps),
        "guidance_scale": 1.0,
        "shift": 3.0,
    }
    if info["lm_model"]:
        req_body["lm_model"] = info["lm_model"]
    if info["dit_model"]:
        req_body["synth_model"] = info["dit_model"]
    if bpm > 0:
        req_body["bpm"] = int(bpm)
    if adapter and adapter in info["adapters"]:
        req_body["adapter"] = adapter

    print(f"[acestep] Submitting LM plan ({duration:.0f}s, steps={steps})...", flush=True)
    lm_raw, _ = _ace_request("/lm", req_body, timeout=30.0)
    lm_job = json.loads(lm_raw.decode("utf-8"))
    lm_id = str(lm_job["id"])
    _ace_poll(lm_id, "LM")
    res_raw, _ = _ace_request(f"/job?id={urllib.parse.quote(lm_id)}&result=1", timeout=30.0)
    enriched = json.loads(res_raw.decode("utf-8"))
    synth_req = enriched[0] if isinstance(enriched, list) and enriched else req_body
    synth_req["output_format"] = out_fmt
    if adapter and adapter in info["adapters"]:
        synth_req["adapter"] = adapter

    print(f"[acestep] Synthesizing {out_fmt.upper()} on local GPU...", flush=True)
    s_raw, _ = _ace_request("/synth", synth_req, timeout=30.0)
    s_job = json.loads(s_raw.decode("utf-8"))
    s_id = str(s_job["id"])
    _ace_poll(s_id, "Synth")
    audio_raw, ct = _ace_request(f"/job?id={urllib.parse.quote(s_id)}&result=1", timeout=60.0)
    audio_bytes = _extract_audio_from_multipart(audio_raw, ct)
    if len(audio_bytes) < 512:
        raise RuntimeError(f"ACE-Step produced empty audio ({len(audio_bytes)} bytes)")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(audio_bytes)
    print(f"[acestep] Saved {out_path} ({len(audio_bytes):,} bytes)", flush=True)


# ------------------------------------------------------------------ Subcommands

def cmd_sfx_bank(args: argparse.Namespace) -> None:
    eb = find_tool("earshot")
    if not eb:
        raise RuntimeError("earshot CLI not found on PATH")
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = [eb, "sfx", "render", args.sound, "-o", str(out), "--sr", "48000"]
    if args.dur is not None and args.dur > 0:
        cmd.extend(["--dur", str(args.dur)])
    if args.seed is not None:
        cmd.extend(["--seed", str(args.seed)])
    print(f"[sfx-bank] Rendering {args.sound} -> {out.name}", flush=True)
    subprocess.run(cmd, check=True)


def _make_seamless_loop(src: Path, dst: Path) -> None:
    ff = find_tool("ffmpeg")
    fp = _ffprobe()
    if not ff or not fp:
        shutil.copy2(src, dst)
        return
    dur = float(subprocess.check_output(
        [fp, "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(src)],
        text=True,
    ).strip())
    xfade = min(2.0, max(0.3, dur * 0.2))
    half = dur / 2.0
    if dur < 2.5:
        subprocess.run([ff, "-y", "-i", str(src), "-ar", "48000", "-ac", "2", str(dst)], check=True)
        return
    # Split at midpoint and crossfade tail into head for a seamless loop seam
    fc = (
        f"[0:a]atrim=start={half:.3f},asetpts=PTS-STARTPTS[tail];"
        f"[0:a]atrim=end={half:.3f},asetpts=PTS-STARTPTS[head];"
        f"[tail][head]acrossfade=d={xfade:.3f}:c1=tri:c2=tri[out]"
    )
    subprocess.run(
        [ff, "-y", "-i", str(src), "-filter_complex", fc, "-map", "[out]", "-ar", "48000", "-ac", "2", str(dst)],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def cmd_sfx_gen(args: argparse.Namespace) -> None:
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    if args.engine == "acestep":
        caption = f"ambient soundscape, beatless atmospheric room tone, no drums, no percussion, no vocals, {args.prompt}"
        with tempfile.TemporaryDirectory() as td:
            raw = Path(td) / "bed.wav"
            run_acestep_score(caption, raw, instrumental=True, duration=args.duration, steps=8)
            if args.loop:
                print("[ambience] Building seamless equal-power crossfade loop...", flush=True)
                _make_seamless_loop(raw, out)
            else:
                shutil.copy2(raw, out)
        print(f"[ambience] Saved {out}", flush=True)
        return

    # ElevenLabs sound-generation
    key = _elevenlabs_key()
    if not key:
        raise RuntimeError("Missing ELEVENLABS_API_KEY in environment or .env")
    payload: dict[str, Any] = {
        "text": args.prompt,
        "duration_seconds": max(0.5, min(22.0, float(args.duration))),
        "prompt_influence": 0.35,
    }
    req = urllib.request.Request(
        "https://api.elevenlabs.io/v1/sound-generation",
        data=json.dumps(payload).encode("utf-8"),
        headers={"xi-api-key": key, "Content-Type": "application/json", "Accept": "audio/mpeg"},
        method="POST",
    )
    print(f"[elevenlabs-sfx] Generating {payload['duration_seconds']:.1f}s sound...", flush=True)
    try:
        with urllib.request.urlopen(req, timeout=60.0) as resp:
            audio = resp.read()
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"ElevenLabs SFX failed (HTTP {exc.code})") from None
    if args.loop:
        with tempfile.TemporaryDirectory() as td:
            raw = Path(td) / "raw.mp3"
            raw.write_bytes(audio)
            _make_seamless_loop(raw, out)
    else:
        out.write_bytes(audio)
    print(f"[elevenlabs-sfx] Saved {out} ({out.stat().st_size:,} bytes)", flush=True)


def cmd_video_foley(args: argparse.Namespace) -> None:
    cf = find_tool("colab_foley")
    if not cf:
        raise RuntimeError(f"colab-foley CLI not found ({tool_setting('colab_foley')})")
    video = Path(args.video)
    out_wav = Path(args.out_wav)
    out_mp4 = Path(args.out_mp4)
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        cmd = [cf, "generate", str(video), "-o", td, "--gpu", args.gpu]
        if args.prompt:
            cmd.extend(["-p", args.prompt])
        if args.xl:
            cmd.append("--xl")
        if args.keep_alive:
            cmd.append("--keep-alive")
        print(f"[colab-foley] Running HunyuanVideo-Foley on Colab {args.gpu}...", flush=True)
        subprocess.run(cmd, check=True)
        wavs = sorted(Path(td).glob("*_foley.wav"))
        mp4s = sorted(Path(td).glob("*_foley.mp4"))
        if wavs:
            shutil.copy2(wavs[0], out_wav)
            print(f"[colab-foley] Saved {out_wav}", flush=True)
        if mp4s:
            shutil.copy2(mp4s[0], out_mp4)
            print(f"[colab-foley] Saved {out_mp4}", flush=True)
        if not wavs and not mp4s:
            raise RuntimeError("colab-foley completed without producing *_foley.wav or *_foley.mp4")


def cmd_score(args: argparse.Namespace) -> None:
    run_acestep_score(
        args.prompt,
        Path(args.out),
        lyrics=args.lyrics or "",
        instrumental=bool(args.instrumental),
        duration=float(args.duration),
        bpm=int(args.bpm),
        adapter=args.adapter or "",
        steps=int(args.steps),
    )


def cmd_dialogue(args: argparse.Namespace) -> None:
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    if args.engine == "zonos3":
        payload: dict[str, Any] = {
            "model": "zonos3",
            "input": args.text,
            "response_format": "wav",
        }
        if args.voice:
            payload["voice"] = args.voice
        print(f"[zonos3] Synthesizing local WAV on the local GPU...", flush=True)
        req = urllib.request.Request(
            f"{service_url('zonos3')}/v1/audio/speech",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "User-Agent": "VeilStudio/1.0"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=120.0) as resp:
                wav = resp.read()
        except urllib.error.HTTPError as exc:
            msg = exc.read().decode("utf-8", errors="ignore")[:240]
            raise RuntimeError(f"ZONOS3 synthesis failed (HTTP {exc.code}): {msg}") from None
        if not wav.startswith(b"RIFF"):
            raise RuntimeError("ZONOS3 did not return a valid RIFF WAV")
        out.write_bytes(wav)
        print(f"[zonos3] Saved {out} ({len(wav):,} bytes)", flush=True)
        return

    # ElevenLabs v4 TTS
    key = _elevenlabs_key()
    if not key:
        raise RuntimeError("Missing ELEVENLABS_API_KEY in environment or .env")
    vid = args.custom_voice_id if args.voice == "custom" else ELEVENLABS_VOICES.get(
        voice_name(args.voice or "detective"), args.voice)
    if not vid:
        raise RuntimeError("No valid ElevenLabs voice ID specified")
    payload = {
        "text": args.text,
        "model_id": "eleven_v4",
        "voice_settings": {"stability": float(args.stability), "similarity_boost": 0.75},
    }
    req = urllib.request.Request(
        f"https://api.elevenlabs.io/v1/text-to-speech/{urllib.parse.quote(vid)}?output_format=mp3_44100_192",
        data=json.dumps(payload).encode("utf-8"),
        headers={"xi-api-key": key, "Content-Type": "application/json", "Accept": "audio/mpeg"},
        method="POST",
    )
    print("[elevenlabs] Synthesizing dialogue MP3...", flush=True)
    try:
        with urllib.request.urlopen(req, timeout=60.0) as resp:
            audio = resp.read()
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"ElevenLabs TTS failed (HTTP {exc.code})") from None
    out.write_bytes(audio)
    print(f"[elevenlabs] Saved {out} ({len(audio):,} bytes)", flush=True)


def _probe_duration(path: Path) -> float:
    fp = _ffprobe()
    if not fp:
        return 10.0
    out = subprocess.check_output(
        [fp, "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)],
        text=True,
    ).strip()
    return max(0.5, float(out))


def _has_audio_stream(path: Path) -> bool:
    fp = _ffprobe()
    if not fp:
        return False
    out = subprocess.check_output(
        [fp, "-v", "error", "-select_streams", "a", "-show_entries", "stream=index", "-of", "csv=p=0", str(path)],
        text=True,
    ).strip()
    return bool(out)


def cmd_mix(args: argparse.Namespace) -> None:
    ff = find_tool("ffmpeg")
    if not ff:
        raise RuntimeError("ffmpeg not found on PATH")
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)

    video = Path(args.video) if args.video else None
    fg_tracks: list[tuple[str, Path, float]] = []
    bed_tracks: list[tuple[str, Path, float]] = []
    if args.dialogue:
        fg_tracks.append(("dialogue", Path(args.dialogue), float(args.dialogue_db)))
    if args.foley:
        fg_tracks.append(("foley", Path(args.foley), float(args.foley_db)))
    if args.ambience:
        bed_tracks.append(("ambience", Path(args.ambience), float(args.ambience_db)))
    if args.score:
        bed_tracks.append(("score", Path(args.score), float(args.score_db)))

    if not fg_tracks and not bed_tracks:
        raise RuntimeError("Select at least one audio track (dialogue, foley, ambience, or score)")

    if video:
        target_dur = _probe_duration(video)
    elif fg_tracks:
        target_dur = max(_probe_duration(p) for _, p, _ in fg_tracks)
    else:
        target_dur = max(_probe_duration(p) for _, p, _ in bed_tracks)

    cmd = [ff, "-y"]
    filters: list[str] = []
    mix_labels: list[str] = []
    idx = 0

    if video:
        cmd.extend(["-i", str(video)])
        if args.keep_video_audio and _has_audio_stream(video):
            lbl = f"a_vid"
            filters.append(f"[{idx}:a]aresample=48000,aformat=channel_layouts=stereo[{lbl}]")
            mix_labels.append(f"[{lbl}]")
        idx += 1

    for name, p, db in fg_tracks:
        cmd.extend(["-i", str(p)])
        lbl = f"a_{name}"
        filters.append(f"[{idx}:a]aresample=48000,aformat=channel_layouts=stereo,volume={db:.1f}dB[{lbl}]")
        mix_labels.append(f"[{lbl}]")
        idx += 1

    fade_out_d = min(1.5, target_dur * 0.2)
    fade_out_st = max(0.0, target_dur - fade_out_d)
    for name, p, db in bed_tracks:
        cmd.extend(["-stream_loop", "-1", "-i", str(p)])
        lbl = f"a_{name}"
        filters.append(
            f"[{idx}:a]aresample=48000,aformat=channel_layouts=stereo,"
            f"atrim=0:{target_dur:.3f},asetpts=PTS-STARTPTS,"
            f"afade=t=in:st=0:d=0.35,afade=t=out:st={fade_out_st:.3f}:d={fade_out_d:.3f},"
            f"volume={db:.1f}dB[{lbl}]"
        )
        mix_labels.append(f"[{lbl}]")
        idx += 1

    if len(mix_labels) == 1:
        filters.append(f"{mix_labels[0]}alimiter=limit=0.95[aout]")
    else:
        filters.append(
            f"{''.join(mix_labels)}amix=inputs={len(mix_labels)}:duration=longest:normalize=0,"
            f"alimiter=limit=0.95[aout]"
        )

    cmd.extend(["-filter_complex", ";".join(filters)])
    if video:
        cmd.extend([
            "-map", "0:v:0", "-map", "[aout]",
            "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
            "-shortest", "-movflags", "+faststart", str(out),
        ])
    else:
        cmd.extend(["-map", "[aout]", "-c:a", "pcm_s16le", "-ar", "48000", str(out)])

    print(f"[mix] Mixing {len(mix_labels)} track(s) ({target_dur:.1f}s) -> {out.name}", flush=True)
    subprocess.run(cmd, check=True)
    print(f"[mix] Saved {out} ({out.stat().st_size:,} bytes)", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser(description="Veil Studio Sound Department CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_bank = sub.add_parser("sfx-bank")
    p_bank.add_argument("--sound", required=True)
    p_bank.add_argument("--out", required=True)
    p_bank.add_argument("--dur", type=float, default=None)
    p_bank.add_argument("--seed", type=int, default=None)

    p_gen = sub.add_parser("sfx-gen")
    p_gen.add_argument("--engine", choices=("acestep", "elevenlabs"), default="acestep")
    p_gen.add_argument("--prompt", required=True)
    p_gen.add_argument("--out", required=True)
    p_gen.add_argument("--duration", type=float, default=15.0)
    p_gen.add_argument("--loop", action="store_true")

    p_vf = sub.add_parser("video-foley")
    p_vf.add_argument("--video", required=True)
    p_vf.add_argument("--prompt", default="")
    p_vf.add_argument("--out-wav", required=True)
    p_vf.add_argument("--out-mp4", required=True)
    p_vf.add_argument("--gpu", choices=("L4", "A100"), default="L4")
    p_vf.add_argument("--xl", action="store_true")
    p_vf.add_argument("--keep-alive", action="store_true")

    p_sc = sub.add_parser("score")
    p_sc.add_argument("--prompt", required=True)
    p_sc.add_argument("--out", required=True)
    p_sc.add_argument("--lyrics", default="")
    p_sc.add_argument("--instrumental", action="store_true")
    p_sc.add_argument("--duration", type=float, default=30.0)
    p_sc.add_argument("--bpm", type=int, default=0)
    p_sc.add_argument("--adapter", default="")
    p_sc.add_argument("--steps", type=int, default=8)

    p_dl = sub.add_parser("dialogue")
    p_dl.add_argument("--engine", choices=("zonos3", "elevenlabs"), default="zonos3")
    p_dl.add_argument("--text", required=True)
    p_dl.add_argument("--out", required=True)
    p_dl.add_argument("--voice", default="")
    p_dl.add_argument("--custom-voice-id", default="")
    p_dl.add_argument("--stability", type=float, default=0.5)

    p_mx = sub.add_parser("mix")
    p_mx.add_argument("--out", required=True)
    p_mx.add_argument("--video", default="")
    p_mx.add_argument("--keep-video-audio", action="store_true")
    p_mx.add_argument("--dialogue", default="")
    p_mx.add_argument("--dialogue-db", type=float, default=0.0)
    p_mx.add_argument("--foley", default="")
    p_mx.add_argument("--foley-db", type=float, default=-2.0)
    p_mx.add_argument("--ambience", default="")
    p_mx.add_argument("--ambience-db", type=float, default=-14.0)
    p_mx.add_argument("--score", default="")
    p_mx.add_argument("--score-db", type=float, default=-12.0)

    args = ap.parse_args()
    dispatch = {
        "sfx-bank": cmd_sfx_bank,
        "sfx-gen": cmd_sfx_gen,
        "video-foley": cmd_video_foley,
        "score": cmd_score,
        "dialogue": cmd_dialogue,
        "mix": cmd_mix,
    }
    dispatch[args.cmd](args)


if __name__ == "__main__":
    main()
