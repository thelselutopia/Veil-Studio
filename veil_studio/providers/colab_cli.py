"""Google Colab GPUs through the existing command-line runners."""
from __future__ import annotations

import re
import subprocess
import time
from dataclasses import replace
from pathlib import Path

from veil_studio.config import ALPHA_GPUS, ENGINES, PREVIS_GPUS, runtime_env

from .base import (FILENAME, PROMPT, SAVE_AS, BaseProvider, Field, ProviderError, ProviderInfo, check_destination, clean_params,
                   image_folder, python, readiness, script_env, tool_path)

SIZES = {"16:9": (1344, 768), "3:2": (1248, 832), "1:1": (1024, 1024), "3:4": (896, 1152), "21:9": (1664, 768)}
TOOLS = {"generate": ("colab", "colab_ideogram"), "relight": ("colab", "colab_ideogram"), "animate": ("colab",),
         "previs_render": ("colab", "colab_previs"), "rescue": ("colab", "sign_rescue"), "lipsync": ("colab",),
         "video_foley": ("colab", "colab_foley")}
KEEP = Field("keep_session", "Keep the GPU running", "boolean", False)
REUSE = Field("reuse_session", "Reuse the running GPU", "boolean", False)
LORA = Field("lora", "Style", "select", "none", options=("none", "realism-engine"))
IGNORE = {"mode", "engine", "duration", "aspect", "resolution"}


def _gpu(default, *options):
    return Field("gpu", "GPU", "select", default, options=options)


def _file(key, label, kind="image", required=True, aliases=()):
    return Field(key, label, "file", kind=kind, required=required, input=True, aliases=aliases)


class ColabCliProvider(BaseProvider):
    cli = True
    mode_aliases = {"speak": "lipsync", "rescue_alpha": "rescue", "alpha": "rescue"}
    info = ProviderInfo(
        id="colab_cli", title="Colab CLI", jobs=("image", "video", "voice_lipsync", "audio"),
        modes={"image": ("generate", "relight"), "video": ("animate", "previs_render", "rescue"),
               "voice_lipsync": ("lipsync",), "audio": ("video_foley",)},
        pricing_tier="byo_gpu", lane="cloud_colab",
        config_schema=[{"key": "r2_bucket", "label": "R2 model bucket", "type": "text", "default": ""}])

    def fields(self, job_type, mode):
        steps = Field("steps", "Steps", "integer", 12, min=4, max=30)
        seed = Field("seed", "Seed", "integer", min=0, max=2**64 - 2)
        if mode == "generate":
            return [PROMPT, Field("ref_ids", "Reference images", "files", max=3, input=True), SAVE_AS, FILENAME,
                    Field("aspect", "Aspect", "select", "16:9", options=tuple(SIZES)), _gpu("L4", "L4", "A100"), steps,
                    replace(LORA, default="realism-engine"), KEEP]
        if mode == "relight":
            return [PROMPT, _file("source_id", "Source render"),
                    Field("ref_ids", "Cast references", "files", max=4, input=True),
                    Field("no_snapback", "Keep the new lighting", "boolean", True), _gpu("L4", "L4", "A100"), steps, LORA, KEEP]
        if mode == "animate":
            return [PROMPT, _file("first_frame_id", "First frame"), _file("last_frame_id", "Last frame", required=False),
                    Field("engine", "Engine", "select", "turbo8", options=("turbo8", "turbo4", "dwd")),
                    Field("duration", "Duration (s)", "number", 4.5, min=2, max=8), _gpu("A100", "A100", "G4", "H100"),
                    seed, KEEP, REUSE]
        if mode == "previs_render":
            return [PROMPT, _file("control_video_id", "Control video", "video", aliases=("video_id",)),
                    _file("first_frame_id", "First frame", required=False),
                    Field("engine", "Engine", "select", ENGINES[0], options=ENGINES), _gpu("L4", *PREVIS_GPUS),
                    Field("negative", "Negative prompt"), Field("frames", "Frames", "integer", min=9, max=241),
                    Field("steps", "Steps", "integer", min=4, max=60), seed, KEEP, REUSE]
        if mode == "rescue":
            return [_file("ai_video_id", "AI video", "video", aliases=("video_id",)),
                    _file("clean_plate_id", "Clean plate", "video"), _gpu("L4", *ALPHA_GPUS),
                    Field("feather", "Feather", "integer", 4, min=0, max=64),
                    Field("shadow_band", "Shadow band", "integer", 12, min=0, max=128), KEEP, REUSE]
        if mode == "lipsync":
            return [_file("image_id", "Speaker still"), _file("audio_id", "Recording", "audio", False),
                    Field("text", "Line", "textarea", input=True), PROMPT, Field("voice", "Voice"),
                    Field("custom_voice_id", "Custom voice ID"),
                    Field("stability", "Stability", "number", 0.5, min=0.2, max=0.9), _gpu("A100", "A100", "G4", "L4"),
                    seed, KEEP, REUSE]
        return [_file("video_id", "Video", "video"), Field("prompt", "Prompt", "textarea", input=True),
                _gpu("L4", "L4", "A100"), Field("xl", "Larger model", "boolean", False),
                Field("keep_alive", "Keep the GPU running", "boolean", False, aliases=("keep_session",))]

    def _missing(self, settings, mode):
        return [f"Install {t.replace('_', '-')} or set its path in Settings" for t in TOOLS[mode] if not tool_path(settings, t)]

    def check_ready(self, settings, mode=None):
        if mode:
            return readiness(self._missing(settings, mode))
        # The colab command alone can already animate, so the other runners are optional extras.
        missing = list(dict.fromkeys(h for m in TOOLS for h in self._missing(settings, m)))
        ready = bool(tool_path(settings, "colab"))
        return {"ready": ready, "detail": "Ready" if not missing else "; ".join(missing), "missing": missing}

    def test_connection(self, settings, draft=None):
        binary = tool_path(settings, "colab")
        if not binary:
            return {"ok": False, "detail": "Install the colab command or set its path in Settings", "latency_ms": 0}
        start = time.monotonic()
        try:
            done = subprocess.run([binary, "usage"], capture_output=True, text=True, errors="replace", timeout=10,
                                  env=runtime_env(), stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            return {"ok": False, "detail": "The colab command did not answer", "latency_ms": 0}
        text = (done.stdout or "") + (done.stderr or "")
        balance = re.search(r"Current balance:\s*([0-9]+(?:\.[0-9]+)?)", text)
        active = re.search(r"Active assignments:\s*([0-9]+)", text)
        ok = done.returncode == 0
        detail = (f"{balance[1]} compute units left, {active[1] if active else 0} GPUs active" if ok and balance
                  else "Signed in" if ok else "Colab usage check failed. Sign in with the colab command")
        return {"ok": ok, "detail": detail, "latency_ms": int((time.monotonic() - start) * 1000)}

    def validate_params(self, job_type, mode, params, files):
        mode = self.require(job_type, mode)
        if isinstance(params, dict) and params.get("lora") == "":       # the original form's "no style"
            params = {**params, "lora": "none"}
        clean = clean_params(self.fields(job_type, mode), params, files, cli=True, ignore=IGNORE)
        if mode == "generate":
            check_destination(clean)
        elif mode == "lipsync":
            if bool(clean.get("audio_id")) == bool(clean.get("text")):
                raise ValueError("Choose either a recording or a dialogue line")
            if clean.get("text"):
                from scripts import colab_lipsync
                clean.setdefault("voice", "detective")
                colab_lipsync.voice_id(clean["voice"], clean.get("custom_voice_id"), clean["stability"])
                if not self.settings.secrets.get("ELEVENLABS_API_KEY"):
                    raise ValueError("Speaking a typed line needs an ElevenLabs API key. Add one or choose a recording")
        return clean

    # -- jobs

    def _env(self, ctx, voice=False):
        env = script_env(self.settings)
        if bucket := self.config().get("r2_bucket"):
            env["VEIL_STUDIO_R2_BUCKET"] = bucket
        if voice:
            # The key reaches this one process through its environment and is never an argument.
            env["ELEVENLABS_API_KEY"] = ctx.get_secret("ELEVENLABS_API_KEY") or ""
            from scripts import sound_dept
            env.update({f"VEIL_VOICE_{name.upper()}": vid for name, vid in sound_dept.elevenlabs_voices().items()})
        return env

    def _tool(self, name):
        found = tool_path(self.settings, name)
        if not found:
            raise ProviderError(f"Install {name.replace('_', '-')} or set its path in Settings")
        return found

    def execute(self, job_type, mode, params, ctx):
        mode = self.require(job_type, mode)
        folder = Path(ctx.output_dir)
        out = lambda prefix, ext: folder / (self.output_stem(prefix) + ext)  # noqa: E731
        path = lambda key: ctx.resolve_file(params[key])  # noqa: E731
        given = lambda key, flag: [flag, params[key]] if params.get(key) is not None else []  # noqa: E731
        session = [f"--{k.replace('_', '-')}" for k in ("keep_session", "reuse_session") if params.get(k)]
        env = self._env(ctx, mode == "lipsync" and bool(params.get("text")))

        if mode in ("generate", "relight"):
            refs = [ctx.resolve_file(fid) for fid in params.get("ref_ids") or []]
            if mode == "relight":
                refs.insert(0, path("source_id"))
            argv = [self._tool("colab_ideogram")]
            if refs:
                argv += ["edit", refs[0], params["prompt"], *(a for r in refs[1:] for a in ("--ref", r))]
                argv += ["--no-snapback"] if params.get("no_snapback", True) else []
            else:
                width, height = SIZES[params["aspect"]]
                argv += ["t2i", params["prompt"], "--width", width, "--height", height]
            place, name = image_folder(ctx, params)
            target = place / ((name or self.output_stem("gen" if mode == "generate" else "relight")) + ".png")
            if target.exists():
                target = target.with_name(self.output_stem(target.stem) + ".png")
            argv += [*(["--lora", params["lora"]] if params["lora"] != "none" else []), "--steps", params["steps"], "--gpu", params["gpu"], *session, "-o", target]
            return self.run_cli(ctx, argv, [("image", target)], env)
        if mode == "animate":
            target = out("h3_i2v", ".mp4")
            argv = [python(), self.studio_root / "scripts" / "colab_h3_i2v.py", "--first-frame", path("first_frame_id")]
            argv += ["--last-frame", path("last_frame_id")] if params.get("last_frame_id") else []
            argv += ["--prompt", params["prompt"], "--engine", params["engine"], "--duration", params["duration"],
                     "--gpu", params["gpu"], *given("seed", "--seed")]
            return self.run_cli(ctx, [*argv, *session, "-o", target], [("video", target)], env)
        if mode == "previs_render":
            target = out(f"previs_{params['engine']}", ".mp4")
            argv = [self._tool("colab_previs"), "render", "--engine", params["engine"], "--control-video",
                    path("control_video_id"), "--prompt", params["prompt"], "--gpu", params["gpu"], "-o", target]
            argv += ["--first-frame", path("first_frame_id")] if params.get("first_frame_id") else []
            for key in ("negative", "frames", "steps", "seed"):
                argv += given(key, f"--{key}")
            return self.run_cli(ctx, argv + session, [("video", target)], env)
        if mode == "rescue":
            target, matte = out("rescue_alpha", ".mp4"), out("rescue_matte", ".mp4")
            argv = [self._tool("sign_rescue"), "alpha-comp", "--ai-video", path("ai_video_id"), "--clean-plate",
                    path("clean_plate_id"), "--gpu", params["gpu"], "--feather", params["feather"], "--shadow-band",
                    params["shadow_band"], "--matte-out", matte, "-o", target]
            return self.run_cli(ctx, argv + session, [("video", target), ("matte", matte)], env)
        if mode == "lipsync":
            target = out("lipsync", ".mp4")
            argv = [python(), self.studio_root / "scripts" / "colab_lipsync.py", "--image", path("image_id")]
            if params.get("text"):
                argv += ["--text", params["text"], "--voice", params["voice"], "--stability", params["stability"],
                         *given("custom_voice_id", "--custom-voice-id")]
            else:
                argv += ["--audio", path("audio_id")]
            argv += ["--prompt", params["prompt"], "--gpu", params["gpu"], *given("seed", "--seed")]
            return self.run_cli(ctx, [*argv, *session, "-o", target], [("video", target)], env)
        wav = out("foley", ".wav")
        clip = wav.with_suffix(".mp4")
        argv = [python(), self.studio_root / "scripts" / "sound_dept.py", "video-foley", "--video", path("video_id"),
                "--out-wav", wav, "--out-mp4", clip, "--gpu", params["gpu"], *given("prompt", "--prompt")]
        argv += [f for f, on in (("--xl", params["xl"]), ("--keep-alive", params["keep_alive"])) if on]
        return self.run_cli(ctx, argv, [("video", clip), ("audio", wav)], env)
