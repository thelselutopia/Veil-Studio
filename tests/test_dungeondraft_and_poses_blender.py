import base64
import http.client
import json
import math
import struct
import sys
import threading
import zlib
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from stage import compose_scene as compose
from tests.test_projects_imports import chunk
from veil_studio import dungeondraft as dd
from veil_studio import server


PNG = dd._pixel((70, 80, 90))
FILES = [("res://textures/terrain/Stone.png", PNG), ("textures/walls/Stone.png", PNG),
         ("textures/tilesets/Floor.png", PNG), ("textures/objects/Item.png", PNG),
         ("textures/objects/run.gd", b"script"), ("textures/terrain/t.png.import", b"meta")]


def pack(version=1, files=FILES, narrow=False):
    names = [name.encode() for name, _ in files]
    names = [name + bytes(-len(name) % 4) for name in names]
    fmt = "<II" if narrow else "<QQ"
    header = struct.pack("<4sIIII", b"GDPC", version, 3, 2, 0)
    size = sum(4 + len(n) + struct.calcsize(fmt) + 16 + (4 if version == 2 else 0) for n in names)
    offset = len(header) + 68 + size
    if version == 2:
        header += struct.pack("<IQ", 0, offset + 12)
        offset = 0
    header += bytes(64) + struct.pack("<I", len(names))
    for name, (_, content) in zip(names, files):
        header += struct.pack("<I", len(name)) + name + struct.pack(fmt, offset, len(content)) + bytes(16)
        if version == 2:
            header += bytes(4)
        offset += len(content)
    return header + b"".join(data for _, data in files)


def install(data, folder):
    return dd.import_dungeondraft_pack(data, "Stone.dungeondraft_pack", packs_dir=folder)


@pytest.mark.parametrize("version,narrow", [(1, False), (1, True), (2, False)])
def test_materials(tmp_path, version, narrow):
    result = install(pack(version, narrow=narrow), tmp_path)
    assert result["materials_count"] == 3 and result["decals_count"] == 1 and result["skipped_count"] == 2
    root = result["path"]
    assert json.loads((root / "pack.json").read_text())["id"] == "dd-stone"
    assert next((root / "decals").iterdir()).read_bytes() == PNG
    for folder in (root / "materials").iterdir():
        assert (folder / "maps/albedo.png").read_bytes() == (folder / "preview.png").read_bytes() == PNG
        assert json.loads((folder / "material.json").read_text())["slug"] == folder.name
    with pytest.raises(ValueError):
        install(pack(), tmp_path)


@pytest.mark.parametrize("path", ["res://../x", "/etc/x", "res:///x", "C:/file", "a\\b", "a\0b",
                                  "textures/terrain/../a.png", "textures/objects/./a.png"])
def test_bad_names(tmp_path, path):
    with pytest.raises(ValueError):
        install(pack(2, FILES + [(path, PNG)]), tmp_path)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("data", [b"", b"GDPC", pack(3), pack()[:-1], pack(2)[:-4],
                                  pack(files=[("textures/terrain/x.png", b"exe")]),
                                  pack(files=[("textures/walls/x.exe", PNG)])])
def test_invalid(tmp_path, data):
    with pytest.raises(ValueError):
        install(data, tmp_path)
    assert not list(tmp_path.iterdir())


def test_bounds(tmp_path, monkeypatch):
    data = pack(2)
    first = 100 + 4 + len(FILES[0][0]) + (-len(FILES[0][0]) % 4)
    second = first + 36 + 4 + len(FILES[1][0]) + (-len(FILES[1][0]) % 4)
    for pos, n in [(96, 5001), (20, 1), (first, 2**63), (first+8, dd.MAX_ENTRY+1),
                   (second, 1), (first+32, 1)]:
        bad = bytearray(data)
        struct.pack_into("<Q" if pos in (first, first+8, second) else "<I", bad, pos, n)
        with pytest.raises(ValueError):
            install(bytes(bad), tmp_path)
    for key in ("MAX_DD_PACK_BYTES", "MAX_ENTRY", "MAX_TOTAL"):
        with monkeypatch.context() as patch:
            patch.setattr(dd, key, 1)
            with pytest.raises(ValueError):
                install(data, tmp_path)
    assert not list(tmp_path.iterdir())


JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIx"
    "wcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/2wBDAQkJCQwLDBgNDRgyIRwhMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIy"
    "MjIyMjIyMjIyMjIyMjIyMjIyMjIyMjL/wAARCAACAAMDASIAAhEBAxEB/8QAFQABAQAAAAAAAAAAAAAAAAAAAAb/xA"
    "AUEAEAAAAAAAAAAAAAAAAAAAAA/8QAFAEBAAAAAAAAAAAAAAAAAAAABv/EABQRAQAAAAAAAAAAAAAAAAAAAAD/2gAM"
    "AwEAAhEDEQA/AIoAaD3/2Q=="
)
WEBP = base64.b64decode(
    "UklGRjoAAABXRUJQVlA4IC4AAADQAQCdASoDAAIAAUAmJaACdLoB+AADsAD+82mX/mwIGaH0wf+mkeNI8aR8poAA"
)


@pytest.mark.parametrize("name,data,size", [
    ("a.png", PNG, (1, 1)), ("a.jpg", JPEG, (3, 2)), ("a.webp", WEBP, (3, 2)),
])
def test_image(tmp_path, name, data, size):
    item = dd.save_battlemap_image(data, name, directory=tmp_path)
    assert (item["width"], item["height"]) == size
    assert item["path"].read_bytes() == data


def test_links_and_headers(tmp_path, monkeypatch):
    link = tmp_path / "link"
    link.symlink_to(tmp_path)
    for data, name, folder in [(PNG, "x.jpg", tmp_path), (PNG[:12], "x.png", tmp_path), (PNG, "x.png", link)]:
        with pytest.raises(ValueError):
            dd.save_battlemap_image(data, name, directory=folder)
    with pytest.raises(ValueError):
        install(pack(), link)
    monkeypatch.setattr(dd, "MAX_BATTLEMAP_BYTES", 1)
    with pytest.raises(ValueError):
        dd.save_battlemap_image(PNG, "x.png", directory=tmp_path)


def test_http_pack(studio):
    body = dict(data=base64.b64encode(pack()).decode(), name="a.dungeondraft_pack", title="Tiles")
    result = studio.api("/api/packs/import-dungeondraft", body)
    assert result["pack"]["id"] == "dd-tiles" and result["pack"]["enabled"]
    assert studio.api("/api/home")["active_project"]["enabled_packs"] == ["core", "dd-tiles"]
    assert result["materials_count"] == 3 and result["decals_count"] == 1
    tiles = [m for m in studio.api("/api/manifest")["materials"] if m["pack_id"] == "dd-tiles"]
    assert len(tiles) == 3 and all("albedo" in t["maps"] for t in tiles)
    studio.api("/api/packs/import-dungeondraft", body, status=400)
    conn = http.client.HTTPConnection("127.0.0.1", studio.port, timeout=10)
    try:
        conn.request("POST", "/api/packs/import-dungeondraft", pack(2), {
            "Content-Type": "application/octet-stream", "X-Filename": "b.pck", "X-Pack-Title": "Raw"})
        response = conn.getresponse()
        assert response.status == 200 and json.loads(response.read())["pack"]["id"] == "dd-raw"
    finally:
        conn.close()


def test_home_and_map(studio):
    for i in range(10):
        (studio.workspace / "outputs" / f"{i}.png").write_bytes(PNG)
    home = studio.api("/api/home")
    assert home["active_project"]["id"] == "default" and home["packs"]["enabled"] == 1
    assert len(home["recent_dailies"]) == 8 and home["plugins"]["enabled"] == 0
    body = dict(name="map.png", title="Floor", data=base64.b64encode(PNG).decode())
    bm = studio.api("/api/imports/battlemap", body)["battlemap"]
    assert bm["width"] == bm["height"] == 1 and bm["title"] == "Floor"
    assert studio.request(bm["url"][2:])[2] == PNG
    studio.api("/api/imports/battlemap", dict(body, data="!"), status=400)
    target = studio.api("/api/projects", {"title": "Second"}, status=201)["project"]
    result = studio.api("/api/projects/switch", {"id": target["id"]})
    assert result["active"] == target["id"] and result["enabled_packs"] == ["core"]
    assert studio.api("/api/home")["recent_dailies"] == []


def test_rollback(tmp_path):
    handler = object.__new__(server.StudioHandler)
    packs = Mock(config_dir=tmp_path)
    packs.change.side_effect = ValueError()
    handler.server = SimpleNamespace(packs=packs)
    handler._send_error_json = Mock()
    handler._import_dd(pack(), "x.pck", None)
    assert handler._send_error_json.call_args.args[0] == 400
    assert not list((tmp_path / "packs").iterdir())


def test_plugin_and_pose_routes(tmp_path, monkeypatch):
    from tests.conftest import Studio
    svg = tmp_path / "icon.svg"
    svg.write_text("<svg/>")
    row = {"id": "demo", "enabled": True}
    plugins = Mock()
    plugins.set_enabled.return_value = plugins.reapprove.return_value = row
    plugins.list_plugins.return_value = plugins.enabled_frontends.return_value = [row]
    plugins.resolve_static.return_value = svg.read_bytes(), "image/svg+xml"
    svg.write_text("unapproved replacement")
    plugins.dispatch_route.return_value = 201, {"ok": True}
    poses = Mock()
    poses.list_poses.return_value = []
    poses.save_pose.return_value = {"id": "custom"}
    monkeypatch.setattr(server, "PluginManager", lambda *a, **kw: plugins)
    monkeypatch.setattr(server, "PoseStore", lambda *a: poses)
    monkeypatch.setattr(server, "projects", server.projects.__class__(tmp_path))
    settings = Mock()
    settings.secrets.redact.side_effect = str
    with server.StudioServer(("127.0.0.1", 0), Mock(), Mock(), settings, Mock()) as http:
        thread = threading.Thread(target=http.serve_forever)
        thread.start()
        try:
            client = Studio(http.server_port, tmp_path)
            for suffix in ("", "/enabled"):
                assert client.api("/api/plugins" + suffix)["plugins"] == [row]
            for suffix in ("toggle", "reapprove"):
                assert client.api("/api/plugins/" + suffix, row)["plugin"] == row
            route = "/api/plugins/demo/action"
            client.api(route, {}, status=403, Origin="https://invalid.example")
            client.api(route, {}, status=415, **{"Content-Type": "text/plain"})
            plugins.dispatch_route.assert_not_called()
            client.api(route + "?q=a", status=201)
            plugins.dispatch_route.assert_called_with("GET", "demo", "action", {"q": ["a"]}, {})
            client.api(route, row, status=201)
            plugins.dispatch_route.assert_called_with("POST", "demo", "action", {}, row)
            status, headers, content = client.request("/api/plugins/demo/static/icon.svg")
            assert status == 200 and content == b"<svg/>"
            assert headers["Content-Length"] == "6"
            partial, fields, body = client.request("/api/plugins/demo/static/icon.svg", Range="bytes=1-3")
            assert (partial, fields["Content-Range"], body) == (206, "bytes 1-3/6", b"svg")
            assert headers["Content-Security-Policy"] == "sandbox" and headers["X-Content-Type-Options"] == "nosniff"
            assert client.api("/api/poses")["custom_poses"] == []
            assert client.api("/api/poses/save", {"title": "Turn"})["pose"]["id"] == "custom"
            client.api("/api/poses/delete", {"id": "custom"})
            poses.delete_pose.assert_called_once_with("custom")
        finally:
            http.shutdown()
            thread.join()


def test_pose(monkeypatch):
    item = {"bone_rotations": {"Head": [300, -201, 12], "Unknown": [1, 2, 3], "LeftArm": [0, math.nan, 1]},
            "hand_grips": {"left": "pointing", "right": "holding"}}
    rotations = dict(compose.pose_deltas(item))
    assert rotations["Head"] == (180, -180, 12) and len(rotations) == 31
    assert rotations["LeftHandIndex3"][0] == 2 and rotations["LeftHandRing2"][0] == 88
    assert rotations["RightHandThumb2"][0] == 32
    monkeypatch.setitem(sys.modules, "mathutils", SimpleNamespace(
        Euler=lambda a: SimpleNamespace(to_quaternion=lambda: a),
        Quaternion=lambda axis, angle: (angle, 0, 0)))

    class Base:
        def __matmul__(self, delta):
            return delta

    bones = {k: SimpleNamespace(rotation_quaternion=Base()) for k in ("Head", "mixamorig:LeftHandIndex3", "mixamorigRightHandThumb2")}
    compose.apply_pose_deltas(SimpleNamespace(pose=SimpleNamespace(bones=bones)), item)
    assert [b.rotation_quaternion[0] for b in bones.values()] == list(map(math.radians, (180, 2, 32)))


def test_floor(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    image = root / "map.png"
    image.write_bytes(PNG)
    assert compose.battlemap_path(image, root) == image
    (root / "link").symlink_to(root)
    for path in (root / "link/map.png", root / "../project/map.png", tmp_path / "map.png", root / "other"):
        with pytest.raises(ValueError):
            compose.battlemap_path(path, root)


def test_project_pack_memory(monkeypatch, tmp_path):
    store = server.projects.__class__(tmp_path)
    store.create("Second")
    store.get_enabled_packs = Mock(return_value=["missing", "extra"])
    store.set_enabled_packs = Mock()
    monkeypatch.setattr(server, "projects", store)
    rows = [dict(id="core", enabled=True), dict(id="extra", enabled=False)]

    def change(action, body):
        assert action == "toggle"
        next(p for p in rows if p["id"] == body["id"])["enabled"] = body["enabled"]
        return {"ok": True}

    packs = Mock()
    packs.list_packs.return_value = rows
    packs.change.side_effect = change
    handler = object.__new__(server.StudioHandler)
    handler.server = Mock(packs=packs)
    handler._send_json = Mock()
    handler._handle_projects("switch", {"id": "second"})
    result = handler._send_json.call_args.args[1]
    assert result["packs_switched"] and result["enabled_packs"] == ["extra"]
    store.get_enabled_packs.assert_called_with("second")
    packs.rescan.assert_called_once()
    handler._post("/api/packs/toggle", {"id": "core", "enabled": True})
    store.set_enabled_packs.assert_called_once_with(["core", "extra"])


def test_map_snapshot(monkeypatch, tmp_path):
    folder = tmp_path / "imports/battlemaps"
    folder.mkdir(parents=True)
    path = folder / "floor.png"
    path.write_bytes(PNG)
    monkeypatch.setattr(server, "projects", server.projects.__class__(tmp_path))
    monkeypatch.setattr(server, "IMPORTS_DIR", tmp_path / "imports")
    registry = Mock()
    registry.resolve_id.return_value = None
    registry.packs.list_packs.return_value = []
    scene = {"_resolved_paths": {"roots": {}}, "battlemap": {"file_id": server.file_id_for(path)}}
    for invalid in ("false", "yes", 1, None):
        scene["battlemap"]["show_in_render"] = invalid
        with pytest.raises(ValueError):
            server.resolve_battlemap(scene, registry)
    scene["battlemap"]["show_in_render"] = False
    server.resolve_battlemap(scene, registry)
    assert "battlemap" not in scene["_resolved_paths"]
    del scene["battlemap"]["show_in_render"]
    server.resolve_battlemap(scene, registry)
    assert scene["_resolved_paths"]["battlemap"] == str(path)
    registry.resolve_id.return_value = tmp_path / "projects/other/imports/floor.png"
    with pytest.raises(ValueError):
        server.resolve_battlemap(scene, registry)


def test_truncated_images(studio, tmp_path, monkeypatch):
    for ext, data in (("png", PNG[:8]), ("png", PNG[:24]), ("png", PNG[:-1]),
                      ("jpg", JPEG[:-2]), ("webp", WEBP[:-1])):
        name = "floor." + ext
        body = dict(name=name, data=base64.b64encode(data).decode())
        studio.api("/api/imports/battlemap", body, status=400)
        for kind in ("terrain", "objects"):
            with pytest.raises(ValueError):
                install(pack(files=[(f"textures/{kind}/{name}", data)]), tmp_path / "packs")
    monkeypatch.setattr(dd, "Image", None)
    for ext, data in ((".jpeg", JPEG), (".webp", WEBP)):
        with pytest.raises(ValueError, match="Pillow is required to validate JPEG/WebP images"):
            dd._validate_image(data, ext)


def test_image_pixel_budget_and_decode():
    for w, h in ((16385, 1), (8001, 8000), (0, 2)):
        data = dd.PNG + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + PNG[33:]
        with pytest.raises(ValueError, match="budget"):
            dd._validate_image(data, ".png")
    with pytest.raises(ValueError):
        dd._validate_image(PNG[:33] + chunk(b"IDAT", b"invalid stream") + PNG[-12:], ".png")


@pytest.mark.parametrize("pillow", [True, False], ids=["pillow", "stdlib"])
def test_import_decoders(launch, tmp_path, monkeypatch, pillow):
    # The HTTP fixture runs in its own interpreter, so also mask PIL there.
    env = {}
    if not pillow:
        monkeypatch.setattr(dd, "Image", None)
        (tmp_path / "PIL.py").write_text("raise ImportError('decoder unavailable')\n")
        env["PYTHONPATH"] = str(tmp_path)
    assert (dd.Image is not None) == pillow
    client = launch(extra_env=env)
    corrupt = PNG[:33] + chunk(b"IDAT", b"invalid stream") + PNG[-12:]
    cases = [("png", PNG, True), ("png", corrupt, False),
             ("jpg", JPEG, pillow), ("webp", WEBP, pillow),
             ("jpg", JPEG[:-2], False), ("webp", WEBP[:-1], False)]
    for i, (ext, data, valid) in enumerate(cases):
        name = f"floor{i}.{ext}"
        status = 200 if valid else 400
        if valid:
            dd.save_battlemap_image(data, name, directory=tmp_path)
        else:
            with pytest.raises(ValueError):
                dd.save_battlemap_image(data, name, directory=tmp_path)
        result = client.api("/api/imports/battlemap", dict(name=name, data=base64.b64encode(data).decode()), status=status)
        if not pillow and ext != "png":
            assert "Pillow" in result["error"] and "convert to PNG" in result["error"]
        for kind in ("terrain", "objects"):
            archive = pack(files=[(f"textures/{kind}/{name}", data)])
            folder = tmp_path / f"{kind}{i}"
            if valid:
                install(archive, folder)
            else:
                with pytest.raises(ValueError):
                    install(archive, folder)
                assert not list(folder.iterdir())
            body = dict(name=f"{kind}{i}.dungeondraft_pack", data=base64.b64encode(archive).decode())
            client.api("/api/packs/import-dungeondraft", body, status=status)


def test_png_scanlines(monkeypatch):
    monkeypatch.setattr(dd, "Image", None)

    def picture(header, compressed):
        return (dd.PNG + chunk(b"IHDR", header) + chunk(b"IDAT", compressed[:2]) +
                chunk(b"IDAT", compressed[2:]) + chunk(b"IEND", b""))

    # 3x3, 1-bit Adam7 has six nonempty scanlines, each with a single packed byte.
    header = struct.pack(">IIBBBBB", 3, 3, 1, 0, 0, 0, 1)
    rows = bytes([0, 0, 1, 0, 2, 0, 3, 0, 4, 0, 0, 0])
    stream = zlib.compress(rows)
    assert dd._validate_image(picture(header, stream), ".png") == (3, 3)
    for bad in (stream[:-1], stream + b"tail", stream + stream, zlib.compress(rows[:-1]),
                zlib.compress(rows + b"x"), zlib.compress(rows[:-2] + b"\x05\0")):
        with pytest.raises(ValueError):
            dd._validate_image(picture(header, bad), ".png")
    for index, value in ((8, 3), (9, 5), (10, 1), (11, 1), (12, 2)):
        invalid = bytearray(header)
        invalid[index] = value
        with pytest.raises(ValueError):
            dd._validate_image(picture(bytes(invalid), stream), ".png")
    for offset in (32, 46, -1):
        broken = bytearray(picture(header, stream))
        broken[offset] ^= 1
        with pytest.raises(ValueError):
            dd._validate_image(bytes(broken), ".png")
    # A 16-bit RGBA row crosses the decompressor's output block boundary.
    wide = struct.pack(">IIBBBBB", 16384, 2, 16, 6, 0, 0, 0)
    raw = bytes(2 * (1 + 16384 * 8))
    assert dd._validate_image(picture(wide, zlib.compress(raw)), ".png") == (16384, 2)


def test_pose_bounds_http(studio):
    for angle in (-181, 900):
        studio.api("/api/poses/save", {"title": "Bad", "bone_rotations": {"Head": [0, angle, 0]}}, status=400)
    assert not studio.api("/api/poses")["custom_poses"]


@pytest.mark.parametrize("color,channels,depths", [
    (0, 1, [1, 2, 4, 8, 16]), (2, 3, [8, 16]), (3, 1, [1, 2, 4, 8]),
    (4, 2, [8, 16]), (6, 4, [8, 16]),
])
def test_png_variants(monkeypatch, color, channels, depths):
    monkeypatch.setattr(dd, "Image", None)
    for depth in depths:
        header = struct.pack(">IIBBBBB", 13, 7, depth, color, 0, 0, 0)
        palette = chunk(b"PLTE", bytes(6)) + chunk(b"tRNS", bytes(2)) if color == 3 else b""
        pixels = bytes(7 * (1 + (13 * channels * depth + 7) // 8))
        image = (dd.PNG + chunk(b"IHDR", header) + palette + chunk(b"tEXt", b"Author\0Studio") +
                 chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b""))
        assert dd._validate_image(image, ".png") == (13, 7)


def test_battlemap_transport(studio):
    route = "/api/imports/battlemap"
    for ext, mime, data in [("png", "png", PNG), ("jpg", "jpeg", JPEG), ("webp", "webp", WEBP)]:
        encoded = base64.b64encode(data).decode()
        assert studio.api(route, dict(name="map." + ext, data=f"data:image/{mime};base64,{encoded}"))["ok"]
    for body, reason in [
        ([], "Expected JSON object"), ({}, "Missing base64"), (dict(data="!"), "Invalid base64"),
        (dict(data="data:text/plain;base64,AAAA"), "data URL"),
        (dict(name="../private.png", data="AAAA"), "Invalid filename"),
        (dict(name="map.bmp", data="AAAA"), "Unsupported image format"),
        (dict(name="map.png", data="AAAA"), "Invalid image signature"),
    ]:
        assert reason in studio.api(route, body, status=400)["error"]
    assert "50 MiB" in studio.api(route, {}, status=413, **{"Content-Length": str(70 * 1024**2)})["error"]
    conn = http.client.HTTPConnection("127.0.0.1", studio.port, timeout=10)
    try:
        conn.request("POST", route, b"{private", {"Content-Type": "application/json"})
        response = conn.getresponse()
        assert response.status == 400
        assert json.loads(response.read())["error"] == "Invalid battlemap JSON"
    finally:
        conn.close()
    # A valid PNG well over the normal JSON limit.
    image = PNG[:33] + chunk(b"paDd", bytes(11 * 1024**2)) + PNG[33:]
    assert studio.api(route, dict(name="large.png", data=base64.b64encode(image).decode()))["ok"]
