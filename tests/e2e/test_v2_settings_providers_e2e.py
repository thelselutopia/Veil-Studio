"""v2.0 in a real browser: Settings, write-only keys, provider pickers and Omni multi-turn edits.

The settings and provider routes are mocked here, so no key, network or GPU is ever used.
test_real_server runs the same window against the real routes when the server has them.
"""

import copy
import json
import os
import re
from contextlib import contextmanager
from pathlib import Path

import pytest

from tests.e2e.test_browser_e2e import select_pipeline_tool

SECRET = "sk-e2e-never-show-this-0123456789"
JOBS = {
    "image": ["generate", "relight"], "video": ["animate"], "voice_lipsync": ["lipsync"],
    "audio": ["sfx", "ambience", "score"],
}


def provider(id, title, tier, modes, **extra):
    return {"id": id, "title": title, "jobs": list(modes), "modes": modes, "pricing_tier": tier, "lane": "cloud_api",
            "enabled": True, "ready": True, "detail": "Ready", "missing": [], "secret_keys": [],
            "config_schema": [], "option_schema": {}, **extra}


def pick(*jobs):
    return {job: JOBS[job] for job in jobs}


class Backend:
    """The Phase 1 contract: settings, write-only secrets, providers, connection tests and jobs."""

    def __init__(self, take=None):
        self.take = take
        self.secrets, self.posts, self.jobs = {}, [], []
        self.colab = True
        self.settings = {
            "schema_version": 1,
            "tools": dict.fromkeys(("blender", "ffmpeg", "bloodshot_dir", "earshot", "colab", "colab_ideogram",
                                    "colab_previs", "sign_rescue", "colab_foley"), ""),
            "services": {"acestep_url": "http://127.0.0.1:8085", "zonos3_url": "http://127.0.0.1:1919",
                         "comfyui_url": "http://127.0.0.1:8188", "mirli_url": "http://127.0.0.1:17494",
                         "voicestudio_url": "http://127.0.0.1:3900"},
            "defaults": {"image": "auto", "video": "colab_cli", "voice_lipsync": "auto",
                         "audio": "local_free", "titles": "local_free"},
            "workspace": {"default_cycles_samples": 32, "show_colab_strip": "auto", "strip_output_metadata": True},
            "providers": {
                "local_free": {"enabled": True},
                "google_gemini": {"enabled": True, "video_model": "gemini-omni-1.2-flash",
                                  "image_model": "gemini-nano-banana-3", "imagen_model": "imagen-3.0-generate-002",
                                  "default_resolution": "1080p", "default_aspect": "16:9", "relax_safety": False},
                "openai": {"enabled": True, "image_model": "gpt-image-2.6-sunburst", "default_quality": "high",
                           "default_aspect": "16:9"},
                "colab_cli": {"enabled": True, "r2_bucket": ""},
                "runpod": {"enabled": True, "payload_preset": "wan_i2v_v1",
                           "endpoints": {"image": "", "video": "", "voice_lipsync": "", "audio": ""}},
                "comfyui": {"enabled": True, "url": "http://127.0.0.1:8188", "allow_private_network": True, "workflows": {}},
                "elevenlabs": {"enabled": True, "model_id": "eleven_flash_v2_5", "voices": {}},
                "custom_http": [],
            },
        }

    def status(self, key):
        saved = key in self.secrets
        return {"configured": saved, "source": "secrets_file" if saved else "none", "updated_at": 1 if saved else None}

    def providers(self):
        config = self.settings["providers"]
        seconds = {"key": "steps", "label": "Steps", "type": "integer", "min": 1, "max": 60, "default": 25}
        built = [
            provider("local_free", "Local / Free", "free_local", {
                "voice_lipsync": ["dialogue"], "audio": ["sfx", "ambience", "score", "mix"], "titles": ["title_card"]}),
            provider("google_gemini", "Google Gemini", "byo_api",
                     {**pick("image", "voice_lipsync"), "video": ["animate", "edit_turn"]}, secret_keys=["GEMINI_API_KEY"],
                     option_schema={"animate": [{"key": "resolution", "type": "select", "default": "1080p",
                                                 "options": ["360p", "720p", "1080p", "4k"]}]}),
            provider("openai", "OpenAI", "byo_api", {"image": ["generate", "relight"]},
                     secret_keys=["OPENAI_API_KEY"],
                     option_schema={"relight": [{"key": "quality", "type": "select", "default": "high",
                                                 "options": ["auto", "low", "medium", "high"]}]}),
            provider("colab_cli", "Colab CLI", "byo_gpu", {**pick("image", "video", "voice_lipsync"),
                                                             "audio": ["video_foley"]}),
            provider("runpod", "RunPod Serverless", "byo_gpu", pick(*JOBS), secret_keys=["RUNPOD_API_KEY"],
                     option_schema={"animate": [seconds, {"key": "negative_prompt", "label": "Avoid", "type": "text"}]}),
            provider("comfyui", "ComfyUI", "byo_gpu", pick(*JOBS), secret_keys=["COMFYUI_API_KEY"]),
            provider("elevenlabs", "ElevenLabs", "byo_api", {"voice_lipsync": ["dialogue"], "audio": ["sfx", "ambience"]},
                     secret_keys=["ELEVENLABS_API_KEY"]),
        ]
        for item in config["custom_http"]:
            built.append(provider("http:" + item["id"], item["title"], "byo_api",
                                  {job: item["modes"] for job in item["jobs"]}, secret_keys=[item["auth"]["secret_key"]]))
        for item in built:
            item["enabled"] = config.get(item["id"], {}).get("enabled", True)
        return built

    def snapshot(self):
        keys = {key for item in self.providers() for key in item["secret_keys"]}
        return {"ok": True, "settings": self.settings, "secrets": {key: self.status(key) for key in sorted(keys)}}

    def merge(self, base, patch):
        for key, value in patch.items():
            if isinstance(value, dict) and isinstance(base.get(key), dict):
                self.merge(base[key], value)
            else:
                base[key] = copy.deepcopy(value)

    def answer(self, method, path, body):
        if method == "POST":
            self.posts.append((path, body))
        if path == "settings" and method == "GET":
            return {**self.snapshot(), "tool_probes": {
                name: {"ready": name in ("blender", "ffmpeg"), "detail": "Ready"} for name in self.settings["tools"]}}
        if path == "settings":
            self.merge(self.settings, body)
            return {**self.snapshot(), "providers": self.providers()}
        if path == "settings/secrets":
            if body.get("clear"):
                self.secrets.pop(body["key"], None)
            else:
                self.secrets[body["key"]] = body["value"]
            return {"ok": True, "key": body["key"], "status": self.status(body["key"])}
        if path == "providers/test":
            ok = body["provider"] != "runpod"
            return {"ok": ok, "provider": body["provider"], "latency_ms": 42,
                    "detail": "Key accepted" if ok else "No endpoint ID yet"}
        if path == "providers":
            strip = self.settings["workspace"]["show_colab_strip"]
            auto = self.colab and self.settings["providers"]["colab_cli"]["enabled"]
            return {"ok": True, "defaults": self.settings["defaults"], "providers": self.providers(),
                    "colab_strip_visible": strip == "always" or (strip == "auto" and auto), "webhook_templates": []}
        if path == "jobs/execute":
            job = {"id": f"{len(self.jobs):012x}", "title": "Omni", "status": "running", "kind": "provider_" + body["job_type"],
                   "lane": "cloud_api", "outputs": [], "logs": [], "meta": {"provider": body["provider"], "mode": body["mode"]}}
            self.jobs.insert(0, job)
            return {"ok": True, "job": job}
        raise AssertionError(path)

    def sent(self, path):
        return [body for name, body in self.posts if name == path]

    def install(self, page):
        def handle(route):
            request = route.request
            path = request.url.split("/api/", 1)[1].split("?")[0]
            body = json.loads(request.post_data) if request.post_data else None
            route.fulfill(json=self.answer(request.method, path, body))

        page.route(re.compile(r"/api/(settings(/secrets)?|providers(/test)?|jobs/execute)$"), handle)
        page.route(re.compile(r"/api/colab/status$"), lambda route: route.fulfill(
            json={"ok": True, "balance_cu": 88.5, "active_count": 0}))
        tools = ("blender", "ffmpeg", "earshot", "acestep", "zonos3", "elevenlabs", "colab", "colab_ideogram",
                 "colab_previs", "sign_rescue", "colab_foley", "bloodshot")
        page.route(re.compile(r"/api/capabilities$"), lambda route: route.fulfill(
            json={"ok": True, "tools": {name: {"ready": True, "detail": "Ready"} for name in tools}, "voices": []}))

        def jobs(route):
            name = route.request.url.rsplit("/", 1)[1]
            found = next((job for job in self.jobs if job["id"] == name), None)
            route.fulfill(json=found or {"ok": True, "jobs": self.jobs})

        page.route(re.compile(r"/api/jobs(/[0-9a-f]{12})?$"), jobs)
        if self.take:
            def files(route):
                data = route.fetch().json()
                data["videos"] = [self.take, *data["videos"]]
                route.fulfill(json=data)

            page.route(re.compile(r"/api/files$"), files)
            page.route(re.compile(r"/api/frame\?id=" + self.take["id"]), lambda route: route.fulfill(
                content_type="image/svg+xml", body='<svg xmlns="http://www.w3.org/2000/svg" width="16" height="9"/>'))


@pytest.fixture
def shot(tmp_path):
    out = Path(os.getenv("VEIL_E2E_SCREENSHOT_DIR", tmp_path))
    out.mkdir(parents=True, exist_ok=True)

    def save(page, name):
        page.wait_for_load_state("networkidle")
        page.screenshot(path=out / f"{name}.png", animations="disabled")

    return save


@contextmanager
def studio_page(server, backend=None):
    """The viewer at 1440x900. Fails on any page, console, network or HTTP error."""
    from playwright.sync_api import expect, sync_playwright

    expect.set_options(timeout=20000)
    system = Path("/usr/bin/chromium")
    errors = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=True, executable_path=str(system) if system.is_file() else None,
            args=["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900}, reduced_motion="reduce")
            page.set_default_timeout(15000)
            page.on("pageerror", lambda err: errors.append(str(err)))
            page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
            page.on("requestfailed", lambda r: errors.append(f"{r.failure} {r.url}"))
            page.on("response", lambda r: errors.append(f"{r.status} {r.url}") if r.status >= 400 else None)
            if backend:
                backend.install(page)
            page.goto(server.url + "/viewer/", wait_until="networkidle")
            yield page
            assert not errors, "\n".join(errors)
        finally:
            browser.close()


def open_settings(page, tab=None):
    from playwright.sync_api import expect

    page.locator("header").get_by_role("button", name="Settings").click()
    dialog = page.get_by_role("dialog", name="Settings")
    expect(dialog).to_be_visible()
    if tab:
        dialog.get_by_role("tab", name=tab).click()
    expect(dialog.locator("#settings-body")).to_be_visible()
    return dialog


def assert_hidden_everywhere(page, secret):
    """Not in the markup, the visible text, or any field a script could read."""
    assert secret not in page.content()
    assert secret not in page.evaluate(
        "() => [...document.querySelectorAll('input, textarea')].map(node => node.value).join('\\n')")


def open_tool(page, tool):
    page.locator("#tab-pipeline").click()
    select_pipeline_tool(page, tool)


def test_settings_tabs_and_paths(studio):
    from playwright.sync_api import expect

    backend = Backend()
    with studio_page(studio, backend) as page:
        dialog = open_settings(page)
        for name, panel in [("AI Providers", "providers"), ("Bridges", "bridges"), ("General", "general")]:
            dialog.get_by_role("tab", name=name).click()
            expect(dialog.locator("[role=tabpanel]:visible")).to_have_count(1)
            expect(dialog.locator("#settings-panel-" + panel)).to_be_visible()
        dialog.get_by_role("tab", name="General").press("ArrowRight")
        expect(dialog.get_by_role("tab", name="AI Providers")).to_be_focused()
        dialog.get_by_role("tab", name="General").click()

        expect(dialog.locator("[data-probe=blender]")).to_have_text("Ready")
        expect(dialog.locator("[data-probe=earshot]")).to_have_text("Missing")
        dialog.locator("#set-tools-blender").fill("/opt/blender/blender")
        dialog.locator("#set-workspace-default-cycles-samples").fill("64")
        dialog.get_by_role("button", name="Save Settings").click()
        expect(dialog.locator("#settings-status")).to_contain_text("Saved")
        # Only what changed is sent, so untouched defaults never override the server's environment.
        assert backend.sent("settings") == [
            {"tools": {"blender": "/opt/blender/blender"}, "workspace": {"default_cycles_samples": 64}}]

        dialog.locator("[data-close]").click()
        expect(dialog).to_be_hidden()
        dialog = open_settings(page)
        expect(dialog.locator("#set-tools-blender")).to_have_value("/opt/blender/blender")


def test_keys_are_write_only(studio, shot):
    from playwright.sync_api import expect

    backend = Backend()
    with studio_page(studio, backend) as page:
        dialog = open_settings(page, "AI Providers")
        cards = dialog.locator("#settings-providers [data-provider-card]")
        assert cards.evaluate_all("nodes => nodes.map(node => node.dataset.providerCard)") == [
            "local_free", "google_gemini", "openai", "colab_cli", "runpod", "comfyui", "elevenlabs"]
        for tier in ("Free Local", "BYO GPU", "BYO API"):
            expect(cards.get_by_text(tier, exact=True).first).to_be_visible()

        gemini = dialog.locator("[data-provider-card=google_gemini]")
        status = gemini.locator("[data-role=key-status]")
        field = gemini.get_by_label("Google Gemini API key")
        expect(status).to_have_text("Not Configured")
        expect(field).to_have_attribute("type", "password")
        expect(gemini.get_by_role("button", name="Clear Key")).to_be_hidden()
        field.fill(SECRET)
        gemini.get_by_role("button", name="Save Key").click()
        expect(status).to_have_text("Configured via Settings")
        expect(field).to_have_value("")
        assert backend.secrets == {"GEMINI_API_KEY": SECRET}
        assert_hidden_everywhere(page, SECRET)
        assert SECRET not in page.evaluate("() => fetch('../api/settings').then(r => r.text())")

        # The connection test carries the fields on screen, saved or not, and never a key.
        gemini.locator("#set-google_gemini-video_model").fill("gemini-omni-next")
        gemini.get_by_role("button", name="Test Connection").click()
        expect(gemini.locator("[data-role=test-status]")).to_have_text("OK · 42 ms · Key accepted")
        [tested] = backend.sent("providers/test")
        assert tested["provider"] == "google_gemini"
        assert tested["draft"]["video_model"] == "gemini-omni-next"
        assert SECRET not in json.dumps(tested)
        shot(page, "v2-settings-providers")

        runpod = dialog.locator("[data-provider-card=runpod]")
        runpod.get_by_role("button", name="Test Connection").click()
        expect(runpod.locator("[data-role=test-status]")).to_have_text("Error · 42 ms · No endpoint ID yet")
        runpod.get_by_label("Video endpoint ID").fill("abc123")
        runpod.get_by_role("button", name="Save RunPod Serverless settings").click()
        expect(runpod.locator("[data-role=test-status]")).to_contain_text("saved")
        assert backend.settings["providers"]["runpod"]["endpoints"]["video"] == "abc123"

        gemini.get_by_role("button", name="Clear Key").click()
        expect(status).to_have_text("Not Configured")
        assert backend.secrets == {}

        # A key that was typed and not saved does not stay behind.
        field.fill(SECRET)
        dialog.locator("[data-close]").click()
        expect(dialog).to_be_hidden()
        assert_hidden_everywhere(page, SECRET)


def test_animate_providers_and_refine(studio, shot):
    from playwright.sync_api import expect

    backend = Backend({"id": "0123456789abcdef", "name": "gemini_rooftop.mp4", "label": "outputs/gemini_rooftop.mp4",
                       "rel": "outputs/gemini_rooftop.mp4", "kind": "video", "group": "workspace", "mtime": 1798470000,
                       "interaction_id": "int-abc.123"})
    with studio_page(studio, backend) as page:
        open_tool(page, "animate")
        picker = page.locator("#animate-provider")
        seconds = page.locator("#animate-duration")
        h3 = page.locator("#animate-engine, #animate-gpu, #animate-keep, #animate-reuse")
        omni = page.locator("#animate-resolution, #animate-aspect, #animate-native-audio, #animate-relax-safety, #animate-refine")
        expect(picker).to_have_value("colab_cli")
        for i in range(4):
            expect(h3.nth(i)).to_be_visible()
        for i in range(5):
            expect(omni.nth(i)).to_be_hidden()
        assert [seconds.get_attribute(name) for name in ("min", "max")] == ["2", "8"]
        expect(page.locator("#animate-status")).to_contain_text("H3 rounds to")

        picker.select_option("runpod")
        expect(page.locator("#animate-opt-steps")).to_have_value("25")
        expect(page.locator("#animate-opt-negative_prompt")).to_be_visible()

        picker.select_option("google_gemini")
        expect(page.locator("#animate-opt-steps")).to_have_count(0)
        for i in range(4):
            expect(h3.nth(i)).to_be_hidden()
        for i in range(5):
            expect(omni.nth(i)).to_be_visible()
        assert [seconds.get_attribute(name) for name in ("min", "max")] == ["3", "15"]
        assert page.locator("#animate-resolution option:enabled").evaluate_all("nodes => nodes.map(node => node.value)") == [
            "360p", "720p", "1080p", "4k"]
        # Omni clips that end on a chosen frame are shorter.
        page.locator("#animate-last").select_option(index=1)
        expect(seconds).to_have_attribute("max", "10")
        page.locator("#animate-last").select_option("")
        expect(seconds).to_have_attribute("max", "15")

        # From a finished take: Refine Take fills in the card, and only the change is sent.
        acting = page.locator("#animate-prompt").input_value()
        page.locator('#dailies-filters [data-filter="videos"]').click()
        page.locator("#dailies-grid .daily-card", has_text="Rooftop").get_by_role("button", name="→ Refine Take").click()
        expect(page.locator("#animate-refine")).to_have_value("0123456789abcdef")
        expect(page.locator("#animate-first")).to_be_hidden()
        expect(page.locator("#animate-prompt")).to_have_value("")
        expect(page.locator("#btn-animate")).to_contain_text("Refine Take")
        # Left alone, an edit keeps the take's own length and look.
        for name in ("duration", "resolution", "aspect"):
            expect(page.locator("#animate-" + name)).to_have_value("")
        page.locator("#animate-prompt").fill("Make the rain heavier and slow the camera down.")
        seconds.fill("12")
        page.locator("#animate-resolution").select_option("4k")
        shot(page, "v2-pipeline-gemini-omni")
        page.locator("#btn-animate").click()
        expect(page.locator("#animate-status")).to_contain_text("Google Gemini")
        job = backend.sent("jobs/execute")[-1]
        assert (job["job_type"], job["mode"], job["provider"]) == ("video", "edit_turn", "google_gemini")
        assert job["inputs"] == {"prompt": "Make the rain heavier and slow the camera down.",
                                 "previous_interaction_id": "int-abc.123"}
        assert (job["options"]["duration"], job["options"]["resolution"]) == (12, "4k")
        assert "aspect" not in job["options"]

        # Starting over brings the acting prompt back.
        page.locator("#animate-refine").select_option("")
        expect(page.locator("#animate-first")).to_be_visible()
        expect(page.locator("#animate-prompt")).to_have_value(acting)
        expect(page.locator("#animate-resolution")).to_have_value("1080p")

        # Colab keeps using the original route with the original payload.
        page.route("**/api/pipeline/animate", lambda route: route.fulfill(json=backend.answer(
            "POST", "jobs/execute", {"job_type": "video", "mode": "animate", "provider": "colab_cli",
                                     "legacy": json.loads(route.request.post_data)})))
        picker.select_option("colab_cli")
        page.locator("#btn-animate").click()
        expect(page.locator("#animate-status")).to_contain_text("Colab CLI")
        legacy = backend.posts[-1][1]["legacy"]
        assert set(legacy) == {"first_frame_id", "prompt", "engine", "duration", "gpu", "keep_session", "reuse_session"}


def test_speak_and_sound_providers(studio):
    from playwright.sync_api import expect

    backend = Backend()
    with studio_page(studio, backend) as page:
        open_tool(page, "speak")
        page.locator("#speak-provider").select_option("google_gemini")
        expect(page.locator("#speak-source")).to_have_value("native")
        expect(page.locator("#speak-gpu")).to_be_hidden()
        page.locator("#speak-text").fill("Nobody saw a thing.")
        page.locator("#btn-speak").click()
        expect(page.locator("#speak-status")).to_contain_text("Google Gemini")
        job = backend.sent("jobs/execute")[-1]
        assert (job["job_type"], job["mode"]) == ("voice_lipsync", "lipsync")
        assert job["inputs"]["text"] == "Nobody saw a thing."
        page.locator("#speak-provider").select_option("colab_cli")
        expect(page.locator("#speak-source")).to_have_value("elevenlabs")
        page.locator("#speak-source").select_option("audio")
        expect(page.locator("#speak-audio")).to_be_visible()
        expect(page.locator("#speak-text")).to_be_hidden()

        for tool, card in [("sound", "sfx"), ("titles", "titles")]:
            select_pipeline_tool(page, tool)
            expect(page.locator(f"#{card}-provider")).to_have_value("local_free")
            assert "($0)" in page.locator(f"#{card}-provider option").first.text_content()
        select_pipeline_tool(page, 'sound')
        # The source and its provider always agree.
        page.locator("#sfx-mode").select_option("prompt")
        expect(page.locator("#sfx-provider")).to_have_value("elevenlabs")
        page.locator("#sfx-provider").select_option("colab_cli")
        expect(page.locator("#sfx-mode")).to_have_value("video_foley")


def test_no_colab(studio, shot):
    from playwright.sync_api import expect

    backend = Backend()
    with studio_page(studio, backend) as page:
        page.locator("#tab-pipeline").click()
        strip = page.locator("#colab-strip")
        expect(strip).to_be_visible()
        expect(page.locator("#colab-balance")).to_have_text("Colab CU: 88.50 CU")
        dialog = open_settings(page, "AI Providers")
        switch = dialog.get_by_role("switch", name="Use Colab CLI")
        expect(switch).to_be_checked()
        switch.click()
        expect(switch).not_to_be_checked()
        dialog.locator("[data-close]").click()
        expect(strip).to_be_hidden()
        expect(page.locator("#pipeline-side-toggle")).to_be_visible()
        for card in ("generate", "relight", "animate", "speak"):
            values = page.locator(f"#{card}-provider option").evaluate_all("nodes => nodes.map(node => node.value)")
            assert values and "colab_cli" not in values
        shot(page, "v2-pipeline-no-colab")

        dialog = open_settings(page, "General")
        dialog.locator("#set-workspace-show-colab-strip").select_option("always")
        dialog.get_by_role("button", name="Save Settings").click()
        expect(dialog.locator("#settings-status")).to_contain_text("Saved")
        dialog.locator("[data-close]").click()
        expect(strip).to_be_visible()


def test_custom_http_provider(studio):
    from playwright.sync_api import expect

    backend = Backend()
    with studio_page(studio, backend) as page:
        dialog = open_settings(page, "AI Providers")
        dialog.get_by_role("button", name="+ Add Custom HTTP Provider").click()
        templates = dialog.locator("#custom-templates button")
        assert templates.all_text_contents() == ["fal.ai", "Replicate", "Higgsfield", "Generic JSON API"]
        templates.filter(has_text="fal.ai").click()
        expect(dialog.locator("#custom-submit-url")).to_have_value(re.compile("^https://queue.fal.run/"))
        dialog.locator("#custom-title").fill("Kling <img src=x onerror=alert(1)>")
        dialog.locator("#custom-id").fill("fal_kling")
        dialog.locator("#custom-key").fill(SECRET)
        dialog.locator("#custom-payload-template").fill("{broken")
        dialog.get_by_role("button", name="Add Provider", exact=True).click()
        expect(dialog.locator("#custom-status")).to_contain_text("not valid JSON")
        dialog.locator("#custom-payload-template").fill('{"prompt": "$prompt"}')
        dialog.get_by_role("button", name="Add Provider", exact=True).click()

        card = dialog.locator('[data-provider-card="http:fal_kling"]')
        # A name is only ever text, whatever is in it.
        expect(card.locator("h4")).to_have_text("Kling <img src=x onerror=alert(1)>")
        expect(card.locator("img")).to_have_count(0)
        expect(card.locator("[data-role=key-status]")).to_have_text("Configured via Settings")
        [saved] = backend.settings["providers"]["custom_http"]
        assert (saved["id"], saved["jobs"], saved["modes"], saved["mode"]) == ("fal_kling", ["video"], ["animate"], "async_poll")
        assert saved["auth"] == {"header": "Authorization", "prefix": "Key ", "secret_key": "custom:fal_kling"}
        assert saved["payload_template"] == {"prompt": "$prompt"}
        assert backend.secrets == {"custom:fal_kling": SECRET}
        assert SECRET not in json.dumps(backend.settings)
        assert_hidden_everywhere(page, SECRET)
        card.get_by_role("button", name="Test Connection").click()
        expect(card.locator("[data-role=test-status]")).to_contain_text("OK")
        dialog.locator("[data-close]").click()

        open_tool(page, "animate")
        page.locator("#animate-provider").select_option("http:fal_kling")
        page.locator("#btn-animate").click()
        expect(page.locator("#animate-status")).to_contain_text("Running on Kling")
        assert backend.sent("jobs/execute")[-1]["provider"] == "http:fal_kling"

        dialog = open_settings(page, "AI Providers")
        dialog.get_by_role("button", name=re.compile("^Remove Kling")).click()
        page.get_by_role("button", name="Remove Provider").click()
        expect(card).to_have_count(0)
        assert backend.settings["providers"]["custom_http"] == []
        assert backend.secrets == {}


def test_older_server(studio):
    """A server without the v2 routes keeps every original control, and Settings says what to do."""
    from playwright.sync_api import expect, sync_playwright

    system = Path("/usr/bin/chromium")
    errors = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, executable_path=str(system) if system.is_file() else None)
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.route(re.compile(r"/api/(settings|providers)"), lambda route: route.fulfill(
            status=404, json={"ok": False, "error": "Unknown API route"}))
        page.goto(studio.url + "/viewer/", wait_until="networkidle")
        open_tool(page, "animate")
        expect(page.locator("#animate-provider")).to_have_value("")
        expect(page.locator("#btn-animate")).to_be_disabled()
        page.locator("#animate-provider").select_option("colab_cli")
        expect(page.locator("#animate-engine")).to_be_visible()
        expect(page.locator("#colab-strip")).to_be_visible()
        page.locator("header").get_by_role("button", name="Settings").click()
        expect(page.locator("#settings-load")).to_contain_text("does not have Settings yet")
        browser.close()
    assert not errors, "\n".join(errors)


def test_real_server(studio):
    """The same window against the real routes, with no mocks."""
    from playwright.sync_api import expect

    if studio.request("/api/settings")[0] == 404:
        pytest.skip("This server does not have the settings routes yet")
    with studio_page(studio) as page:
        dialog = open_settings(page)
        dialog.locator("#set-workspace-default-cycles-samples").fill("48")
        dialog.get_by_role("button", name="Save Settings").click()
        expect(dialog.locator("#settings-status")).to_contain_text("Saved")
        assert studio.api("/api/settings")["settings"]["workspace"]["default_cycles_samples"] == 48
        dialog.get_by_role("tab", name="AI Providers").click()
        gemini = dialog.locator("[data-provider-card=google_gemini]")
        status = gemini.locator("[data-role=key-status]")
        gemini.get_by_label("Google Gemini API key").fill(SECRET)
        gemini.get_by_role("button", name="Save Key").click()
        expect(status).to_have_text("Configured via Settings")
        assert_hidden_everywhere(page, SECRET)
        for path in ("/api/settings", "/api/providers", "/api/capabilities"):
            assert SECRET not in studio.request(path)[2].decode()
        gemini.get_by_role("button", name="Clear Key").click()
        expect(status).to_have_text("Not Configured")

        # Every starter template on offer can be saved.
        dialog.get_by_role("button", name="+ Add Custom HTTP Provider").click()
        names = dialog.locator("#custom-templates button").all_text_contents()
        assert len(names) >= 4
        for name in names:
            dialog.locator("#custom-templates button").get_by_text(name, exact=True).click()
            if not dialog.locator("#custom-submit-url").input_value():
                dialog.locator("#custom-submit-url").fill("https://example.com/v1/generate")
            dialog.locator("#custom-save").click()
            expect(dialog.locator("#custom-form")).to_be_hidden()
        expect(dialog.locator("#settings-custom [data-provider-card]")).to_have_count(len(names))
        assert len(studio.api("/api/settings")["settings"]["providers"]["custom_http"]) == len(names)
