import os
import re
from contextlib import contextmanager
from pathlib import Path

import pytest

from scripts.capture_screenshots import example_report


@contextmanager
def open_viewer(server):
    """The viewer in headless Chromium. Fails on any page, console or network error."""
    from playwright.sync_api import expect, sync_playwright

    # Software rendering is slow on a busy computer, so waits are longer than the 5 s default.
    expect.set_options(timeout=20000)
    system = Path("/usr/bin/chromium")
    errors = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=True,
            executable_path=str(system) if system.is_file() else None,
            args=["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"],
        )
        try:
            page = browser.new_page(viewport={"width": 1600, "height": 1000}, reduced_motion="reduce")
            page.set_default_timeout(45000 if os.getenv("GITHUB_ACTIONS") else 15000)
            page.on("pageerror", lambda err: errors.append(str(err)))
            page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
            page.on("requestfailed", lambda r: errors.append(f"{r.failure} {r.url}"))
            page.goto(server.url + "/viewer/", wait_until="networkidle")
            yield page
            assert not errors, "\n".join(errors)
        finally:
            browser.close()


def pixels(page, canvas):
    """A canvas after two quiet frames, for before and after comparisons."""
    page.wait_for_load_state("networkidle")
    page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
    return page.locator(canvas).screenshot(animations="disabled", timeout=60000)


@pytest.mark.parametrize("external", [False, True], ids=["core", "sample"])
def test_viewer(launch, pack, tmp_path, external):
    from playwright.sync_api import expect, sync_playwright

    server = launch(pack if external else None)
    out = Path(os.getenv("VEIL_E2E_SCREENSHOT_DIR", tmp_path))
    out.mkdir(parents=True, exist_ok=True)
    prefix = "sample" if external else "core"
    errors = []
    system = Path("/usr/bin/chromium")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=True,
            executable_path=str(system) if system.is_file() else None,
            args=[
                "--use-gl=angle",
                "--use-angle=swiftshader",
                "--enable-unsafe-swiftshader",
            ],
        )
        try:
            page = browser.new_page(viewport={"width": 1600, "height": 1000})
            page.set_default_timeout(45000 if os.getenv("GITHUB_ACTIONS") else 15000)
            page.on("pageerror", lambda err: errors.append(str(err)))
            page.on(
                "console",
                lambda msg: errors.append(msg.text) if msg.type == "error" else None,
            )
            page.on(
                "response",
                lambda r: (
                    errors.append(f"{r.status} {r.url}") if r.status >= 400 else None
                ),
            )
            page.on("requestfailed", lambda r: errors.append(f"{r.failure} {r.url}"))

            def shot(name):
                if name in {"materials", "stage", "pipeline", "delete"}:
                    selector = {
                        "materials": "#material-sheet img",
                        "stage": "#stage img",
                        "pipeline": "#dailies-grid img",
                        "delete": "#confirm-delete img",
                    }[name]
                    page.locator(selector + ":visible").first.wait_for()
                    page.evaluate("""async () => {
                        const images = [...document.images].filter(img => img.getClientRects().length)
                        for (const img of images) img.loading = 'eager'
                        await Promise.all(images.map(img => img.decode()))
                        if (!images.every(img => img.complete && img.naturalWidth > 0))
                            throw new Error('Incomplete screenshot image')
                        await new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))
                    }""")
                page.screenshot(
                    path=out / f"{prefix}-{name}.png",
                    full_page=True,
                    animations="disabled",
                )

            try:
                page.goto(server.url + "/viewer/", wait_until="networkidle")
                tabs = page.locator("header nav [role=tab]")
                expect(tabs).to_have_count(4)
                expect(page.locator("#tab-materials")).to_have_count(0)
                for tab in ("studio", "materials", "stage", "pipeline", "composer"):
                    if tab == "materials":
                        page.locator("#studio-modes [data-mode=materials]").click()
                    else:
                        button = page.locator("#tab-" + tab)
                        button.click()
                        expect(button).to_have_attribute("aria-selected", "true")
                    expect(page.locator("#" + tab)).to_be_visible()
                    page.wait_for_load_state("networkidle")
                    if tab == "studio":
                        expect(page.locator("#status")).to_be_hidden()
                        page.locator('#studio-tint [data-tint="#1f7a80"]').click()
                    if tab == "composer":
                        expect(page.locator("#composer-progress")).to_be_hidden(timeout=45000)
                        page.locator("[data-drawer=all]").click()
                        page.locator('#composer-filters [data-filter="props"]').click()
                        expect(page.locator("#composer-categories")).to_be_visible()
                    shot(tab)
                    if tab == "composer":
                        page.locator("#composer-side-toggle").click()
                        expect(page.locator("#composer-side")).to_be_hidden()
                        shot("composer-collapsed")
                        page.locator("#composer-side-toggle").click()
                        expect(page.locator("#composer-side")).to_be_visible()
                    if tab == "pipeline":
                        page.locator('#dailies-filters [data-filter="all"]').click()
                        remove = page.locator(
                            '#dailies-grid button[title="Remove daily.png"]'
                        )
                        remove.locator("..").hover()
                        remove.click()
                        dialog = page.locator("#confirm-delete")
                        expect(dialog).to_be_visible()
                        expect(dialog).to_contain_text("daily.png")
                        expect(dialog).not_to_contain_text(
                            re.compile(r"fuck|nuke it|nah, keep it|shit", re.IGNORECASE)
                        )
                        expect(dialog).to_contain_text("uploads/daily.png")
                        expect(dialog).not_to_contain_text("uploads/uploads/")
                        shot("delete")
                        page.locator("#btn-delete-cancel").click()
                        expect(dialog).not_to_be_visible()
                        assert (server.workspace / "uploads/daily.png").is_file()

                page.locator("#btn-settings").click()
                page.locator("#btn-engine-room").click()
                engine = page.locator("#engine-room")
                expect(engine).to_be_visible()
                expect(engine).to_contain_text(
                    re.compile("Loaded Packs", re.IGNORECASE)
                )
                expect(engine).to_contain_text(
                    "Sample Pack" if external else "Veil Studio Starter"
                )
                expect(engine).to_contain_text(
                    re.compile("Blender|FFmpeg", re.IGNORECASE)
                )
                expect(engine.locator(".eng-tag").first).to_contain_text(
                    re.compile("^(ready|missing|setup|unavailable|offline)$", re.IGNORECASE)
                )
                # The saved picture shows example hardware, never the computer that ran the tests.
                page.route("**/api/system/engines*", lambda route: route.fulfill(json=example_report()))
                page.locator("#btn-engine-refresh").click()
                expect(engine).to_contain_text("Example GPU")
                shot("engine")
                engine.locator("[data-close]").first.click()
                page.locator("#director-guide").click()
                guide = page.locator("#primer")
                expect(guide).to_be_visible()
                shot("guide")
                guide.locator("[data-close]").first.click()

                templates = page.locator("#composer-template")
                if external:
                    expect(
                        templates.locator("option", has_text="Test Set")
                    ).to_have_count(1)
                templates.select_option("alley")
                page.locator("#composer-dimensions summary").click()
                width = page.locator("#composer-width")
                alley = next(
                    t
                    for t in server.api("/api/manifest")["templates"]
                    if t["id"] == "alley"
                )
                before = format(alley["scene"]["shell"]["width_m"], "g")
                expect(width).to_have_value(before)
                after = str(int(float(before)) + 1)
                width.fill(after)
                width.blur()
                expect(width).to_have_value(after)
                page.keyboard.press("Control+z")
                expect(width).to_have_value(before)
                page.keyboard.press("Control+Shift+z")
                expect(width).to_have_value(after)
                shot("redo")
                assert not errors, "\n".join(errors)
            except Exception:
                print("Browser errors:", errors)
                shot("failure")
                raise
        finally:
            browser.close()


def test_manifest_failure_banner(studio):
    from playwright.sync_api import expect, sync_playwright

    system = Path("/usr/bin/chromium")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=True, executable_path=str(system) if system.is_file() else None,
            args=["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"],
        )
        try:
            for status, body, message in [
                (500, "{}", "HTTP 500"),
                (200, "{", "Invalid manifest JSON"),
                (200, "{}", "requires assets and materials"),
                (404, "", None),
            ]:
                page = browser.new_page()
                requests = []
                page.on("request", lambda request: requests.append(request.url))
                page.route("**/api/manifest", lambda route: route.fulfill(
                    status=status, content_type="application/json", body=body
                ))
                page.goto(studio.url + "/viewer/")
                if message:
                    expect(page.locator("#status")).to_be_visible()
                    expect(page.locator("#status")).to_contain_text(message)
                else:
                    expect(page.locator("#material-title")).not_to_have_text("")
                assert (studio.url + "/viewer/manifest.json" in requests) == (message is None)
                page.close()
        finally:
            browser.close()


def test_studio_library_and_tint(studio):
    from playwright.sync_api import expect

    from stage.compose_scene import linear_rgb, tinted_rgb

    with open_viewer(studio) as page:
        page.locator("#tab-studio").click()
        modes = page.locator("#studio-modes")
        expect(modes).to_have_text(re.compile(r"Props\s*34\s*Cast\s*1\s*Materials\s*12"))
        expect(page.locator("#status")).to_be_hidden()

        expect(page.locator("#asset-title")).to_have_text(re.compile("Yellow Cab"))
        original = pixels(page, "#model")
        page.locator('#studio-tint [data-tint="#b3202c"]').click()
        crimson = pixels(page, "#model")
        assert crimson != original
        strength = page.locator("#studio-tint input[type=range]")
        strength.fill("0.3")
        assert pixels(page, "#model") not in (original, crimson)
        page.locator("#studio-tint input[type=color]").fill("#1d2f5f")
        assert pixels(page, "#model") not in (original, crimson)
        page.locator("#studio-tint .original").click()
        expect(strength).to_be_disabled()
        assert pixels(page, "#model") == original

        # The live preview and the Cycles render share one formula.
        for base in [(1, 0.41, 0.002), (0.007, 0.008, 0.009), (1, 1, 1), (0, 0, 0)]:
            live = page.evaluate("""async ([base, hex, strength]) => {
                const { tintedColor } = await import('./tint.js')
                const { Color } = await import('three')
                return tintedColor(new Color(...base), hex, strength).toArray()
            }""", [base, "#1f7a80", 0.6])
            assert live == pytest.approx(tinted_rgb(base, linear_rgb("#1f7a80"), 0.6), abs=1e-5)

        modes.locator("[data-mode=cast]").click()
        expect(page.locator("#cast-empty")).to_be_hidden()
        expect(page.locator("#results .item")).to_have_count(1)
        modes.locator("[data-mode=props]").click()
        expect(page.locator("#results .item")).to_have_count(34)

        page.locator("#tab-stage").click()
        page.locator("#stage-browse-materials").click()
        expect(page.locator("#tab-studio")).to_have_attribute("aria-selected", "true")
        expect(page.locator("#materials")).to_be_visible()
        expect(page.locator("#assets")).to_be_hidden()
        expect(page.locator("#packs .item")).to_have_count(12)
        expect(page.locator("#maps .picture")).to_have_count(6)
        expect(page.locator('#material-files a[href$=".pat"]')).to_have_count(1)
        page.locator("#tab-composer").click()
        page.locator("#composer-finishes summary").click()
        page.locator("#composer-browse-materials").click()
        expect(page.locator("#materials")).to_be_visible()


def test_pipeline_sidebar(studio):
    from playwright.sync_api import expect

    cards = ["generate", "relight", "animate", "previs", "rescue", "speak",
             "sfx", "ambience", "score", "dialogue", "mix", "titles", "jobs"]
    with open_viewer(studio) as page:
        page.locator("#tab-pipeline").click()

        def visible():
            return [c for c in cards if page.locator("#card-" + c).is_visible()]

        assert visible() == ["generate"]
        for tool, card in [("35mm", "relight"), ("animate", "animate"), ("speak", "speak"),
                           ("sound", "sfx"), ("titles", "titles"), ("queue", "jobs"), ("create", "generate")]:
            select_pipeline_tool(page, tool)
            expect(page.locator("#tool-tab-" + tool)).to_have_attribute("aria-expanded" if tool == "queue" else "aria-pressed", "true")
            assert visible() == [card]
        for card in cards:
            if card in ("previs", "rescue"):
                select_pipeline_tool(page, 'animate')
            elif card in ("ambience", "score", "dialogue", "mix"):
                select_pipeline_tool(page, 'sound')
            else:
                continue
            page.locator(f'[data-card="card-{card}"]').click()
            assert visible() == [card]

        # A daily opens the matching tool with the image loaded, even when the sidebar is closed.
        daily = page.locator("#dailies-grid .daily-card", has_text="Daily").first
        gallery = page.locator("#dailies-gallery")
        width = gallery.bounding_box()["width"]
        page.locator("#pipeline-side-toggle").click()
        expect(page.locator("#pipeline-side")).to_be_hidden()
        assert gallery.bounding_box()["width"] > width + 300
        daily.get_by_text("Make 35mm").click()
        assert visible() == ["relight"]
        assert "daily" in page.locator("#relight-source option:checked").text_content()
        daily.get_by_text("Animate").click()
        assert visible() == ["animate"]
        assert "daily" in page.locator("#animate-first option:checked").text_content()

        # The queue badge stays visible even when idle.
        expect(page.locator("#queue-badge")).to_have_text("0")
        page.route("**/api/jobs", lambda route: route.fulfill(json={"jobs": [
            {"id": "x", "title": "Still", "status": "running", "kind": "stage_render", "outputs": []}]}))
        page.route("**/api/jobs/x", lambda route: route.fulfill(json={
            "id": "x", "title": "Still", "status": "running", "logs": ["working"]}))
        expect(page.locator("#queue-badge")).to_have_text("1")


def test_composer_direct_controls(studio, tmp_path):
    from playwright.sync_api import expect

    with open_viewer(studio) as page:
        # Keep the software renderer at laptop size for repeated pixel comparisons.
        page.set_viewport_size({"width": 1280, "height": 800})
        page.locator("#tab-composer").click()
        expect(page.locator("#composer-progress")).to_be_hidden()
        page.locator("#composer-items").select_option(index=1)
        adjust = page.locator("#composer-adjust")
        numbers = page.locator("#composer-transform")
        expect(numbers).to_be_hidden()
        assert page.locator(".composer-stage input[type=number]:visible").count() == 0

        def value(name):
            return float(page.locator("#composer-" + name).input_value())

        def click(name):
            adjust.get_by_role("button", name=name).click()

        undo = page.locator("#composer-undo")
        turn = value("rot")
        assert value("z") == 0
        click("↑ Up")
        click("↑ Up")
        assert value("z") == 0.5
        click("↓ Down")
        assert value("z") == 0.25
        click("Floor")
        assert value("z") == 0
        expect(adjust.get_by_role("button", name="↓ Down")).to_be_disabled()
        undo.click()
        assert value("z") == 0.25
        page.locator("#composer-redo").click()
        assert value("z") == 0
        click("Left")
        assert value("rot") == turn + 15
        click("Right")
        click("90°")
        assert value("rot") == turn + 90
        undo.click()
        assert value("rot") == turn
        click("+ Bigger")
        assert value("scale") == 1.1
        click("− Smaller")
        assert value("scale") == 1
        click("+ Bigger")
        page.locator("#composer-size-reset").click()
        assert value("scale") == 1

        page.locator("#composer-exact").click()
        expect(numbers).to_be_visible()
        page.locator("#composer-exact").click()
        expect(numbers).to_be_hidden()

        # Tint: recolor, save, undo.
        def frame(name):
            expect(page.locator("#toast")).to_be_hidden()
            image = pixels(page, "#composer-canvas")
            (tmp_path / f"{name}.png").write_bytes(image)
            return image

        plain = frame("plain")
        page.locator("#composer-tint-toggle").click()
        page.locator('#composer-tint [data-tint="#1f8a52"]').click()
        page.keyboard.press("Escape")
        expect(page.locator("#composer-tint")).to_be_hidden()
        assert frame("tinted") != plain
        page.locator("#composer-save").click()
        expect(page.locator("#composer-dirty")).to_be_empty()
        name = page.locator("#composer-name").input_value()
        items = studio.api("/api/composer/load?name=" + name)["scene"]["items"]
        tinted = [i for i in items if "tint" in i]
        assert len(tinted) == 1 and tinted[0]["tint"] == "#1f8a52" and tinted[0]["tint_strength"] == 0.9
        undo.click()
        assert frame("undone") == plain

        # Zero strength is a real value: it looks like the original, saves and loads as 0.
        page.locator("#composer-tint-toggle").click()
        page.locator('#composer-tint [data-tint="#1f8a52"]').click()
        strength = page.locator("#composer-tint input[type=range]")
        strength.fill("0")
        page.keyboard.press("Escape")
        assert frame("zero") == plain
        page.locator("#composer-save").click()
        expect(page.locator("#composer-dirty")).to_be_empty()
        items = studio.api("/api/composer/load?name=" + name)["scene"]["items"]
        assert [i["tint_strength"] for i in items if "tint" in i] == [0]
        page.reload(wait_until="networkidle")
        page.locator("#tab-composer").click()
        page.locator("#composer-scenes").select_option(name)
        page.locator("#composer-load").click()
        expect(page.locator("#composer-template")).to_have_value("")
        page.locator("#composer-items").select_option(next(i["id"] for i in items if "tint" in i))
        page.locator("#composer-tint-toggle").click()
        expect(strength).to_have_value("0")
        expect(strength).to_be_enabled()
        page.keyboard.press("Escape")

        # A lone sofa in an empty room sits at the middle of the framed stage.
        page.locator("[data-drawer=all]").click()
        page.locator("#composer-template").select_option("empty")
        if page.locator(".confirm-dialog").count():
            page.locator(".confirm-dialog [data-choice=confirm]").click()
        page.locator("#composer-query").fill("chesterfield")
        page.locator("#composer-palette .item").click()
        expect(page.locator("#composer-progress")).to_be_hidden()
        page.wait_for_load_state("networkidle")
        # Orbit looks a quarter of the room height above the floor, so aim a little lower.
        box = page.locator("#composer-canvas").bounding_box()
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2 + 12

        def drag(dx, dy, key=None):
            if key:
                page.keyboard.down(key)
            page.mouse.move(x, y)
            page.mouse.down()
            page.mouse.move(x + dx / 2, y + dy / 2)
            page.mouse.move(x + dx, y + dy)
            page.mouse.up()
            if key:
                page.keyboard.up(key)

        drag(0, -80, "Shift")
        height = value("z")
        assert 0.3 < height < 4 and (value("x"), value("y"), value("rot")) == (0, 0, 0)
        undo.click()
        assert value("z") == 0
        drag(60, 0, "Alt")
        assert value("rot") == 30 and value("x") == 0
        undo.click()
        assert value("rot") == 0
        page.keyboard.press("q")
        assert value("rot") == 5
        page.keyboard.press("e")
        page.keyboard.press("e")
        assert value("rot") == -5
        drag(60, 0)
        assert value("x") > 0.2 and value("z") == 0

        # Lights keep height, brightness and color, without turn, size or tint.
        page.locator("[data-drawer=lights]").click()
        page.locator('#composer-practicals [data-light="Lamp"]').click()
        for hidden in ("turn", "size", "tint-toggle"):
            expect(page.locator("#composer-" + hidden)).to_be_hidden()
        watts = value("watts")
        click("+ Brighter")
        assert value("watts") > watts
        expect(page.locator("#composer-light-color")).to_be_visible()

        width = page.locator("#composer-canvas").bounding_box()["width"]
        page.locator("#composer-side-toggle").click()
        expect(page.locator("#composer-side")).to_be_hidden()
        assert page.locator("#composer-canvas").bounding_box()["width"] > width + 250
        page.locator("#composer-side-toggle").click()
        expect(page.locator("#composer-side")).to_be_visible()
        assert page.locator("#composer-canvas").bounding_box()["width"] == width


def add_cast(pack, names):
    import json
    import shutil

    source = pack / "assets/triangles/tiny_triangle"
    for slug, extra in names.items():
        folder = pack / "assets/cast" / slug
        folder.mkdir(parents=True)
        shutil.copy(source / "tiny_triangle.glb", folder / f"{slug}.glb")
        shutil.copy(source / "tiny_triangle_iso.png", folder / f"{slug}_iso.png")
        meta = {"slug": slug, "category": "cast", "dimensions_m": [1, 1, 0], **extra}
        (folder / f"{slug}_meta.json").write_text(json.dumps(meta))


def test_palette_categories_and_pack_wording(launch, pack):
    import json

    from playwright.sync_api import expect

    add_cast(pack, {
        "ada_quill": {"cast_group": "PCs"}, "bo_finch": {}, "night_guard": {}, "marsh_ghoul": {},
        "odd_one": {"tags": ["monster"]}, "mapped": {},
    })
    descriptor = json.loads((pack / "pack.json").read_text())
    descriptor["cast_groups"] = {"generic": ["mapped", "not_here"]}
    descriptor["ui"] = {"delete_modal": {"title": "<b>Bin it?</b>", "keep_label": "Keep", "confirm_label": 7}}
    (pack / "pack.json").write_text(json.dumps(descriptor))
    with open_viewer(launch(pack)) as page:
        page.locator("#tab-composer").click()
        page.locator("[data-drawer=all]").click()
        pills = page.locator("#composer-categories button")
        items = page.locator("#composer-palette .item")
        expect(page.locator("#composer-categories")).to_be_hidden()
        total = items.count()

        page.locator('#composer-filters [data-filter="props"]').click()
        expect(pills.first).to_have_text(re.compile(r"All Props\s*\d+"))
        expect(items).to_have_count(0)
        page.locator('#composer-categories [data-shelf="diner"]').click()
        expect(items.first).to_be_visible()
        assert 0 < items.count() < total
        page.locator('#composer-categories [data-shelf="all"]').click()
        expect(items).to_have_count(total - 7)
        page.get_by_role("button", name="← Categories").click()
        expect(items).to_have_count(0)

        page.locator('#composer-filters [data-filter="cast"]').click()
        assert [re.sub(r"(?<=\D)(?=\d+$)", " ", t) for t in pills.all_text_contents()] == [
            "All Cast 7", "PCs 1", "Named Cast 1", "Generic NPCs 3", "Monsters 2"]
        page.locator('#composer-categories [data-shelf="monsters"]').click()
        expect(items).to_have_count(2)
        page.locator('#composer-filters [data-filter="all"]').click()
        expect(items).to_have_count(total)

        page.locator("#tab-studio").click()
        page.locator("#studio-modes [data-mode=cast]").click()
        expect(page.locator("#results .item")).to_have_count(7)

        page.locator("#tab-pipeline").click()
        remove = page.locator('#dailies-grid button[title="Remove daily.png"]')
        remove.locator("..").hover()
        remove.click()
        # Pack wording is shown as plain text. A label that is not text falls back to the standard one.
        expect(page.locator("#delete-modal-title")).to_have_text("<b>Bin it?</b>")
        expect(page.locator("#btn-delete-cancel")).to_have_text("Keep")
        expect(page.locator("#btn-delete-confirm")).to_have_text("Move to Trash")


EVIL = "url(https://example.invalid/tint.png)"
BAD_STRENGTHS = ["0.5", True, 2.5, -0.2]


@pytest.mark.parametrize("raw", [False, True], ids=["pack", "viewer-alone"])
def test_malformed_template_tint(launch, pack, raw):
    """A pack template cannot make the page load an image, with or without the server check."""
    import json

    from playwright.sync_api import expect

    path = pack / "templates/test_set.json"
    template = json.loads(path.read_text())
    item = template["scene"]["items"][0]
    template["scene"]["items"] = [
        {**item, "id": "evil", "tint": EVIL, "tint_strength": 0.5},
        *({**item, "id": f"bad_{n}", "tint": "#b3202c", "tint_strength": value}
          for n, value in enumerate(BAD_STRENGTHS)),
        {**item, "id": "zero", "tint": "#b3202c", "tint_strength": 0},
    ]
    path.write_text(json.dumps(template))
    server = launch(pack)
    manifest = server.api("/api/manifest")
    assert EVIL not in json.dumps(manifest)
    if raw:
        next(t for t in manifest["templates"] if t["id"] == "test_set")["scene"] = template["scene"]

    with open_viewer(server) as page:
        requests = []
        page.on("request", lambda request: requests.append(request.url))
        page.route("https://**", lambda route: route.abort())
        page.route("**/api/manifest", lambda route: route.fulfill(json=manifest))
        page.reload(wait_until="networkidle")
        page.locator("#tab-composer").click()
        page.locator("[data-drawer=all]").click()
        page.locator("#composer-template").select_option("test_set")
        expect(page.locator("#composer-items option")).to_have_count(7)  # six props and the empty choice
        page.locator("#composer-items").select_option(index=1)
        dot = page.locator("#composer-tint-dot")
        expect(dot).to_be_visible()
        assert dot.evaluate("node => getComputedStyle(node).backgroundImage").startswith("conic-gradient(")
        assert dot.evaluate("node => node.style.cssText") == ""
        page.locator("#composer-tint-toggle").click()
        strength = page.locator("#composer-tint input[type=range]")
        expect(strength).to_be_disabled()
        page.keyboard.press("Escape")
        for n in range(len(BAD_STRENGTHS)):
            page.locator("#composer-items").select_option(f"bad_{n}")
            expect(dot).to_have_css("background-image", "none")
            assert dot.evaluate("node => node.style.backgroundColor") == "rgb(179, 32, 44)"
            expect(strength).to_have_value("0.9")
        page.locator("#composer-items").select_option("zero")
        expect(strength).to_have_value("0")
        page.locator("#composer-items").select_option("evil")
        assert dot.evaluate("node => getComputedStyle(node).backgroundImage").startswith("conic-gradient(")
        assert dot.evaluate("node => node.style.cssText") == ""
        page.wait_for_load_state("networkidle")
        assert requests and [url for url in requests if not url.startswith((server.url, "blob:", "data:"))] == []

        # The preview refuses malformed strengths on its own.
        assert page.evaluate("""async values => {
            const { isStrength, createTinter } = await import('./tint.js')
            const { MeshStandardMaterial } = await import('three')
            return [...values, NaN, Infinity, null].map(value => {
                const tinter = createTinter(), material = new MeshStandardMaterial()
                tinter.set('#b3202c', value)
                return isStrength(value) || tinter.material(material) !== material
            })
        }""", BAD_STRENGTHS) == [False] * 7


def select_pipeline_tool(page, tool):
    if tool != "queue":
        page.locator(f'#creative-tabs [data-group~="{tool}"]').click()
    if tool != "animate":
        page.locator("#tool-tab-" + tool).click()
