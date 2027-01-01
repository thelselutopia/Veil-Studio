#!/usr/bin/env python3
"""Retake the README screenshots in docs/screenshots with a headless browser.

    uv run --no-project --with playwright python scripts/capture_screenshots.py [output folder]

A temporary Studio runs with an empty workspace. Everything it would report about this computer
(hardware, local engines, voices, model names, cloud balance) is replaced with example data.
"""
from __future__ import annotations

import base64
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from functools import partial
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.engine_room import recommend_models  # noqa: E402
from veil_studio.settings import SettingsStore  # noqa: E402

HARDWARE = {
    "gpu_name": "Example GPU", "vendor": "nvidia", "vram_gb": 12.0, "ram_total_gb": 32.0,
    "ram_avail_gb": 20.0, "cpu_cores": 8, "disk_free_gb": 500.0, "os": "Linux x86_64",
}
ENGINES = [
    {"id": key, "name": name, "department": department, "status": status, "detail": detail, "endpoint": ""}
    for key, name, department, status, detail in [
        ("blender", "Blender Cycles", "3D & Render", "online", "Local Cycles renders"),
        ("ffmpeg", "FFmpeg Mixer", "Sound & Video", "online", "Local $0 4-track audio mix & video mux"),
        ("bloodshot", "Bloodshot Titles", "Motion Graphics", "online", "Local $0 title cards, dossiers & lower-thirds"),
        ("acestep", "ACE-Step 1.5", "Score", "online", "Local music server"),
        ("zonos3", "ZONOS3-Mini", "Voice", "online", "Local TTS · 3 voices ready"),
        ("earshot", "earshot SFX Bank", "Foley & SFX", "online", "Local 48 kHz SFX bank"),
        ("mirli", "Mirli Sound Studio", "Foley & SFX", "offline", "Optional local SFX & ambience studio"),
        ("colab_foley", "colab-foley (HunyuanVideo)", "Foley & SFX", "offline", "Set VEIL_STUDIO_COLAB_FOLEY to enable"),
        ("elevenlabs", "ElevenLabs API", "Voice & SFX", "offline", "Set ELEVENLABS_API_KEY in .env"),
    ]
]
TOOLS = ("blender", "ffmpeg", "earshot", "acestep", "zonos3", "elevenlabs", "colab", "colab_ideogram",
         "colab_previs", "sign_rescue", "colab_foley", "bloodshot")


def example_report() -> dict:
    return {
        "ok": True, "hardware": HARDWARE, "engines": ENGINES, "hf_checked": False,
        "online_count": sum(e["status"] == "online" for e in ENGINES),
        "recommendations": recommend_models(HARDWARE, ENGINES),
    }


def example_api() -> dict[str, dict]:
    return {
        "system/engines": example_report(),
        "capabilities": {"ok": True, "tools": {t: {"ready": True, "detail": "Ready"} for t in TOOLS}, "voices": []},
        "colab/status": {"ok": True, "balance_cu": 100.0, "usage_rate": 0, "active_count": 0, "sessions": []},
        "sound/catalog": {
            "ok": True, "elevenlabs_configured": True, "colab_foley_available": True,
            "earshot_sfx": [{"id": name, "dur_s": length, "peak_s": 0.1, "kinds": kind} for name, length, kind in
                            [("door/wood", 1.2, "door"), ("rain/street", 8.0, "rain"), ("switch/desk", 0.2, "click")]],
            "zonos_voices": [{"id": f"voice_{n}", "label": f"Example Voice {n}", "scope": "default"} for n in (1, 2, 3)],
            "acestep": {"online": True, "adapters": []},
        },
    }


def answer(body: dict, route) -> None:
    route.fulfill(json=body)


def capture(page, url: str, out: Path) -> None:
    page.set_default_timeout(10000)
    for path, body in example_api().items():
        page.route(f"**/api/{path}*", partial(answer, body))

    def shot(name: str) -> None:
        page.wait_for_load_state("networkidle")
        page.evaluate("""async () => {
            const shown = [...document.images].filter(i => i.getAttribute('src') && i.getClientRects().length)
            for (const image of shown) image.loading = 'eager'
            await Promise.all(shown.map(i => i.decode()))
            await new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))
        }""")
        page.mouse.move(0, 0)
        png = page.screenshot(animations="disabled")
        with (out / f"{name}.png").open("wb") as stream:
            stream.write(png[:8])
            offset = 8
            while offset < len(png):
                end = offset + 12 + int.from_bytes(png[offset:offset + 4], "big")
                if png[offset + 4:offset + 8] not in (b"tEXt", b"iTXt", b"zTXt", b"eXIf"):
                    stream.write(png[offset:end])
                offset = end
        print(out / f"{name}.png")

    page.goto(url + "/viewer/", wait_until="networkidle")
    page.add_style_tag(content="""
        #asset-filters button { padding-inline: 6px; font-size: 11px }
        #settings-dialog { height: 722px }
    """)
    shot("studio_home")
    click = page.click
    click("#tab-studio")
    page.locator("#status").wait_for(state="hidden")
    page.locator("#studio-tint .tint-swatch").nth(3).click()
    shot("studio_library")
    click("#tab-pipeline")
    click('#creative-tabs [data-group~="titles"]')
    page.locator("#colab-strip").wait_for(state="hidden")
    shot("pipeline_desk")
    click("#btn-settings")
    page.get_by_role("tab", name="AI Providers").click()
    page.locator("[data-provider-card=google_gemini]").wait_for()
    shot("settings_providers")
    page.keyboard.press("Escape")

    click("#tab-composer")
    page.locator("#composer-progress").wait_for(state="hidden")
    click("[data-drawer=all]")
    page.select_option("#composer-template", "empty")
    page.locator("#composer-progress").wait_for(state="hidden")
    click('#composer-filters [data-filter="cast"]')
    click('#composer-categories [data-shelf="generic"]')
    page.locator("#composer-palette .item", has_text="Studio Artist Mannequin").first.click()
    click("#composer-pose-toggle")
    click('[data-joint="LeftForeArm"]')
    page.fill("#composer-pose-x", "35")
    page.keyboard.press("Tab")
    page.select_option("#composer-grip-left", "holding")
    page.hover("#composer-canvas")
    page.mouse.wheel(0, -3100)
    page.fill("#composer-pose-title", "Lantern")
    page.wait_for_timeout(900)
    shot("composer_posing")

    click("#composer-pose-toggle")
    click("#composer-delete")
    click("#composer-frame")
    click("#composer-import")
    page.get_by_text("Battlemap", exact=True).first.click()
    blueprint = page.evaluate("""() => {
        const c = document.createElement('canvas')
        c.width = 1200
        c.height = 900
        const g = c.getContext('2d')
        g.fillStyle = '#16344a'
        g.fillRect(0,0,1200,900)
        g.strokeStyle = '#47778a'
        for (let x=0;x<1200;x+=50)
            for (let y=0;y<900;y+=50) g.strokeRect(x,y,50,50)
        g.strokeStyle = '#afe8df'
        g.lineWidth = 10
        g.strokeRect(50,50,1100,800)
        for (const x of [50,850]) {
            for (const y of [50,600]) g.strokeRect(x,y,300,250)
            for (const y of [300,600]) g.clearRect(x+100,y-6,100,12)
        }
        g.strokeStyle = '#edbd76'
        for (const r of [110,140]) {
            g.beginPath()
            g.arc(600,450,r,0,Math.PI*2)
            g.stroke()
        }
        for (const x of [400,800])
            for (const y of [250,450,650]) g.strokeRect(x-15,y-15,30,30)
        return c.toDataURL().split(',')[1]
    }""")
    page.locator("#import-file").set_input_files({
        "name": "Observatory.png", "mimeType": "image/png", "buffer": base64.b64decode(blueprint)})
    click(".battlemap-load")
    click("#composer-walls summary")
    page.locator("#composer-battlemap-clear").wait_for()
    page.locator("#toast").wait_for(state="hidden")
    shot("composer_battlemap")


def main() -> None:
    from playwright.sync_api import sync_playwright

    out = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "docs/screenshots"
    out.mkdir(parents=True, exist_ok=True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    system = Path("/usr/bin/chromium")
    with tempfile.TemporaryDirectory() as temp, sync_playwright() as pw:
        # A bare environment, so no key, pack or setting of this computer reaches the pictures.
        env = {"PATH": os.environ.get("PATH", ""), "HOME": temp, "VEIL_STUDIO_CONFIG_DIR": temp + "/config",
               "PYTHONDONTWRITEBYTECODE": "1"}
        SettingsStore(Path(temp) / "config").update({"providers": {"colab_cli": {"enabled": False}}})
        server = subprocess.Popen(
            [sys.executable, "studio_server.py", "--host", "127.0.0.1", "--port", str(port),
             "--workspace", temp + "/workspace"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL)
        try:
            for _ in range(100):
                try:
                    urllib.request.urlopen(url + "/api/health", timeout=5).close()
                    break
                except OSError:
                    time.sleep(0.1)
            browser = pw.chromium.launch(
                headless=True, executable_path=str(system) if system.is_file() else None,
                args=["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
            page = browser.new_page(viewport={"width": 1440, "height": 900}, reduced_motion="reduce")
            capture(page, url, out)
            browser.close()
        finally:
            server.terminate()
            server.wait()


if __name__ == "__main__":
    main()
