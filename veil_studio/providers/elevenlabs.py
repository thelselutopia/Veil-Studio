"""ElevenLabs speech and sound effects."""
from __future__ import annotations

import re
import time
import urllib.parse

from .base import (FOREIGN_OPTIONS, MIB, PROMPT, SEED, BaseProvider, Field, ProviderError, ProviderInfo, check_cancelled,
                   clean_params, http_call, http_object, readiness)

HOST = "api.elevenlabs.io"
API = f"https://{HOST}/v1"
VOICE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")


class ElevenLabsProvider(BaseProvider):
    info = ProviderInfo(
        id="elevenlabs", title="ElevenLabs", jobs=("voice_lipsync", "audio"),
        modes={"voice_lipsync": ("dialogue",), "audio": ("sfx", "ambience")},
        pricing_tier="byo_api", lane="cloud_api", secret_keys=("ELEVENLABS_API_KEY",),
        config_schema=[
            {"key": "model_id", "label": "Speech model", "type": "text", "default": "eleven_flash_v2_5"},
            {"key": "voices", "label": "Voices", "type": "json", "default": {},
             "help": "Voice names mapped to ElevenLabs voice IDs"},
        ])

    def voices(self, settings=None) -> dict[str, str]:
        """Settings win over VEIL_VOICE_* and ELEVENLABS_VOICE_*, then the stock voices."""
        from scripts import sound_dept
        saved = self.config(settings).get("voices") or {}
        return {**sound_dept.environment_voices(),
                **{sound_dept.voice_name(k): v for k, v in saved.items() if isinstance(v, str) and v}}

    def fields(self, job_type, mode):
        if mode == "dialogue":
            names = tuple(sorted(self.voices())) if self.settings else ()
            return [Field("text", "Line", "textarea", required=True, input=True, max_length=10000),
                    Field("voice", "Voice", default="detective", help="One of: " + ", ".join(names) if names else ""),
                    Field("custom_voice_id", "Custom voice ID"),
                    Field("stability", "Stability", "number", 0.5, min=0, max=1), Field("model", "Speech model"), SEED]
        loop = [] if mode == "ambience" else [Field("loop", "Loop", "boolean", False)]
        return [PROMPT, Field("duration", "Duration (s)", "number", 20 if mode == "ambience" else 5, min=0.5, max=22), *loop]

    def check_ready(self, settings, mode=None):
        return readiness([] if settings.secrets.get("ELEVENLABS_API_KEY") else ["Add an ElevenLabs API key in Settings"])

    def validate_params(self, job_type, mode, params, files):
        mode = self.require(job_type, mode)
        clean = clean_params(self.fields(job_type, mode), params, files,
                             ignore=FOREIGN_OPTIONS | {"mode"})
        if mode == "dialogue":
            self.voice_id(clean)
            clean.setdefault("model", self.config().get("model_id") or "eleven_v4")
            if not VOICE_ID.fullmatch(clean["model"]):
                raise ValueError("Invalid ElevenLabs model name")
        return clean

    def voice_id(self, params) -> str:
        from scripts import sound_dept
        voice = params.get("voice", "detective")
        custom = params.get("custom_voice_id")
        if voice == "custom" and not custom:
            raise ValueError("Custom voice ID is required")
        value = custom or self.voices().get(sound_dept.voice_name(voice))
        if not value or not VOICE_ID.fullmatch(value):
            raise ValueError("Select a valid ElevenLabs voice")
        return value

    def test_connection(self, settings, draft=None):
        key = settings.secrets.get("ELEVENLABS_API_KEY")
        if not key:
            return {"ok": False, "detail": "Add an ElevenLabs API key in Settings", "latency_ms": 0}
        start = time.monotonic()
        plan = http_object(f"{API}/user/subscription", label="ElevenLabs", timeout=10, allowed_hosts=(HOST,),
                           secret_headers={"xi-api-key": key})
        used, limit = plan.get("character_count"), plan.get("character_limit")
        left = f"{max(0, limit - used):,} characters left" if type(used) is int and type(limit) is int else "API key accepted"
        return {"ok": True, "detail": left, "latency_ms": int((time.monotonic() - start) * 1000)}

    def execute(self, job_type, mode, params, ctx):
        mode = self.require(job_type, mode)
        key = ctx.get_secret("ELEVENLABS_API_KEY")
        if not key:
            raise ProviderError("Add an ElevenLabs API key in Settings")
        if mode == "dialogue":
            path = f"text-to-speech/{urllib.parse.quote(self.voice_id(params), safe='')}?output_format=mp3_44100_128"
            payload = {"text": params["text"], "model_id": params["model"],
                       "voice_settings": {"stability": params["stability"], "similarity_boost": 0.75}}
            if "seed" in params:
                payload["seed"] = params["seed"]
        else:
            path = "sound-generation"
            payload = {"text": params["prompt"], "duration_seconds": params["duration"], "prompt_influence": 0.35}
            if mode == "ambience" or params.get("loop"):
                payload.update(loop=True, model_id="eleven_text_to_sound_v2")
        ctx.log("Sending the request to ElevenLabs")
        _, audio = http_call(f"{API}/{path}", label="ElevenLabs", method="POST", payload=payload, timeout=180,
                             headers={"Accept": "audio/mpeg"}, max_bytes=60 * MIB, allowed_hosts=(HOST,),
                             secret_headers={"xi-api-key": key})
        check_cancelled(ctx)
        return [("audio", self.save_media(audio, ctx.output_dir, self.output_stem(f"elevenlabs_{mode}"), "audio"))]
