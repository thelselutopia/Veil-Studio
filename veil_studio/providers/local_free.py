"""Everything that runs on this computer for free."""
from __future__ import annotations

import re
import time
from pathlib import Path

from veil_studio import net_guard
from veil_studio.config import PRESETS, SWAP_SLOTS

from .base import (FOREIGN_OPTIONS, PROMPT, BaseProvider, Field, ProviderError, ProviderInfo, check_cancelled, clean_params,
                   http_call, python, readiness, script_env, service_up, tool_path)

HINTS = {"blender": "Install Blender or set its path", "ffmpeg": "Install FFmpeg or set its path",
         "earshot": "Install earshot or set its path", "sign_rescue": "Install sign-rescue or set its path",
         "colab_previs": "Install colab-previs or set its path"}


def _file(key, label, kind, required=True, aliases=()):
    return Field(key, label, "file", kind=kind, required=required, input=True, aliases=aliases)


def _gain(name, value):
    return Field(f"{name}_db", f"{name.title()} level (dB)", "number", value, min=-36, max=12)


class LocalFreeProvider(BaseProvider):
    cli = True
    mode_aliases = {"rescue_patch": "rescue", "patch": "rescue", "bloodshot": "title_card"}
    info = ProviderInfo(
        id="local_free", title="Local / Free", jobs=("image", "video", "voice_lipsync", "audio", "titles"),
        modes={"image": ("stage_render",), "video": ("rescue", "previs_export"), "voice_lipsync": ("dialogue",),
               "audio": ("sfx", "ambience", "score", "mix"), "titles": ("title_card",)},
        pricing_tier="free_local", lane="local_fast")

    def lane_for(self, job_type, mode=None):
        # Same grouping as the original job queue: these compete for the GPU.
        return "local_blender" if self.canonical_mode(mode) in ("stage_render", "previs_export", "title_card") else "local_fast"

    def fields(self, job_type, mode):
        if mode == "stage_render":
            samples = 24
            if self.settings:
                samples = (self.settings.get_all().get("workspace") or {}).get("default_cycles_samples") or samples
            return [Field("preset", "Set", "select", "office", options=PRESETS),
                    Field("samples", "Samples", "integer", samples, min=1, max=512),
                    Field("overrides", "Materials", "json", input=True), Field("cpu", "Use the CPU", "boolean", False)]
        if mode == "previs_export":
            return [_file("scene_id", "Scene", "scene"), Field("start", "First frame", "integer", 1, min=1, max=10000),
                    Field("end", "Last frame", "integer", 49, min=1, max=10240),
                    Field("width", "Width", "integer", 768, min=256, max=1920),
                    Field("height", "Height", "integer", 512, min=256, max=1088),
                    Field("fps", "Frame rate", "integer", 24, min=8, max=60)]
        if mode == "rescue":
            return [_file("ai_video_id", "AI video", "video", aliases=("video_id",)),
                    _file("clean_plate_id", "Clean plate", "video"),
                    Field("roi", "Sign area (x,y,w,h)", required=True, input=True, max_length=64),
                    Field("feather", "Feather", "integer", 6, min=0, max=64),
                    Field("smooth_alpha", "Smoothing", "number", 0.7, min=0, max=1),
                    Field("color_match", "Match color", "boolean", True)]
        if mode == "dialogue":
            return [Field("text", "Line", "textarea", required=True, input=True), Field("voice", "Voice", max_length=200)]
        if mode == "sfx":
            return [Field("sound_id", "Sound", required=True, input=True, max_length=200),
                    Field("duration", "Duration (s)", "number", min=0.05, max=30),
                    Field("seed", "Seed", "integer", min=0, max=2**31 - 1)]
        if mode == "ambience":
            return [PROMPT, Field("duration", "Duration (s)", "number", 20, min=5, max=60)]
        if mode == "score":
            return [PROMPT, Field("duration", "Duration (s)", "number", 30, min=8, max=180),
                    Field("bpm", "BPM (0 for any)", "integer", 0, min=0, max=240),
                    Field("steps", "Steps", "integer", 8, min=4, max=32),
                    Field("instrumental", "Instrumental", "boolean", True), Field("lyrics", "Lyrics", "textarea"),
                    Field("adapter", "Style adapter", max_length=200)]
        if mode == "mix":
            return [_file("video_id", "Video", "video", False),
                    Field("keep_video_audio", "Keep the video's sound", "boolean", False),
                    *(_file(f"{n}_id", n.title(), "audio", False) for n in ("dialogue", "foley", "ambience", "score")),
                    _gain("dialogue", 0.0), _gain("foley", -2.0), _gain("ambience", -14.0), _gain("score", -12.0)]
        from scripts import bloodshot_card
        return [Field("preset", "Template", "select", next(iter(bloodshot_card.PRESETS)), options=tuple(bloodshot_card.PRESETS)),
                Field("title", "Title", required=True, input=True), Field("subtitle", "Subtitle", input=True),
                Field("case_id", "Case ID", input=True),
                Field("accent_color", "Accent color", "color", bloodshot_card.DEFAULT_ACCENT),
                Field("duration", "Duration (s)", "number", min=0.5, max=60),
                Field("fps", "Frame rate", "select", 30, options=tuple(bloodshot_card.FPS_CHOICES)),
                Field("set", "Template controls", "json", input=True)]

    # -- readiness

    def _missing(self, settings, mode) -> list[str]:
        tools = {"stage_render": ("blender",), "previs_export": ("blender", "colab_previs"), "rescue": ("sign_rescue",),
                 "sfx": ("earshot",), "ambience": ("ffmpeg",), "mix": ("ffmpeg",)}.get(mode, ())
        missing = [HINTS[t] for t in tools if not tool_path(settings, t)]
        if mode in ("ambience", "score") and not service_up(settings.get_service_url("acestep")):
            missing.append("Start ACE-Step or set its URL")
        if mode == "dialogue" and not service_up(settings.get_service_url("zonos3")):
            missing.append("Start ZONOS3 or set its URL")
        if mode == "title_card":
            from scripts import sound_dept
            state = sound_dept.bloodshot_status()
            missing += [] if state["ready"] else [state["detail"]]
        return missing

    def check_ready(self, settings, mode=None):
        if mode:
            return readiness(self._missing(settings, mode))
        states = {m: self._missing(settings, m) for modes in self.info.modes.values() for m in modes}
        missing = list(dict.fromkeys(hint for hints in states.values() for hint in hints))
        able = [m.replace("_", " ") for m, hints in states.items() if not hints]
        return {"ready": bool(able), "missing": missing,
                "detail": "Ready: " + ", ".join(able) if able else "No local tools found. " + "; ".join(missing)}

    def test_connection(self, settings, draft=None):
        start = time.monotonic()
        found = [name for name in ("blender", "ffmpeg", "earshot", "sign_rescue") if tool_path(settings, name)]
        for name, path in (("acestep", "/props"), ("zonos3", "/v1/models")):
            try:
                http_call(settings.get_service_url(name) + path, label=name, timeout=3, allow_private_network=True)
                found.append(name)
            except ProviderError:
                pass
        return {"ok": bool(found), "detail": "Found: " + ", ".join(found) if found else "No local tools found",
                "latency_ms": int((time.monotonic() - start) * 1000)}

    # -- validation

    def validate_params(self, job_type, mode, params, files):
        mode = self.require(job_type, mode)
        fields = self.fields(job_type, mode)
        ignore = FOREIGN_OPTIONS | {"mode"}
        clean = clean_params(fields, params, files, cli=True, ignore=ignore)
        if mode == "stage_render":
            for slot, slug in clean.get("overrides", {}).items():
                if slot not in SWAP_SLOTS or not isinstance(slug, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", slug):
                    raise ValueError("Invalid material override")
        elif mode == "previs_export" and not clean["start"] <= clean["end"] <= clean["start"] + 240:
            raise ValueError("Last frame must be up to 240 frames after the first")
        elif mode == "rescue":
            area = re.fullmatch(r"(\d{1,5}),(\d{1,5}),(\d{1,5}),(\d{1,5})", clean["roi"])
            if not area or int(area[3]) < 4 or int(area[4]) < 4:
                raise ValueError("Sign area must be x,y,w,h with width and height of at least 4 pixels")
        elif mode == "sfx" and (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./-]*", clean["sound_id"]) or ".." in clean["sound_id"]):
            raise ValueError("Select a valid sound")
        elif mode == "mix" and not any(clean.get(f"{n}_id") for n in ("dialogue", "foley", "ambience", "score")):
            raise ValueError("Select at least one audio track to mix")
        elif mode == "title_card":
            self._plan(clean)
        return clean

    @staticmethod
    def _plan(params):
        from scripts import bloodshot_card
        return bloodshot_card.make_plan(params)

    # -- jobs

    def execute(self, job_type, mode, params, ctx):
        mode = self.require(job_type, mode)
        env = script_env(self.settings)
        folder = Path(ctx.output_dir)
        sound = [python(), self.studio_root / "scripts" / "sound_dept.py"]
        if mode in ("dialogue", "ambience", "score"):
            url = self.settings.get_service_url("zonos3" if mode == "dialogue" else "acestep")
            try:
                net_guard.validate_outbound_url(url, allow_private_network=True)
            except net_guard.NetworkPolicyError as exc:
                raise ProviderError(f"Local service blocked: {exc}") from None
        out = lambda prefix, ext: folder / (self.output_stem(prefix) + ext)  # noqa: E731
        path = lambda key: ctx.resolve_file(params[key])  # noqa: E731

        if mode == "stage_render":
            target = out(f"stage_{params['preset']}", ".png")
            argv = [self._tool("blender"), "-b", "--factory-startup", "--disable-autoexec", "--python-exit-code", "1",
                    "-P", self.studio_root / "stage" / "swap_stage.py", "--", "--preset", params["preset"],
                    *(a for slot, slug in params.get("overrides", {}).items() for a in ("--override", f"{slot}={slug}")),
                    "--samples", params["samples"], "--render", target, *(["--cpu"] if params["cpu"] else [])]
            return self.run_cli(ctx, argv, [("render", target)], env)
        if mode == "previs_export":
            target = out("previs", "")
            target.mkdir()
            argv = [self._tool("colab_previs"), "export-previs", path("scene_id"),
                    *(a for key in ("start", "end", "width", "height", "fps") for a in (f"--{key}", params[key])),
                    "-o", target]
            return self.run_cli(ctx, argv, [("clay", target / "clay_previs.mp4"), ("depth", target / "depth_previs.mp4"),
                                            ("clean", target / "clean_plate.mp4")], env)
        if mode == "rescue":
            target = out("rescue_patch", ".mp4")
            argv = [self._tool("sign_rescue"), "patch", "--ai-video", path("ai_video_id"), "--clean-plate",
                    path("clean_plate_id"), "--roi", params["roi"], "--feather", params["feather"], "--smooth-alpha",
                    f"{params['smooth_alpha']:.2f}", "-o", target, *(["--color-match"] if params["color_match"] else [])]
            return self.run_cli(ctx, argv, [("video", target)], env)
        if mode == "dialogue":
            target = out("dialogue", ".wav")
            argv = [*sound, "dialogue", "--engine", "zonos3", "--text", params["text"], "--out", target]
            return self.run_cli(ctx, argv + (["--voice", params["voice"]] if params.get("voice") else []), [("audio", target)], env)
        if mode == "sfx":
            target = out("sfx_" + re.sub(r"[^A-Za-z0-9]+", "_", params["sound_id"]).strip("_")[:40], ".wav")
            argv = [*sound, "sfx-bank", "--sound", params["sound_id"], "--out", target]
            for key, flag in (("duration", "--dur"), ("seed", "--seed")):
                argv += [flag, params[key]] if key in params else []
            return self.run_cli(ctx, argv, [("audio", target)], env)
        if mode == "ambience":
            target = out("ambience", ".wav")
            return self.run_cli(ctx, [*sound, "sfx-gen", "--engine", "acestep", "--prompt", params["prompt"], "--duration",
                                      params["duration"], "--loop", "--out", target], [("audio", target)], env)
        if mode == "score":
            target = out("score", ".mp3")
            argv = [*sound, "score", "--prompt", params["prompt"], "--out", target, "--duration", params["duration"],
                    "--bpm", params["bpm"], "--steps", params["steps"]]
            if params["instrumental"]:
                argv.append("--instrumental")
            elif params.get("lyrics"):
                argv += ["--lyrics", params["lyrics"]]
            return self.run_cli(ctx, argv + (["--adapter", params["adapter"]] if params.get("adapter") else []),
                                [("audio", target)], env)
        if mode == "mix":
            video = params.get("video_id")
            target = out("mix", ".mp4" if video else ".wav")
            argv = [*sound, "mix", "--out", target]
            if video:
                argv += ["--video", path("video_id"), *(["--keep-video-audio"] if params["keep_video_audio"] else [])]
            for name in ("dialogue", "foley", "ambience", "score"):
                if params.get(f"{name}_id"):
                    argv += [f"--{name}", path(f"{name}_id"), f"--{name}-db", params[f"{name}_db"]]
            return self.run_cli(ctx, argv, [("video" if video else "audio", target)], env)
        return self._title(params, ctx, env, folder)

    def _tool(self, name):
        found = tool_path(self.settings, name)
        if not found:
            raise ProviderError(HINTS[name])
        return found

    def _title(self, params, ctx, env, folder):
        from veil_studio.config import CACHE_DIR
        from veil_studio.projects import projects
        plan = self._plan(params)
        check_cancelled(ctx)
        work = projects.workspace_dir(CACHE_DIR / "bloodshot", create=True)
        slug = re.sub(r"[^a-z0-9]+", "_", plan["title"].lower()).strip("_")[:32].strip("_") or "card"
        target = folder / (self.output_stem(f"title_{slug}_{plan['preset']}") + plan["ext"])
        # Values join their flag with "=", so none of them can be read as another option.
        argv = [python(), self.studio_root / "scripts" / "bloodshot_card.py", f"--preset={plan['preset']}",
                f"--title={plan['title']}", f"--accent-color={plan['accent_color']}", f"--duration={plan['duration']}",
                f"--fps={plan['fps']}"]
        argv += [f"--{key.replace('_', '-')}={plan[key]}" for key in ("subtitle", "case_id") if plan.get(key)]
        argv += [f"--set={name}={value}" for name, value in plan["set"].items()]
        return self.run_cli(ctx, [*argv, f"--work-dir={work}", f"--out={target}"], [("video", target)], env)
