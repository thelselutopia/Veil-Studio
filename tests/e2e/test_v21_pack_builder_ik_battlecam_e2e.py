"""Track 1 workflows against the offline server and real WebGL viewport."""
import io
import json
import math
import os
import zipfile
from pathlib import Path

from PIL import Image, PngImagePlugin
from playwright.sync_api import expect

from scripts.strip_png_metadata import METADATA, chunks
from tests.e2e.test_v12_packs_importer_e2e import MANNEQUIN, open_packs, studio_page
from tests.e2e.test_wave2_home_posing_bridges_e2e import empty_stage, save_scene
from tests.test_full_importer import send_maps, upload
from tests.test_projects_imports import GLB


def capture(page, name):
    if folder := os.getenv("VEIL_E2E_SCREENSHOT_DIR"):
        page.mouse.move(1, 1)
        expect(page.locator("#toast")).to_be_hidden()
        page.wait_for_load_state("networkidle")
        page.screenshot(path=Path(folder) / f"v21-{name}.png", animations="disabled")


def test_pack_builder(studio):
    metadata = PngImagePlugin.PngInfo()
    metadata.add_text("Note", "private")
    for title, color in (("Wet Slate", "#304961"), ("Polished Oak", "#865132"), ("Aged Brass", "#ad8946")):
        data = io.BytesIO()
        Image.new("RGB", (8, 8), color).save(data, "PNG", pnginfo=metadata)
        send_maps(studio, {"albedo": data.getvalue()}, title=title)
    with studio_page(studio) as page:
        open_packs(page)
        with page.expect_response("**/api/packs/export-candidates") as candidates:
            page.locator("#packs-build-btn").click()
        assert len(candidates.value.json()["materials"]) == 3
        page.locator("#pack-builder-title").fill("Detective Office Finishes")
        page.locator("#pack-builder-id").fill("office-finishes")
        description = page.locator("#pack-builder-description")
        description.fill("Invalid\ttext")
        expect(page.locator("#pack-builder-description-hint")).to_contain_text("Description")
        description.fill("Three surfaces\nfor a rain-soaked city office.")
        page.locator("#pack-builder-tab-materials").click()
        page.locator("#pack-builder-all").click()
        expect(page.locator("#pack-builder-strip")).to_be_checked()
        capture(page, "pack-builder")
        with page.expect_response("**/api/packs/build-zip") as build:
            page.locator("#pack-builder-build").click()
        assert build.value.json()["counts"]["materials"] == 3
        link = page.locator("#pack-builder-download")
        expect(link).to_be_visible()
        url = link.evaluate("a => a.href")
        assert url.startswith(studio.url + "/api/packs/download-zip?token=")
        response = page.request.get(url)
        assert response.status == 200
        with zipfile.ZipFile(io.BytesIO(response.body())) as archive:
            assert archive.testzip() is None
            descriptor = json.loads(archive.read("pack.json"))
            assert descriptor["id"] == "office-finishes"
            assert descriptor["description"] == "Three surfaces\nfor a rain-soaked city office."
            images = [name for name in archive.namelist() if name.endswith(".png")]
            assert sum(name.endswith("_albedo.png") for name in images) == 3
            for name in images:
                assert METADATA.isdisjoint(dict(chunks(archive.read(name))))


def test_stale_pack_builder(studio):
    upload(studio, "prop", "bench.glb", GLB)
    with studio_page(studio) as home:
        # The normal page guard rejects every HTTP error. Expect a 409 in a separate tab.
        page = home.context.browser.new_page()
        page.goto(studio.url + "/viewer/", wait_until="networkidle")
        open_packs(page)
        page.locator("#packs-build-btn").click()
        page.locator("#pack-builder-title").fill("Furniture")
        page.locator("#pack-builder-all").click()
        other = studio.api("/api/projects", {"title": "Destination"}, status=201)["project"]
        studio.api("/api/projects/select", {"id": other["id"]})
        upload(studio, "prop", "bench.glb", GLB)
        build = page.locator("#pack-builder-build")
        with page.expect_response("**/api/packs/build-zip") as response:
            build.click()
        assert response.value.status == 409
        expect(page.locator("#pack-builder-error")).to_contain_text("Select your items again")
        expect(page.locator("#pack-builder-project")).to_have_text("Destination")
        expect(page.locator("#pack-builder-list input")).not_to_be_checked()
        expect(build).to_be_disabled()
        page.close()


def observe_view(page):
    """Read the rendered scene and camera without replacing the renderer or input handlers."""
    page.evaluate("""async () => {
        const {Scene} = await import('three')
        const after = Scene.prototype.onAfterRender
        Scene.prototype.onAfterRender = function(renderer, scene, camera, ...args) {
            after.call(this, renderer, scene, camera, ...args)
            if (renderer.domElement.id === 'composer-canvas') window.view = {scene, camera}
        }
    }""")


def test_grab_limbs(studio):
    with studio_page(studio) as page:
        observe_view(page)
        empty_stage(page)
        page.locator('#composer-filters [data-filter="cast"]').click()
        page.locator('#composer-categories [data-shelf="generic"]').click()
        page.locator("#composer-palette .item", has_text=MANNEQUIN).first.click()
        page.locator("#composer-pose-toggle").click()
        page.get_by_role("button", name="Drag Limbs (IK)").click()
        expect(page.locator(".ik-limb:enabled")).to_have_count(4)
        canvas = page.locator("#composer-canvas")
        canvas.hover()
        page.mouse.wheel(0, -3100)
        page.mouse.move(1, 1)
        page.wait_for_load_state("networkidle")
        page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
        targets = canvas.evaluate("""canvas => {
            const {scene, camera} = window.view
            const rect = canvas.getBoundingClientRect()
            const points = {}
            scene.traverseVisible(node => {
                if (!node.name.startsWith('ik-target-')) return
                const p = node.position.clone().project(camera)
                points[node.userData.limb] = [rect.left + (1+p.x)*rect.width/2,
                                              rect.top + (1-p.y)*rect.height/2]
            })
            return points
        }""")
        assert set(targets) == {"left_hand", "right_hand", "left_foot", "right_foot"}
        x, y = targets["left_hand"]
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x + 46, y - 85, steps=10)
        page.mouse.up()
        expect(page.locator(".ik-limb.is-posed")).to_have_count(1)
        page.locator("#composer-undo").click()
        expect(page.locator(".ik-limb.is-posed")).to_have_count(0)
        page.locator("#composer-redo").click()
        page.locator("#composer-grip-left").select_option("holding")
        page.locator("#composer-pose-title").fill("Signal")
        page.locator("#composer-pose-title").blur()
        capture(page, "ik-posing")
        with page.expect_response("**/api/poses/save"):
            page.get_by_role("button", name="Save Custom Pose").click()
        pose, = studio.api("/api/poses")["custom_poses"]
        rotations = pose["bone_rotations"]
        assert {"LeftArm", "LeftForeArm"} <= rotations.keys()
        for angles in rotations.values():
            assert len(angles) == 3 and all(math.isfinite(a) and abs(a) <= 180 for a in angles)
        assert pose["hand_grips"]["left"] == "holding"
        actor, = save_scene(page, studio)["items"]
        assert actor["bone_rotations"] == rotations
        assert actor["hand_grips"] == pose["hand_grips"]


def test_battlecam(studio):
    with studio_page(studio) as page:
        observe_view(page)
        empty_stage(page)
        page.locator("#composer-template").select_option("office")
        expect(page.locator("#composer-progress")).to_be_hidden()
        toggle = page.locator("#composer-battlecam-btn")
        toggle.click()
        expect(page.locator("#composer-battlecam-hide-ceiling")).to_be_checked()
        expect(page.locator("#composer-battlecam-span")).to_be_visible()
        expect(page.locator("#composer-battlecam-readout")).to_have_text("8 × 5.3 squares @ 1.5m (5 ft)")
        page.wait_for_function("""() => window.view?.camera.isOrthographicCamera &&
            !view.scene.getObjectByName('room-ceiling').visible && view.scene.getObjectByName('battlecam-grid')""")
        capture(page, "battlemap-cam")
        camera = save_scene(page, studio)["camera"]
        assert camera["mode"] == "topdown" and camera["ortho_scale"] == 12
        assert camera["grid_overlay"] and camera["hide_ceiling"]
        toggle.click()
        expect(page.locator("#composer-battlecam-panel")).to_be_hidden()
        expect(page.locator("#composer-lens")).to_be_enabled()
        page.wait_for_function("""() => view.camera.isPerspectiveCamera &&
            view.scene.getObjectByName('room-ceiling').visible && !view.scene.getObjectByName('battlecam-grid')""")
        assert save_scene(page, studio)["camera"]["mode"] == "perspective"
