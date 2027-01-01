"""v1.2 in a real browser: Pack Manager, the six import tabs and the Studio Artist Mannequin."""

import os
import re
from contextlib import contextmanager
from pathlib import Path

import pytest

from tests.e2e.test_browser_e2e import open_viewer, pixels
from tests.test_full_importer import RIGGED, pbr_zip
from tests.test_pack_manager import make_zip, sample_files
from tests.test_projects_imports import GLB, HTML, png, wav

CORE = re.compile(r"Veil Studio Starter|Core", re.IGNORECASE)
MANNEQUIN = "Studio Artist Mannequin"


@pytest.fixture
def shot(tmp_path):
    out = Path(os.getenv("VEIL_E2E_SCREENSHOT_DIR", tmp_path))
    out.mkdir(parents=True, exist_ok=True)

    def save(page, name):
        page.wait_for_load_state("networkidle")
        page.screenshot(path=out / f"v12-{name}.png", animations="disabled")

    return save


@contextmanager
def studio_page(server):
    """open_viewer already fails on page, console and network errors. This adds every HTTP error."""
    with open_viewer(server) as page:
        page.set_viewport_size({"width": 1440, "height": 900})
        bad = []
        page.on("response", lambda r: bad.append(f"{r.status} {r.url}") if r.status >= 400 else None)
        yield page
        page.wait_for_load_state("networkidle")
        assert not bad, "\n".join(bad)


def open_packs(page):
    from playwright.sync_api import expect

    page.locator("header").get_by_role("button", name=re.compile(r"\bPacks?\b", re.IGNORECASE)).click()
    manager = page.get_by_role("dialog", name=re.compile("Pack Manager", re.IGNORECASE))
    expect(manager).to_be_visible()
    return manager


def close(dialog):
    from playwright.sync_api import expect

    dialog.locator("[data-close]").first.click()
    expect(dialog).to_be_hidden()


def flip(manager, name, on):
    from playwright.sync_api import expect

    switch = manager.get_by_role("switch", name=name)
    expect(switch).to_be_enabled()
    expect(switch).to_be_checked(checked=not on)
    switch.click()
    expect(switch).to_be_checked(checked=on)
    expect(switch).to_be_enabled()


def show_shelf(page, mode):
    page.locator("#tab-studio").click()
    page.locator(f"#studio-modes [data-mode={mode}]").click()


def open_import(page, button="#studio-import"):
    from playwright.sync_api import expect

    page.locator(button).click()
    window = page.get_by_role("dialog", name=re.compile("Import", re.IGNORECASE))
    expect(window).to_be_visible()
    return window


def tab(window, label):
    name = re.compile("^" + label, re.IGNORECASE)
    return window.get_by_role("button", name=name).or_(window.get_by_role("tab", name=name)).first


def drop_file(window, name, body):
    window.locator("#import-file").set_input_files({"name": name, "mimeType": "", "buffer": body})


# ---------------------------------------------------------------- packs

def test_pack_manager(launch, shot):
    """Import a pack from the window, make it the only one, then bring the Core back and remove it."""
    from playwright.sync_api import expect

    server = launch()
    with studio_page(server) as page:
        results = page.locator("#results .item")
        show_shelf(page, "props")
        expect(results).to_have_count(34)
        manager = open_packs(page)
        expect(manager.get_by_role("switch")).to_have_count(1)
        expect(manager.get_by_role("switch", name=CORE)).to_be_checked()
        # Core can be switched off, but never removed.
        expect(manager.get_by_role("button", name=re.compile("^Remove"))).to_have_count(0)
        shot(page, "packs-core")

        manager.locator("input[type=file]").set_input_files(
            {"name": "fantasy.zip", "mimeType": "application/zip", "buffer": make_zip(sample_files())})
        sample = manager.get_by_role("switch", name="Sample Pack")
        expect(sample).to_be_checked()
        expect(manager).to_contain_text(re.compile("Imported", re.IGNORECASE))
        shot(page, "packs-imported")

        # Core off: the catalog behind the window changes without a reload.
        flip(manager, CORE, False)
        shot(page, "packs-modal")
        close(manager)
        show_shelf(page, "props")
        expect(results).to_have_count(2)
        expect(page.locator("#results")).to_contain_text("Tiny Triangle")
        show_shelf(page, "cast")
        expect(results).to_have_count(0)
        show_shelf(page, "materials")
        expect(page.locator("#packs .item")).to_have_count(1)
        shot(page, "catalog-core-off")
        page.locator("#tab-composer").click()
        page.locator("[data-drawer=all]").click()
        page.locator('#composer-filters [data-filter="all"]').click()
        page.locator("#composer-query").fill("yellow cab")
        expect(page.locator("#composer-palette .item")).to_have_count(0)
        page.locator("#composer-query").fill("")
        assert {a["pack_id"] for a in server.api("/api/manifest")["assets"]} == {"sample-pack"}

        # The choice is still there after a reload.
        page.reload(wait_until="networkidle")
        manager = open_packs(page)
        expect(manager.get_by_role("switch", name=CORE)).not_to_be_checked()
        flip(manager, CORE, True)
        flip(manager, "Sample Pack", False)
        close(manager)
        show_shelf(page, "props")
        expect(results).to_have_count(34)
        expect(page.locator("#results")).not_to_contain_text("Tiny Triangle")

        manager = open_packs(page)
        manager.get_by_role("button", name=re.compile("^Remove")).click()
        confirm = page.get_by_role("dialog").filter(has_text=re.compile("delete|remove", re.IGNORECASE)).last
        expect(confirm).to_contain_text("Sample Pack")
        shot(page, "packs-remove")
        confirm.get_by_role("button", name=re.compile("delete|remove", re.IGNORECASE)).last.click()
        expect(manager.get_by_role("switch")).to_have_count(1)
        close(manager)
    assert [p["id"] for p in server.api("/api/packs")["packs"]] == ["core"]


def test_pack_manager_mounts_a_folder(launch, pack, shot):
    from playwright.sync_api import expect

    server = launch()
    with studio_page(server) as page:
        manager = open_packs(page)
        manager.get_by_role("textbox", name=re.compile("folder|path", re.IGNORECASE)).fill(str(pack))
        manager.get_by_role("button", name=re.compile("Mount", re.IGNORECASE)).click()
        expect(manager.get_by_role("switch", name="Sample Pack")).to_be_checked()
        expect(manager).to_contain_text(re.compile("Linked", re.IGNORECASE))
        shot(page, "packs-linked")
        manager.get_by_role("button", name=re.compile("^Remove")).click()
        confirm = page.get_by_role("dialog").filter(has_text=re.compile("remove", re.IGNORECASE)).last
        expect(confirm).to_contain_text(re.compile("stay|kept|not deleted", re.IGNORECASE))
        confirm.get_by_role("button", name=re.compile("remove", re.IGNORECASE)).last.click()
        expect(manager.get_by_role("switch")).to_have_count(1)
    assert (pack / "pack.json").is_file() and list(pack.rglob("*.glb"))


def test_pack_manager_explains_a_wrong_file(launch):
    from playwright.sync_api import expect

    server = launch()
    with studio_page(server) as page:
        manager = open_packs(page)
        manager.locator("input[type=file]").set_input_files(
            {"name": "notes.txt", "mimeType": "text/plain", "buffer": HTML})
        expect(manager.get_by_role("alert")).to_contain_text("notes.txt")
        expect(manager.get_by_role("switch")).to_have_count(1)


# ---------------------------------------------------------------- imports

def test_import_window_has_six_kinds(launch, shot):
    from playwright.sync_api import expect

    server = launch()
    labels = ("3D Prop", "Cast", "Material", "Portrait", "Audio", "Battlemap")
    with studio_page(server) as page:
        page.locator("#tab-studio").click()
        window = open_import(page)
        for label in labels:
            expect(tab(window, label)).to_be_visible()
            tab(window, label).click()
            shot(page, "import-modal-6tabs" if label == "Cast" else "import-" + label.lower().replace(" ", "-"))

        tab(window, "Cast").click()
        window.get_by_label(re.compile("Cast category", re.IGNORECASE)).select_option("monsters")
        drop_file(window, "harbor ghoul.glb", RIGGED)
        expect(window).to_contain_text("Harbor Ghoul")
        tab(window, "Material").click()
        drop_file(window, "wet slate.zip", pbr_zip())
        expect(window).to_contain_text("Wet Slate")
        for label, name, body in (("3D Prop", "crate.glb", GLB), ("Portrait", "ada.png", png()),
                                  ("Audio", "rain.wav", wav())):
            tab(window, label).click()
            drop_file(window, name, body)
            expect(window).to_contain_text(re.compile(name.split(".")[0], re.IGNORECASE))
        expect(window.get_by_role("alert")).to_have_count(0)
        shot(page, "import-done")
        close(window)

        catalog = {a["slug"]: a for a in server.api("/api/manifest")["assets"]}
        assert (catalog["harbor_ghoul"]["cast_group"], catalog["harbor_ghoul"]["rigged"]) == ("monsters", True)
        assert "crate" in catalog
        show_shelf(page, "cast")
        expect(page.locator("#results")).to_contain_text("Harbor Ghoul")
        show_shelf(page, "materials")
        expect(page.locator("#packs")).to_contain_text("Wet Slate")

        # Remove one again from its inspector.
        show_shelf(page, "cast")
        page.locator("#results .item", has_text="Harbor Ghoul").click()
        expect(page.locator("#asset-title")).to_have_text("Harbor Ghoul")
        page.locator("#inspector").get_by_role("button", name=re.compile("Remove Import", re.IGNORECASE)).click()
        confirm = page.get_by_role("dialog").filter(has_text="Harbor Ghoul").last
        confirm.get_by_role("button", name=re.compile("remove|delete", re.IGNORECASE)).last.click()
        expect(page.locator("#results")).not_to_contain_text("Harbor Ghoul")
    slugs = {a["slug"] for a in server.api("/api/manifest")["assets"]}
    assert "harbor_ghoul" not in slugs and "crate" in slugs


# ---------------------------------------------------------------- the built-in actor

def test_mannequin_renders_and_poses(studio, shot):
    from playwright.sync_api import expect

    with studio_page(studio) as page:
        show_shelf(page, "cast")
        page.locator("#results .item", has_text=MANNEQUIN).click()
        expect(page.locator("#asset-title")).to_have_text(MANNEQUIN)
        expect(page.locator("#status")).to_be_hidden()
        expect(page.locator("#source")).to_have_text("Rigged GLB")
        shot(page, "mannequin-cast")

        page.locator("#tab-composer").click()
        expect(page.locator("#composer-progress")).to_be_hidden()
        page.locator("[data-drawer=all]").click()
        page.locator('#composer-filters [data-filter="cast"]').click()
        page.locator('#composer-categories [data-shelf="generic"]').click()
        placed = page.locator("#composer-items option")
        before = placed.count()
        page.locator("#composer-palette .item", has_text=MANNEQUIN).first.click()
        expect(placed).to_have_count(before + 1)
        expect(page.locator("#composer-progress")).to_be_hidden()
        pose = page.locator("#composer-pose")
        expect(pose).to_be_enabled()
        # Keep the actor large enough to compare poses in the framed office.
        page.locator("#composer-canvas").hover()
        page.mouse.wheel(0, -2600)
        seen = []
        for name in ("standing_idle", "pointing", "sitting_upright"):
            pose.select_option(name)
            frame = pixels(page, "#composer-canvas")
            assert frame not in seen, f"{name} looks the same as an earlier pose"
            seen.append(frame)
            shot(page, "mannequin-composer-posed" if name == "pointing" else "mannequin-" + name.replace("_", "-"))
