"""RunPod Serverless over plain REST, with your own endpoints."""
from __future__ import annotations

import base64
import json
import re
import secrets
import time

from .base import (FOREIGN_OPTIONS, JOB_TYPES, MAX_JSON_MEDIA_BYTES, MIB, MODE_JOB, OUTPUT_KIND, BaseProvider, Field,
                   ProviderError, ProviderInfo, RemoteCancel, check_destination, check_template, clean_params, decode_media,
                   defaults, fill_template, generic_fields, http_object, image_folder, origin, poll, read_input, readiness,
                   remote_url, sniff)
from .comfyui import fill_workflow, find_workflow, needs_inputs

HOST = "api.runpod.ai"
API = f"https://{HOST}/v2"
PRESETS = ("wan_i2v_v1", "comfyui_worker", "custom_json")
ENDPOINT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
MAX_REQUEST = 10 * MIB          # RunPod's own limit for /run
JOBS = ("image", "video", "voice_lipsync", "audio")


class RunPodProvider(BaseProvider):
    mode_aliases = {"speak": "lipsync"}
    info = ProviderInfo(
        id="runpod", title="RunPod Serverless", jobs=JOBS,
        modes={"image": ("generate", "relight"), "video": ("animate", "previs_render"),
               "voice_lipsync": ("dialogue", "lipsync"), "audio": ("sfx", "video_foley", "ambience", "score")},
        pricing_tier="byo_gpu", lane="cloud_api", secret_keys=("RUNPOD_API_KEY",),
        config_schema=[
            {"key": "payload_preset", "label": "Worker type", "type": "select", "default": PRESETS[0],
             "options": list(PRESETS)},
            *({"key": f"endpoints.{job}", "label": f"{job.replace('_', ' ').title()} endpoint ID", "type": "text",
               "default": ""} for job in JOBS),
        ])

    def fields(self, job_type, mode):
        preset = self.config().get("payload_preset") if self.settings else None
        if mode != "animate" and preset in (None, "", PRESETS[0]):
            preset = "comfyui_worker"       # the Wan worker only animates stills
        shared = [
            Field("payload_preset", "Worker type", "select", PRESETS[0], options=PRESETS),
            Field("workflow", "Workflow", help="ComfyUI worker: a workflow name from the ComfyUI settings"),
            Field("payload_template", "Input JSON", "json",
                  help='Custom worker: the job input, with placeholders such as "$prompt" and "$image_base64"'),
        ]
        extra = []
        if mode == "animate":
            extra = [Field("cfg", "Guidance", "number", min=0, max=30),
                     Field("context_overlap", "Context overlap", "integer", min=0, max=256)]
        return defaults(shared, payload_preset=preset) + generic_fields(job_type, mode) + extra

    def _endpoint(self, settings, job_type, draft=None):
        cfg = self.config(settings, draft)
        value = (draft or {}).get("endpoint_id") or (cfg.get("endpoints") or {}).get(job_type) or ""
        if value and (not isinstance(value, str) or not ENDPOINT.fullmatch(value)):
            raise ValueError("Invalid RunPod endpoint ID")
        return value

    def check_ready(self, settings, mode=None):
        missing = [] if settings.secrets.get("RUNPOD_API_KEY") else ["Add a RunPod API key in Settings"]
        jobs = (MODE_JOB[mode],) if mode in MODE_JOB else JOBS
        endpoints = self.config(settings).get("endpoints") or {}
        if not any(ENDPOINT.fullmatch(endpoints.get(job) or "") for job in jobs):
            missing.append("Add a RunPod endpoint ID" + (f" for {jobs[0].replace('_', ' ')}" if len(jobs) == 1 else ""))
        return readiness(missing)

    def validate_params(self, job_type, mode, params, files):
        mode = self.require(job_type, mode)
        clean = check_destination(clean_params(self.fields(job_type, mode), params, files, ignore=FOREIGN_OPTIONS))
        preset = clean["payload_preset"]
        if preset == "wan_i2v_v1":
            if mode != "animate":
                raise ValueError("The Wan worker only animates stills. Choose the ComfyUI or custom worker type")
            if not clean.get("first_frame_id"):
                raise ValueError("First frame is required")
            if any(clean.get(side, 16) % 16 for side in ("width", "height")):
                raise ValueError("Width and height must be multiples of 16")
            if clean["duration"] > 20:
                raise ValueError("Duration must be from 0.5 to 20")
        elif preset == "comfyui_worker":
            needs_inputs(find_workflow(self.settings, job_type, mode, clean.get("workflow")), clean)
        else:
            if not clean.get("payload_template"):
                raise ValueError("Input JSON is required for a custom worker")
            check_template(clean["payload_template"])
        if not self._endpoint(self.settings, job_type):
            raise ValueError(f"Add a RunPod endpoint ID for {job_type.replace('_', ' ')} in Settings")
        return clean

    def _call(self, key, path, **options):
        return http_object(f"{API}/{path}", label="RunPod", secret_headers={"Authorization": f"Bearer {key}"},
                           allowed_hosts=(HOST,), max_bytes=MAX_JSON_MEDIA_BYTES, **options)

    def test_connection(self, settings, draft=None):
        key = settings.secrets.get("RUNPOD_API_KEY")
        if not key:
            return {"ok": False, "detail": "Add a RunPod API key in Settings", "latency_ms": 0}
        endpoint = next((e for job in JOB_TYPES if (e := self._endpoint(settings, job, draft))), None)
        if not endpoint:
            return {"ok": False, "detail": "Add a RunPod endpoint ID to test", "latency_ms": 0}
        start = time.monotonic()
        workers = self._call(key, f"{endpoint}/health", timeout=10).get("workers") or {}
        counts = ", ".join(f"{workers[n]} {n}" for n in ("ready", "idle", "running", "throttled")
                           if type(workers.get(n)) is int)
        return {"ok": True, "detail": f"Endpoint reachable. Workers: {counts or 'none'}",
                "latency_ms": int((time.monotonic() - start) * 1000)}

    # -- jobs

    def _input(self, job_type, mode, params, ctx):
        preset = params["payload_preset"]
        if preset == "custom_json":
            return fill_template(params["payload_template"], params, ctx, job_type, mode)
        if preset == "comfyui_worker":
            images = []

            def attach(file_id):
                data, mime, ext = read_input(ctx, file_id)
                name = f"input_{len(images) + 1}{ext}"
                images.append({"name": name, "image": f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"})
                return name

            workflow = find_workflow(self.settings, job_type, mode, params.get("workflow"))
            return {"workflow": fill_workflow(workflow, params, attach), "images": images}
        still = lambda fid: base64.b64encode(read_input(ctx, fid)[0]).decode("ascii")  # noqa: E731
        tall = params.get("aspect") in ("9:16", "3:4", "2:3")
        out = {
            "prompt": params["prompt"], "negative_prompt": params.get("negative", ""),
            "image_base64": still(params["first_frame_id"]),
            "width": params.get("width", 720 if tall else 1280), "height": params.get("height", 1280 if tall else 720),
            "length": max(1, round(params["duration"] * 4)) * 4 + 1,       # 16 fps, always 4n + 1 frames
            "steps": params.get("steps", 10), "seed": params.get("seed", secrets.randbits(31)),
            "cfg": float(params.get("cfg", 2.0)), "context_overlap": params.get("context_overlap", 48), "lora_pairs": [],
        }
        if params.get("last_frame_id"):
            out["end_image_base64"] = still(params["last_frame_id"])
        return out

    def execute(self, job_type, mode, params, ctx):
        mode = self.require(job_type, mode)
        key = ctx.get_secret("RUNPOD_API_KEY")
        if not key:
            raise ProviderError("Add a RunPod API key in Settings")
        endpoint = self._endpoint(self.settings, job_type)
        if not endpoint:
            raise ProviderError("Add a RunPod endpoint ID in Settings")
        body = {"input": self._input(job_type, mode, params, ctx)}
        if len(json.dumps(body)) > MAX_REQUEST:
            raise ProviderError("The images are too large for RunPod (10 MB per request). Use smaller JPEG files")
        ctx.log("Sending the job to RunPod")
        job = self._call(key, f"{endpoint}/run", method="POST", payload=body, timeout=120)
        job_id = job.get("id")
        if not isinstance(job_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", job_id):
            raise ProviderError("RunPod did not return a job ID")
        ctx.update_meta({"runpod_job_id": job_id})
        seen = []

        def fetch():
            data = self._call(key, f"{endpoint}/status/{job_id}", timeout=60)
            status = data.get("status")
            if [status] != seen[-1:]:
                seen.append(status)
                ctx.log(f"RunPod: {str(status)}")
            if status == "COMPLETED":
                return data
            if status in ("FAILED", "CANCELLED", "TIMED_OUT"):
                remote.finished()
                raise ProviderError(f"RunPod job {status.lower()}: {str(data.get('error') or 'no details')}")
            return None

        # Leaving a job behind keeps billing, so every early exit cancels it.
        with RemoteCancel(ctx, lambda: self._call(key, f"{endpoint}/cancel/{job_id}", method="POST", payload={},
                                                  timeout=10)) as remote:
            data = poll(ctx, fetch, every=3, limit=60 * 60, label="RunPod")
        return self._collect(job_type, mode, params, data.get("output"), ctx)

    def _collect(self, job_type, mode, params, output, ctx):
        kind = "audio" if mode == "dialogue" else "video" if mode == "lipsync" else OUTPUT_KIND[job_type]
        folder, name = image_folder(ctx, params) if job_type == "image" else (ctx.output_dir, None)
        if isinstance(output, str) and output.lstrip()[:1] in "[{":
            try:
                output = json.loads(output)
            except ValueError:
                pass
        for value in media_values(output, kind):
            stem = name or self.output_stem(f"runpod_{mode}")
            if re.match(r"https?://", value):
                url = remote_url(value, API)
                if origin(url)[0] != "https":
                    raise ProviderError("RunPod returned an insecure URL")
                return [(kind, self.download(url, folder, stem, kind))]
            try:
                data = decode_media(value)
            except ProviderError:
                continue
            if (sniff(data) or ("",))[0] == kind:
                return [(kind, self.save_media(data, folder, stem, kind))]
        raise ProviderError(f"The RunPod worker finished without {kind} output")


def media_values(node, kind, depth=0):
    """Likely media strings, best matches first. Workers disagree about where they put results."""
    if isinstance(node, str):
        if len(node) > 64 or re.match(r"https?://", node):
            yield node
    elif depth < 6 and isinstance(node, list):
        for item in node[:16]:
            yield from media_values(item, kind, depth + 1)
    elif depth < 6 and isinstance(node, dict):
        order = [kind, f"{kind}_url", f"{kind}_base64", f"{kind}s", "url", "data", "output", "result", "message"]
        for name in sorted(node, key=lambda k: order.index(k) if k in order else len(order)):
            yield from media_values(node[name], kind, depth + 1)
