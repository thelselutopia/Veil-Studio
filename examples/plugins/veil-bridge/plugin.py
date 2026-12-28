"""Explicit outbound export to an operator-configured HTTPS receiver."""
import base64
import json
import os
from urllib.parse import urlsplit

from veil_studio.net_guard import safe_http_request

ENDPOINT = ""
LIMIT = 25 * 1024 * 1024


def register(ctx):
    def export(query, body):
        endpoint = ctx.settings.get("endpoint", ENDPOINT)
        token = ctx.secrets.get("foundry_api_key")
        if not token or not endpoint.startswith("https://"):
            return 400, {"ok": False, "error": "Configure the bridge first."}
        value = body.get("kind")
        if value not in ("battlemap", "backdrop", "cutscene"):
            return 400, {"ok": False, "error": "Invalid kind."}
        path = ctx.files.resolve_id(body.get("file_id"))
        extensions = {".png", ".jpg", ".jpeg", ".webp"}
        if value == "cutscene":
            extensions = {".mp4", ".webm"}
        if not path or path.is_symlink() or path.suffix.lower() not in extensions:
            return 400, {"ok": False, "error": "Invalid media."}
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as source:
            data = source.read(LIMIT + 1)
        if not data or len(data) > LIMIT:
            return 400, {"ok": False, "error": "Expected content up to 25 MiB."}
        payload = {"name": path.name, "kind": value, "data": base64.b64encode(data).decode("ascii")}
        status, _, _ = safe_http_request(
            endpoint, method="POST", headers={"Content-Type": "application/json"},
            unredirected_headers={"Authorization": "Bearer " + token},
            body=json.dumps(payload).encode(), max_bytes=65536,
            allowed_hosts=[urlsplit(endpoint).hostname],
        )
        if not 200 <= status < 300:
            return 502, {"ok": False, "error": "Receiver rejected export."}
        return 200, {"ok": True}

    ctx.add_route("POST", "export", export)
