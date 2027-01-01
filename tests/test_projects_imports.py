"""Projects, imported files and the windows that manage both."""

import http.client
import io
import json
import os
import re
import struct
import wave
import zlib

import pytest

from tests.conftest import ROOT, SAMPLE

GLB = (SAMPLE / "assets/triangles/tiny_triangle/tiny_triangle.glb").read_bytes()
HTML = b"<!doctype html><script>alert(1)</script>" + b" " * 200


def chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def png(*extra, size=(2, 2)):
    rows = (b"\0" + b"\x20\x40\x60" * size[0]) * size[1] if size[0] * size[1] < 1000 else b""
    return b"".join([
        b"\x89PNG\r\n\x1a\n", chunk(b"IHDR", struct.pack(">IIBBBBB", *size, 8, 2, 0, 0, 0)),
        *extra, chunk(b"IDAT", zlib.compress(rows)), chunk(b"IEND", b""),
    ])


def wav():
    out = io.BytesIO()
    with wave.open(out, "wb") as clip:
        clip.setnchannels(1)
        clip.setsampwidth(2)
        clip.setframerate(8000)
        clip.writeframes(b"\0\1" * 800)
    return out.getvalue()


def glb(**changes):
    """The sample triangle with parts of its JSON replaced."""
    size = struct.unpack_from("<I", GLB, 12)[0]
    doc = {**json.loads(GLB[20:20 + size]), **changes}
    text = json.dumps(doc).encode()
    text += b" " * (-len(text) % 4)
    rest = GLB[20 + size:]
    return struct.pack("<4sIII4s", b"glTF", 2, 20 + len(text) + len(rest), len(text), b"JSON") + text + rest


def send(studio, body, headers, path="/api/imports/upload"):
    conn = http.client.HTTPConnection("127.0.0.1", studio.port, timeout=10)
    try:
        conn.request("POST", path, body, headers)
        response = conn.getresponse()
        return response.status, json.loads(response.read())
    finally:
        conn.close()


def upload(studio, kind, name, body, status=201, **headers):
    code, data = send(studio, body, {
        "Content-Type": "application/octet-stream", "X-Import-Kind": kind, "X-Filename": name, **headers})
    assert code == status, data
    assert data["ok"] is (status == 201)
    return data


def new_project(studio, title, **extra):
    return studio.api("/api/projects", {"title": title, **extra}, status=201)["project"]


def select(studio, slug):
    data = studio.api("/api/projects/select", {"id": slug})
    assert data["active"] == slug == studio.api("/api/projects")["active"]


def names(studio, key):
    return {f["name"] for f in studio.api("/api/files")[key]}


def assets(studio):
    return {a["slug"]: a for a in studio.api("/api/manifest")["assets"]}


def save_scene(studio, name, slug=None):
    scene = next(t["scene"] for t in studio.api("/api/manifest")["templates"] if t["id"] == "office")
    scene["name"] = name
    if slug:
        scene["items"] = [{"id": "a", "slug": slug, "pos": [0, 0, 0], "rot_z_deg": 0, "scale": 1}]
    return studio.api("/api/composer/save", scene)


def imported(studio):
    return [p for p in (studio.workspace / "imports").rglob("*") if p.is_file()]


# ---------------------------------------------------------------- projects

def test_existing_workspace_is_the_default_project(workspace, launch):
    scene = json.loads((ROOT / "templates/office.json").read_text())["scene"]
    scene.update(name="old_scene", camera={"pos": [2, -2, 1], "target": [0, 0, 1], "lens_mm": 28, "motion": "static"})
    (workspace / "scenes").mkdir()
    (workspace / "scenes/old_scene.json").write_text(json.dumps(scene))
    (workspace / "outputs").mkdir()
    (workspace / "outputs/old.png").write_bytes(png())
    studio = launch()
    data = studio.api("/api/projects")
    assert data["ok"] is True and data["active"] == "default"
    [project] = data["projects"]
    assert set(project) == {"id", "title", "created_at", "scenes_count", "imports_count", "outputs_count", "enabled_packs", "updated_at"}
    assert (project["id"], project["scenes_count"], project["imports_count"], project["outputs_count"]) == (
        "default", 1, 0, 1)
    assert studio.api("/api/composer/scenes")["scenes"] == ["old_scene"]
    assert studio.api("/api/composer/load?name=old_scene")["scene"]["name"] == "old_scene"
    assert {"old.png", "daily.png"} <= names(studio, "images")
    save_scene(studio, "new_scene")
    assert (workspace / "scenes/new_scene.json").is_file()
    assert not (workspace / "projects").exists()
    assert json.loads((workspace / "projects.json").read_text())["active"] == "default"


def test_projects_are_separate(studio):
    old_id = next(f["id"] for f in studio.api("/api/files")["images"] if f["name"] == "daily.png")
    save_scene(studio, "first")
    project = new_project(studio, "Dock Job №2")
    assert project["id"] == "dock-job-no2" and project["scenes_count"] == 0
    # Creating a project does not open it.
    assert studio.api("/api/projects")["active"] == "default"
    select(studio, project["id"])
    home = studio.workspace / "projects/dock-job-no2"
    assert studio.api("/api/composer/scenes")["scenes"] == []
    assert "daily.png" not in names(studio, "images")
    studio.api("/api/files/delete", {"id": old_id}, status=403)
    assert (studio.workspace / "uploads/daily.png").is_file()

    save_scene(studio, "second")
    assert (home / "scenes/second.json").is_file()
    code, data = send(studio, png(), {"Content-Type": "image/png", "X-Filename": "note.png"}, "/api/upload")
    assert code == 201 and len(list((home / "uploads").iterdir())) == 1
    (home / "renders/shot.png").write_bytes(png())
    row = next(f for f in studio.api("/api/files")["images"] if f["name"] == "shot.png")
    assert row["label"] == "workspace/renders/shot.png"
    studio.api("/api/files/delete", {"id": row["id"]})
    assert list((home / "renders/.trash").iterdir())

    select(studio, "default")
    assert studio.api("/api/composer/scenes")["scenes"] == ["first"]
    assert "daily.png" in names(studio, "images")


def test_project_survives_restart(launch, workspace):
    studio = launch()
    select(studio, new_project(studio, "Night Shift")["id"])
    studio.api("/api/projects/rename", {"id": "night-shift", "title": "Day Shift"})
    render = workspace / "projects/night-shift/renders/a.png"
    render.write_bytes(png())
    fid = studio.api("/api/files")["images"][0]["id"]
    assert studio.request("/api/media?id=" + fid)[0] == 200
    again = launch()
    data = again.api("/api/projects")
    assert data["active"] == "night-shift"
    assert {p["id"]: p["title"] for p in data["projects"]} == {"default": "Default", "night-shift": "Day Shift"}
    # Job history lists results from every project, so they keep opening after a switch and a restart.
    select(again, "default")
    assert launch().request("/api/media?id=" + fid)[0] == 200


@pytest.mark.parametrize("index", ["{broken", "[]", '{"active":"../..","projects":{"../x":{},"kept":7}}'])
def test_damaged_index_keeps_projects(workspace, launch, index):
    (workspace / "projects/kept/scenes").mkdir(parents=True)
    (workspace / "projects/Bad Name").mkdir()
    (workspace / "projects.json").write_text(index)
    data = launch().api("/api/projects")
    assert data["active"] == "default" and [p["id"] for p in data["projects"]] == ["default", "kept"]


def test_duplicate_and_rename(studio):
    upload(studio, "prop", "crate.glb", GLB)
    upload(studio, "portrait", "ada.png", png())
    save_scene(studio, "with_crate", "crate")
    (studio.workspace / "outputs/big.png").write_bytes(png())
    (studio.workspace / "scenes/link.json").symlink_to(studio.workspace / "scenes/with_crate.json")
    copy = new_project(studio, "The Copy", duplicate_from="default")
    assert (copy["scenes_count"], copy["imports_count"], copy["outputs_count"]) == (1, 2, 0)
    home = studio.workspace / "projects/the-copy"
    assert not os.path.lexists(home / "scenes/link.json")
    select(studio, "the-copy")
    asset = assets(studio)["crate"]
    assert asset["urls"]["glb"] == "../api/imports/file/the-copy/assets/custom/crate/crate.glb"
    assert studio.api("/api/composer/load?name=with_crate")["scene"]["items"][0]["slug"] == "crate"
    assert "ada.png" in names(studio, "portraits")

    renamed = studio.api("/api/projects/rename", {"id": "the-copy", "title": "Better Name"})["project"]
    assert renamed["title"] == "Better Name" and renamed["id"] == "the-copy" and home.is_dir()
    studio.api("/api/projects/rename", {"id": "the-copy", "title": "better name"})
    studio.api("/api/projects/rename", {"id": "default", "title": "Better Name"}, status=400)


def test_invalid_project_names(studio):
    for title in (None, 7, "", "   ", "../evil", "a/b", "a\\b", "x" * 81, "bad\0name", "two\nlines", "!!!",
                  "default", "Default"):
        assert studio.api("/api/projects", {"title": title}, status=400)["error"], title
    studio.api("/api/projects/rename", {"id": "missing", "title": "Fine"}, status=404)
    assert not list((studio.workspace / "projects").glob("*"))


def test_project_route_guards(studio):
    new_project(studio, "Taken")
    for body in ({"title": "taken"}, {"title": "Taken!"}, {"title": "A", "path": "/etc"},
                 {"title": "B", "duplicate_from": "../.."}, {"title": "C", "duplicate_from": ["default"]}):
        studio.api("/api/projects", body, status=400)
    for slug in ("missing", "../default", "..", "", None, 5, ["default"], "Taken", "projects/taken"):
        studio.api("/api/projects/select", {"id": slug}, status=404)
    studio.api("/api/projects/delete", {"id": "default"}, status=400)
    outside = studio.workspace.parent / "outside"
    outside.mkdir()
    (studio.workspace / "projects/linked").symlink_to(outside)
    studio.api("/api/projects/select", {"id": "linked"}, status=404)
    studio.api("/api/projects", {"title": "linked"}, status=400)
    assert [p["id"] for p in studio.api("/api/projects")["projects"]] == ["default", "taken"]
    assert studio.request("/api/projects", {"title": "x"}, Origin="https://evil.example")[0] == 403
    assert studio.request("/api/projects", {"title": "x"}, **{"Content-Type": "text/plain"})[0] == 415

    # A folder replaced by a link after the project was opened must not be followed either.
    select(studio, "taken")
    scenes = studio.workspace / "projects/taken/scenes"
    scenes.rmdir()
    scenes.symlink_to(outside)
    assert studio.request("/api/composer/scenes")[0] == 400
    assert not list(outside.iterdir())


# ---------------------------------------------------------------- imports

def test_import_prop(studio):
    before = studio.api("/api/manifest")
    assert all(c["slug"] != "custom" for c in before["collections"])
    data = upload(studio, "prop", "Harbor Crate.glb", GLB, **{"X-Title": "Harbor%20Crate%20%231"})
    asset = data["asset"]
    assert (data["project"], asset["slug"], asset["title"]) == ("default", "harbor_crate_1", "Harbor Crate #1")
    assert asset["collection"] == "custom" and asset["dimensions_m"] == [1, 0, 1]
    assert (asset["part_count"], asset["vertex_count"], asset["face_count"]) == (1, 3, 1)
    folder = studio.workspace / "imports/assets/custom/harbor_crate_1"
    assert (folder / "harbor_crate_1.glb").read_bytes() == GLB
    assert json.loads((folder / "harbor_crate_1_meta.json").read_text())["title"] == "Harbor Crate #1"

    manifest = studio.api("/api/manifest")
    assert manifest["collections"][0]["label"] == "Custom Imports"
    assert asset in manifest["assets"] and len(manifest["assets"]) == 36
    assert asset["imported"] is True
    code, headers, body = studio.request("/" + asset["urls"]["glb"].removeprefix("../"))
    assert code == 200 and body == GLB
    assert headers["Content-Type"] == "model/gltf-binary"
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert "harbor_crate_1.glb" in names(studio, "scenes")
    save_scene(studio, "crate_scene", "harbor_crate_1")
    assert studio.api("/api/projects")["projects"][0]["imports_count"] == 1

    # An import never replaces a prop that already exists.
    assert upload(studio, "prop", "nyc_yellow_cab.glb", GLB)["slug"] == "nyc_yellow_cab_2"
    assert upload(studio, "prop", "nyc_yellow_cab.GLB", GLB)["slug"] == "nyc_yellow_cab_3"
    assert upload(studio, "prop", "x" * 90 + ".glb", GLB)["slug"] == "x" * 64
    assert upload(studio, "prop", "x" * 90 + ".glb", GLB)["slug"] == "x" * 58 + "_2"
    assert upload(studio, "prop", "%E7%BD%AE.glb", GLB)["slug"] == "imported_prop"

    select(studio, new_project(studio, "Empty")["id"])
    assert len(assets(studio)) == 35


def test_import_reaches_blender_snapshot(workspace):
    """The composer hands Blender the exact file, bound to the imports folder."""
    from veil_studio.packs import PackRegistry

    folder = workspace / "imports/assets/custom/crate"
    folder.mkdir(parents=True)
    (folder / "crate.glb").write_bytes(GLB)
    registry = PackRegistry(ROOT, workspace)
    registry.imports = lambda: ("default", workspace / "imports")
    resolved = registry.build_scene_resolved_paths({"items": [{"slug": "crate"}]})
    path = str(folder / "crate.glb")
    assert resolved["assets"] == {"crate": path} and resolved["roots"][path] == str(workspace / "imports")
    assert registry.get_pack_root("custom-imports") is None
    (folder / "crate.glb").rename(workspace / "outside.glb")
    (folder / "crate.glb").symlink_to(workspace / "outside.glb")
    assert registry.resolve_asset_glb("crate") is None


def test_import_portrait_strips_metadata(studio):
    secret = chunk(b"tEXt", b"prompt\0/home/someone/secret")
    data = upload(studio, "portrait", "Ada Vale.png", png(secret, chunk(b"eXIf", b"MM\0*"), chunk(b"gAMA", b"\0\0\xb1\x8f")))
    assert data["file"]["name"] == "ada_vale.png" and data["file"]["group"] == "cast_refs"
    assert (studio.workspace / "imports/portraits/ada_vale.png").read_bytes() == png(chunk(b"gAMA", b"\0\0\xb1\x8f"))
    assert "ada_vale.png" in names(studio, "portraits")
    code, headers, _ = studio.request("/api/media?id=" + data["file"]["id"])
    assert code == 200 and headers["Content-Type"] == "image/png"
    assert studio.request("/api/imports/file/default/portraits/ada_vale.png")[0] == 200
    jpeg = b"\xff\xd8\xff\xe0" + b"\0" * 100 + b"\xff\xd9"
    webp = b"RIFF" + struct.pack("<I", 32) + b"WEBPVP8 " + b"\0" * 24
    assert upload(studio, "portrait", "a.jpeg", jpeg)["slug"] == "a"
    assert upload(studio, "portrait", "a.webp", webp)["slug"] == "a_2"
    studio.api("/api/files/delete", {"id": data["file"]["id"]})
    assert "ada_vale.png" not in names(studio, "portraits")


def test_import_audio(studio):
    mp3 = b"\xff\xfb\x90\x00" + b"\0" * 413
    ogg = b"OggS\0\2" + b"\0" * 20 + b"\1\x1e\x01vorbis" + b"\0" * 30
    tagged = b"ID3\4\0\0\0\0\0\x14" + b"\0" * 20 + b"\0" * 50 + mp3
    for name, body, mime in [("line.wav", wav(), "audio/wav"), ("a.mp3", mp3, "audio/mpeg"),
                             ("b.mp3", tagged, "audio/mpeg"), ("c.ogg", ogg, "audio/ogg")]:
        row = upload(studio, "audio", name, body)["file"]
        assert row["name"] == name and row["kind"] == "audio"
        code, headers, data = studio.request("/api/imports/file/default/audio/" + name)
        assert code == 200 and headers["Content-Type"] == mime and data == body
    assert {"line.wav", "a.mp3", "b.mp3", "c.ogg"} <= names(studio, "audios")


def test_import_multipart_and_query(studio):
    # Bytes that text handling would damage must arrive untouched.
    tricky = wav() + bytes(range(256)) + b"\r\n\r--x\n\r\n"
    body = (b'--edge\r\nContent-Disposition: form-data; name="file"; filename="clip.wav"\r\n'
            b"Content-Type: audio/wav\r\n\r\n" + tricky + b"\r\n--edge--\r\n")
    kind = {"Content-Type": "multipart/form-data; boundary=edge", "X-Import-Kind": "audio"}
    code, data = send(studio, body, kind)
    assert code == 201 and data["slug"] == "clip"
    assert (studio.workspace / "imports/audio/clip.wav").read_bytes() == tricky
    code, _ = send(studio, body.replace(b"clip.wav", b"../clip.wav"), kind)
    assert code == 400
    code, _ = send(studio, body.replace(b"clip.wav", b"clip.html"), kind)
    assert code == 400
    code, data = send(studio, GLB, {"Content-Type": "model/gltf-binary"},
                      "/api/imports/upload?kind=prop&name=lamp.glb&title=Desk+Lamp")
    assert code == 201 and data["asset"]["title"] == "Desk Lamp"


LINKED = glb(images=[{"uri": "https://evil.example/track.png"}])
SVG_TEXTURE = glb(images=[{"bufferView": 0, "mimeType": "image/svg+xml"}])


# One server takes every case, because starting one per case dominates the run time.
REJECTED = [
    ("prop", "page.glb", HTML),
    ("prop", "page.glb", b"glTF" + HTML),
    ("prop", "old.glb", GLB[:4] + struct.pack("<I", 1) + GLB[8:]),
    ("prop", "cut.glb", GLB[:-4]),
    ("prop", "tail.glb", GLB + HTML),
    ("prop", "chunk.glb", GLB[:12] + struct.pack("<I", 2**31) + GLB[16:]),
    ("prop", "linked.glb", LINKED),
    ("prop", "script.glb", glb(buffers=[{"uri": "javascript:alert(1)", "byteLength": 36}])),
    ("prop", "svg.glb", SVG_TEXTURE),
    ("prop", "draco.glb", glb(extensionsRequired=["KHR_draco_mesh_compression"])),
    ("prop", "empty.glb", glb(meshes=[])),
    ("prop", "odd.glb", glb(meshes=7)),
    ("prop", "nothing.glb", b""),
    ("portrait", "page.png", HTML),
    ("portrait", "page.png", b"\x89PNG\r\n\x1a\n" + HTML),
    ("portrait", "tail.png", png() + HTML),
    ("portrait", "huge.png", png(size=(60000, 60000))),
    ("portrait", "page.jpg", HTML),
    ("portrait", "page.webp", b"RIFF" + HTML),
    ("portrait", "really_a_png.jpg", png()),
    ("audio", "page.wav", HTML),
    ("audio", "page.mp3", HTML),
    ("audio", "page.mp3", b"ID3\4\0\0\0\0\0\0" + HTML),
    ("audio", "page.ogg", b"OggS\0" + HTML),
    ("portrait", "active.svg", b"<svg xmlns='http://www.w3.org/2000/svg'><script/></svg>"),
    ("prop", "page.html", HTML), ("prop", "code.js", HTML), ("prop", "tool.exe", b"MZ" + HTML),
    ("audio", "prop.glb", GLB), ("prop", "ada.png", png()), ("script", "a.glb", GLB), ("", "a.glb", GLB),
    ("prop", "../evil.glb", GLB), ("prop", "..%2f..%2fevil.glb", GLB), ("prop", "..\\evil.glb", GLB),
    ("prop", "/etc/evil.glb", GLB), ("prop", "C:evil.glb", GLB), ("prop", ".hidden.glb", GLB),
    ("prop", "evil%00.glb", GLB), ("prop", "evil.glb%00.png", GLB), ("prop", "", GLB), ("prop", "glb", GLB),
]


def test_import_rejects(studio):
    for kind, name, body in REJECTED:
        code, data = send(studio, body, {"Content-Type": "application/octet-stream",
                                         "X-Import-Kind": kind, "X-Filename": name})
        assert code == 400 and data["ok"] is False and data["error"], (kind, name, body[:40], data)
        assert imported(studio) == [], (kind, name, body[:40])
    assert len(assets(studio)) == 35


def test_import_limits(studio):
    for kind, name, limit in (("prop", "a.glb", 50), ("portrait", "a.png", 20), ("audio", "a.wav", 50)):
        # Only the declared size is needed, so nothing large is ever sent.
        conn = http.client.HTTPConnection("127.0.0.1", studio.port, timeout=10)
        try:
            conn.putrequest("POST", "/api/imports/upload")
            for key, value in {"Content-Type": "application/octet-stream", "X-Import-Kind": kind,
                               "X-Filename": name, "Content-Length": str(limit * 1024 * 1024 + 1)}.items():
                conn.putheader(key, value)
            conn.endheaders()
            assert conn.getresponse().status == 413
        finally:
            conn.close()
    kind = {"Content-Type": "application/octet-stream", "X-Import-Kind": "prop", "X-Filename": "a.glb"}
    assert send(studio, GLB, {**kind, "Origin": "https://evil.example"})[0] == 403
    assert send(studio, GLB, {**kind, "Content-Type": "text/html"})[0] == 415
    assert upload(studio, "prop", "a.glb", GLB, status=400, **{"X-Title": "x" * 81})
    assert imported(studio) == []


def test_import_refuses_links(studio, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    imports = studio.workspace / "imports"
    imports.mkdir()
    (imports / "portraits").symlink_to(outside)
    upload(studio, "portrait", "ada.png", png(), status=400)
    assert not list(outside.iterdir())
    upload(studio, "audio", "real.wav", wav())
    (outside / "secret.wav").write_bytes(wav())
    (imports / "audio/link.wav").symlink_to(outside / "secret.wav")
    (outside / "face.png").write_bytes(png())
    assert studio.request("/api/imports/file/default/audio/real.wav")[0] == 200
    assert studio.request("/api/imports/file/default/audio/link.wav")[0] == 404
    assert studio.request("/api/imports/file/default/portraits/face.png")[0] == 404
    assert "link.wav" not in names(studio, "audios") and "face.png" not in names(studio, "portraits")


def test_import_route_serves_nothing_else(studio):
    upload(studio, "prop", "crate.glb", GLB)
    folder = studio.workspace / "imports/assets/custom/crate"
    for name in ("page.html", "code.js", "style.css", "active.svg"):
        (folder / name).write_bytes(HTML)
    (studio.workspace / "imports/portraits").mkdir()
    (studio.workspace / "imports/portraits/active.svg").write_bytes(HTML)
    base = "/api/imports/file/default/"
    assert studio.request(base + "assets/custom/crate/crate.glb")[0] == 200
    for path in ("", "assets/custom/crate/", "assets/custom/crate/page.html", "assets/custom/crate/code.js",
                 "assets/custom/crate/style.css", "assets/custom/crate/active.svg", "portraits/active.svg",
                 "assets/custom/crate/crate_meta.json", "../../projects.json", "audio/../../projects.json",
                 "assets/custom/crate/..%2f..%2f..%2f..%2fprojects.json", "assets/custom/crate/crate.glb%0a"):
        assert studio.request(base + path)[0] == 404, path
    assert studio.request("/api/imports/file/missing/assets/custom/crate/crate.glb")[0] == 404
    assert studio.request("/api/imports/file/%2e%2e/assets/custom/crate/crate.glb")[0] == 404
    for path in ("page.html", "active.svg", "crate.glb"):
        assert studio.request("/packs/custom-imports/assets/custom/crate/" + path)[0] == 404
    assert studio.request("/workspace/imports/assets/custom/crate/crate.glb")[0] == 404


# ---------------------------------------------------------------- browser

def test_project_and_import_windows(studio, tmp_path):
    from pathlib import Path
    from playwright.sync_api import expect
    from tests.e2e.test_browser_e2e import open_viewer

    out = Path(os.getenv("VEIL_E2E_SCREENSHOT_DIR", tmp_path))
    out.mkdir(parents=True, exist_ok=True)
    prop = {"name": "harbor crate.glb", "mimeType": "", "buffer": GLB}
    with open_viewer(studio) as page:
        page.locator("#tab-studio").click()
        bad = []
        page.on("response", lambda r: bad.append(f"{r.status} {r.url}") if r.status >= 400 else None)
        pill = page.locator("#project-pill")
        window = page.locator("#projects-dialog")
        importer = page.locator("#import-dialog")
        expect(pill).to_have_text("Default")
        expect(page.locator("header nav [role=tab]")).to_have_count(4)

        # Import from 3D Studio: the new prop opens straight away.
        page.locator("#studio-import").click()
        expect(importer).to_contain_text("Import into Default")
        page.locator("#import-file").set_input_files(prop)
        expect(importer.locator("#import-done li")).to_have_text(re.compile("Harbor Crate"))
        expect(page.locator("#import-error")).to_be_hidden()
        page.screenshot(path=out / "import-window.png")
        importer.locator("[data-close]").click()
        expect(page.locator("#asset-title")).to_have_text("Harbor Crate")
        expect(page.locator("#asset-filters [aria-pressed=true]")).to_have_text("Custom Imports")
        expect(page.locator("#status")).to_be_hidden()
        page.screenshot(path=out / "import-studio.png")

        # Wrong files are explained in the window and never reach the server.
        page.locator("#studio-import").click()
        page.locator("#import-file").set_input_files({"name": "page.svg", "mimeType": "", "buffer": HTML})
        expect(page.locator("#import-error")).to_contain_text("page.svg: This file type cannot be imported")
        importer.locator("[data-close]").click()

        # Drag and drop onto the Scene Composer palette button's window.
        page.locator("#tab-composer").click()
        expect(page.locator("#composer-progress")).to_be_hidden()
        page.locator("[data-drawer=all]").click()
        page.locator("#composer-import").click()
        transfer = page.evaluate_handle("""files => {
            const data = new DataTransfer()
            for (const [name, bytes] of files) data.items.add(new File([new Uint8Array(bytes)], name))
            return data
        }""", [["ada.png", list(png())], ["rain.wav", list(wav())], ["lamp.glb", list(GLB)]])
        zone = page.locator("#import-zone")
        zone.dispatch_event("dragenter", {"dataTransfer": transfer})
        expect(zone).to_have_class(re.compile("over"))
        zone.dispatch_event("drop", {"dataTransfer": transfer})
        expect(zone).not_to_have_class(re.compile("over"))
        expect(importer.locator("#import-done li")).to_have_count(3)
        importer.locator("[data-close]").click()
        page.locator("#composer-query").fill("lamp custom")
        items = page.locator("#composer-items option")
        before = items.count()
        page.locator("#composer-palette .item", has_text="Lamp").first.click()
        expect(items).to_have_count(before + 1)
        expect(page.locator("#composer-progress")).to_be_hidden()
        page.screenshot(path=out / "import-composer.png")
        page.locator("#composer-name").fill("lamp_scene")
        page.locator("#composer-name").blur()
        page.locator("#composer-save").click()
        expect(page.locator("#composer-dirty")).to_be_empty()

        page.locator("#tab-pipeline").click()
        expect(page.locator("#relight-ref-1 option", has_text="ada.png")).to_have_count(1)
        expect(page.locator("#mix-dialogue option", has_text="rain.wav")).to_have_count(1)
        page.locator("#dailies-filters [data-filter=portraits]").click()
        expect(page.locator("#dailies-grid .daily-card")).to_contain_text(["Ada"])

        # A new project opens empty. The first one is untouched when it is opened again.
        page.locator("#tab-composer").click()
        page.locator("#composer-query").fill("")
        page.locator("#composer-palette .item").first.click()
        expect(page.locator("#composer-dirty")).not_to_be_empty()
        pill.click()
        page.locator("#project-title").fill("Second <b>Case<b>")
        page.locator("#project-create").click()
        page.locator("[data-choice=confirm]").click()
        expect(pill).to_have_text("Second <b>Case<b>")
        expect(window).to_be_hidden()
        expect(page.locator("#composer-dirty")).to_be_empty()
        expect(page.locator("#composer-scenes")).to_have_text("No saved scenes")
        page.locator("#composer-query").fill("lamp custom")
        expect(page.locator("#composer-palette .item")).to_have_count(0)
        expect(page.locator("#relight-ref-1 option", has_text="ada.png")).to_have_count(0)
        assert studio.api("/api/projects")["active"] == "second-b-case-b"

        pill.click()
        row = window.locator("[data-project=second-b-case-b]")
        expect(row).to_have_attribute("aria-current", "true")
        row.get_by_text("Rename").click()
        row.locator("input").fill("Second Case")
        row.get_by_text("Save").click()
        expect(pill).to_have_text("Second Case")
        first = window.locator("[data-project=default]")
        expect(first).to_contain_text("1 scene · 4 imports")
        first.get_by_text("Duplicate").click()
        expect(window.locator("[data-project=default-copy]")).to_contain_text("1 scene · 4 imports")
        page.screenshot(path=out / "projects-window.png")
        window.locator("[data-project=default-copy]").get_by_text("Open", exact=True).click()
        expect(pill).to_have_text("Default copy")
        expect(page.locator("#composer-scenes")).to_have_text("lamp_scene")
        page.locator("#composer-load").click()
        expect(page.locator("#composer-items")).to_contain_text("Lamp")
        expect(page.locator("#composer-progress")).to_be_hidden()

        # Another window changes the project. This one follows when it is used again.
        select(studio, "default")
        page.evaluate("window.dispatchEvent(new Event('focus'))")
        expect(pill).to_have_text("Default")
        page.wait_for_load_state("networkidle")
        assert not bad, "\n".join(bad)


@pytest.mark.parametrize("named", [False, True])
def test_save_rejects_linked_scenes(studio, tmp_path, named):
    home = studio.workspace
    if named:
        select(studio, new_project(studio, "Dock")["id"])
        home /= "projects/dock"
    scene = save_scene(studio, "office")["scene"]
    outside = tmp_path / "outside"
    (home / "scenes").rename(outside)
    (outside / "office.json").write_bytes(b"keep")
    (home / "scenes").symlink_to(outside, target_is_directory=True)
    studio.api("/api/composer/save", scene, status=400)
    assert {p.name: p.read_bytes() for p in outside.iterdir()} == {"office.json": b"keep"}


@pytest.mark.parametrize("named", [False, True])
def test_delete_rejects_linked_trash(studio, tmp_path, named):
    if named:
        select(studio, new_project(studio, "Dock")["id"])
        row = upload(studio, "portrait", "face.png", png())["file"]
        source = studio.workspace / "projects/dock/imports/portraits" / row["name"]
    else:
        row = next(f for f in studio.api("/api/files")["images"] if f["name"] == "daily.png")
        source = studio.workspace / "uploads/daily.png"
    before = source.read_bytes()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_bytes(b"unchanged")
    (source.parent / ".trash").symlink_to(outside, target_is_directory=True)
    studio.api("/api/files/delete", {"id": row["id"]}, status=400)
    assert source.read_bytes() == before
    assert {p.name: p.read_bytes() for p in outside.iterdir()} == {"keep": b"unchanged"}


def test_repeated_index_recovery_preserves_both_backups(tmp_path):
    from veil_studio.projects import ProjectStore

    store = ProjectStore(tmp_path)
    for bad in (b"{broken", b"[]"):
        store.index.write_bytes(bad)
        store.load()
    assert sorted(p.read_bytes() for p in tmp_path.glob("projects.json.*.damaged")) == [b"[]", b"{broken"]


@pytest.mark.parametrize("folder", ["uploads", "imports", "cache", "cache/bloodshot"])
def test_rejects_linked_write_directories(studio, tmp_path, folder):
    outside = tmp_path / "outside"
    outside.mkdir()
    path = studio.workspace / folder
    if path.exists():
        path.rename(tmp_path / "old")
    path.symlink_to(outside, target_is_directory=True)
    if folder == "uploads":
        headers = {"Content-Type": "image/png", "X-Filename": "note.png"}
        assert send(studio, png(), headers, "/api/upload")[0] == 400
    elif folder == "imports":
        upload(studio, "portrait", "face.png", png(), status=400)
    else:
        studio.api("/api/pipeline/bloodshot", {"preset": "noir_title_sting", "title": "Rain"}, status=400)
    assert not list(outside.iterdir())
