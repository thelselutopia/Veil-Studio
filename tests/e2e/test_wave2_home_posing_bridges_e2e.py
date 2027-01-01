"""Serial, offline Wave 2 journeys through the integrated studio."""
import base64
import json
import os
import shutil
from pathlib import Path

from playwright.sync_api import expect

from tests.e2e.test_browser_e2e import pixels
from tests.e2e.test_v12_packs_importer_e2e import (
    MANNEQUIN, close, drop_file, flip, open_import, open_packs, studio_page, tab,
)
from tests.test_dungeondraft_and_poses_blender import pack as dungeon_pack
from tests.test_plugins_and_project_packs import install
from tests.test_projects_imports import new_project


def capture(page, name):
    if folder := os.getenv("VEIL_E2E_SCREENSHOT_DIR"):
        page.mouse.move(1, 1)
        expect(page.locator("#toast")).to_be_hidden()
        page.wait_for_load_state("networkidle")
        page.screenshot(path=Path(folder) / f"w2-{name}.png", animations="disabled")


def test_home(launch, pack):
    server = launch(pack)
    other = new_project(server, "Harbor Lights")["id"]
    new_project(server, "Night Shift")
    with studio_page(server) as page:
        expect(page.locator("#panel-home")).to_be_visible()
        expect(page.locator("#home-projects article")).to_have_count(3)
        expect(page.locator("#home-launch")).to_contain_text("Scene Composer")
        for badge in ("providers", "packs", "bridges"):
            expect(page.locator("#home-" + badge)).to_be_visible()
        capture(page, "studio-home")
        for project, enabled in (("default", False), (other, True)):
            if project != "default":
                page.locator(f'[data-project="{project}"] [data-action=open]').click()
                expect(page.locator("#project-pill")).to_have_text("Harbor Lights")
            manager = open_packs(page)
            if enabled:
                expect(manager.get_by_role("switch", name="Sample Pack")).to_be_checked()
            else:
                flip(manager, "Sample Pack", False)
            close(manager)
            page.locator("#tab-home").click()
        for project, count in (("default", 1), (other, 2)):
            page.locator(f'[data-project="{project}"] [data-action=open]').click()
            page.locator("#tab-home").click()
            expect(page.locator("#home-packs")).to_contain_text(f"{count} of 2")
            assert server.api("/api/home")["packs"]["enabled"] == count


def test_bridges(launch, tmp_path):
    config = tmp_path / "config"
    for key, title in (("veil-bridge", "VeilBridge"), ("flow-bridge", "FlowBridge")):
        folder = shutil.copytree(Path("examples/plugins") / key, config / "plugins" / key)
        manifest = folder / "manifest.json"
        manifest.write_text(json.dumps({**json.loads(manifest.read_text()), "title": title}))
    server = launch()
    with studio_page(server) as page:
        page.locator("#btn-settings").click()
        page.locator("#settings-tab-bridges").click()
        expect(page.locator(".plugin-card-hash")).to_have_count(2)
        capture(page, "settings-bridges")
        ui = install(config) / "ui.js"
        ui.write_text("""
            const p = window.VeilStudioPlugins
            p.registerTab({id:'demo', label:'Demo', mount() {}})
            try { p.registerToolbarAction({id:'bad', label:'Bad', target:'topbar', onClick() {}}) } catch {}
            try { p.registerProviderUI('bad', {renderOptions() {}, collectParams() {}}) } catch {}
        """)
        page.locator("#settings-plugins-reload").click()
        card = page.locator(".plugin-card", has_text="Demo")
        expect(card).to_contain_text("Enable")
        demo = page.locator("#tab-plugin-demo")
        expect(demo).to_have_count(0)
        with page.expect_response("**/api/plugins/toggle") as response:
            card.get_by_role("button", name="Enable").click()
        row = response.value.json()["plugin"]
        assert row["approved_sha256"] == row["sha256"] and len(row["sha256"]) == 64
        expect(demo).to_have_count(1)
        assert not page.evaluate("VeilStudioPlugins.getProviderUI('bad') || VeilStudioPlugins.getToolbarActions().length")
        ui.write_text("// changed")
        page.locator("#settings-plugins-reload").click()
        expect(demo).to_have_count(0)
        row = next(p for p in server.api("/api/plugins")["plugins"] if p["id"] == "demo")
        assert not row["enabled"] and row["status"] == "hash_mismatch"


def empty_stage(page):
    page.locator("#tab-composer").click()
    expect(page.locator("#composer-progress")).to_be_hidden()
    page.locator("[data-drawer=all]").click()
    page.locator("#composer-template").select_option("empty")
    expect(page.locator("#composer-progress")).to_be_hidden()


def save_scene(page, server):
    page.locator("#composer-name").fill("study")
    with page.expect_response("**/api/composer/save"):
        page.locator("#composer-save").click()
    return server.api("/api/composer/load?name=study")["scene"]


def blueprint(page):
    """A gridded gallery with four side rooms and a central rotunda."""
    data = page.evaluate("""() => {
        const c = document.createElement('canvas')
        c.width = c.height = 1024
        const g = c.getContext('2d')
        g.fillStyle = '#123351'
        g.fillRect(0, 0, 1024, 1024)
        g.strokeStyle = '#347394'
        g.lineWidth = 2
        for (let i = 0; i < 1024; i += 64) {
            g.strokeRect(i, 0, 64, 1024)
            g.strokeRect(0, i, 1024, 64)
        }
        g.translate(512, 512)
        for (let i = 0; i < 4; i++) {
            g.strokeStyle = '#d0faff'
            g.lineWidth = 12
            g.stroke(new Path2D('M-64 -448 H-448 V-64 M-192 -448 V-192 H-256 M-352 -192 H-448'))
            g.beginPath()
            g.arc(0, 0, 160, 0.32, 1.25)
            g.stroke()
            g.strokeStyle = '#ffca73'
            g.strokeRect(-340, -340, 40, 40)
            g.lineWidth = 5
            g.stroke(new Path2D('M0 -104 L28 -28 L104 0'))
            for (let y = -448; y < -320; y += 16) g.strokeRect(-60, y, 120, 16)
            g.rotate(Math.PI / 2)
        }
        return c.toDataURL()
    }""")
    return base64.b64decode(data.split(",")[1])


def test_battlemap(studio):
    with studio_page(studio) as page:
        manager = open_packs(page)
        with page.expect_response("**/api/packs/import-dungeondraft*") as result:
            page.locator("#packs-import-dd-file").set_input_files(
                {"name": "Stone.dungeondraft_pack", "mimeType": "", "buffer": dungeon_pack()})
        assert result.value.json()["materials_count"] == 3
        close(manager)
        empty_stage(page)
        before = pixels(page, "#composer-canvas")
        window = open_import(page, "#composer-import")
        tab(window, "Battlemap").click()
        drop_file(window, "Gallery.png", blueprint(page))
        window.locator(".battlemap-load").click()
        page.locator("#composer-walls summary").click()
        expect(page.locator("#composer-battlemap-clear")).to_be_visible()
        assert pixels(page, "#composer-canvas") != before
        capture(page, "composer-battlemap")
        assert save_scene(page, studio)["battlemap"]["file_id"]
        from tests.test_dungeondraft_and_poses_blender import JPEG, WEBP
        for kind, image in [("jpeg", JPEG), ("webp", WEBP), ("png", blueprint(page))]:
            with page.expect_response("**/api/imports/battlemap") as response:
                page.locator("#composer-battlemap-file").set_input_files(
                    {"name": "Floor." + kind, "mimeType": "image/" + kind, "buffer": image})
            assert response.value.json()["ok"]


def test_posing(studio):
    with studio_page(studio) as page:
        empty_stage(page)
        page.locator('#composer-filters [data-filter="cast"]').click()
        page.locator('#composer-categories [data-shelf="generic"]').click()
        page.locator("#composer-palette .item", has_text=MANNEQUIN).first.click()
        page.locator("#composer-pose-toggle").click()
        page.locator('[data-joint="LeftForeArm"]').click()
        axis = page.locator("#composer-pose-x")
        axis.fill("35")
        axis.press("Tab")
        page.locator("#composer-grip-left").select_option("holding")
        page.locator("#composer-canvas").hover()
        page.mouse.wheel(0, -3100)
        page.locator("#composer-pose-title").fill("Lantern")
        capture(page, "composer-posing")
        with page.expect_response("**/api/poses/save"):
            page.get_by_role("button", name="Save Custom Pose").click()
        pose, = studio.api("/api/poses")["custom_poses"]
        assert pose["bone_rotations"]["LeftForeArm"][0] == 35
        assert pose["hand_grips"]["left"] == "holding"
        actor, = save_scene(page, studio)["items"]
        for key in ("bone_rotations", "hand_grips"):
            assert actor[key] == pose[key]
        expect(page.locator("#composer-save")).to_be_enabled()
        page.reload()
        page.locator("#tab-composer").click()
        expect(page.locator("#composer-pose")).to_contain_text("Lantern")


def test_scoped_plugin_helpers(launch, tmp_path):
    from veil_studio.plugins import PluginManager

    config = tmp_path / "config"
    for key, grants in (("limited", []), ("reader", ["files_read", "jobs", "routes"])):
        folder = install(config, key=key, source="pass", permissions=["tab", "toolbar", "provider", *grants])
        (folder / "ui.js").write_text(f"const id = {json.dumps(key)}\n" + """
            const p = window.VeilStudioPlugins
            p.registerTab({id, label: id, mount: (_, studio) => studio})
            p.registerProviderUI(id, {renderOptions: (_, studio) => studio, collectParams() {}})
            p.registerToolbarAction({id, label: id, target: 'dailies',
                match: item => item, onClick: (item, studio) => ({item, studio})})
        """)
        PluginManager(config).set_enabled(key, True)
    with studio_page(launch()) as page:
        expect(page.locator("#tab-plugin-reader")).to_have_count(1)
        result = page.evaluate("""async () => {
            const p = window.VeilStudioPlugins
            const file = {id: 'abc', kind: 'image', name: 'private'}
            const helpers = id => {
                const action = p.getToolbarActions('dailies').find(a => a.id === id)
                const {item, studio} = action.onClick(file)
                if (studio !== p.getTabs().find(t => t.id === id).mount() ||
                    studio !== p.getProviderUI(id).renderOptions()) throw Error('Incorrect scope')
                return {studio, item, match: action.match(file)}
            }
            const limited = helpers('limited'), reader = helpers('reader')
            const original = window.fetch, calls = []
            window.fetch = async path => { calls.push(path); return new Response('{}') }
            try {
                const denied = [
                    limited.studio.files(), limited.studio.api('jobs'), limited.studio.post('jobs/execute', {}),
                    limited.studio.api('plugins/limited/run'), reader.studio.api('plugins/limited/run'),
                    reader.studio.post('settings/secrets', {}), reader.studio.api('files'),
                    reader.studio.api('plugins/reader/../../settings'), reader.studio.api('jobs/%2e%2e/settings'),
                    p.studio.files(),
                ]
                for (const outcome of await Promise.allSettled(denied)) {
                    if (!outcome.reason?.message.includes('permission')) throw Error('Missing denial')
                }
                if (calls.length) throw Error('Denied request reached fetch')
                await reader.studio.files()
                await reader.studio.api('jobs')
                await reader.studio.post('plugins/reader/run', {})
                return [limited.item, limited.match, reader.item.name, calls]
            } finally { window.fetch = original }
        }""")
        minimal = {"id": "abc", "kind": "image"}
        assert result == [minimal, minimal, "private", ["../api/files", "../api/jobs", "../api/plugins/reader/run"]]


def test_category_overflow(studio):
    with studio_page(studio) as page:
        page.locator("#tab-studio").click()
        strip = page.locator("#asset-filters")
        strip.evaluate("""bar => {
          bar.replaceChildren()
          for (const name of ['All', 'Vehicles', ...Array.from({length: 24}, (_, i) => 'Archive Library ' + i)]) {
            const button = document.createElement('button')
            button.textContent = name
            bar.append(button)
          }
        }""")
        prev, following = page.locator("#studio-cats-prev"), page.locator("#studio-cats-next")
        expect(prev).to_be_visible()
        expect(prev).to_be_disabled()
        following.click()
        page.wait_for_function("document.querySelector('#asset-filters').scrollLeft >= 279")
        prev.click()
        expect(prev).to_be_disabled()
        strip.hover()
        page.mouse.wheel(0, 420)
        page.wait_for_function("document.querySelector('#asset-filters').scrollLeft > 300")
        expect(prev).to_be_enabled()
        prev.click(modifiers=["Shift"])
        expect(prev).to_be_disabled()
        assert strip.evaluate("""bar => bar.scrollLeft === 0 &&
          bar.previousElementSibling.getBoundingClientRect().right <= bar.firstChild.getBoundingClientRect().left &&
          bar.children[1].getBoundingClientRect().right <= bar.getBoundingClientRect().right &&
          bar.getBoundingClientRect().right <= document.querySelector("#studio-cats-next").getBoundingClientRect().left""")
