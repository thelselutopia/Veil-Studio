"""One offline Chromium session, real WebGL and saved scenes."""
import os
from pathlib import Path

from playwright.sync_api import expect

from tests.e2e.test_v12_packs_importer_e2e import studio_page
from tests.e2e.test_v21_pack_builder_ik_battlecam_e2e import observe_view
from tests.e2e.test_wave2_home_posing_bridges_e2e import save_scene


def test_pegdoll_previs(studio):
    scene = next(t["scene"] for t in studio.api("/api/manifest")["templates"] if t["id"] == "empty")
    scene["name"] = "blocking"
    scene["camera"].update(pos=[0, -3.7, 1.35], target=[0, 0, .92], lens_mm=35)
    scene["items"] = [
        dict(id=f"actor{i}", slug="studio_mannequin", pos=[x, y, 0], rot_z_deg=angle, scale=scale)
        for i, (x, y, angle, scale) in enumerate([(-1, 0, 48, 1), (0, .35, -28, .94), (1, 0, -55, 1.04)])
    ]
    studio.api("/api/composer/save", scene)
    with studio_page(studio) as page:
        observe_view(page)
        page.locator("#tab-composer").click()
        page.locator("#composer-scenes").select_option("blocking")
        page.locator("#composer-load").click()
        expect(page.locator("#composer-name")).to_have_value("blocking")
        page.wait_for_function("() => view.scene.getObjectByProperty('isSkinnedMesh', true)")
        page.locator("#composer-shot").click()

        def mode(value):
            return page.locator(f'[data-cast-mode="{value}"]')

        expect(mode("full")).to_have_attribute("aria-pressed", "true")
        mode("pegdoll").click()
        page.wait_for_function("() => view.scene.getObjectsByProperty('name','Nose').length === 3")
        assert page.evaluate("""() => {
            const dolls = view.scene.getObjectsByProperty('name','Peg')
            return new Set(dolls.map(d => d.getObjectByName('Torso').material.color.getHex())).size === 3 &&
              dolls.every(d => d.getObjectByName('Nose').material.color.getHex() === 0xffffff &&
                d.getObjectsByProperty('name','Leg').length === 2)
        }""")
        flat = page.locator("#composer-previs-flat-light")
        expect(flat).to_be_checked()
        flat.uncheck()
        page.locator("#composer-undo").click()
        expect(flat).to_be_checked()
        page.locator("#composer-redo").click()
        expect(flat).not_to_be_checked()
        flat.check()
        page.locator("#composer-peg-color").fill("#ed2349")
        page.locator("#composer-yaw").press("ArrowRight")
        assert page.evaluate("""() => {
            const peg = view.scene.getObjectByName('Peg')
            return peg.getObjectByName('Torso').material.color.getHex() === 0xed2349 &&
              Math.abs(peg.getObjectByName('Nose').parent.rotation.y - Math.PI / 180) < 1e-5
        }""")
        saved = save_scene(page, studio)
        assert saved["lighting"]["cast_mode"] == "pegdoll" and not saved["lighting"]["hide_actors"]
        assert saved["items"][0]["peg_color"] == "#ed2349"
        assert saved["items"][0]["head_yaw_deg"] == 1
        page.locator("#composer-scenes").select_option("study")
        page.locator("#composer-load").click()
        expect(mode("pegdoll")).to_have_attribute("aria-pressed", "true")
        expect(page.locator("#composer-peg-color")).to_have_value("#ed2349")
        page.locator("#composer-shot").click()
        mode("pegdoll").scroll_into_view_if_needed()
        if folder := os.getenv("VEIL_E2E_SCREENSHOT_DIR"):
            page.mouse.move(1, 1)
            expect(page.locator("#toast")).to_be_hidden()
            page.wait_for_load_state("networkidle")
            page.screenshot(path=Path(folder) / "v221-pegdoll-previs.png", animations="disabled")
        page.locator("#composer-battlecam-btn").click()
        page.wait_for_function("() => view.camera.isOrthographicCamera && view.scene.getObjectByName('Peg')")
        page.locator("#composer-battlecam-btn").click()
        page.locator("#composer-pose").select_option("sitting_upright")
        page.wait_for_function("() => view.scene.getObjectsByProperty('name','Thigh').length === 2")
        mode("hidden").click()
        expect(page.locator("#composer-hide-actors")).to_be_checked()
        assert page.evaluate("""() => !view.scene.getObjectByName('Peg') &&
            !view.scene.children.some(group => group.children.some(n => n.userData.item && n.visible))""")
        mode("full").click()
        page.wait_for_function("() => view.scene.getObjectByProperty('isSkinnedMesh', true)")
        expect(flat).to_be_hidden()
