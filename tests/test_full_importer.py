"""Imported cast and materials, deleting imports, and deleting projects."""

import base64
import json

import pytest

from tests.conftest import ROOT
from tests.test_pack_manager import METADATA, SECRET, link, make_zip, tree
from tests.test_privacy_hygiene import png_chunks
from tests.test_projects_imports import (GLB, HTML, LINKED, assets, glb, imported, names, new_project, png, select,
                                         send, wav)

RIGGED = glb(skins=[{"joints": [0]}])
JPEG = b"\xff\xd8\xff\xe0" + b"\0" * 100 + b"\xff\xd9"
CHANNELS = ("albedo", "normal", "roughness", "metallic")
MANNEQUIN = ROOT / "assets/cast/studio_mannequin/studio_mannequin.glb"


def upload(studio, kind, name, body, ok=True, **headers):
    code, data = send(studio, body, {"Content-Type": "application/octet-stream", "X-Import-Kind": kind,
                                     "X-Filename": name, **headers})
    assert data["ok"] is ok and code in ((200, 201) if ok else (400,)), (code, data)
    return data


def send_maps(studio, maps, status=200, title="Wet Slate", tile_size=1.5, **extra):
    encoded = {k: base64.b64encode(v).decode() if isinstance(v, bytes) else v for k, v in maps.items()}
    return studio.api("/api/imports/material-maps", {"title": title, "tile_size": tile_size, "maps": encoded, **extra},
                      status=status)


def delete(studio, kind, slug, ok=True):
    code, _, raw = studio.request("/api/imports/delete", {"kind": kind, "slug": slug})
    data = json.loads(raw)
    assert data["ok"] is ok and code in ((200,) if ok else (400, 404)), (kind, slug, code, data)


def materials(studio):
    return {m["slug"]: m for m in studio.api("/api/manifest")["materials"]}


def links(value):
    """Every URL in a manifest row."""
    if isinstance(value, dict):
        for item in value.values():
            yield from links(item)
    elif isinstance(value, str):
        yield value


def check_served(studio, row, project="default"):
    found = list(links(row["urls"]))
    assert found
    for url in found:
        assert url.startswith(f"../api/imports/file/{project}/"), url
        assert studio.request("/" + url.removeprefix("../"))[0] == 200, url


def check_clean(folder):
    pictures = list(folder.rglob("*.png"))
    assert pictures
    for picture in pictures:
        assert not METADATA & {kind for kind, _ in png_chunks(picture)}, picture
        assert b"/home/someone" not in picture.read_bytes()


def resolve(studio, scene):
    """The exact files the composer hands to Blender for the default project."""
    from veil_studio.packs import PackRegistry

    registry = PackRegistry(ROOT, studio.workspace.parent / "config")
    registry.imports = lambda: ("default", studio.workspace / "imports")
    return registry.build_scene_resolved_paths(scene)


def office(studio, name, **items):
    scene = next(t["scene"] for t in studio.api("/api/manifest")["templates"] if t["id"] == "office")
    scene["name"] = name
    scene["shell"]["materials"].update(items.pop("materials", {}))
    if "slug" in items:
        scene["items"] = [{"id": "a", "slug": items["slug"], "pos": [0, 0, 0], "rot_z_deg": 0, "scale": 1,
                           "pose": "pointing", "head_yaw_deg": 10, "head_pitch_deg": 0}]
    return scene


def pbr_zip(prefix="", **maps):
    maps = maps or {name: png(SECRET) for name in (*CHANNELS, "ao", "height")}
    return make_zip({f"{prefix}wet_slate_{name}.png": data for name, data in maps.items()})


# ---------------------------------------------------------------- the built-in actor

def test_core_mannequin(studio):
    from tests.test_privacy_hygiene import gltf

    row = assets(studio)["studio_mannequin"]
    assert (row["title"], row["collection"], row["cast_group"], row["rigged"], row["pack_id"]) == (
        "Studio Artist Mannequin", "cast", "generic_npcs", True, "core")
    assert row["height_m"] == 1.75 and row["dimensions_m"][2] == 1.75
    assert set(row["urls"]) == {"glb", "iso_png", "quad_png"}
    assert studio.api("/api/health")["cast"] == 1
    assert MANNEQUIN.stat().st_size == row["glb_bytes"] < 2 * 1024 * 1024
    doc = gltf(MANNEQUIN)
    [skin] = doc["skins"]
    bones = {doc["nodes"][joint]["name"] for joint in skin["joints"]}
    assert len(bones) == 65 and all(bone.startswith("mixamorig:") for bone in bones)
    # The joints that stage/pose_lib.py and viewer/poses.js reach for by name.
    needed = {"Hips", "Spine", "Spine1", "Spine2", "Neck", "Head"}
    for side in ("Left", "Right"):
        needed |= {side + bone for bone in ("Shoulder", "Arm", "ForeArm", "Hand", "UpLeg", "Leg", "Foot", "ToeBase")}
        needed |= {f"{side}Hand{finger}{n}" for finger in ("Thumb", "Index", "Middle", "Ring", "Pinky")
                   for n in (1, 2, 3)}
    assert {"mixamorig:" + bone for bone in needed} <= bones
    for mesh in doc["meshes"]:
        for piece in mesh["primitives"]:
            assert {"POSITION", "NORMAL", "JOINTS_0", "WEIGHTS_0"} <= set(piece["attributes"])
    assert not doc.get("animations")
    check_clean(MANNEQUIN.parent)
    assert b"/home/" not in MANNEQUIN.read_bytes()


# ---------------------------------------------------------------- cast

def test_import_cast(studio):
    data = upload(studio, "cast", "Harbor%20Ghoul.glb", RIGGED, **{"X-Cast-Group": "monsters", "X-Title": "Harbor%20Ghoul%20%231"})
    slug = data["slug"]
    row = assets(studio)[slug]
    assert (slug, row["title"]) == ("harbor_ghoul_1", "Harbor Ghoul #1")
    assert (row["collection"], row["cast_group"], row["rigged"], row["imported"]) == ("cast", "monsters", True, True)
    check_served(studio, row)
    folder = studio.workspace / "imports/assets/cast" / slug
    assert (folder / f"{slug}.glb").read_bytes() == RIGGED
    assert json.loads((folder / f"{slug}_meta.json").read_text())["rigged"] is True
    assert studio.api("/api/health")["cast"] == 2

    path = str(folder / f"{slug}.glb")
    resolved = resolve(studio, {"items": [{"slug": slug}]})
    assert resolved["assets"] == {slug: path} and resolved["roots"][path] == str(studio.workspace / "imports")
    studio.api("/api/composer/save", office(studio, "ghoul", slug=slug))
    assert studio.api("/api/composer/load?name=ghoul")["scene"]["items"][0]["pose"] == "pointing"

    # Cast belongs to the open project, like every other import.
    select(studio, new_project(studio, "Other")["id"])
    assert slug not in assets(studio)


def test_import_cast_groups(studio):
    for group in ("pcs", "named_cast", "generic_npcs", "monsters"):
        slug = upload(studio, "cast", f"{group}.glb", RIGGED, **{"X-Cast-Group": group})["slug"]
        assert assets(studio)[slug]["cast_group"] == group
    slug = upload(studio, "cast", "nobody.glb", RIGGED)["slug"]
    assert assets(studio)[slug]["cast_group"] == "named_cast"
    # A model without a skeleton is accepted, and says so.
    slug = upload(studio, "cast", "statue.glb", GLB)["slug"]
    assert assets(studio)[slug]["rigged"] is False and assets(studio)[slug]["collection"] == "cast"
    before = imported(studio)
    for group in ("villains", "Monsters!", "../pcs", "pcs,monsters"):
        upload(studio, "cast", "bad.glb", RIGGED, ok=False, **{"X-Cast-Group": group})
    assert imported(studio) == before


def test_import_cast_keeps_existing_items(studio):
    """An import never replaces something that is already in the catalog."""
    core = assets(studio)["studio_mannequin"]
    slug = upload(studio, "cast", "studio_mannequin.glb", MANNEQUIN.read_bytes())["slug"]
    assert slug != "studio_mannequin" and assets(studio)[slug]["rigged"] is True
    assert assets(studio)["studio_mannequin"] == core
    prop = upload(studio, "prop", "twin.glb", GLB)["slug"]
    actor = upload(studio, "cast", "twin.glb", RIGGED)["slug"]
    assert prop != actor and {prop, actor} <= set(assets(studio))


def test_import_cast_rejects(studio):
    for name, body in (("page.glb", HTML), ("page.glb", b"glTF" + HTML), ("cut.glb", RIGGED[:-4]), ("a.glb", b""),
                       ("tail.glb", RIGGED + HTML), ("linked.glb", LINKED), ("empty.glb", glb(meshes=[])),
                       ("skins.glb", glb(skins=7)), ("a.zip", RIGGED), ("a.fbx", RIGGED), ("a.html", HTML),
                       ("../evil.glb", RIGGED), ("..%2fevil.glb", RIGGED), ("evil%00.glb", RIGGED), ("", RIGGED)):
        upload(studio, "cast", name, body, ok=False)
        assert imported(studio) == [], name


# ---------------------------------------------------------------- materials from a zip

def check_material(studio, slug, tile):
    row = materials(studio)[slug]
    assert row["imported"] is True and row["title"]
    assert set(CHANNELS) <= set(row["urls"]["maps"]) and row["urls"]["sheet_png"]
    check_served(studio, row)
    folder = studio.workspace / "imports/materials" / slug
    check_clean(folder)
    assert not [p for p in folder.rglob("*") if p.is_file() and p.suffix not in (".png", ".json")]
    # stage/swap_stage.py and the composer both read the scale from here.
    assert json.loads((folder / "maps/export.json").read_text())["material"]["tile_size"] == pytest.approx(tile)
    assert studio.request(f"/api/imports/file/default/materials/{slug}/{slug}_meta.json")[0] == 404

    resolved = resolve(studio, {"shell": {"materials": {"floor_main": slug}}})
    assert resolved["materials"] == {slug: str(folder / "maps")}
    assert resolved["roots"][str(folder / "maps")] == str(studio.workspace / "imports")
    studio.api("/api/composer/save", office(studio, "slate", materials={"floor_main": slug}))
    return row


@pytest.mark.parametrize("prefix", ["", "Wet Slate/maps/"], ids=["flat", "nested"])
def test_import_material_zip(studio, prefix):
    data = upload(studio, "material", "Wet%20Slate.zip", pbr_zip(prefix), **{"X-Tile-Size": "2.5"})
    row = check_material(studio, data["slug"], 2.5)
    assert {"ao", "height"} <= set(row["urls"]["maps"])
    assert studio.api("/api/health")["materials"] == 13
    select(studio, new_project(studio, "Other")["id"])
    assert data["slug"] not in materials(studio)


def test_import_material_fills_missing_maps(studio):
    """A plain texture pack often has a colour map and nothing else."""
    for name in ("albedo", "basecolor", "diffuse"):
        color = png(size=(3, 3))
        slug = upload(studio, "material", f"{name}.zip", pbr_zip(**{name: color}))["slug"]
        check_material(studio, slug, 1.0)
        folder = studio.workspace / "imports/materials" / slug
        assert (folder / f"maps/{slug}_albedo.png").read_bytes() == color, name


def test_import_material_reads_exported_scale(studio):
    body = make_zip({"slate/maps/slate_albedo.png": png(), "slate/slate_sheet.png": png(size=(4, 4)),
                     "slate/maps/export.json": json.dumps({"material": {"tile_size": 3.25}})})
    slug = upload(studio, "material", "slate.zip", body)["slug"]
    check_material(studio, slug, 3.25)
    assert (studio.workspace / f"imports/materials/{slug}/{slug}_sheet.png").read_bytes() == png(size=(4, 4))


def test_import_material_keeps_existing_items(studio):
    core = materials(studio)["brooklyn_noir_brick"]
    slug = upload(studio, "material", "brooklyn_noir_brick.zip", pbr_zip())["slug"]
    assert slug != "brooklyn_noir_brick" and materials(studio)["brooklyn_noir_brick"] == core


def test_import_material_zip_rejects(studio, tmp_path):
    good = {"wet_slate_albedo.png": png()}
    cases = {
        "no color map": pbr_zip(normal=png(), roughness=png()), "no maps": make_zip({"readme.txt": b"hello"}),
        "empty": make_zip({}), "not a zip": HTML, "magic only": b"PK\x03\x04" + HTML, "no bytes": b"",
        "truncated": make_zip(good)[:-30], "fake picture": pbr_zip(albedo=HTML),
        "fake second picture": pbr_zip(albedo=png(), normal=HTML), "huge picture": pbr_zip(albedo=png(size=(60000, 60000))),
        "symlink": make_zip({**good, **link("wet_slate_normal.png", "/etc/passwd")}),
        **{name: make_zip({**good, name: HTML}) for name in (
            "../escape.png", "a/../../escape.png", "/escape.png", "C:/escape.png", "..\\escape.png", "page.html",
            "maps/code.js", "tool.py", "run.sh", "tool.EXE", "style.css")},
    }
    for label, body in cases.items():
        upload(studio, "material", "slate.zip", body, ok=False)
        assert imported(studio) == [], label
        assert not list(tmp_path.rglob("*escape*")), label
    for tile in ("0", "-1", "nan", "inf", "wide", "1e999"):
        upload(studio, "material", "slate.zip", make_zip(good), ok=False, **{"X-Tile-Size": tile})
    upload(studio, "material", "slate.glb", make_zip(good), ok=False)
    assert imported(studio) == [] and len(materials(studio)) == 12


# ---------------------------------------------------------------- materials from single pictures

def test_material_maps(studio):
    maps = {name: png(SECRET) for name in (*CHANNELS, "ao", "height")}
    maps["normal"] = "data:image/png;base64," + base64.b64encode(png(SECRET)).decode()
    data = send_maps(studio, maps)
    assert data["ok"] is True and data["item"]["slug"] == "wet_slate" and data["item"]["title"] == "Wet Slate"
    assert check_material(studio, "wet_slate", 1.5) == data["item"]
    again = send_maps(studio, {"albedo": png()}, title="Wet Slate")["item"]["slug"]
    assert again != "wet_slate"
    check_material(studio, again, 1.5)


def test_material_maps_rejects(studio):
    good = png()
    for maps in ({}, {"normal": good}, {"albedo": HTML}, {"albedo": b""}, {"albedo": "not base64!"}, {"albedo": 7},
                 {"albedo": None}, {"albedo": good, "normal": HTML}, {"albedo": good[:-20]},
                 {"albedo": "https://evil.example/a.png"}, {"albedo": "file:///etc/passwd"},
                 {"albedo": "data:text/html;base64," + base64.b64encode(HTML).decode()},
                 {"albedo": "data:image/svg+xml;base64," + base64.b64encode(b"<svg/>").decode()},
                 {"albedo": good, "../../evil": good}, {"albedo": JPEG[:20]}):
        assert send_maps(studio, maps, status=400)["error"], maps
        assert imported(studio) == [], maps
    for tile in (0, -1, "wide", [1], True):
        send_maps(studio, {"albedo": good}, status=400, tile_size=tile)
    for title in ("", None, 7, "x" * 81, "bad\0name", "two\nlines"):
        send_maps(studio, {"albedo": good}, status=400, title=title)
    for maps in (None, [], "albedo"):
        studio.api("/api/imports/material-maps", {"title": "A", "tile_size": 1, "maps": maps}, status=400)
    assert imported(studio) == [] and len(materials(studio)) == 12


# ---------------------------------------------------------------- delete an import

def test_delete_each_kind(studio):
    slugs = {
        "prop": upload(studio, "prop", "crate.glb", GLB)["slug"],
        "cast": upload(studio, "cast", "ghoul.glb", RIGGED)["slug"],
        "material": upload(studio, "material", "slate.zip", pbr_zip())["slug"],
        "portrait": upload(studio, "portrait", "ada.png", png())["slug"],
        "audio": upload(studio, "audio", "rain.wav", wav())["slug"],
    }
    assert {"crate", "ghoul"} <= set(assets(studio)) and "ada.png" in names(studio, "portraits")
    assert "rain.wav" in names(studio, "audios") and slugs["material"] in materials(studio)
    for done, (kind, slug) in enumerate(slugs.items(), 1):
        # A slug only counts for its own kind.
        for other in slugs.keys() - {kind}:
            delete(studio, other, slug, ok=False)
        delete(studio, kind, slug)
        delete(studio, kind, slug, ok=False)
        left = {p.relative_to(studio.workspace / "imports").parts[:2] for p in imported(studio)
                if not any(part.startswith(".") for part in p.relative_to(studio.workspace).parts)}
        assert len(left) == len(slugs) - done, (kind, left)
    assert not {"crate", "ghoul"} & set(assets(studio)) and slugs["material"] not in materials(studio)
    assert "ada.png" not in names(studio, "portraits") and "rain.wav" not in names(studio, "audios")
    assert len(assets(studio)) == 35 and len(materials(studio)) == 12
    # The name is free again.
    assert upload(studio, "cast", "ghoul.glb", RIGGED)["slug"] == "ghoul"


def test_delete_stays_in_the_open_project(studio):
    upload(studio, "cast", "ghoul.glb", RIGGED)
    select(studio, new_project(studio, "Other")["id"])
    delete(studio, "cast", "ghoul", ok=False)
    upload(studio, "cast", "ghoul.glb", RIGGED)
    delete(studio, "cast", "ghoul")
    select(studio, "default")
    assert "ghoul" in assets(studio)


def test_delete_refuses_everything_else(launch, pack):
    studio = launch(pack)
    upload(studio, "prop", "crate.glb", GLB)
    upload(studio, "portrait", "ada.png", png())
    before, catalog = tree(studio.workspace / "imports"), assets(studio)
    core = MANNEQUIN.read_bytes()
    for kind, slug in (
            ("prop", "nyc_yellow_cab"), ("cast", "studio_mannequin"), ("material", "brooklyn_noir_brick"),
            ("prop", "tiny_triangle"), ("material", "blue_tile"), ("prop", "missing"),
            ("prop", ".."), ("prop", "."), ("prop", ""), ("prop", "../custom/crate"), ("prop", "crate/../crate"),
            ("prop", "crate/crate.glb"), ("prop", "/etc"), ("prop", "..%2fcrate"), ("prop", "crate\0"), ("prop", "crate\n"),
            ("cast", "../custom/crate"), ("material", "../assets/custom/crate"), ("portrait", "../assets"),
            ("portrait", "../portraits/ada.png"), ("audio", "../portraits/ada.png"), ("portrait", "ada.jpg"),
            ("prop", None), ("prop", 7), ("prop", ["crate"]), ("prop", {"a": "crate"}),
            ("", "crate"), (None, "crate"), ("assets", "crate"), ("../imports", "crate"), (["prop"], "crate")):
        delete(studio, kind, slug, ok=False)
    for body in ({}, {"kind": "prop"}, {"slug": "crate"}):
        studio.api("/api/imports/delete", body, status=400)
    assert tree(studio.workspace / "imports") == before and assets(studio) == catalog
    assert MANNEQUIN.read_bytes() == core
    assert studio.request("/api/imports/delete", {"kind": "prop", "slug": "crate"}, Origin="https://evil.example")[0] == 403
    assert studio.request("/api/imports/delete", {"kind": "prop", "slug": "crate"}, **{"Content-Type": "text/plain"})[0] == 415
    assert "crate" in assets(studio)


def test_delete_never_follows_links(studio, tmp_path):
    outside = tmp_path / "outside"
    (outside / "ghoul").mkdir(parents=True)
    (outside / "ghoul/ghoul.glb").write_bytes(RIGGED)
    (outside / "face.png").write_bytes(png())
    files = tree(outside)
    upload(studio, "prop", "crate.glb", GLB)
    upload(studio, "portrait", "ada.png", png())
    home = studio.workspace / "imports"
    # A linked item, a linked shelf, and a link inside a real import.
    (home / "assets/custom/ghoul").symlink_to(outside / "ghoul", target_is_directory=True)
    (home / "portraits/face.png").symlink_to(outside / "face.png")
    (home / "assets/cast").symlink_to(outside, target_is_directory=True)
    (home / "assets/custom/crate/extra").symlink_to(outside, target_is_directory=True)
    delete(studio, "prop", "ghoul", ok=False)
    delete(studio, "portrait", "face", ok=False)
    delete(studio, "cast", "ghoul", ok=False)
    # Whether this one is refused or removed, only the link itself may go.
    studio.request("/api/imports/delete", {"kind": "prop", "slug": "crate"})
    assert tree(outside) == files


# ---------------------------------------------------------------- delete a project

def test_delete_project(launch):
    studio = launch()
    upload(studio, "prop", "crate.glb", GLB)
    for title in ("Dock Job", "Night Shift"):
        new_project(studio, title)
    select(studio, "dock-job")
    upload(studio, "cast", "ghoul.glb", RIGGED)
    home = studio.workspace / "projects/dock-job"
    assert home.is_dir()

    # Deleting another project leaves the open one open.
    data = studio.api("/api/projects/delete", {"id": "night-shift"})
    assert data["ok"] is True and data["active"] == "dock-job"
    assert [p["id"] for p in data["projects"]] == ["default", "dock-job"]
    assert "ghoul" in assets(studio)

    data = studio.api("/api/projects/delete", {"id": "dock-job"})
    assert data["active"] == "default" and [p["id"] for p in data["projects"]] == ["default"]
    assert not home.exists()
    assert "ghoul" not in assets(studio) and "crate" in assets(studio)
    again = launch()
    state = again.api("/api/projects")
    assert state["active"] == "default" and [p["id"] for p in state["projects"]] == ["default"]
    assert "crate" in assets(again)
    # The name can be used again, and starts empty.
    assert new_project(again, "Dock Job")["imports_count"] == 0


def test_delete_project_refuses(studio, tmp_path):
    new_project(studio, "Taken")
    upload(studio, "prop", "crate.glb", GLB)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_bytes(b"keep")
    (studio.workspace / "projects/linked").symlink_to(outside, target_is_directory=True)
    files = tree(studio.workspace)
    for slug in ("default", "missing", "linked", "", ".", "..", "../default", "../../workspace", "taken/../taken",
                 "projects/taken", "/etc", "Taken", "taken\n", "taken\0", None, 5, ["taken"], {"id": "taken"}):
        code, _, raw = studio.request("/api/projects/delete", {"id": slug})
        assert code in ((400,) if slug == "default" else (400, 404)) and json.loads(raw)["ok"] is False, slug
    assert studio.api("/api/projects/delete", {}, status=400)["error"]
    assert studio.request("/api/projects/delete", {"id": "taken"}, Origin="https://evil.example")[0] == 403
    assert studio.request("/api/projects/delete", {"id": "taken"}, **{"Content-Type": "text/plain"})[0] == 415
    assert tree(studio.workspace) == files and tree(outside) == {"keep.txt": b"keep"}
    assert [p["id"] for p in studio.api("/api/projects")["projects"]] == ["default", "taken"]


def test_delete_project_never_follows_links(studio, tmp_path):
    """A link inside a project is removed as a link. What it points at stays."""
    new_project(studio, "Dock")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_bytes(b"keep")
    (studio.workspace / "projects/dock/uploads/elsewhere").symlink_to(outside, target_is_directory=True)
    studio.request("/api/projects/delete", {"id": "dock"})
    assert tree(outside) == {"keep.txt": b"keep"}
