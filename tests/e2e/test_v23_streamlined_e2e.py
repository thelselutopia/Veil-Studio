"""Browser checks use the isolated test server with an empty tool path."""
import os
from pathlib import Path

from PIL import Image
from playwright.sync_api import expect

from tests.e2e.test_browser_e2e import open_viewer
from tests.e2e.test_v21_pack_builder_ik_battlecam_e2e import observe_view


def composer(page):
    observe_view(page)
    page.locator("#tab-composer").click()
    expect(page.locator("#composer-progress")).to_be_hidden()
    page.wait_for_load_state("networkidle")


def check_header(page):
    assert page.locator("header").evaluate("""h => {
        const controls = [...h.querySelectorAll('button, select, h1')].filter(e => e.offsetWidth)
        const boxes = controls.map(e => e.getBoundingClientRect())
        return h.offsetHeight === 48 && boxes.every((b, i) =>
            b.left >= 0 && b.right <= innerWidth && b.bottom <= 48 &&
            (!i || boxes[i-1].right <= b.left + 0.5))
    }""")
    assert page.locator("#composer-title").evaluate("e => e.clientWidth >= e.scrollWidth && e.clientWidth > 80")
    expect(page.locator("#render-menu")).to_be_visible()


def test_streamlined_workspace(studio, tmp_path):
    out = Path(os.getenv("STUDIO_LAYOUT_SHOTS", tmp_path))
    with open_viewer(studio) as page:
        page.set_viewport_size({"width": 1440, "height": 900})
        composer(page)
        menu = page.locator("header .theme-select")
        expect(menu).to_have_value("quiet")
        check_header(page)
        box = page.locator("#composer-canvas").bounding_box()
        assert box["width"] * box["height"] >= .55 * 1440 * 900
        expect(page.locator("#composer-kind")).to_have_text("Room")
        assert page.locator("#composer :is(button,select,input):visible").count() <= 35
        materials = """() => {
            const properties = []
            view.scene.traverse(o => {
                if (o.material?.isMeshStandardMaterial) properties.push([o.uuid, o.material.color.getHex()])
                if (o.isLight) properties.push([o.uuid, o.intensity, o.color.getHex()])
            })
            return properties
        }"""
        original = page.evaluate(materials)
        assert len(original) > 3
        for theme in ["quiet", "noir", "teal"]:
            menu.select_option(theme)
            expect(page.locator("html")).to_have_attribute("data-theme", theme)
            assert page.evaluate(materials) == original
            assert page.evaluate("localStorage.getItem('veil_studio_theme')") == theme
            page.screenshot(path=out / f"v23-{theme}-composer-1440.png")
        page.reload(wait_until="networkidle")
        expect(menu).to_have_value("teal")
        menu.select_option("quiet")
        page.locator("#tab-pipeline").click()
        page.wait_for_load_state("networkidle")
        expect(page.locator("#creative-tabs button")).to_have_text(["Picture", "Motion", "Audio", "Deliver"])
        expect(page.locator("#generate-provider")).to_have_value("")
        expect(page.locator("#btn-generate")).to_be_disabled()
        page.locator("#dailies-grid img").evaluate_all("images => Promise.all(images.map(img => img.decode()))")
        page.screenshot(path=out / "v23-pipeline-1440.png")
        for width in [1440, 1280]:
            page.set_viewport_size({"width": width, "height": 900 if width == 1440 else 800})
            assert page.locator(".daily-actions button").evaluate_all("""buttons => buttons.length &&
                buttons.every(b => b.scrollWidth <= b.clientWidth &&
                    b.getBoundingClientRect().right <= b.parentElement.getBoundingClientRect().right + 1)""")
        page.locator("#creative-tabs button").last.click()
        page.locator("#tool-tab-finish").click()
        expect(page.locator("#finish-hint")).to_contain_text("Install the cam-finish CLI")
        page.locator("#tool-tab-queue").click()
        expect(page.locator("#card-jobs")).to_be_visible()
        page.locator("#tool-tab-queue").click()
        expect(page.locator("#card-cam-finish")).to_be_visible()
        composer(page)
        check_header(page)
        page.screenshot(path=out / "v23-laptop-1280.png")


def test_shots_and_local_draft(studio):
    with open_viewer(studio) as page:
        composer(page)
        page.locator("#composer-items").select_option(index=1)
        expect(page.locator("#composer-kind")).to_have_text("Prop")
        page.locator("[data-drawer=cast]").click()
        page.locator("#composer-palette .item").first.click()
        expect(page.locator("#composer-kind")).to_have_text("Actor")
        page.locator("[data-drawer=room]").click()
        page.locator("#render-menu").click()
        expect(page.locator("#composer-render")).to_be_disabled()
        with page.expect_download() as pending:
            page.locator("#composer-draft").click()
        assert pending.value.suggested_filename.endswith("-viewport-draft.png")
        with Image.open(pending.value.path()) as png:
            assert png.format == "PNG" and png.getbbox()
        page.locator("#composer-framing").select_option("crop")
        page.locator("#composer-center-x").fill("2")
        page.locator("#composer-center-x").blur()
        page.locator("#composer-snap").check()
        expect(page.locator("#composer-density")).to_contain_text("px/cell")
        page.locator("#composer-add-shot").click()
        page.locator("#composer-battlecam-btn").click()
        page.locator("#composer-mood").select_option("rain_dusk")
        page.locator('[data-cast-mode="hidden"]').click()
        page.locator("#composer-add-shot").click()
        page.get_by_role("button", name="Shot 1", exact=True).click()
        expect(page.locator("#composer-center-x")).to_have_value("2")
        expect(page.locator('[data-cast-mode="full"]')).to_have_attribute("aria-pressed", "true")
        page.locator("#composer-save").click()
        expect(page.locator("#composer-dirty")).to_be_empty()
        name = page.locator("#composer-name").input_value()
        shots = studio.api("/api/composer/load?name=" + name)["scene"]["shots"]
        assert shots[0]["camera"]["center_x"] == 2
        assert shots[1]["cast_mode"] == "clean" and shots[1]["mood"] == "rain_dusk"
        page.get_by_role("button", name="Edit Shot 2").click()
        page.locator("#composer-shot-name").fill("Reverse")
        page.locator("#composer-shot-index").fill("1")
        page.locator("#composer-edit-shot [value=save]").click()
        expect(page.locator(".shot-chip button:first-child")).to_have_text(["Reverse", "Shot 1"])
        page.locator("#composer-play").click()
        expect(page.locator("#composer-mood")).to_have_value("rain_dusk")
        page.locator("#composer-play").click()
        page.locator("#composer-name").fill("unsaved")
        page.wait_for_function("() => Object.keys(localStorage).some(k => k.startsWith('veil_draft:'))")
        with page.expect_event("dialog") as guard:
            page.once("dialog", lambda dialog: dialog.accept())
            page.reload(wait_until="networkidle", timeout=45000)
        assert guard.value.type == "beforeunload"
        composer(page)
        expect(page.locator("#composer-restored")).to_be_visible()
        expect(page.locator("#composer-name")).to_have_value("unsaved")
        page.locator("#composer-discard").click()
        expect(page.locator("#composer-name")).to_have_value(name)
