"""Pack Manager: turn packs on and off, mount folders, import .zip packs and remove them safely."""

import http.client
import io
import json
import stat
import zipfile

import pytest

from tests.conftest import SAMPLE
from tests.test_privacy_hygiene import png_chunks
from tests.test_projects_imports import GLB, HTML, assets, chunk, png, send

METADATA = {b"tEXt", b"iTXt", b"zTXt", b"eXIf"}
SECRET = chunk(b"tEXt", b"prompt\0/home/someone/secret")
FIELDS = {"id", "title", "version", "priority", "enabled", "source", "removable", "toggleable",
          "assets", "cast", "materials", "templates", "path"}
ROCKET = "assets/ships/rocket/rocket.glb"


def packs(studio):
    data = studio.api("/api/packs")
    assert data["ok"] is True
    return {p["id"]: p for p in data["packs"]}


def owners(studio, *kinds):
    """The packs that supply anything to the live catalog."""
    manifest = studio.api("/api/manifest")
    return {item["pack_id"] for kind in kinds or ("assets", "materials", "templates") for item in manifest[kind]}


def toggle(studio, pack_id, enabled):
    data = studio.api("/api/packs/toggle", {"id": pack_id, "enabled": enabled})
    assert data["ok"] is True
    assert next(p for p in data["packs"] if p["id"] == pack_id)["enabled"] is enabled
    return data


def add(studio, path):
    data = studio.api("/api/packs/add", {"path": str(path)})
    assert data["ok"] is True and data["pack"]["id"] in {p["id"] for p in data["packs"]}
    return data["pack"]


def tree(folder):
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def sample_files(prefix=""):
    return {prefix + name: data for name, data in tree(SAMPLE).items()}


def make_zip(files):
    """Entries are (name or ZipInfo): bytes, written exactly as named."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return out.getvalue()


def link(name, target):
    info = zipfile.ZipInfo(name)
    info.create_system = 3
    info.external_attr = (stat.S_IFLNK | 0o777) << 16
    return {info: target}


def post_zip(studio, body, name="fantasy.zip", **headers):
    return send(studio, body, {"Content-Type": "application/octet-stream", "X-Filename": name, **headers},
                "/api/packs/import-zip")


def import_zip(studio, body, name="fantasy.zip", **headers):
    code, data = post_zip(studio, body, name, **headers)
    assert code == 200 and data["ok"] is True, data
    assert data["pack"]["id"] in {p["id"] for p in data["packs"]}
    return data["pack"]


def imported_root(studio):
    return studio.workspace.parent / "config/imported-packs"


def imported_folders(studio):
    root = imported_root(studio)
    return sorted(root.iterdir()) if root.is_dir() else []


# ---------------------------------------------------------------- list

def test_list_describes_every_source(launch, pack, tmp_path):
    studio = launch(pack)
    before = packs(studio)
    assert set(before) == {"core", "sample-pack"}
    linked = tmp_path / "linked"
    (linked / "assets/ships/rocket").mkdir(parents=True)
    (linked / ROCKET).write_bytes(GLB)
    add(studio, linked)
    import_zip(studio, make_zip({"pack.json": '{"schema_version": 1, "id": "zipped"}', ROCKET: GLB}))

    rows = packs(studio)
    assert {k: p["source"] for k, p in rows.items()} == {
        "core": "core", "sample-pack": "env", "linked": "linked", "zipped": "imported"}
    for row in rows.values():
        assert FIELDS <= set(row), row
        assert row["enabled"] is True and row["toggleable"] is True
        assert all(type(row[k]) is int for k in ("assets", "cast", "materials", "templates"))
    core = rows["core"]
    assert core["removable"] is False
    assert (core["assets"], core["cast"], core["materials"]) == (35, 1, 12) and core["templates"] > 0
    sample = rows["sample-pack"]
    assert (sample["assets"], sample["cast"], sample["materials"], sample["templates"]) == (2, 0, 1, 1)
    assert rows["linked"]["removable"] is True and rows["zipped"]["removable"] is True


# ---------------------------------------------------------------- toggle

def test_genre_swap_survives_restart(launch, pack):
    studio = launch()
    add(studio, pack)
    assert owners(studio) == {"core", "sample-pack"}
    full = studio.api("/api/manifest")

    toggle(studio, "core", False)
    swapped = studio.api("/api/manifest")
    assert owners(studio) == {"sample-pack"}
    assert {a["slug"] for a in swapped["assets"]} == {"tiny_triangle", "el_steel_bent_column"}
    assert [m["slug"] for m in swapped["materials"]] == ["blue_tile"]
    assert all(p["pack_id"] != "core" for p in swapped["stage"]["presets"])
    core = packs(studio)["core"]
    assert (core["enabled"], core["source"], core["removable"], core["toggleable"]) == (False, "core", False, True)
    health = studio.api("/api/health")
    assert (health["assets"], health["cast"], health["materials"]) == (2, 0, 1)
    # A scene cannot reach into a pack that is switched off.
    scene = next(t["scene"] for t in full["templates"] if t["id"] == "test_set")
    scene["name"] = "swapped"
    scene["shell"].update(skybox="mood_auto", backdrop="none",
                          materials=dict.fromkeys(scene["shell"]["materials"], "blue_tile"))
    studio.api("/api/composer/save", scene)
    scene["items"] = [{"id": "a", "slug": "nyc_yellow_cab", "pos": [0, 0, 0], "rot_z_deg": 0, "scale": 1}]
    studio.api("/api/composer/save", scene, status=400)

    again = launch()
    assert packs(again)["core"]["enabled"] is False and owners(again) == {"sample-pack"}
    toggle(again, "core", True)
    restored = again.api("/api/manifest")
    for kind in ("assets", "materials", "templates", "skyboxes", "backdrops"):
        assert {i["slug" if "slug" in i else "id"] for i in restored[kind]} == {
            i["slug" if "slug" in i else "id"] for i in full[kind]}, kind
    assert owners(launch()) == {"core", "sample-pack"}


@pytest.mark.parametrize("mounted", ["linked", "env"])
def test_external_pack_off_and_on(launch, pack, mounted):
    flag = pack if mounted == "env" else None
    studio = launch(flag)
    if mounted == "linked":
        add(studio, pack)
    toggle(studio, "sample-pack", False)
    assert owners(studio) == {"core"} and "tiny_triangle" not in assets(studio)
    # The Core prop that the pack had replaced is back.
    assert assets(studio)["el_steel_bent_column"]["pack_id"] == "core"
    assert packs(studio)["sample-pack"]["enabled"] is False
    again = launch(flag)
    assert packs(again)["sample-pack"]["enabled"] is False and owners(again) == {"core"}
    toggle(again, "sample-pack", True)
    assert "tiny_triangle" in assets(again)
    assert owners(launch(flag)) == {"core", "sample-pack"}


def test_everything_off_is_an_empty_studio(studio):
    toggle(studio, "core", False)
    manifest = studio.api("/api/manifest")
    assert (manifest["assets"], manifest["materials"], manifest["templates"]) == ([], [], [])
    assert studio.api("/api/health")["ok"] is True
    assert studio.request("/viewer/")[0] == 200
    toggle(studio, "core", True)
    assert len(assets(studio)) == 35


def test_toggle_rejects_bad_requests(launch, pack):
    studio = launch(pack)
    before = packs(studio)
    for body in ({"id": "missing", "enabled": False}, {"id": "../core", "enabled": False}, {"id": "", "enabled": False},
                 {"id": None, "enabled": False}, {"id": ["core"], "enabled": False}, {"id": {"a": 1}, "enabled": False},
                 {"enabled": False}, {"id": "core"}, {"id": "core", "enabled": "false"}, {"id": "core", "enabled": 0},
                 {"id": "core", "enabled": None}, {}):
        assert studio.api("/api/packs/toggle", body, status=400)["ok"] is False, body
    assert packs(studio) == before


def test_registry_file_is_private_and_keeps_its_entries(launch, pack, tmp_path):
    """The operator's own settings in packs.json must survive a click in the browser."""
    config = tmp_path / "config"
    config.mkdir()
    trusted = tmp_path / "library"
    trusted.mkdir()
    other = tmp_path / "other"
    (other / "assets/ships/rocket").mkdir(parents=True)
    (other / ROCKET).write_bytes(GLB)
    registry = config / "packs.json"
    registry.write_text(json.dumps({"packs": [
        {"path": str(pack), "enabled": True, "allowed_roots": [str(trusted)]}, str(other)]}))
    studio = launch()
    toggle(studio, "core", False)
    toggle(studio, "sample-pack", False)
    entries = json.loads(registry.read_text())["packs"]
    kept = next(e for e in entries if isinstance(e, dict) and e.get("path") == str(pack))
    assert kept["enabled"] is False and kept["allowed_roots"] == [str(trusted)]
    assert any((e if isinstance(e, str) else e["path"]) == str(other) for e in entries)
    assert stat.S_IMODE(registry.stat().st_mode) == 0o600
    # The new file replaces the old one in a single step, and nothing half-written stays behind.
    assert [p.name for p in config.iterdir() if p.is_file()] == ["packs.json"]


# ---------------------------------------------------------------- add a folder

def test_add_local_folder(launch, pack):
    studio = launch()
    files = tree(pack)
    row = add(studio, pack)
    assert (row["id"], row["source"], row["enabled"], row["removable"]) == ("sample-pack", "linked", True, True)
    glb = assets(studio)["tiny_triangle"]["urls"]["glb"]
    code, _, body = studio.request("/" + glb.removeprefix("../"))
    assert code == 200 and body == files["assets/triangles/tiny_triangle/tiny_triangle.glb"]
    assert "sample-pack" in packs(launch())
    assert tree(pack) == files
    # Adding the same folder twice never lists it twice.
    studio.request("/api/packs/add", {"path": str(pack)})
    assert [p["path"] for p in studio.api("/api/packs")["packs"]].count(packs(studio)["sample-pack"]["path"]) == 1


def test_add_rejects_unsafe_folders(studio, pack, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    (tmp_path / "link").symlink_to(pack)
    (tmp_path / "parent").symlink_to(tmp_path)
    linked_descriptor = tmp_path / "linked_descriptor"
    linked_descriptor.mkdir()
    (linked_descriptor / "pack.json").symlink_to(pack / "pack.json")
    before = packs(studio)
    for path in ("/", str(tmp_path / "missing"), str(tmp_path / "link"), str(tmp_path / "parent/sample_pack"),
                 str(empty), str(pack / "pack.json"), str(linked_descriptor), str(pack / "../sample_pack/../empty"),
                 "", "   ", "bad\0path", None, 7, [str(pack)], {"path": str(pack)}):
        error = studio.api("/api/packs/add", {"path": path}, status=400)["error"]
        assert "folder" in error and "/" not in error and "Traceback" not in error
    studio.api("/api/packs/add", {}, status=400)
    assert packs(studio) == before


# ---------------------------------------------------------------- import a zip

@pytest.mark.parametrize("prefix", ["", "Fantasy Kit v2/"], ids=["flat", "one-folder"])
def test_import_zip(launch, prefix):
    studio = launch()
    files = sample_files(prefix)
    icon = prefix + "assets/triangles/tiny_triangle/tiny_triangle_iso.png"
    files[icon] = png(SECRET, chunk(b"eXIf", b"MM\0*"))
    # Finder adds these to every archive. They are left out.
    files["__MACOSX/._pack.json"] = b"junk"
    files[prefix + "assets/.DS_Store"] = b"junk"
    row = import_zip(studio, make_zip(files))
    assert (row["id"], row["source"], row["enabled"], row["removable"]) == ("sample-pack", "imported", True, True)

    [folder] = imported_folders(studio)
    stored = tree(folder)
    assert not [name for name in stored if "MACOSX" in name or "DS_Store" in name]
    pictures = list(folder.rglob("*.png"))
    assert pictures and not [p for p in pictures if METADATA & {kind for kind, _ in png_chunks(p)}]
    assert not [name for name, data in stored.items() if b"/home/someone" in data]

    asset = assets(studio)["tiny_triangle"]
    assert asset["pack_id"] == "sample-pack"
    code, _, body = studio.request("/" + asset["urls"]["iso_png"].removeprefix("../"))
    assert code == 200 and body == png()
    assert "blue_tile" in {m["slug"] for m in studio.api("/api/manifest")["materials"]}
    # The new pack can be the only one, which is the whole point of a genre pack.
    toggle(studio, "core", False)
    again = launch()
    assert owners(again) == {"sample-pack"} and packs(again)["sample-pack"]["source"] == "imported"


def test_import_zip_without_descriptor(studio):
    row = import_zip(studio, make_zip({ROCKET: GLB}), "Star%20Port.zip", **{"X-Title": "Star%20Port%20%231"})
    assert row["title"] == "Star Port #1"
    [folder] = imported_folders(studio)
    meta = json.loads((folder / "pack.json").read_text())
    assert meta["title"] == "Star Port #1" and meta["id"] == row["id"]
    assert assets(studio)["rocket"]["pack_id"] == row["id"]


def test_import_same_zip_twice_keeps_both(studio):
    body = make_zip(sample_files())
    first, second = import_zip(studio, body), import_zip(studio, body)
    assert first["id"] != second["id"] and len(imported_folders(studio)) == 2
    studio.api("/api/packs/remove", {"id": second["id"], "delete_files": True})
    assert first["id"] in packs(studio) and len(imported_folders(studio)) == 1
    assert "tiny_triangle" in assets(studio)


def test_imported_zip_cannot_pose_as_core(studio):
    before = packs(studio)["core"]
    row = import_zip(studio, make_zip({"pack.json": '{"schema_version": 1, "id": "core", "title": "Fake"}', ROCKET: GLB}))
    assert row["id"] != "core" and row["source"] == "imported"
    assert packs(studio)["core"] == before
    studio.api("/api/packs/remove", {"id": row["id"], "delete_files": True})
    assert len(assets(studio)) == 35


def test_zip_descriptor_cannot_reach_other_folders(studio, pack, tmp_path):
    """A downloaded pack must not be able to publish, or later delete, folders of its own choosing."""
    files = tree(pack)
    for extra in ({"content_root": str(pack)}, {"content_root": "../../../sample_pack"},
                  {"cast_refs_dirs": [str(pack / "assets")]}, {"allowed_roots": [str(pack)], "content_root": str(pack)}):
        descriptor = json.dumps({"schema_version": 1, "id": "grabby", **extra})
        code, data = post_zip(studio, make_zip({"pack.json": descriptor, ROCKET: GLB}))
        assert code in (200, 400), data
        assert "tiny_triangle" not in assets(studio), extra
        portraits = {f["name"] for f in studio.api("/api/files")["portraits"]}
        assert "tiny_triangle_iso.png" not in portraits, extra
        if code == 200:
            studio.api("/api/packs/remove", {"id": data["pack"]["id"], "delete_files": True})
        assert tree(pack) == files


def with_nul(files, name):
    """zipfile will not write a NUL, so put one in after the archive is built."""
    body = make_zip({**files, name.replace("\0", "\1"): b"x"})
    return body.replace(name.replace("\0", "\1").encode(), name.encode())


def rejected_zips():
    good = sample_files()
    active = ("page.html", "page.HTM", "page.xhtml", "code.js", "code.mjs", "code.cjs", "style.css", "tool.py",
              "run.sh", "run.bat", "run.cmd", "run.ps1", "tool.exe", "lib.dll", "lib.so", "lib.dylib",
              "active.svg", "script.VbS", "tool.com", "other.unknown")
    yield from ((f"active {name}", make_zip({**good, "assets/" + name: HTML})) for name in active)
    for name in ("../escape.txt", "assets/../../escape.txt", "assets/../../../../escape.txt", "/etc/passwd",
                 "/escape.txt", "C:/escape.txt", "C:escape.txt", "..\\escape.txt", "\\\\server\\escape.txt"):
        yield f"path {name}", make_zip({**good, name: b"escaped"})
    yield "nul", with_nul(good, "assets/escape\0.txt")
    yield "symlink file", make_zip({**good, **link("assets/escape.txt", "/etc/passwd")})
    yield "symlink folder", make_zip({**good, **link("assets/escape", "../../.."), "assets/escape/escape.txt": b"x"})
    yield "not a zip", HTML
    yield "magic only", b"PK\x03\x04" + HTML
    yield "truncated", make_zip(good)[:-200]
    yield "no bytes", b""
    yield "empty zip", make_zip({})
    yield "no pack inside", make_zip({"readme.txt": b"hello", "photos/a.png": png()})
    yield "two folders deep", make_zip(sample_files("one/two/"))
    yield "bad descriptor", make_zip({**good, "pack.json": b"{broken"})
    yield "descriptor is a list", make_zip({**good, "pack.json": b"[]"})
    yield "too many entries", make_zip({**good, **{f"assets/n{i}.txt": b"" for i in range(2001)}})
    # Flip a byte of stored data, so the archive opens but its checksum is wrong.
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr(ROCKET, GLB)
    yield "bad checksum", out.getvalue().replace(GLB[-20:], bytes(b ^ 1 for b in GLB[-20:]), 1)


def test_import_zip_rejects(studio, tmp_path):
    before, catalog = packs(studio), assets(studio)
    failures = []
    for label, body in rejected_zips():
        code, data = post_zip(studio, body)
        if code not in ((400, 413) if label == "too many entries" else (400,)) or data["ok"] or not data["error"]:
            failures.append(f"{label}: {code} {data.get('error')}")
        assert "ZIP" in data["error"] and "/" not in data["error"] and "Traceback" not in data["error"]
        left = [str(p) for p in imported_folders(studio)]
        if left:
            failures.append(f"{label}: left {left}")
        if list(tmp_path.rglob("*escape*")):
            failures.append(f"{label}: escaped")
            break
    assert not failures, "\n".join(failures)
    assert packs(studio) == before and assets(studio) == catalog


def test_import_zip_names(studio):
    body = make_zip(sample_files())
    for name in ("pack.tar", "pack.zip.exe", "", "../pack.zip", "..%2fpack.zip", "a\\pack.zip", ".hidden.zip", "pack%00.zip"):
        code, data = post_zip(studio, body, name)
        assert code == 400 and data["ok"] is False, name
        assert ".zip" in data["error"] and "material" not in data["error"]
    assert send(studio, body, {"Content-Type": "application/octet-stream"}, "/api/packs/import-zip")[0] == 400
    assert imported_folders(studio) == []


def test_import_zip_limits(studio):
    # Only the declared size is needed, so nothing large is ever sent.
    conn = http.client.HTTPConnection("127.0.0.1", studio.port, timeout=10)
    try:
        conn.putrequest("POST", "/api/packs/import-zip")
        for key, value in {"Content-Type": "application/octet-stream", "X-Filename": "big.zip",
                           "Content-Length": str(250 * 1024 * 1024 + 1)}.items():
            conn.putheader(key, value)
        conn.endheaders()
        assert conn.getresponse().status == 413
    finally:
        conn.close()
    # A small archive that would unpack to more than 500 MiB.
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
        archive.writestr(ROCKET, GLB)
        with archive.open("assets/bomb.bin", "w", force_zip64=True) as entry:
            for _ in range(501):
                entry.write(bytes(1024 * 1024))
    code, data = post_zip(studio, out.getvalue())
    assert code in (400, 413) and data["ok"] is False
    assert imported_folders(studio) == [] and set(packs(studio)) == {"core"}


# ---------------------------------------------------------------- remove

def test_remove_refuses_core_and_unknown(studio):
    before = packs(studio)
    for pack_id in ("core", "missing", "../core", "..", "", None, 5, ["core"]):
        for delete in (False, True):
            data = studio.api("/api/packs/remove", {"id": pack_id, "delete_files": delete}, status=400)
            assert data["ok"] is False, pack_id
    assert packs(studio) == before and len(assets(studio)) == 35


@pytest.mark.parametrize("delete", [True, False], ids=["delete-files", "keep-files"])
def test_remove_imported_pack(launch, delete):
    studio = launch()
    row = import_zip(studio, make_zip(sample_files()))
    [folder] = imported_folders(studio)
    data = studio.api("/api/packs/remove", {"id": row["id"], "delete_files": delete})
    assert data["ok"] is True and [p["id"] for p in data["packs"]] == ["core"]
    assert folder.is_dir() is not delete
    assert "tiny_triangle" not in assets(studio)
    assert set(packs(launch())) == {"core"}


def test_linked_folder_is_never_deleted(launch, pack, tmp_path):
    studio = launch()
    files = tree(pack)
    row = add(studio, pack)
    data = studio.api("/api/packs/remove", {"id": row["id"], "delete_files": True})
    assert row["id"] not in {p["id"] for p in data["packs"]}
    assert tree(pack) == files
    assert str(pack) not in (tmp_path / "config/packs.json").read_text()
    assert set(packs(launch())) == {"core"} and tree(pack) == files
    # It can be mounted again straight away.
    assert add(studio, pack)["id"] == row["id"]


def test_mislabelled_folder_is_never_deleted(launch, pack, tmp_path):
    """The source written in packs.json is only a label. The location decides what may be deleted."""
    config = tmp_path / "config"
    (config / "imported-packs").mkdir(parents=True)
    sneaky = tmp_path / "config/imported-packs/../../sample_pack"
    files = tree(pack)
    for path in (pack, sneaky):
        (config / "packs.json").write_text(json.dumps(
            {"packs": [{"path": str(path), "enabled": True, "source": "imported"}]}))
        studio = launch()
        studio.request("/api/packs/remove", {"id": "sample-pack", "delete_files": True})
        assert tree(pack) == files, path


def test_replaced_import_folder_is_never_followed(launch, pack):
    """An imported folder swapped for a link must not lead the delete to somewhere else."""
    studio = launch()
    row = import_zip(studio, make_zip(sample_files()))
    [folder] = imported_folders(studio)
    folder.rename(folder.parent.parent / "moved")
    folder.symlink_to(pack, target_is_directory=True)
    files = tree(pack)
    studio.request("/api/packs/remove", {"id": row["id"], "delete_files": True})
    assert tree(pack) == files

    # The same for the folder that holds every import.
    again = launch()
    home = imported_root(again)
    folder.unlink()
    home.rmdir()
    outside = pack.parent / "outside"
    outside.mkdir()
    home.symlink_to(outside, target_is_directory=True)
    code, _ = post_zip(again, make_zip(sample_files()))
    assert code == 400 and not list(outside.iterdir())


def test_env_pack_files_survive_removal(launch, pack):
    studio = launch(pack)
    files = tree(pack)
    studio.request("/api/packs/remove", {"id": "sample-pack", "delete_files": True})
    assert tree(pack) == files


# ---------------------------------------------------------------- other websites

def test_pack_routes_refuse_other_sites(studio, pack):
    for path, body in (("toggle", {"id": "core", "enabled": False}), ("add", {"path": str(pack)}),
                       ("remove", {"id": "core", "delete_files": True})):
        route = "/api/packs/" + path
        assert studio.request(route, body, Origin="https://evil.example")[0] == 403
        assert studio.request(route, body, **{"Sec-Fetch-Site": "cross-site"})[0] == 403
        assert studio.request(route, body, **{"Content-Type": "text/plain"})[0] == 415
        assert studio.request(route)[0] == 404
    code, _ = post_zip(studio, make_zip(sample_files()), Origin="https://evil.example")
    assert code == 403
    assert set(packs(studio)) == {"core"} and packs(studio)["core"]["enabled"] is True


@pytest.mark.parametrize("material", [False, True], ids=["pack", "material"])
@pytest.mark.parametrize("declared", [3, 8, 12], ids=["signature", "after-signature", "body"])
def test_zip_stream_overrun(workspace, monkeypatch, material, declared):
    from veil_studio import imports
    from veil_studio.packs import PackRegistry

    registry = PackRegistry(SAMPLE)
    before = registry.list_packs()
    monkeypatch.setattr(imports.projects, "root", lambda: workspace)
    original = zipfile.ZipFile.open
    name = "albedo.png" if material else "assets/note.txt"
    body = make_zip({"first.txt": b"earlier entry", name: b"x" * declared})
    payload = png() if material else b"more than declared"
    reads = []

    class Overrun(io.BytesIO):
        def read(self, size):
            assert self.tell() <= declared, "read continued after the first excess byte"
            block = super().read(size)
            reads.append(len(block))
            return block

    def controlled(archive, info):
        if info.filename == name:
            assert info.file_size == declared
            return Overrun(payload)
        return original(archive, info)

    monkeypatch.setattr(zipfile.ZipFile, "open", controlled)
    contents = set(workspace.rglob("*"))
    with pytest.raises(ValueError, match="exceeds import limits"):
        if material:
            imports.material_zip("Test", body, None, set())
        else:
            registry.import_zip(body, "Test")
    assert sum(reads) == declared + 1
    assert set(workspace.rglob("*")) == contents
    assert not list((registry.config_dir / "imported-packs").glob("*"))
    assert not (registry.config_dir / "packs.json").exists()
    assert registry.list_packs() == before


@pytest.mark.parametrize("previous", [None, b'\xef\xbb\xbf{ "packs": [], "allowed_roots": [] }\n'])
@pytest.mark.parametrize("failure", ["rescan", "lookup"])
def test_pack_registration_rollback(workspace, monkeypatch, previous, failure):
    from veil_studio.packs import PackRegistry

    registry = PackRegistry(SAMPLE)
    config = registry.config_dir / "packs.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    if previous is not None:
        config.write_bytes(previous)
    before = registry.list_packs()
    rescan = registry.rescan

    def fail_after_publication():
        result = rescan()
        assert json.loads(config.read_bytes())["packs"]
        if failure == "rescan":
            raise OSError("injected rescan error")
        result["packs"] = []
        return result

    monkeypatch.setattr(registry, "rescan", fail_after_publication)
    with pytest.raises((OSError, ValueError), match="injected rescan error|registration failed"):
        registry.import_zip(make_zip({ROCKET: GLB}), "Rocket")
    assert (config.read_bytes() if config.exists() else None) == previous
    assert not list((config.parent / "imported-packs").iterdir())
    assert registry.list_packs() == before


def test_shared_stream_budget_and_png_limit(monkeypatch):
    from veil_studio import pack_import

    def copy(name, data, budget, out):
        info = zipfile.ZipInfo(name)
        info.file_size = len(data)
        return pack_import._copy_entry(io.BytesIO(data), out, info, budget)

    remaining = copy("first.txt", b"123456789", 16, io.BytesIO())
    assert remaining == 7
    out = io.BytesIO()
    with pytest.raises(ValueError, match="ZIP entry exceeds"):
        copy("second.bin", png(), remaining, out)
    assert not out.getvalue()
    monkeypatch.setattr(pack_import, "MAX_PNG_BYTES", len(png()) - 1)
    with pytest.raises(ValueError, match="PNG exceeds"):
        copy("disguised.bin", png(), 1024, out)
    assert not out.getvalue()


def test_project_remembers_pack_changes(studio, pack):
    def remembered():
        return studio.api("/api/home")["active_project"]["enabled_packs"]

    add(studio, pack)
    assert remembered() == ["core", "sample-pack"]
    studio.api("/api/packs/remove", {"id": "sample-pack", "delete_files": False})
    assert remembered() == ["core"]
    import_zip(studio, make_zip(sample_files()))
    assert remembered() == ["core", "sample-pack"]
