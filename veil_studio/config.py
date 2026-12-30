from __future__ import annotations
import os
from pathlib import Path
STUDIO_ROOT = Path(__file__).resolve().parent.parent
WORKSPACE = Path(os.getenv("VEIL_STUDIO_WORKSPACE", STUDIO_ROOT / "workspace")).expanduser().resolve()
CONFIG_DIR = Path(os.getenv("VEIL_STUDIO_CONFIG_DIR", Path.home() / ".config/veil-studio")).expanduser()
UPLOADS_DIR = WORKSPACE / "uploads"
RENDERS_DIR = WORKSPACE / "renders"
PREVIS_DIR = WORKSPACE / "previs"
OUTPUTS_DIR = WORKSPACE / "outputs"
CACHE_DIR = WORKSPACE / "cache"
SCENES_DIR = WORKSPACE / "scenes"
CAST_REFS_DIR = Path(os.environ.get("VEIL_STUDIO_CAST_REFS_DIR", str(WORKSPACE / "cast_refs")))

COLAB_H3 = STUDIO_ROOT / "scripts" / "colab_h3_i2v.py"
COLAB_LIPSYNC = STUDIO_ROOT / "scripts" / "colab_lipsync.py"
BLOODSHOT_SCRIPT = STUDIO_ROOT / "scripts" / "bloodshot_card.py"
SOUND_SCRIPT = STUDIO_ROOT / "scripts" / "sound_dept.py"
STAGE_BLEND = STUDIO_ROOT / "stage" / "uv_soundstage.blend"
SWAP_SCRIPT = STUDIO_ROOT / "stage" / "swap_stage.py"
COMPOSE_SCRIPT = STUDIO_ROOT / "stage" / "compose_scene.py"
MANIFEST_PATH = STUDIO_ROOT / "viewer" / "manifest.json"

MAX_UPLOAD_BYTES = 250 * 1024 * 1024  # 250 MiB
MAX_JSON_BYTES = 256 * 1024

VIDEO_EXTS = {".mp4", ".mov", ".webm", ".mkv", ".m4v", ".avi"}
AUDIO_EXTS = {".wav", ".mp3", ".flac", ".ogg", ".m4a"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
SCENE_EXTS = {".blend", ".glb"}
ALLOWED_MEDIA_EXTS = VIDEO_EXTS | AUDIO_EXTS | IMAGE_EXTS | SCENE_EXTS

PRESETS = ("office", "apartment", "diner", "restaurant",
           "precinct", "alley", "el_underpass")
SWAP_SLOTS = ("wall_interior", "wall_exterior", "floor_main", "ceiling_main", "trim_wood")
ENGINES = ("ltx-layout", "h3-controlnet")
PREVIS_GPUS = ("L4", "A100", "G4", "H100", "T4")
ALPHA_GPUS = ("L4", "A100")


def ensure_dirs() -> None:
    from .projects import projects

    WORKSPACE.mkdir(parents=True, exist_ok=True)
    for d in (UPLOADS_DIR, RENDERS_DIR, PREVIS_DIR, OUTPUTS_DIR, CACHE_DIR, SCENES_DIR, CAST_REFS_DIR):
        projects.workspace_dir(d, create=True)


def runtime_env() -> dict[str, str]:
    env = os.environ.copy()
    extra_bins = [
        str(Path.home() / ".local" / "bin"),
        "/usr/local/bin",
        "/usr/bin",
        "/bin",
    ]
    current = env.get("PATH", "")
    parts = [p for p in current.split(os.pathsep) if p]
    for b in reversed(extra_bins if os.name == "posix" else []):
        if b not in parts:
            parts.insert(0, b)
    env["PATH"] = os.pathsep.join(parts)
    env["PYTHONUNBUFFERED"] = "1"
    return env


def get_settings():
    from .settings import SettingsStore

    directory = Path(os.getenv("VEIL_STUDIO_CONFIG_DIR", CONFIG_DIR)).expanduser()
    env_file = os.getenv("VEIL_STUDIO_ENV_FILE")
    return SettingsStore(directory, Path(env_file) if env_file else None, STUDIO_ROOT)


def get_tool_path(name: str) -> str | None:
    return get_settings().get_tool_path(name)


def get_service_url(name: str) -> str:
    return get_settings().get_service_url(name)


def __getattr__(name):
    # Resolve legacy module attributes each time callers access config.NAME.
    if name in {"COLAB_PREVIS", "COLAB_IDEOGRAM", "SIGN_RESCUE"}:
        return Path(get_tool_path(name.lower()) or name.lower().replace("_", "-"))
    if name == "COLAB_CTL":
        value = get_tool_path("colab")
        return Path(value) if value else None
    raise AttributeError(name)
