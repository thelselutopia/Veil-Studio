"""Google Gemini: Omni video, native images and talking clips with one API key."""
from __future__ import annotations

import base64
import json
import math
import os
import re
import stat
import tempfile
import time
import urllib.parse
from dataclasses import replace
from pathlib import Path

from .base import (FILENAME, FOREIGN_OPTIONS, MAX_INPUT_BYTES, MAX_JSON_MEDIA_BYTES, MIB, PROMPT, SAVE_AS, BaseProvider,
                   Field, ProviderError, ProviderInfo, RemoteCancel, check_cancelled, check_destination, clean_params,
                   decode_media, defaults, http_object, image_folder, poll, read_input, readiness)

HOST = "generativelanguage.googleapis.com"
API = f"https://{HOST}/v1beta"
VIDEO_MODEL = "gemini-omni-1.2-flash"
IMAGE_MODEL = "gemini-nano-banana-3"
IMAGEN_MODEL = "imagen-3.0-generate-002"
RESOLUTIONS = ("360p", "720p", "1080p", "4k")
VIDEO_ASPECTS = ("16:9", "9:16")
IMAGE_ASPECTS = ("16:9", "9:16", "1:1", "4:3", "3:4", "3:2", "2:3", "5:4", "4:5", "21:9")
IMAGEN_ASPECTS = ("16:9", "9:16", "1:1", "4:3", "3:4")
# Consumer keys accept only the text categories. The image_* ones return 400.
SAFETY_CATEGORIES = ("hate_speech", "dangerous_content", "harassment", "sexually_explicit")
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
INTERACTION = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:=-]{0,255}")

MODEL_FIELD = Field("model", "Model", max_length=128, help="Leave empty to use the model from Settings")
DURATION = Field("duration", "Duration (s)", "integer", 8, min=3, max=15)
RESOLUTION = Field("resolution", "Resolution", "select", "1080p", options=RESOLUTIONS)
ASPECT = Field("aspect", "Aspect", "select", "16:9", options=VIDEO_ASPECTS, aliases=("aspect_ratio",))
AUDIO = Field("native_audio", "Sync native audio", "boolean", True, aliases=("sync_audio", "audio"),
              help="Off asks the model for a silent clip")
RELAX = Field("relax_safety", "Relax text safety", "boolean", False)
PREVIOUS = Field("previous_interaction_id", "Previous take", "token", input=True, aliases=("interaction_id",))
PREVIOUS_FILE = Field("video_id", "Previous take", "file", kind="video", input=True)


class GoogleGeminiProvider(BaseProvider):
    mode_aliases = {"speak": "lipsync"}
    info = ProviderInfo(
        id="google_gemini", title="Google Gemini", jobs=("image", "video", "voice_lipsync"),
        modes={"image": ("generate", "relight"), "video": ("animate", "edit_turn"), "voice_lipsync": ("lipsync",)},
        pricing_tier="byo_api", lane="cloud_api", secret_keys=("GEMINI_API_KEY",),
        config_schema=[
            {"key": "video_model", "label": "Video model", "type": "text", "default": VIDEO_MODEL},
            {"key": "image_model", "label": "Image model", "type": "text", "default": IMAGE_MODEL},
            {"key": "imagen_model", "label": "Imagen model", "type": "text", "default": IMAGEN_MODEL},
            {"key": "default_resolution", "label": "Resolution", "type": "select", "default": "1080p",
             "options": list(RESOLUTIONS)},
            {"key": "default_aspect", "label": "Aspect", "type": "select", "default": "16:9",
             "options": list(IMAGE_ASPECTS)},
            {"key": "relax_safety", "label": "Relax text safety", "type": "boolean", "default": False},
        ])

    def fields(self, job_type, mode):
        cfg = self.config() if self.settings else {}
        aspect = cfg.get("default_aspect")
        if mode == "generate":
            return defaults([
                PROMPT, Field("ref_ids", "Reference images", "files", max=4, input=True), SAVE_AS, FILENAME,
                Field("image_engine", "Image engine", "select", "gemini", options=("gemini", "imagen")),
                Field("aspect", "Aspect", "select", "16:9", options=IMAGE_ASPECTS, aliases=("aspect_ratio",)),
                Field("image_size", "Size", "select", options=("1K", "2K", "4K"),
                      help="Only newer Gemini image models accept a size"), MODEL_FIELD,
            ], aspect=aspect if aspect in IMAGE_ASPECTS else None)
        if mode == "relight":
            return [PROMPT, Field("source_id", "Source render", "file", required=True, input=True),
                    Field("ref_ids", "Cast references", "files", max=4, input=True),
                    Field("aspect", "Aspect", "select", options=IMAGE_ASPECTS, aliases=("aspect_ratio",),
                          help="Leave empty to match the source"),
                    Field("image_size", "Size", "select", options=("1K", "2K", "4K")), MODEL_FIELD]
        live = dict(aspect=aspect if aspect in VIDEO_ASPECTS else None, relax_safety=cfg.get("relax_safety"),
                    resolution=cfg.get("default_resolution") if cfg.get("default_resolution") in RESOLUTIONS else None)
        if mode == "lipsync":
            return defaults([
                Field("image_id", "Speaker still", "file", required=True, input=True),
                Field("text", "Line", "textarea", required=True, input=True), replace(PROMPT, required=False),
                replace(DURATION, default=None, help="Leave empty to fit the line"), RESOLUTION, ASPECT, RELAX, MODEL_FIELD,
            ], **live)
        if mode == "edit_turn":
            # Unset values keep whatever the previous take used.
            return defaults([PROMPT, PREVIOUS, PREVIOUS_FILE, replace(DURATION, default=None),
                             replace(RESOLUTION, default=None), replace(ASPECT, default=None), AUDIO, RELAX,
                             MODEL_FIELD], relax_safety=live["relax_safety"])
        return defaults([
            PROMPT, Field("first_frame_id", "First frame", "file", input=True),
            Field("last_frame_id", "Last frame", "file", input=True),
            Field("ref_ids", "Reference images", "files", max=4), PREVIOUS,
            DURATION, RESOLUTION, ASPECT, AUDIO, RELAX, MODEL_FIELD,
        ], **live)

    def check_ready(self, settings, mode=None):
        return readiness([] if settings.secrets.get("GEMINI_API_KEY") else ["Add a Gemini API key in Settings"])

    def validate_params(self, job_type, mode, params, files):
        mode = self.require(job_type, mode)
        if mode == "animate" and isinstance(params, dict) and (
                params.get("previous_interaction_id") or params.get("interaction_id")):
            mode = "edit_turn"
            params = {k: v for k, v in params.items() if k not in ("first_frame_id", "last_frame_id", "ref_ids")}
        if mode == "lipsync" and isinstance(params, dict) and params.get("audio_id"):
            raise ValueError("Gemini speaks the line itself and cannot use a recording. Choose another lip-sync provider")
        clean = clean_params(self.fields(job_type, mode), params, files, ignore=FOREIGN_OPTIONS)
        cfg = self.config()
        if mode == "generate":
            check_destination(clean)
            imagen = clean["image_engine"] == "imagen" or clean.get("model", "").startswith("imagen")
            clean["image_engine"] = "imagen" if imagen else "gemini"
            if imagen and clean.get("ref_ids"):
                raise ValueError("Imagen takes text only. Use the Gemini image engine with references")
            if imagen and clean["aspect"] not in IMAGEN_ASPECTS:
                raise ValueError("Imagen aspect must be one of: " + ", ".join(IMAGEN_ASPECTS))
            fallback = cfg.get("imagen_model") or IMAGEN_MODEL if imagen else cfg.get("image_model") or IMAGE_MODEL
        elif mode == "relight":
            fallback = cfg.get("image_model") or IMAGE_MODEL
        else:
            fallback = cfg.get("video_model") or VIDEO_MODEL
        clean.setdefault("model", fallback)
        if not MODEL.fullmatch(clean["model"]):
            raise ValueError("Invalid Gemini model name")
        if clean.get("last_frame_id"):
            if not clean.get("first_frame_id"):
                raise ValueError("Choose a first frame to go with the last frame")
            if clean["duration"] > 10:
                raise ValueError("Clips with a last frame can be 3 to 10 seconds long")
        if mode == "edit_turn":
            if clean.get("video_id") and not clean.get("previous_interaction_id") and files is not None:
                clean["previous_interaction_id"] = saved_interaction(files.resolve_id(clean["video_id"]))
            clean.pop("video_id", None)
            if not INTERACTION.fullmatch(clean.get("previous_interaction_id") or ""):
                raise ValueError("Choose a previous Gemini take to refine")
        return clean

    # -- transport

    def _call(self, key, path, *, method="GET", payload=None, timeout=60.0):
        return http_object(f"{API}/{path}", label="Gemini", method=method, payload=payload, timeout=timeout,
                           max_bytes=MAX_JSON_MEDIA_BYTES, secret_headers={"x-goog-api-key": key},
                           allowed_hosts=(HOST,))

    def test_connection(self, settings, draft=None):
        key = settings.secrets.get("GEMINI_API_KEY")
        if not key:
            return {"ok": False, "detail": "Add a Gemini API key in Settings", "latency_ms": 0}
        start = time.monotonic()
        self._call(key, "models?pageSize=1", timeout=10)
        return {"ok": True, "detail": "API key accepted", "latency_ms": int((time.monotonic() - start) * 1000)}

    # -- jobs

    def _check_identifiers(self, key, *values):
        for value in values:
            if isinstance(value, str) and (key in value or self.settings.secrets.redact(value) != value):
                raise ProviderError("Gemini identifiers cannot contain credentials")

    def execute(self, job_type, mode, params, ctx):
        mode = self.require(job_type, mode)
        key = ctx.get_secret("GEMINI_API_KEY")
        if not key:
            raise ProviderError("Add a Gemini API key in Settings")
        self._check_identifiers(key, params["model"], params.get("previous_interaction_id"))
        if job_type == "image":
            return self._image(mode, params, ctx, key)
        return self._video(mode, params, ctx, key)

    def _images(self, ctx, ids):
        """Encoded inputs in the order given."""
        out, total = [], 0
        for fid in ids:
            data, mime, _ = read_input(ctx, fid)
            total += len(data)
            if total > MAX_INPUT_BYTES:
                raise ProviderError(f"The images are too large together ({MAX_INPUT_BYTES // MIB} MB limit)")
            out.append((base64.b64encode(data).decode("ascii"), mime))
        return out

    def _image(self, mode, params, ctx, key):
        model = params["model"]
        ctx.log(f"Generating an image with {model}")
        if params.get("image_engine") == "imagen":
            try:
                reply = self._call(key, f"models/{model}:predict", method="POST", timeout=180, payload={
                    "instances": [{"prompt": params["prompt"]}],
                    "parameters": {"sampleCount": 1, "aspectRatio": params["aspect"]}})
            except ProviderError as exc:
                if exc.status != 404:
                    raise
                raise ProviderError(f"Google no longer offers {model} to this key. Choose the Gemini image engine",
                                    404) from None
            found = next((p.get("bytesBase64Encoded") for p in reply.get("predictions") or []
                          if isinstance(p, dict) and p.get("bytesBase64Encoded")), None)
        else:
            ids = [params["source_id"]] if mode == "relight" else []
            parts = [{"inlineData": {"mimeType": mime, "data": data}}
                     for data, mime in self._images(ctx, ids + (params.get("ref_ids") or []))]
            text = params["prompt"]
            if mode == "relight":
                text = ("Image 1 is a 3D render. Turn it into a photoreal still. Keep its camera, framing, set and "
                        "blocking. " + ("The other images show the cast. Match their faces and wardrobe. "
                                        if len(parts) > 1 else "") + text)
            config = {k: v for k, v in (("aspectRatio", params.get("aspect")), ("imageSize", params.get("image_size"))) if v}
            reply = self._call(key, f"models/{model}:generateContent", method="POST", timeout=300, payload={
                "contents": [{"role": "user", "parts": [*parts, {"text": text}]}],
                "generationConfig": {"responseModalities": ["IMAGE"], **({"imageConfig": config} if config else {})}})
            found = generated_image(reply)
        if not found:
            raise ProviderError("Gemini returned no image")
        check_cancelled(ctx)
        folder, name = image_folder(ctx, params)
        path = self.save_media(decode_media(found), folder, name or self.output_stem(f"gemini_{mode}"), "image")
        ctx.update_meta({"model": model})
        return [("image", path)]

    def _request(self, mode, params, ctx):
        response = {"type": "video", "delivery": "uri"}
        for name, field in (("aspect_ratio", "aspect"), ("resolution", "resolution")):
            if params.get(field):
                response[name] = params[field]
        body = {"model": params["model"], "background": True, "store": True, "response_format": response}
        duration = params.get("duration")
        text = params.get("prompt", "")
        ids = []
        if mode == "lipsync":
            ids = [params["image_id"]]
            duration = duration or max(3, min(15, math.ceil(len(params["text"].split()) / 2.5) + 1))
            text = ("The person in the image speaks to camera with natural, accurate lip sync, matching room sound "
                    f"and no other dialogue. They say exactly: \"{params['text']}\"" + (f"\n{text}" if text else ""))
        elif params.get("previous_interaction_id"):
            body["previous_interaction_id"] = params["previous_interaction_id"]
        else:
            first, last, refs = params.get("first_frame_id"), params.get("last_frame_id"), params.get("ref_ids") or []
            ids = [i for i in (first, last) if i] + refs
            cues = [f"Image {n} is the {label}." for n, label in enumerate(
                [name for name, used in (("first frame", first), ("last frame", last)) if used]
                + ["character or scene reference"] * len(refs), 1)]
            text = " ".join([*cues, text])
            if first and not refs:
                body["generation_config"] = {"video_config": {"task": "image_to_video"}}
        if params.get("native_audio") is False:
            text += "\nThe clip is silent: no speech, music or sound effects."
        if duration:
            response["duration"] = f"{duration}s"
        if params.get("relax_safety"):
            body["safety_settings"] = [{"type": name, "threshold": "off"} for name in SAFETY_CATEGORIES]
        body["input"] = [*({"type": "image", "data": data, "mime_type": mime} for data, mime in self._images(ctx, ids)),
                         {"type": "text", "text": text}]
        return body

    def _video(self, mode, params, ctx, key):
        body = self._request(mode, params, ctx)
        ctx.log(f"Sending the clip to {params['model']}")
        try:
            reply = self._call(key, "interactions", method="POST", payload=body, timeout=120)
        except ProviderError as exc:
            # A model without background support refuses before generating, so asking again costs nothing.
            if exc.status != 400 or "background" not in str(exc).lower():
                raise
            ctx.log("This model answers directly. Waiting for the finished clip")
            reply = self._call(key, "interactions", method="POST", payload={**body, "background": False}, timeout=900)
        interaction = reply.get("id")
        if not isinstance(interaction, str) or not INTERACTION.fullmatch(interaction):
            raise ProviderError("Gemini did not return an interaction ID")
        self._check_identifiers(key, interaction, reply.get("model"), reply.get("previous_interaction_id"))
        ctx.update_meta({"interaction_id": interaction, "model": params["model"]})
        path = "interactions/" + urllib.parse.quote(interaction, safe="")
        with RemoteCancel(ctx, lambda: self._call(key, path + "/cancel", method="POST", payload={}, timeout=10)) as remote:
            if not finished(reply):
                def fetch():
                    data = self._call(key, path)
                    self._check_identifiers(key, data.get("id"), data.get("model"), data.get("previous_interaction_id"))
                    return data if finished(data) else None
                if ctx.cancel_event.wait(4):
                    check_cancelled(ctx)
                reply = poll(ctx, fetch, every=4, limit=30 * 60, label="Gemini")
            remote.finished()
        video = generated_video(reply)
        stem = self.output_stem("gemini")
        folder = Path(ctx.output_dir)
        if video.get("data"):
            target = self.save_media(decode_media(video["data"]), folder, stem, "video")
        else:
            target = self._download(ctx, key, video.get("uri"), folder, stem)
        self._check_identifiers(key, interaction, params["model"], params.get("previous_interaction_id"))
        sidecar(target, {
            "provider": self.info.id, "model": params["model"], "mode": mode, "interaction_id": interaction,
            "previous_interaction_id": params.get("previous_interaction_id"), "duration": params.get("duration"),
            "resolution": params.get("resolution"), "aspect": params.get("aspect"), "created_at": int(time.time())})
        return [("video", target)]

    def _download(self, ctx, key, uri, folder, stem):
        found = re.fullmatch(rf"https://{re.escape(HOST)}/(?:download/)?v1beta/files/([A-Za-z0-9_-]{{1,128}})"
                             r"(?::download)?(?:\?alt=media)?", uri or "")
        if not found:
            raise ProviderError("Gemini returned no usable video")
        file = "files/" + found.group(1)

        def active():
            state = self._call(key, file).get("state")
            state = state.get("name") if isinstance(state, dict) else state
            if state == "FAILED":
                raise ProviderError("Gemini could not prepare the video file")
            return state if state == "ACTIVE" else None

        poll(ctx, active, every=2, limit=600, label="Gemini file")
        return self.download(f"{API}/{file}:download?alt=media", folder, stem, "video",
                             unredirected_headers={"x-goog-api-key": key}, allowed_hosts=(HOST,), timeout=300)


def finished(reply: dict) -> bool:
    status = reply.get("status")
    if status == "completed":
        return True
    if status in ("in_progress", "queued", None):
        return False
    errors = reply.get("errors") or reply.get("error") or []
    first = errors[0] if isinstance(errors, list) and errors else errors
    message = first.get("message") if isinstance(first, dict) else None
    raise ProviderError(f"Gemini stopped with status {status}" + (f": {str(message)}" if message else ""))


def generated_video(reply: dict) -> dict:
    """The clip lives in model_output steps. User steps repeat the inputs and are skipped."""
    items = [reply.get("output_video"), *(reply.get("outputs") or [])]
    for step in reply.get("steps") or []:
        if isinstance(step, dict) and step.get("type") == "model_output":
            items.extend(step.get("content") or [])
    for item in reversed(items):
        if isinstance(item, dict) and item.get("type", "video") == "video" and (item.get("data") or item.get("uri")):
            return item
    raise ProviderError("Gemini finished without a video. The prompt or images may have been declined")


def generated_image(reply: dict) -> str | None:
    blocked = (reply.get("promptFeedback") or {}).get("blockReason")
    if blocked:
        raise ProviderError(f"Gemini declined the prompt ({str(blocked)})")
    why = None
    for candidate in reply.get("candidates") or []:
        why = why or candidate.get("finishReason")
        for part in (candidate.get("content") or {}).get("parts") or []:
            data = part.get("inlineData") or part.get("inline_data") or {}
            if not part.get("thought") and data.get("data"):
                return data["data"]
    raise ProviderError("Gemini returned no image" + (f" ({str(why)})" if why else ""))


def sidecar(media: Path, data: dict) -> None:
    """Write <stem>.meta.json, which lets a later edit find this take."""
    fd, tmp = tempfile.mkstemp(dir=media.parent, prefix=".veil-", suffix=".part")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            os.fchmod(fd, 0o600)
            json.dump({k: v for k, v in data.items() if v is not None}, out, indent=2)
            out.flush()
            os.fsync(fd)
        os.replace(tmp, media.with_name(media.stem + ".meta.json"))
    finally:
        Path(tmp).unlink(missing_ok=True)


def saved_interaction(video: Path | None) -> str | None:
    if video is None:
        return None
    path = Path(video).with_name(Path(video).stem + ".meta.json")
    try:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(path, flags)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > 65536:
                return None
            raw = stream.read(65537)
            if len(raw) > 65536:
                return None
            value = json.loads(raw).get("interaction_id")
    except (OSError, ValueError, AttributeError, RecursionError):
        return None
    return value if isinstance(value, str) else None
