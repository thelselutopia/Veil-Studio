"""OpenAI GPT Image generation and photoreal 35mm relighting."""
from __future__ import annotations

import json
import re
import time
import uuid

from .base import (FILENAME, FOREIGN_OPTIONS, MAX_INPUT_BYTES, MAX_JSON_MEDIA_BYTES, MIB, PROMPT, SAVE_AS, BaseProvider,
                   Field, ProviderError, ProviderInfo, check_cancelled, check_destination, clean_params, decode_media,
                   defaults, http_call, http_object, image_folder, read_input, readiness, remote_url)

HOST = "api.openai.com"
API = f"https://{HOST}/v1"
# Azure Blob Storage is multi-tenant. Trust only the named delivery account.
DELIVERY_HOSTS = (HOST, "oaidalleapiprodscus.blob.core.windows.net")
IMAGE_MODEL = "gpt-image-2.6-sunburst"
QUALITIES = ("auto", "low", "medium", "high")
FIDELITY_MODELS = ("gpt-image-1", "gpt-image-1.5")
FIDELITIES = ("high", "low")
IMAGE_ASPECTS = ("16:9", "9:16", "1:1", "4:3", "3:4", "3:2", "2:3", "21:9")
ASPECT_SIZES = {
    "16:9": "1536x1024",
    "3:2": "1536x1024",
    "4:3": "1536x1024",
    "21:9": "1536x1024",
    "9:16": "1024x1536",
    "2:3": "1024x1536",
    "3:4": "1024x1536",
    "1:1": "1024x1024",
}
SIZE_HELP = ("OpenAI output: 16:9, 4:3, 21:9 and 3:2 use 1536×1024 (3:2). "
             "9:16, 3:4 and 2:3 use 1024×1536 (2:3). Square uses 1024×1024 (1:1).")
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
MODEL_FIELD = Field("model", "Model", max_length=128, help="Leave empty to use the model from Settings")


def _build_multipart(fields: list[tuple[str, str]],
                     files: list[tuple[str, str, str, bytes]]) -> tuple[bytes, str]:
    """Encode RFC 2046 multipart/form-data using the standard library."""
    boundary = f"----VeilStudio{uuid.uuid4().hex}"
    chunks: list[bytes] = []
    for name, value in fields:
        chunks.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n".encode("utf-8")
        )
    for field_name, filename, mime, data in files:
        safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", filename) or "input.png"
        chunks.append(
            (
                f"--{boundary}\r\n"
                f"Content-Disposition: form-data; name=\"{field_name}\"; filename=\"{safe_name}\"\r\n"
                f"Content-Type: {mime}\r\n\r\n"
            ).encode("utf-8")
        )
        chunks.append(data)
        chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


class OpenAIProvider(BaseProvider):
    info = ProviderInfo(
        id="openai",
        title="OpenAI",
        jobs=("image",),
        modes={"image": ("generate", "relight")},
        pricing_tier="byo_api",
        lane="cloud_api",
        secret_keys=("OPENAI_API_KEY",),
        config_schema=[
            {"key": "image_model", "label": "Image model", "type": "text", "default": IMAGE_MODEL},
            {"key": "default_quality", "label": "Default quality", "type": "select", "default": "high",
             "options": list(QUALITIES)},
            {"key": "default_aspect", "label": "Aspect", "type": "select", "default": "16:9",
             "options": list(IMAGE_ASPECTS), "help": SIZE_HELP},
        ],
    )

    def fields(self, job_type, mode):
        cfg = self.config() if self.settings else {}
        aspect = cfg.get("default_aspect")
        quality = cfg.get("default_quality")
        if mode == "generate":
            return defaults([
                PROMPT,
                Field("ref_ids", "Reference images", "files", max=4, input=True),
                SAVE_AS,
                FILENAME,
                Field("aspect", "Aspect", "select", "16:9", options=IMAGE_ASPECTS, aliases=("aspect_ratio",), help=SIZE_HELP),
                Field("quality", "Quality", "select", "high", options=QUALITIES),
                MODEL_FIELD,
            ], aspect=aspect if aspect in IMAGE_ASPECTS else None,
               quality=quality if quality in QUALITIES else None)
        return defaults([
            PROMPT,
            Field("source_id", "Source render", "file", required=True, input=True),
            Field("ref_ids", "Cast references", "files", max=4, input=True),
            Field("aspect", "Aspect", "select", options=IMAGE_ASPECTS, aliases=("aspect_ratio",),
                  help="Leave empty for automatic sizing. " + SIZE_HELP),
            Field("quality", "Quality", "select", "high", options=QUALITIES),
            Field("input_fidelity", "Input fidelity", "select", "high", options=FIDELITIES,
                  help="High preserves camera framing and cast faces more tightly"),
            MODEL_FIELD,
        ], quality=quality if quality in QUALITIES else None)

    def option_schema(self):
        schema = super().option_schema()
        model = self.config().get("image_model") if self.settings else None
        for field in schema["relight"]:
            if field["key"] == "input_fidelity":
                field.update(supported_models=list(FIDELITY_MODELS), configured_model=model or IMAGE_MODEL)
        return schema

    def check_ready(self, settings, mode=None):
        return readiness([] if settings.secrets.get("OPENAI_API_KEY") else ["Add an OpenAI API key in Settings"])

    def _check_identifiers(self, key, *values):
        for value in values:
            if isinstance(value, str) and (key in value or self.settings.secrets.redact(value) != value):
                raise ProviderError("OpenAI identifiers cannot contain credentials")

    def validate_params(self, job_type, mode, params, files):
        mode = self.require(job_type, mode)
        clean = clean_params(self.fields(job_type, mode), params, files, ignore=FOREIGN_OPTIONS)
        if mode == "generate":
            check_destination(clean)
        clean.setdefault("model", self.config().get("image_model") or IMAGE_MODEL)
        if not MODEL.fullmatch(clean["model"]):
            raise ValueError("Invalid OpenAI model name")
        key = self.settings.secrets.get("OPENAI_API_KEY") if self.settings else None
        if key and (key in clean["model"] or self.settings.secrets.redact(clean["model"]) != clean["model"]):
            raise ValueError("OpenAI identifiers cannot contain credentials")
        return clean

    def test_connection(self, settings, draft=None):
        key = settings.secrets.get("OPENAI_API_KEY")
        if not key:
            return {"ok": False, "detail": "Add an OpenAI API key in Settings", "latency_ms": 0}
        start = time.monotonic()
        http_object(f"{API}/models", label="OpenAI", timeout=10,
                    secret_headers={"Authorization": f"Bearer {key}"}, allowed_hosts=(HOST,))
        return {"ok": True, "detail": "API key accepted", "latency_ms": int((time.monotonic() - start) * 1000)}

    def _load_images(self, ctx, ids):
        loaded, total = [], 0
        for idx, fid in enumerate(ids, 1):
            data, mime, ext = read_input(ctx, fid, image_only=True)
            total += len(data)
            if total > MAX_INPUT_BYTES:
                raise ProviderError(f"The images are too large together ({MAX_INPUT_BYTES // MIB} MB limit)")
            loaded.append(("image[]", f"input_{idx}{ext}", mime, data))
        return loaded

    def execute(self, job_type, mode, params, ctx):
        mode = self.require(job_type, mode)
        key = ctx.get_secret("OPENAI_API_KEY")
        if not key:
            raise ProviderError("Add an OpenAI API key in Settings")
        model = params["model"]
        self._check_identifiers(key, model)
        size = ASPECT_SIZES.get(params.get("aspect"), "auto" if mode == "relight" else "1536x1024")
        ids = ([params["source_id"]] if mode == "relight" else []) + (params.get("ref_ids") or [])
        ctx.log(f"Generating an image with {model}")
        if ids:
            files = self._load_images(ctx, ids)
            text = params["prompt"]
            if mode == "relight":
                text = (
                    "Image 1 is a 3D render. Turn it into a photoreal still. Keep its camera, framing, set and "
                    "blocking. "
                    + ("The other images show the cast. Match their faces and wardrobe. " if len(files) > 1 else "")
                    + text
                )
            fields = [
                ("model", model),
                ("prompt", text),
                ("n", "1"),
                ("size", size),
                ("quality", params["quality"]),
                ("output_format", "png"),
            ]
            if model in FIDELITY_MODELS and params.get("input_fidelity"):
                fields.append(("input_fidelity", params["input_fidelity"]))
            body, content_type = _build_multipart(fields, files)
            _, raw = http_call(
                f"{API}/images/edits",
                label="OpenAI",
                method="POST",
                body=body,
                headers={"Content-Type": content_type},
                secret_headers={"Authorization": f"Bearer {key}"},
                allowed_hosts=(HOST,),
                max_bytes=MAX_JSON_MEDIA_BYTES,
                timeout=300,
            )
            try:
                reply = json.loads(raw) if raw.strip() else {}
            except (ValueError, RecursionError):
                raise ProviderError("OpenAI did not return JSON") from None
            if not isinstance(reply, dict):
                raise ProviderError("OpenAI returned an unexpected response")
        else:
            reply = http_object(
                f"{API}/images/generations",
                label="OpenAI",
                method="POST",
                payload={
                    "model": model,
                    "prompt": params["prompt"],
                    "n": 1,
                    "size": size,
                    "quality": params["quality"],
                    "output_format": "png",
                },
                secret_headers={"Authorization": f"Bearer {key}"},
                allowed_hosts=(HOST,),
                max_bytes=MAX_JSON_MEDIA_BYTES,
                timeout=300,
            )
        items = reply.get("data")
        first = items[0] if isinstance(items, list) and items and isinstance(items[0], dict) else None
        if not first:
            raise ProviderError("OpenAI returned no image")
        check_cancelled(ctx)
        folder, name = image_folder(ctx, params)
        stem = name or self.output_stem(f"openai_{mode}")
        if first.get("b64_json"):
            path = self.save_media(decode_media(first["b64_json"]), folder, stem, "image")
        elif first.get("url"):
            url = remote_url(first["url"], API)
            path = self.download(url, folder, stem, "image", timeout=120,
                                 allowed_hosts=DELIVERY_HOSTS, allowed_kinds=("image",))
        else:
            raise ProviderError("OpenAI returned no image")
        ctx.update_meta({"model": model})
        return [("image", path)]
