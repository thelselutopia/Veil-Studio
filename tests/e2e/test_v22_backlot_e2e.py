"""Exercise the offline Backlot workflow in a single Chromium session."""
import json
import math
import os
import struct
from pathlib import Path

from PIL import Image, ImageDraw
from playwright.sync_api import expect

from tests.e2e.test_v12_packs_importer_e2e import MANNEQUIN, close, flip, open_packs, studio_page
from tests.e2e.test_v21_pack_builder_ik_battlecam_e2e import observe_view
from tests.e2e.test_wave2_home_posing_bridges_e2e import empty_stage, save_scene
from tests.test_projects_imports import glb


def terrace_glb():
    # One indexed unit cube, instanced as architectural elements in glTF Y-up.
    vertices = [((i >> axis) & 1) - 0.5 for i in range(8) for axis in range(3)]
    faces = [(0, 2, 3, 1), (4, 5, 7, 6), (0, 1, 5, 4),
             (2, 6, 7, 3), (0, 4, 6, 2), (1, 3, 7, 5)]
    indices = [i for a, b, c, d in faces for i in (a, b, c, a, c, d)]
    binary = struct.pack("<24f36B", *vertices, *indices)
    nodes = []

    def box(name, material, position, size):
        nodes.append(dict(name=name, mesh=material, translation=position, scale=size))

    box("Floor", 0, [0, -0.1, 0], [18, 0.2, 16])
    box("Platform", 1, [0, 0.6, 0], [6, 1.2, 5])
    box("Trim", 2, [0, 1.1, 0], [6.04, 0.06, 5.04])
    for i in range(4):
        box(f"Step{i}", 1, [0, 0.12 * (4-i), 2.75+i*0.5], [3, 0.24 * (4-i), 0.5])
    for i in range(-4, 5):
        box(f"Pier{i}", 0, [2*i, 2.5, -5], [0.6, 5, 0.6])
        box(f"Cap{i}", 2, [2*i, 4.8, -5], [0.75, 0.25, 0.75])
    box("Lintel", 1, [0, 5.3, -5], [18, 0.6, 0.9])
    colors = [[0.08, 0.18, 0.23, 1], [0.55, 0.32, 0.17, 1], [1, 0.62, 0.14, 1]]
    doc = dict(
        asset=dict(version="2.0"), scene=0, scenes=[dict(nodes=list(range(len(nodes))))], nodes=nodes,
        buffers=[dict(byteLength=len(binary))],
        bufferViews=[dict(buffer=0, byteLength=96), dict(buffer=0, byteOffset=96, byteLength=36)],
        accessors=[dict(bufferView=0, componentType=5126, count=8, type="VEC3", min=[-0.5]*3, max=[0.5]*3),
                   dict(bufferView=1, componentType=5121, count=36, type="SCALAR")],
        materials=[dict(pbrMetallicRoughness=dict(baseColorFactor=c, metallicFactor=0)) for c in colors],
        meshes=[dict(primitives=[dict(attributes=dict(POSITION=0), indices=1, material=i)]) for i in range(3)],
    )
    header = json.dumps(doc).encode()
    header += b" " * (-len(header) % 4)
    return (struct.pack("<4sIII4s", b"glTF", 2, 28+len(header)+len(binary), len(header), b"JSON")
            + header + struct.pack("<I4s", len(binary), b"BIN\0") + binary)


def capture(page, name):
    if folder := os.getenv("VEIL_E2E_SCREENSHOT_DIR"):
        page.mouse.move(1, 1)
        expect(page.locator("#toast")).to_be_hidden()
        page.wait_for_load_state("networkidle")
        page.screenshot(path=Path(folder) / f"v22-backlot-{name}.png", animations="disabled")


def check_backlot_guards(page):
    # Keep the texture unbound so even a broken policy cannot issue a real request.
    adversarial = glb(images=[{"uri": "https://example.invalid/a.png"}])
    result = page.evaluate("""async bytes => {
        const {backlotLoader, cleanBacklot, cleanSets, openingShot} = await import('./composer.js')
        const preview_url = '../packs/sample-pack/sets/terrace/preview.glb'
        const loader = backlotLoader(preview_url)
        const {parser} = await loader.parseAsync(new Uint8Array(bytes).buffer, '')
        const manager = parser.options.manager
        const blocked = [parser.json.images[0].uri, '//example.invalid', 'file:///asset.png',
                         '../packs/sample-pack/sets/terrace/other.png', 'javascript:void(0)'].every(uri => {
            try { manager.resolveURL(uri); return false }
            catch (error) { return error.message === 'External Backlot resource blocked' }
        })
        const angles = [270, -270, -180, 180].map(backlot_rot_deg => {
            const shell = {backlot_rot_deg}
            cleanBacklot(shell)
            return shell.backlot_rot_deg
        })
        const cameras = [0.1, 0.2].map(d => ({id: String(d), pos: [0,0,d], target: [0,0,0]}))
        const [set] = cleanSets([{slug: 'terrace', preview_url, cameras, spawn_pos: [0,0,500],
                                  bounds_m: [1000,1000,12]}])
        const shots = [openingShot(set, {backlot_scale: 0.1}), openingShot({...set, cameras: []}, {}),
                       openingShot({...set, cameras: [], bounds_m: [0.001,0.001,0.001]}, {})]
        return {blocked, angles, ids: set.cameras.map(c => c.id), shots}
    }""", list(adversarial))
    assert result["blocked"] and result["angles"] == [-90, 90, 180, 180]
    assert result["ids"] == ["0.2"]
    for shot in result["shots"]:
        assert all(-500 <= n <= 500 for n in shot["pos"] + shot["target"])
        assert math.dist(shot["pos"], shot["target"]) >= 0.2


def test_backlot(launch, pack):
    folder = pack / "sets/terrace"
    folder.mkdir(parents=True)
    cameras = [dict(id="wide", label="Wide", pos=[6, -12, 7], target=[0, 0, 1], lens_mm=28),
               dict(id="stage", label="Stage", pos=[3, -6, 4], target=[0, 0, 1.2], lens_mm=42)]
    (folder / "set.json").write_text(json.dumps(dict(
        slug="terrace", title="Sunset Terrace", category="Outdoor", bounds_m=[18, 16, 5.6],
        spawn_pos=[-5, 0, 0], cameras=cameras, default_camera="wide")))
    (folder / "preview.glb").write_bytes(terrace_glb())
    thumb = Image.new("RGB", (160, 100), "#315965")
    draw = ImageDraw.Draw(thumb)
    draw.ellipse((55, 20, 105, 70), fill="#ffc265")
    draw.rectangle((0, 60, 160, 100), fill="#b27a52")
    thumb.save(folder / "thumb.png")
    server = launch(pack)
    with studio_page(server) as page:
        observe_view(page)
        check_backlot_guards(page)
        with page.expect_response("**/api/sets") as catalog:
            empty_stage(page)
        row, = catalog.value.json()["sets"]
        base = "../packs/sample-pack/sets/terrace/"
        assert row["thumb_url"] == base + "thumb.png"
        assert row["preview_url"] == base + "preview.glb"
        page.wait_for_load_state("networkidle")
        backlot = page.locator("#composer-shell-backlot")
        with page.expect_response("**/sets/terrace/preview.glb"):
            backlot.click()
        page.locator(".backlot-card", has_text="Sunset Terrace").click()
        page.wait_for_function("""() => document.querySelector('.backlot-thumb img')?.naturalWidth &&
            view.scene.getObjectByName('Platform') && !view.scene.getObjectByName('room-ceiling')""")
        shots = page.locator("#composer-backlot-cameras button")
        expect(shots).to_have_text(["Wide", "Stage"])
        shots.last.click()
        page.wait_for_function("() => view.camera.position.distanceTo({x:3,y:4,z:6}) < 0.001")
        page.locator("#composer-canvas").click()
        page.locator('#composer-filters [data-filter="cast"]').click()
        page.locator('#composer-categories [data-shelf="generic"]').click()
        page.locator("#composer-palette .item", has_text=MANNEQUIN).first.click()
        expect(page.locator("#composer-progress")).to_be_hidden()
        page.locator("#composer-pose").select_option("pointing")
        page.locator("[data-drawer=room]").click()
        shots.last.scroll_into_view_if_needed()
        capture(page, "composer")
        scale = page.locator("#composer-backlot-scale")
        rotation = page.locator("#composer-backlot-rot-deg")
        scale.press("ArrowRight")
        rotation.press("ArrowRight")
        page.locator("#composer-backlot-use-set-lights").uncheck()
        scene = save_scene(page, server)
        actor, = scene["items"]
        assert actor["pos"][2] == 1.2 and actor["pose"] == "pointing"
        assert scene["shell"].items() >= dict(mode="backlot", backlot_set="terrace", backlot_scale=1.05,
                                              backlot_rot_deg=1, backlot_use_set_lights=False).items()
        # The save response precedes the scene-list refresh and markSaved().
        expect(page.locator("#composer-save")).to_be_enabled()
        expect(page.locator("#composer-dirty")).to_have_text("")
        page.locator("[data-drawer=all]").click()
        page.locator("#composer-template").select_option("office")
        page.wait_for_function("() => !view.scene.getObjectByName('Platform')")
        expect(page.locator("#composer-progress")).to_be_hidden()
        page.locator("#composer-load").click()
        page.wait_for_function("() => !!view.scene.getObjectByName('Platform')")
        expect(scale).to_have_value("1.05")
        expect(rotation).to_have_value("1")
        page.locator("[data-drawer=room]").click()
        expect(page.locator("#composer-backlot-use-set-lights")).not_to_be_checked()
        page.locator("#composer-battlecam-btn").click()
        page.wait_for_function("""() => view.camera.isOrthographicCamera &&
            view.scene.getObjectByName('battlecam-grid') && view.scene.getObjectByName('Platform')""")
        shots.first.click()
        page.wait_for_function("() => view.camera.isPerspectiveCamera")
        indoor = page.locator('[data-shell="indoor"]')
        page.evaluate("""() => view.scene.getObjectByName('Platform').geometry
            .addEventListener('dispose', () => { window.disposed = true })""")
        indoor.click()
        page.wait_for_function("""() => window.disposed && !view.scene.getObjectByName('backlot-set').children.length &&
            view.scene.getObjectByName('room-ceiling')""")
        assert save_scene(page, server)["shell"]["mode"] == "modular"
        manager = open_packs(page)
        flip(manager, "Sample Pack", False)
        close(manager)
        page.reload(wait_until="networkidle")
        empty_stage(page)
        backlot.click()
        expect(page.locator("#composer-backlot-note")).to_contain_text("No Backlot Sets installed")
        expect(shots).to_have_count(0)
        capture(page, "empty-hint")
