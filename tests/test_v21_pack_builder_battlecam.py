"""Offline coverage for project-scoped exports and the overhead shot camera."""
import io
import json
import os
import stat
import zipfile
import zlib
from types import SimpleNamespace

import pytest

from scripts.strip_png_metadata import METADATA, chunks
from stage import compose_scene as composer
from tests.test_full_importer import send_maps, upload
from tests.test_projects_imports import GLB, chunk, png, send
from veil_studio import pack_builder as builder
from veil_studio.projects import ProjectStore

BUILD = "/api/packs/build-zip"
CANDIDATES = "/api/packs/export-candidates"
PACK = dict(project_id="default", id="studio-kit", title="Studio Kit", version="1.0.0")
IMAGE = png(*(chunk(key, b"private") for key in sorted(METADATA)))


def test_strip_and_decode():
    clean = builder.strip_png_metadata(IMAGE)
    assert clean == png()
    parts = dict(chunks(clean))
    assert METADATA.isdisjoint(parts)
    assert zlib.decompress(parts[b"IDAT"][8:-4]) == (b"\0" + b"\x20\x40\x60" * 2) * 2
    with pytest.raises(ValueError):
        builder.strip_png_metadata(IMAGE.replace(b"private", b"altered"))


def test_build_requires_previewed_project(studio):
    upload(studio, "prop", "bench.glb", GLB, **{"X-Title": "Bench"})
    preview = studio.api(CANDIDATES)
    first, = preview["props"]
    other = studio.api("/api/projects", {"title": "Destination"}, status=201)["project"]
    studio.api("/api/projects/select", {"id": other["id"]})
    upload(studio, "prop", "bench.glb", GLB, **{"X-Title": "BENCH"})
    second, = studio.api(CANDIDATES)["props"]
    assert first["slug"] == second["slug"] == "bench"
    assert first["title"] != second["title"]
    body = dict(PACK, props=["bench"], project_id=preview["project"]["id"])
    error = studio.api(BUILD, body, status=409)
    assert error["error"] == "Active project changed — reload Pack Builder and confirm your selections."
    del body["project_id"]
    studio.api(BUILD, body, status=400)
    for invalid in (None, " ", 1):
        studio.api(BUILD, dict(body, project_id=invalid), status=400)
    assert not list(studio.workspace.rglob("exports/*.zip"))
    result = studio.api(BUILD, dict(body, project_id=other["id"]))
    _, _, payload = studio.request(result["download_url"].removeprefix(".."))
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        assert json.loads(archive.read("content/assets/bench/bench_meta.json"))["title"] == second["title"]


@pytest.mark.parametrize("version", ["1.0.0", "1+2", "2.1.0-beta.1", " 1+2 "])
def test_version_and_multiline_description(studio, version):
    upload(studio, "prop", "bench.glb", GLB)
    body = dict(PACK, props=["bench"], version=version, description="Wood\r\nMetal\rStone\nGlass")
    result = studio.api(BUILD, body)
    status, _, payload = studio.request(result["download_url"].removeprefix(".."))
    assert status == 200
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        descriptor = json.loads(archive.read("pack.json"))
        assert descriptor["version"] == version.strip()
        assert descriptor["description"] == "Wood\nMetal\nStone\nGlass"


@pytest.mark.parametrize("field,value", [
    ("version", "bad version"), ("version", "..."), ("description", "bad\0text"),
    ("description", "bad\ttext"), ("description", "bad\x7ftext"), ("description", "x\n" * 201),
])
def test_invalid_metadata_http(studio, field, value):
    upload(studio, "prop", "bench.glb", GLB)
    error = studio.api(BUILD, {**PACK, "props": ["bench"], field: value}, status=400)
    assert field.title() in error["error"]


def test_round_trip(studio):
    assert all(not studio.api(CANDIDATES)[key] for key in builder.GROUPS)
    upload(studio, "prop", "bench.glb", GLB)
    upload(studio, "cast", "actor.glb", GLB)
    upload(studio, "portrait", "face.png", png())
    send_maps(studio, {"albedo": png()})
    scene = next(t["scene"] for t in studio.api("/api/manifest")["templates"] if t["id"] == "office")
    scene["name"] = "testroom"
    scene["camera"].update(mode="topdown", ortho_scale=150, topdown_height=1, grid_overlay=True, grid_squares=10)
    saved = studio.api("/api/composer/save", scene)["scene"]
    assert saved["camera"]["ortho_scale"] == 100 and saved["camera"]["topdown_height"] == 4
    rows = studio.api(CANDIDATES)
    assert rows["project"] == {"id": "default", "title": "Default"}
    assert str(studio.workspace) not in json.dumps(rows)
    for group in builder.GROUPS:
        assert len(rows[group]) == 1 and rows[group][0]["size_bytes"] > 0
    assert rows["props"][0]["slug"] == "bench"
    assert rows["cast"][0]["slug"] == "actor"
    (studio.workspace / "imports/portraits/face.png").write_bytes(IMAGE)
    result = studio.api(BUILD, dict(PACK, props=["bench"], cast=["actor"], materials=["wet_slate"],
                                    portraits=[rows["portraits"][0]["id"]], scenes=["testroom"]))
    assert result["counts"] == dict.fromkeys(builder.GROUPS, 1)
    assert result["filename"] == "studio-kit-v1.0.0.zip"
    url = result["download_url"].removeprefix("..")
    status, headers, data = studio.request(url)
    assert status == 200 and len(data) == result["size_bytes"]
    assert headers["Content-Type"] == "application/zip"
    assert headers["Content-Disposition"] == 'attachment; filename="studio-kit-v1.0.0.zip"'
    assert headers["X-Content-Type-Options"] == "nosniff"
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert archive.testzip() is None
        assert archive.read("cast_refs/face.png") == png()
        assert archive.read("content/assets/bench/bench.glb") == GLB
        assert archive.read("content/materials/wet_slate/maps/wet_slate_albedo.png") == png()
        assert json.loads(archive.read("templates/testroom.json"))["scene"] == saved
        assert str(studio.workspace).encode() not in archive.read("pack.json")
    # Import into a clean project so custom-imports cannot mask a broken pack.
    project = studio.api("/api/projects", {"title": "Destination"}, status=201)["project"]
    studio.api("/api/projects/select", {"id": project["id"]})
    studio.api(url, status=404)
    code, body = send(studio, data, {"X-Filename": result["filename"], "Content-Type": "application/octet-stream"},
                      "/api/packs/import-zip")
    assert code == 200, body
    manifest = studio.api("/api/manifest")
    assets = {a["slug"]: a for a in manifest["assets"] if a["pack_id"] == PACK["id"]}
    assert set(assets) == {"bench", "actor"} and assets["actor"]["collection"] == "cast"
    assert any(m["slug"] == "wet_slate" and m["pack_id"] == PACK["id"] for m in manifest["materials"])
    assert any(t["scene"] == saved and t["pack_id"] == PACK["id"] for t in manifest["templates"])


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setattr(builder, "projects", ProjectStore(tmp_path))
    path = tmp_path / "imports/portraits/face.png"
    path.parent.mkdir(parents=True)
    path.write_bytes(IMAGE)
    return path, dict(PACK, portraits=[builder.list_export_candidates()["portraits"][0]["id"]])


@pytest.mark.parametrize("change", [dict(id=v) for v in ("Xx", "x", "../escape", "a"*49)] + [
    dict(title=" "), dict(title="t"*81), dict(version=""), dict(version="v"*25),
    dict(author="a"*61), dict(description="d"*401), dict(title="/private/file"),
    dict(strip_png_metadata=1), dict(props=["../bench"]), dict(scenes=["../scene"]),
    dict(portraits=["face.png"]), dict(materials=["/outside"]), dict(cast=[".."])])
def test_invalid(local, change):
    with pytest.raises(ValueError):
        builder.build_pack_zip({**local[1], **change})


def test_unsafe_files_and_limits(local, monkeypatch):
    path, body = local
    monkeypatch.setattr(builder, "MAX_EXPORT_BYTES", len(IMAGE) - 1)
    with pytest.raises(ValueError, match="oversized"):
        builder.build_pack_zip(body)
    monkeypatch.setattr(builder, "MAX_EXPORT_BYTES", 10000)
    original = path.rename(path.parent.parent / "original")
    for make in (lambda: path.symlink_to(original), lambda: os.mkfifo(path), lambda: path.hardlink_to(original)):
        make()
        assert not builder.list_export_candidates()["portraits"]
        with pytest.raises(ValueError):
            builder.build_pack_zip(body)
        path.unlink()
    original.rename(path)
    target = path.parent.rename(path.parent.with_name("elsewhere"))
    path.parent.symlink_to(target)
    with pytest.raises(ValueError):
        builder.build_pack_zip(body)


def test_private_pruning_and_opt_out(local, tmp_path):
    _, body = local
    tokens = [builder.build_pack_zip(dict(body, strip_png_metadata=False))["download_url"].split("=")[1]
              for _ in range(11)]
    files = list((tmp_path / "exports").iterdir())
    assert len(files) == 10 and all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in files)
    assert builder.resolve_export_zip(tokens[0]) is None
    data, _ = builder.resolve_export_zip(tokens[-1])
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert archive.read("cast_refs/face.png") == IMAGE
    path = next(p for p in files if p.name.startswith(tokens[-1]))
    path.symlink_to(path.rename(tmp_path / "other"))
    assert builder.resolve_export_zip(tokens[-1]) is None


def test_request_guards(studio):
    for token in ("", "../", "a"*31, "b"*32, "f"*65):
        studio.api("/api/packs/download-zip?token=" + token, status=404)
    for headers in ({"Origin": "https://invalid.example"}, {"Host": "invalid.example"}, {"Sec-Fetch-Site": "cross-site"}):
        studio.api(BUILD, PACK, status=403, **headers)
    studio.api(BUILD, PACK, status=415, **{"Content-Type": "text/plain"})
    studio.api(BUILD, PACK, status=400)


def test_camera(monkeypatch):
    square = dict(width_m=8.1, depth_m=8.1)
    assert composer.normalize_camera(dict(mode="topdown"), square)["ortho_scale"] == 12.5
    room = dict(width_m=6, depth_m=9)
    assert composer.normalize_camera({}, room) == {}
    shot = composer.normalize_camera(dict(mode="topdown"), room)
    assert shot == dict(mode="topdown", ortho_scale=13.5, topdown_height=14, hide_ceiling=True)
    shot.update(ortho_scale=-2, topdown_height=90, hide_ceiling=False)
    composer.normalize_camera(shot, room)
    assert shot["hide_ceiling"] is False
    cam = SimpleNamespace(data=SimpleNamespace())
    monkeypatch.setattr(composer, "new_camera", lambda *_: cam)
    ceiling = SimpleNamespace()
    for hide in (False, True):
        shot["hide_ceiling"] = hide
        composer.shot_camera(SimpleNamespace(render=SimpleNamespace(), frame_set=lambda _: None), shot, ceiling)
        assert ceiling.hide_render is hide
    assert cam.data.type == "ORTHO" and cam.data.ortho_scale == 1
    assert cam.location == (0, 0, 80) and cam.rotation_euler == (0, 0, 0)
    for invalid in ("false", None, 1, 0, []):
        with pytest.raises(ValueError):
            composer.normalize_camera(dict(mode="topdown", hide_ceiling=invalid), room)
