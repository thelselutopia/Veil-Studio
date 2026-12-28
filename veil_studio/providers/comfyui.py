"""ComfyUI over its HTTP API, on this computer, your network or a remote host."""
from __future__ import annotations

import json
import re
import secrets
import time
import urllib.parse
import uuid
from pathlib import Path

from .base import (AUDIO_EXTS, FOREIGN_OPTIONS, IMAGE_EXTS, JOB_MODES, MEDIA_TOKENS, MODE_JOB, OUTPUT_KIND, SCALAR_TOKENS,
                   VIDEO_EXTS, BaseProvider, Field, ProviderError, ProviderInfo, RemoteCancel, check_destination, clean_params,
                   generic_fields, http_call, http_object, image_folder, origin, poll, read_input, readiness, scalar_token,
                   service_up, substitute, template_tokens)

DEFAULT_URL = "http://127.0.0.1:8188"
TOKEN = re.compile(r"\{\{([a-z][a-z0-9_]*)\}\}")
JOBS = ("image", "video", "voice_lipsync", "audio")
MAX_WORKFLOW = 4 * 1024 * 1024
SIZES = {"16:9": (1344, 768), "9:16": (768, 1344), "1:1": (1024, 1024), "4:3": (1152, 896), "3:4": (896, 1152),
         "3:2": (1216, 832), "2:3": (832, 1216), "21:9": (1536, 640)}


# ------------------------------------------------------------------ Workflows, shared with the RunPod worker

def _load(settings, value) -> dict:
    if isinstance(value, str) and value.lstrip().startswith("{"):
        text = value
    elif isinstance(value, str):
        folder = Path(settings.config_dir) / "workflows"
        path = Path(value).expanduser()
        path = path if path.is_absolute() else folder / path
        if ".." in path.parts or path.suffix.lower() != ".json" or path.is_symlink():
            raise ValueError("A workflow must be a regular .json file")
        try:
            if path.stat().st_size > MAX_WORKFLOW:
                raise ValueError("The workflow file is too large")
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            raise ValueError("Cannot read the ComfyUI workflow file") from None
    else:
        text = None
    try:
        workflow = json.loads(text) if text is not None else value
    except (ValueError, RecursionError):
        raise ValueError("The ComfyUI workflow is not valid JSON") from None
    if isinstance(workflow, dict) and isinstance(workflow.get("nodes"), list):
        raise ValueError("Save the workflow with ComfyUI's Export (API) command")
    if not isinstance(workflow, dict) or not workflow or not all(
            isinstance(node, dict) and "class_type" in node for node in workflow.values()):
        raise ValueError("The ComfyUI workflow has no nodes")
    return workflow


def workflow_source(settings, job_type: str, mode: str, name: str | None = None):
    """A configured workflow, or a file in the workflows folder named after the job."""
    saved = (settings.get_provider_config("comfyui") or {}).get("workflows") or {}
    if name:
        if name not in saved:
            raise ValueError("Unknown ComfyUI workflow")
        return saved[name]
    for key in (f"{job_type}.{mode}", mode, job_type):
        if saved.get(key):
            return saved[key]
    folder = Path(getattr(settings, "config_dir", "")) / "workflows" / job_type
    files = sorted(folder.glob("*.json")) if folder.is_dir() and not folder.is_symlink() else []
    return next((str(f) for f in files if f.stem == mode), str(files[0]) if files else None)


def find_workflow(settings, job_type, mode, name=None) -> dict:
    source = workflow_source(settings, job_type, mode, name)
    if not source:
        raise ValueError(f"Add a ComfyUI workflow for {job_type.replace('_', ' ')} in Settings")
    return _load(settings, source)


def needs_inputs(workflow: dict, params: dict) -> None:
    for name in template_tokens(workflow, TOKEN):
        if name in MEDIA_TOKENS:
            if not MEDIA_TOKENS[name](params):
                raise ValueError(f"This workflow needs a file for {name.replace('_', ' ')}")
        elif name not in SCALAR_TOKENS and name not in ("cfg", "filename_prefix"):
            raise ValueError(f"Unknown workflow placeholder {name}")


def fill_workflow(workflow: dict, params: dict, attach) -> dict:
    """Fill exact {{tokens}}. attach(file_id) sends one input and returns its name on the server."""
    needs_inputs(workflow, params)
    width, height = SIZES.get(params.get("aspect"), (1024, 1024))
    # Every token needs a value, because a node with a missing input fails in ComfyUI.
    usual = {"negative": "", "text": "", "voice": "", "prompt": "", "seed": secrets.randbits(32), "steps": 20,
             "cfg": 7.0, "duration": 5, "width": width, "height": height, "aspect": "16:9", "resolution": "720p",
             "title": "", "subtitle": "", "accent_color": "#efbc6f", "job_type": "", "mode": "",
             "filename_prefix": "veil_studio"}
    values, sent = {**usual, **params}, {}

    def value_of(name):
        if name in MEDIA_TOKENS:
            fid = MEDIA_TOKENS[name](params)
            if fid not in sent:
                sent[fid] = attach(fid)
            return sent[fid]
        return scalar_token(name, values)

    return substitute(workflow, TOKEN, value_of)


class ComfyUIProvider(BaseProvider):
    mode_aliases = {"speak": "lipsync"}
    info = ProviderInfo(
        id="comfyui", title="ComfyUI", jobs=JOBS,
        modes={"image": ("generate", "relight"), "video": ("animate", "previs_render"),
               "voice_lipsync": ("dialogue", "lipsync"), "audio": ("sfx", "video_foley", "ambience", "score")},
        pricing_tier="byo_gpu", lane="cloud_api", secret_keys=("COMFYUI_API_KEY",),
        config_schema=[
            {"key": "url", "label": "Server URL", "type": "url", "default": DEFAULT_URL},
            {"key": "allow_private_network", "label": "Allow a server on my network", "type": "boolean", "default": True},
            {"key": "workflows", "label": "Workflows", "type": "json", "default": {},
             "help": "Job or mode name mapped to an API-format workflow or its .json file"},
        ])

    def fields(self, job_type, mode):
        return generic_fields(job_type, mode) + [
            Field("cfg", "Guidance", "number", min=0, max=30),
            Field("workflow", "Workflow", help="A name from Settings. Leave empty for the default")]

    def _server(self, settings, draft=None):
        """(base URL, may use the local network)"""
        cfg = self.config(settings, draft)
        url = cfg.get("url") or DEFAULT_URL
        if url == DEFAULT_URL and not (draft or {}).get("url"):
            url = settings.get_service_url("comfyui") or url
        return url.rstrip("/"), cfg.get("allow_private_network") is True

    @staticmethod
    def _headers(key):
        # Comfy Cloud reads X-API-Key. Reverse proxies usually expect a bearer token.
        return {"X-API-Key": key, "Authorization": f"Bearer {key}"} if key else {}

    def check_ready(self, settings, mode=None):
        url, _ = self._server(settings)
        missing = [] if service_up(url) else ["Start ComfyUI or set its URL in Settings"]
        wanted = [(MODE_JOB[mode], mode)] if mode in MODE_JOB else [(j, m) for j in JOBS for m in JOB_MODES[j]]
        if not any(workflow_source(settings, job, m) for job, m in wanted):
            missing.append("Add a ComfyUI workflow in Settings")
        return readiness(missing)

    def test_connection(self, settings, draft=None):
        url, private = self._server(settings, draft)
        # A key is only sent to the server it was saved for, not to an address still being typed.
        same = origin(url) == origin(self._server(settings)[0])
        start = time.monotonic()
        stats = http_object(f"{url}/system_stats", label="ComfyUI", timeout=10, allow_private_network=private,
                            secret_headers=self._headers(settings.secrets.get("COMFYUI_API_KEY") if same else None))
        version = str((stats.get("system") or {}).get("comfyui_version") or "unknown")
        devices = [d for d in stats.get("devices") or [] if isinstance(d, dict)]
        gpu = ""
        if devices:
            vram = devices[0].get("vram_total")
            gpu = f", {str(devices[0].get('name') or 'GPU')}"
            gpu += f" ({vram / 1024 ** 3:.0f} GB)" if type(vram) in (int, float) else ""
        return {"ok": True, "detail": f"ComfyUI {version}{gpu}", "latency_ms": int((time.monotonic() - start) * 1000)}

    def validate_params(self, job_type, mode, params, files):
        mode = self.require(job_type, mode)
        clean = check_destination(clean_params(self.fields(job_type, mode), params, files, ignore=FOREIGN_OPTIONS))
        needs_inputs(find_workflow(self.settings, job_type, mode, clean.get("workflow")), clean)
        return clean

    def execute(self, job_type, mode, params, ctx):
        mode = self.require(job_type, mode)
        url, private = self._server(self.settings)
        options = dict(label="ComfyUI", secret_headers=self._headers(ctx.get_secret("COMFYUI_API_KEY")),
                       allow_private_network=private)

        def upload(file_id):
            data, mime, ext = read_input(ctx, file_id)
            boundary = "veil" + uuid.uuid4().hex
            name = f"veil_{uuid.uuid4().hex[:12]}{ext}"
            body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"type\"\r\n\r\ninput\r\n"
                    f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; filename=\"{name}\"\r\n"
                    f"Content-Type: {mime}\r\n\r\n").encode() + data + f"\r\n--{boundary}--\r\n".encode()
            saved = http_object(f"{url}/upload/image", method="POST", body=body, timeout=120,
                                headers={"Content-Type": f"multipart/form-data; boundary={boundary}"}, **options)
            if not isinstance(saved.get("name"), str):
                raise ProviderError("ComfyUI did not accept the input file")
            return f"{saved['subfolder']}/{saved['name']}" if saved.get("subfolder") else saved["name"]

        workflow = fill_workflow(find_workflow(self.settings, job_type, mode, params.get("workflow")), params, upload)
        reply = http_object(f"{url}/prompt", method="POST", timeout=60,
                            payload={"prompt": workflow, "client_id": uuid.uuid4().hex}, **options)
        prompt_id = reply.get("prompt_id")
        if not isinstance(prompt_id, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,64}", prompt_id):
            raise ProviderError("ComfyUI rejected the workflow. Check its nodes and models")
        ctx.update_meta({"comfyui_prompt_id": prompt_id})
        ctx.log("ComfyUI accepted the workflow")

        def stop():
            # Drop it if still waiting. Interrupt only a running job, which may otherwise be someone else's.
            http_call(f"{url}/queue", method="POST", payload={"delete": [prompt_id]}, timeout=10, **options)
            try:
                running = http_object(f"{url}/queue", timeout=10, **options).get("queue_running")
                mine = not isinstance(running, list) or prompt_id in json.dumps(running)
            except ProviderError:
                mine = True
            if mine:
                http_call(f"{url}/interrupt", method="POST", payload={"prompt_id": prompt_id}, timeout=10, **options)

        def fetch():
            entry = http_object(f"{url}/history/{prompt_id}", timeout=30, **options).get(prompt_id)
            if not isinstance(entry, dict):
                return None
            status = entry.get("status") or {}
            if status.get("status_str") == "error":
                remote.finished()
                raise ProviderError("ComfyUI failed: " + failure(status))
            return entry if status.get("completed", True) else None

        with RemoteCancel(ctx, stop) as remote:
            entry = poll(ctx, fetch, every=2, limit=2 * 60 * 60, label="ComfyUI")
        kind = "audio" if mode == "dialogue" else "video" if mode == "lipsync" else OUTPUT_KIND[job_type]
        folder, name = image_folder(ctx, params) if job_type == "image" else (ctx.output_dir, None)
        results = []
        for item in artifacts(entry.get("outputs"), kind)[:4]:
            query = urllib.parse.urlencode({k: item.get(k) or "" for k in ("filename", "subfolder", "type")})
            path = self.download(f"{url}/view?{query}", folder, name or self.output_stem(f"comfyui_{mode}"), kind,
                                 unredirected_headers=options["secret_headers"], allow_private_network=private)
            results.append((kind, path))
        if not results:
            raise ProviderError(f"The workflow finished without {kind} output")
        return results


def failure(status: dict) -> str:
    for message in status.get("messages") or []:
        if isinstance(message, list) and len(message) == 2 and message[0] == "execution_error":
            detail = message[1] if isinstance(message[1], dict) else {}
            return f"{detail.get('node_type', 'node')}: {detail.get('exception_message', 'error')}"
    return "see the ComfyUI log"


def artifacts(outputs, kind) -> list[dict]:
    """Saved files of one kind. Previews count only when nothing was saved."""
    exts = {"image": IMAGE_EXTS, "video": VIDEO_EXTS, "audio": AUDIO_EXTS}[kind]
    found = []
    for node in outputs.values() if isinstance(outputs, dict) else ():
        for group in node.values() if isinstance(node, dict) else ():
            for item in group if isinstance(group, list) else ():
                if isinstance(item, dict) and isinstance(item.get("filename"), str) \
                        and Path(item["filename"]).suffix.lower() in exts and item not in found:
                    found.append(item)
    return [i for i in found if i.get("type") == "output"] or found
