"""Finds, orders and tests providers. Settings are read live, so edits need no restart."""
from __future__ import annotations

import logging
import time
from copy import deepcopy
from pathlib import Path

from .base import JOB_TYPES, WEBHOOK_TEMPLATES, BaseProvider, ProviderInfo, reason
from .colab_cli import ColabCliProvider
from .comfyui import ComfyUIProvider
from .elevenlabs import ElevenLabsProvider
from .google_gemini import GoogleGeminiProvider
from .http_webhook import HttpWebhookProvider
from .local_free import LocalFreeProvider
from .openai_images import OpenAIProvider
from .runpod import RunPodProvider

__all__ = ["ProviderRegistry", "WEBHOOK_TEMPLATES", "JOB_TYPES", "BaseProvider", "ProviderInfo"]

BUILTINS = (LocalFreeProvider, GoogleGeminiProvider, OpenAIProvider, ColabCliProvider, RunPodProvider, ComfyUIProvider,
            ElevenLabsProvider)
# Local tools win where they do the same work for free. Elsewhere they are the last resort.
FREE_FIRST_JOBS = ("audio", "titles")
FREE_FIRST_MODES = ("dialogue", "rescue", "previs_export", "stage_render")


class ProviderRegistry:
    def __init__(self, settings, studio_root: Path):
        self.settings = settings
        self.studio_root = Path(studio_root)
        self._providers = {}
        self._custom = {}
        self._custom_source = None
        for kind in BUILTINS:
            self.register(kind())
        # The sound and engine scripts run in this process too, and should see the same settings.
        from scripts import sound_dept
        sound_dept.use_settings(settings)
        self.refresh_custom_providers()

    def register(self, provider: BaseProvider) -> None:
        if provider.info.id in self._providers:
            raise ValueError(f"Provider {provider.info.id} already exists")
        self._providers[provider.info.id] = provider.bind(self.settings, self.studio_root)

    def refresh_custom_providers(self) -> None:
        items = deepcopy((self.settings.get_all().get("providers") or {}).get("custom_http") or [])
        found = {}
        for item in items:
            try:
                provider = HttpWebhookProvider(item, self.settings, self.studio_root)
            except (ValueError, TypeError, AttributeError) as exc:
                logging.warning("Skipping a custom provider: %s", exc)
                continue
            found[provider.info.id] = provider
        self._custom, self._custom_source = found, items

    def _all(self) -> dict[str, BaseProvider]:
        current = (self.settings.get_all().get("providers") or {}).get("custom_http") or []
        if current != self._custom_source:
            self.refresh_custom_providers()
        return {**self._providers, **self._custom}

    def _enabled(self, provider: BaseProvider) -> bool:
        return (self.settings.get_provider_config(provider.info.id) or {}).get("enabled", True) is not False

    def list_providers(self) -> list[dict]:
        rows = []
        for provider in self._all().values():
            info, enabled = provider.info, self._enabled(provider)
            ready = provider.check_ready(self.settings)
            rows.append({
                "id": info.id, "title": info.title, "jobs": list(info.jobs),
                "modes": {job: list(modes) for job, modes in info.modes.items()},
                "pricing_tier": info.pricing_tier, "lane": info.lane, "enabled": enabled,
                "ready": enabled and ready["ready"], "detail": ready["detail"] if enabled else "Disabled in Settings",
                "missing": ready["missing"], "secret_keys": list(info.secret_keys),
                "config_schema": deepcopy(info.config_schema), "option_schema": deepcopy(provider.option_schema()),
            })
        return rows

    def get(self, provider_id: str) -> BaseProvider | None:
        return self._all().get(provider_id)

    def resolve(self, job_type: str, provider_id: str | None = None, mode: str | None = None) -> BaseProvider:
        """Pick a provider. An explicit choice is returned even when not ready, so callers can say why."""
        if job_type not in JOB_TYPES:
            raise ValueError(f"Unknown job type {job_type!r}")
        providers = self._all()
        if provider_id and provider_id != "auto":
            provider = providers.get(provider_id)
            if provider is None:
                raise LookupError(f"Unknown provider {provider_id!r}")
            if not provider.supports(job_type, mode):
                raise ValueError(f"{provider.info.title} does not support {job_type}" + (f" / {mode}" if mode else ""))
            if not self._enabled(provider):
                raise LookupError(f"{provider.info.title} is disabled in Settings")
            return provider
        if not provider_id:
            chosen = providers.get(self.settings.get_default_provider(job_type))
            # A default that cannot do this mode should not block a provider that can.
            if chosen and self._enabled(chosen) and chosen.supports(job_type, mode):
                return chosen
        able = [p for p in providers.values() if p.supports(job_type, mode)]
        if not able:
            raise ValueError(f"No provider supports {job_type}" + (f" / {mode}" if mode else ""))
        free_first = job_type in FREE_FIRST_JOBS or mode in FREE_FIRST_MODES
        able.sort(key=lambda p: (p.info.id == "local_free") != free_first)
        hints = []
        for provider in able:
            if not self._enabled(provider):
                continue
            ready = provider.check_ready(self.settings, provider.canonical_mode(mode))
            if ready["ready"]:
                return provider
            hints.append(f"{provider.info.title}: {ready['detail']}")
        raise LookupError(f"No provider is ready for {job_type}. " + (". ".join(hints) or "Enable one in Settings") + ".")

    def test_provider(self, provider_id: str, draft: dict | None = None) -> dict:
        """Read-only check that never starts a generation. Unsaved custom providers can be tested by draft."""
        if draft is not None and not isinstance(draft, dict):
            raise ValueError("Expected a draft object")
        provider = self.get(provider_id)
        if provider is None and draft and str(provider_id).startswith("http:"):
            provider = HttpWebhookProvider({**draft, "id": provider_id[5:]}, self.settings, self.studio_root)
        if provider is None:
            raise LookupError(f"Unknown provider {provider_id!r}")
        start = time.monotonic()
        try:
            result = provider.test_connection(self.settings, draft)
        except (RuntimeError, ValueError, OSError) as exc:
            # Remote services can echo credentials. Studio's own messages never hold one.
            result = {"ok": False, "detail": reason(exc)}
        return {"ok": bool(result["ok"]), "provider": provider_id,
                "detail": self.settings.secrets.redact(str(result["detail"]))[:300],
                "latency_ms": int((time.monotonic() - start) * 1000)}
