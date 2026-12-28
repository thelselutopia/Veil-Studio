"""Custom HTTP providers described entirely by settings: fal.ai, Replicate, Higgsfield or your own."""
from __future__ import annotations

import json
import re
import time

from .base import WEBHOOK_TEMPLATES as WEBHOOK_TEMPLATES
from .base import (FOREIGN_OPTIONS, JOB_MODES, JOB_TYPES, MAX_JSON_MEDIA_BYTES, OUTPUT_KIND, BaseProvider, ProviderError,
                   ProviderInfo, RemoteCancel, check_destination, check_template, clean_params, decode_media, dotted,
                   fill_template, generic_fields, http_call, http_object, image_folder, net_guard, origin, poll, readiness,
                   remote_url, sniff)

FORBIDDEN_HEADERS = {"host", "content-length", "transfer-encoding", "connection", "content-type"}


class HttpWebhookProvider(BaseProvider):
    mode_aliases = {"speak": "lipsync"}

    def __init__(self, config: dict, settings=None, studio_root=None):
        slug = config.get("id")
        if not isinstance(slug, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", slug):
            raise ValueError("Invalid custom provider ID")
        jobs = tuple(j for j in JOB_TYPES if j in (config.get("jobs") or ()))
        if not jobs:
            raise ValueError("Choose at least one job type for the custom provider")
        wanted = config.get("modes") or [m for job in jobs for m in JOB_MODES[job][:1]]
        modes = {job: tuple(m for m in JOB_MODES[job] if m in wanted) for job in jobs}
        modes = {job: found or JOB_MODES[job][:1] for job, found in modes.items()}
        if config.get("mode", "sync") not in ("sync", "sync_json", "async_poll"):
            raise ValueError("Invalid request mode")
        self.saved = config
        secret = self.secret_key(config)
        self.info = ProviderInfo(id=f"http:{slug}", title=str(config.get("title") or slug)[:120], jobs=jobs, modes=modes,
                                 pricing_tier="byo_api", lane="cloud_api", secret_keys=(secret,) if secret else ())
        super().__init__(settings, studio_root)

    @staticmethod
    def secret_key(config) -> str | None:
        """Only this provider's own key. A custom entry can never name another provider's secret."""
        auth = config.get("auth") or {}
        if not auth:
            return None
        own = f"custom:{config.get('id')}"
        if auth.get("secret_key", own) != own:
            raise ValueError("A custom provider can only use its own key")
        return own

    def _auth(self, config, key) -> dict[str, str]:
        auth = config.get("auth") or {}
        if not auth or not key:
            return {}
        header = auth.get("header") or "Authorization"
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", header) or header.lower() in FORBIDDEN_HEADERS:
            raise ValueError("Invalid auth header")
        return {header: f"{auth.get('prefix', '')}{key}"}

    def fields(self, job_type, mode):
        return generic_fields(job_type, mode)

    def check_ready(self, settings, mode=None):
        missing = []
        if not re.match(r"https?://", self.saved.get("submit_url") or ""):
            missing.append("Add a submit URL in Settings")
        if self.info.secret_keys and not settings.secrets.get(self.info.secret_keys[0]):
            missing.append(f"Add an API key for {self.info.title} in Settings")
        return readiness(missing)

    def test_connection(self, settings, draft=None):
        config = {**self.saved, **(draft or {}), "id": self.saved["id"]}
        private = config.get("allow_private_network") is True
        start = time.monotonic()
        submit = config.get("submit_url") or ""
        health = config.get("health_url")
        net_guard.validate_outbound_url(submit, allow_private_network=private)
        if not health:
            detail = "Address accepted. Add a health URL to test the key too"
        else:
            # Never POST to submit_url here, because that could start a paid job. The saved key goes
            # only to the saved service, not to an address that is still being typed.
            stored = self.config(settings).get("submit_url")
            trusted = bool(stored) and origin(stored) == origin(submit) == origin(health)
            key = settings.secrets.get(self.info.secret_keys[0]) if trusted and self.info.secret_keys else None
            http_call(health, label=self.info.title, timeout=10, allow_private_network=private,
                      secret_headers=self._auth(config, key))
            detail = "Service reachable" + ("" if key else ". The key was not tested")
        return {"ok": True, "detail": detail, "latency_ms": int((time.monotonic() - start) * 1000)}

    def validate_params(self, job_type, mode, params, files):
        mode = self.require(job_type, mode)
        clean = check_destination(clean_params(self.fields(job_type, mode), params, files, ignore=FOREIGN_OPTIONS))
        names = check_template(self.saved.get("payload_template") or {})
        if mode == "animate" and names & {"image_data_uri", "image_base64", "first_frame_data_uri", "first_frame_base64"} \
                and not (clean.get("first_frame_id") or clean.get("ref_ids")):
            raise ValueError("First frame is required")
        return clean

    def execute(self, job_type, mode, params, ctx):
        mode = self.require(job_type, mode)
        config = self.saved
        mapping = config.get("response_mapping") or {}
        private = config.get("allow_private_network") is True
        submit = config["submit_url"]
        auth = self._auth(config, ctx.get_secret(self.info.secret_keys[0]) if self.info.secret_keys else None)
        if self.info.secret_keys and not auth:
            raise ProviderError(f"Add an API key for {self.info.title} in Settings")

        def options(url):
            # Responses choose later URLs, so the key follows only to the service it belongs to.
            return dict(label=self.info.title, allow_private_network=private, max_bytes=MAX_JSON_MEDIA_BYTES,
                        secret_headers=auth if origin(url) == origin(submit) else {})

        payload = fill_template(config.get("payload_template") or {"prompt": "$prompt"}, params, ctx, job_type, mode)
        kind = "audio" if mode == "dialogue" else "video" if mode == "lipsync" else OUTPUT_KIND[job_type]
        folder, name = image_folder(ctx, params) if job_type == "image" else (ctx.output_dir, None)
        stem = name or self.output_stem(f"{config['id']}_{mode}")
        waiting = config.get("mode") == "async_poll"
        ctx.log(f"Sending the job to {self.info.title}")
        fields, raw = http_call(submit, method="POST", payload=payload, timeout=120 if waiting else 900, **options(submit))
        if not waiting and (sniff(raw) or ("",))[0] == kind:
            return [(kind, self.save_media(raw, folder, stem, kind))]
        try:
            reply = json.loads(raw)
        except (ValueError, RecursionError):
            raise ProviderError(f"{self.info.title} did not return JSON") from None
        if waiting:
            reply = self._wait(reply, mapping, submit, private, options, ctx)
        return self._collect(reply, mapping, submit, private, auth, folder, stem, kind)

    def _wait(self, reply, mapping, submit, private, options, ctx):
        done = {str(v).lower() for v in mapping.get("done_values") or ("completed", "succeeded")}
        failed = {str(v).lower() for v in mapping.get("fail_values") or ("failed", "cancelled", "canceled", "error")}
        status_path = mapping.get("status_path") or "status"
        named = {}
        for which in ("status", "result", "cancel"):
            path = mapping.get(f"{which}_url_path")
            value = dotted(reply, path) if path else None
            named[which] = remote_url(value, submit, private) if value else None

        def outcome(data):
            state = str(dotted(data, status_path) or "").lower()
            if state in failed:
                remote.finished()
                detail = dotted(data, "error") or dotted(data, "detail")
                raise ProviderError(f"{self.info.title} job {state}" + (f": {detail}" if isinstance(detail, str) else ""))
            return data if state in done else None

        def stop():
            if named["cancel"]:
                method = "PUT" if str(mapping.get("cancel_method", "")).upper() == "PUT" else "POST"
                http_call(named["cancel"], method=method, payload={}, timeout=10, **options(named["cancel"]))

        with RemoteCancel(ctx, stop) as remote:
            data = outcome(reply)
            if data is None:
                if not named["status"]:
                    raise ProviderError(f"{self.info.title} did not return a status URL")
                data = poll(ctx, lambda: outcome(http_object(named["status"], timeout=60, **options(named["status"]))),
                            every=3, limit=60 * 60, label=self.info.title)
            remote.finished()
        path = mapping.get("result_url_path")
        late = dotted(data, path) if path else None
        result = remote_url(late, submit, private) if late else named["result"]
        return http_object(result, timeout=120, **options(result)) if result else data

    def _collect(self, reply, mapping, submit, private, auth, folder, stem, kind):
        encoded = dotted(reply, mapping["output_base64_path"]) if mapping.get("output_base64_path") else None
        value = dotted(reply, mapping["output_url_path"]) if mapping.get("output_url_path") else None
        encoded = encoded[0] if isinstance(encoded, list) and encoded else encoded
        value = value[0] if isinstance(value, list) and value else value
        if isinstance(value, dict):
            value = value.get("url")
        if isinstance(value, str) and value.startswith("data:"):
            encoded, value = value, None
        if isinstance(encoded, str) and encoded:
            return [(kind, self.save_media(decode_media(encoded), folder, stem, kind))]
        if not value:
            raise ProviderError(f"{self.info.title} finished without an output. Check the response paths in Settings")
        url = remote_url(value, submit, private)
        # Finished files usually sit on a CDN or a presigned bucket, which must never see the key.
        return [(kind, self.download(url, folder, stem, kind, allow_private_network=private,
                                     unredirected_headers=auth if origin(url) == origin(submit) else {}))]
