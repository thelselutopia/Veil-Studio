import pytest


@pytest.mark.parametrize(
    "path",
    [
        "/studio_server.py",
        "/veil_studio/server.py",
        "/scripts/colab_lipsync.py",
        "/workspace/scenes/foo.json",
        "/tests/conftest.py",
        "/../etc/passwd",
        "/viewer/..%2Fstudio_server.py",
    ],
)
def test_private_routes(studio, path):
    (studio.workspace / "scenes").mkdir(exist_ok=True)
    (studio.workspace / "scenes/foo.json").write_text("{}")
    assert studio.request(path)[0] in (403, 404)


def test_symlink_escape(pack, launch, workspace):
    (pack / "assets/leak.png").symlink_to(workspace / "uploads/daily.png")
    studio = launch(pack)
    assert studio.request("/packs/sample-pack/assets/skyboxes/test_sky.png")[0] == 200
    assert studio.request("/packs/sample-pack/assets/leak.png")[0] in (403, 404)


@pytest.mark.parametrize(
    "headers,allowed",
    [
        ({"Origin": "https://evil.example"}, (403,)),
        ({"Sec-Fetch-Site": "cross-site"}, (403,)),
        ({"Host": "evil.example"}, (403,)),
        ({"Content-Type": "text/plain"}, (400, 415)),
    ],
)
def test_post_guards(studio, headers, allowed):
    for path in ("/api/packs/rescan", "/api/settings", "/api/settings/secrets",
                 "/api/providers/test", "/api/jobs/execute", "/api/cam-finish", "/api/photo-ruler"):
        assert studio.request(path, {}, **headers)[0] in allowed


def test_review_desk_proxy(studio):
    assert studio.api("/api/packs/rescan", {})["ok"] is True


@pytest.mark.parametrize("path", ["/viewer/", "/api/health"])
def test_response_headers(studio, path):
    status, fields, _ = studio.request(path)
    assert status == 200
    assert fields["X-Content-Type-Options"] == "nosniff"
    assert fields["Referrer-Policy"] == "no-referrer"
    assert fields["X-Frame-Options"] == "SAMEORIGIN"


@pytest.mark.parametrize(
    "route,body",
    [
        ("previs/export", {"width": "abc"}),
        ("previs/export", {"fps": "nan"}),
        ("stage/render", {"samples": "-5"}),
    ],
)
def test_bad_numbers(studio, route, body):
    error = studio.api("/api/" + route, body, status=400)
    assert error["ok"] is False and error["error"]


@pytest.mark.parametrize("value", ["--evil", "bad\x00arg"])
@pytest.mark.parametrize("action", ["generate", "speak"])
def test_cli_arguments(studio, action, value):
    body = {"prompt": value}
    if action == "speak":
        image = next(
            i for i in studio.api("/api/files")["images"] if i["name"] == "daily.png"
        )
        body = {
            "prompt": "Still camera",
            "image_id": image["id"],
            "text": value,
            "voice": "detective",
        }
    error = studio.api("/api/pipeline/" + action, body, status=400)
    assert error["ok"] is False and error["error"]


def test_missing_blender(studio):
    error = studio.api(
        "/api/stage/render", {"preset": "office", "samples": 8}, status=503
    )
    assert error["ok"] is False
    assert "blender" in error["error"].lower()


def test_content_documents(pack, launch):
    assets = pack / "assets"
    (pack / "pack.json").write_text('{"id":"probe"}')
    blocked = ["index.html", "test.html", "test.HTM", "test.xhtml", "test.js",
               "test.mjs", "test.cjs", "test.css", "test.unknown"]
    for name in blocked:
        (assets / name).write_text("<script>void 0</script>")
    opaque = ["active.svg", "sample.pat", "sample.blend", "sample.md", "sample.txt", "sample.sculta"]
    for name in opaque:
        (assets / name).write_text("<svg><script>void 0</script></svg>")
    (assets / "example.json").write_text("{}")
    studio = launch(pack)
    prefix = "/packs/probe/assets/"
    for name in ["", *blocked]:
        assert studio.request(prefix + name)[0] in (403, 404)
    for name in opaque:
        code, headers, data = studio.request(prefix + name)
        assert code == 200 and data == (assets / name).read_bytes()
        assert headers["Content-Type"] == "application/octet-stream"
        assert headers["Content-Disposition"] == "attachment"
        assert headers["Content-Security-Policy"] == "sandbox"
    for name, mime in (("example.json", "application/json"), ("skyboxes/test_sky.png", "image/png"),
                       ("triangles/tiny_triangle/tiny_triangle.glb", "model/gltf-binary")):
        status, headers, _ = studio.request(prefix + name)
        assert status == 200 and headers["Content-Type"] == mime


def test_core_content_documents(tmp_path):
    from veil_studio.security import static_path

    for route in ("assets", "materials", "stage/renders"):
        folder = tmp_path / route
        folder.mkdir(parents=True)
        for name in ("index.html", "test.html", "test.js"):
            (folder / name).write_text("blocked")
            assert static_path(f"/{route}/{name}", tmp_path, None) is None
        assert static_path(f"/{route}/", tmp_path, None) is None


@pytest.fixture
def render_snapshot(pack, workspace, monkeypatch):
    import json
    from stage import compose_scene, swap_stage
    from tests.conftest import ROOT
    from veil_studio.packs import PackRegistry

    monkeypatch.setattr(swap_stage, "RESOLVED_MATERIALS", {})
    monkeypatch.setattr(compose_scene, "RESOLVED_IMAGES", {})
    registry = PackRegistry(ROOT, workspace, [pack])
    scene = json.loads((pack / "templates/test_set.json").read_text())["scene"]
    resolved = registry.build_scene_resolved_paths(scene)
    path = workspace / "snapshot.json"
    path.write_text(json.dumps(dict(scene, _resolved_paths=resolved)))
    return path, resolved


@pytest.mark.parametrize("target", ["maps", "maps/blue_tile_normal.png", "maps/export.json"])
def test_material_rechecked_by_both_consumers(pack, workspace, render_snapshot, target):
    from stage import compose_scene, swap_stage

    snapshot, resolved = render_snapshot
    swap_stage.use_resolved_paths(resolved)
    assert swap_stage.patina_maps("blue_tile")[0]["normal"].is_file()
    path = pack / "materials/blue_tile" / target
    path.symlink_to(path.rename(workspace / path.name))
    with pytest.raises(ValueError):
        swap_stage.patina_maps("blue_tile")
    with pytest.raises(ValueError):
        swap_stage.use_resolved_paths(resolved)
    with pytest.raises(ValueError):
        compose_scene.load_snapshot(snapshot)


def test_optional_metadata_absent_or_dangling(pack, render_snapshot):
    from stage import compose_scene, swap_stage

    snapshot, _ = render_snapshot
    export = pack / "materials/blue_tile/maps/export.json"
    export.unlink()
    compose_scene.load_snapshot(snapshot)
    assert swap_stage.patina_maps("blue_tile")[1] == 1.0
    export.symlink_to("missing")
    with pytest.raises(ValueError):
        swap_stage.patina_maps("blue_tile")


@pytest.mark.parametrize("kind", ["assets", "skybox", "backdrop"])
def test_composer_rechecks_resolved_files(workspace, render_snapshot, kind):
    from pathlib import Path
    from stage import compose_scene

    snapshot, resolved = render_snapshot
    scene, manifest = compose_scene.load_snapshot(snapshot)
    if kind == "assets":
        asset = next(a for a in manifest["assets"] if a["slug"] == "tiny_triangle")
        path = Path(resolved[kind]["tiny_triangle"])
    else:
        path = Path(resolved[kind])
    path.symlink_to(path.rename(workspace / path.name))
    with pytest.raises(ValueError):
        if kind == "assets":
            compose_scene.asset_path(asset)
        else:
            compose_scene.image_path(kind, scene["shell"][kind])
    with pytest.raises(ValueError):
        compose_scene.load_snapshot(snapshot)


@pytest.mark.parametrize("swap", ["existing", "file", "parent", "none"])
def test_stage_presets_are_bound_to_descriptor(pack, workspace, monkeypatch, swap):
    import json
    import sys
    from unittest.mock import Mock
    from stage import swap_stage
    from tests.conftest import ROOT
    from veil_studio.packs import PackRegistry

    descriptor = workspace / "descriptor"
    folder = descriptor / "stage"
    folder.mkdir(parents=True)
    (descriptor / "pack.json").write_text(json.dumps({"id": "test", "content_root": str(pack)}))
    presets = folder / "presets.json"
    presets.write_text('{"presets":{"marker":{"materials":{}}}}')
    if swap == "existing":
        presets.symlink_to(presets.rename(workspace / "outside.json"))
    registry = PackRegistry(ROOT, workspace, [descriptor], allowed_roots=[pack])
    resolved = registry.build_scene_resolved_paths({"preset": "office"})
    snapshot = workspace / "stage.json"
    snapshot.write_text(json.dumps({"preset": "office", "_resolved_paths": resolved}))
    monkeypatch.setattr(sys, "argv", ["blender", "--", "--scene", str(snapshot)])
    monkeypatch.setattr(swap_stage, "PRESETS", swap_stage.PRESETS.copy())
    monkeypatch.setattr(swap_stage, "RESOLVED_MATERIALS", {})
    monkeypatch.setattr(swap_stage, "open_stage", Mock())
    monkeypatch.setattr(swap_stage, "apply_preset", Mock())
    bpy = Mock()
    bpy.data.filepath = str(folder / "soundstage.blend")
    monkeypatch.setattr(swap_stage, "bpy", bpy, raising=False)
    if swap == "existing":
        assert str(presets) not in resolved["presets_files"]
        swap_stage.main()
        assert "marker" not in swap_stage.PRESETS
        with pytest.raises(ValueError):
            swap_stage.use_open_pack()
        return
    assert resolved["roots"][str(presets)] == str(descriptor)
    if swap == "none":
        swap_stage.main()
        assert "marker" in swap_stage.PRESETS
        return
    target = folder if swap == "parent" else presets
    target.symlink_to(target.rename(workspace / "outside"))
    with pytest.raises(ValueError, match="Symlink"):
        swap_stage.main()
    swap_stage.apply_preset.assert_not_called()
    assert "marker" not in swap_stage.PRESETS


def test_composer_passes_checked_sidecar_dimensions(workspace, render_snapshot, monkeypatch):
    from pathlib import Path
    from unittest.mock import MagicMock
    from stage import compose_scene

    snapshot, resolved = render_snapshot
    scene, manifest = compose_scene.load_snapshot(snapshot)
    glb = Path(resolved["assets"]["tiny_triangle"])
    meta = glb.with_name("tiny_triangle_meta.json")
    outside = meta.rename(workspace / "outside.json")
    outside.write_text('{"dimensions_m":[9,9,9]}')
    meta.symlink_to(outside)
    stage = MagicMock()
    monkeypatch.setattr(compose_scene, "stage", stage, raising=False)
    compose_scene.add_props(scene["items"], manifest, scene["lighting"])
    stage.load_asset.assert_called_once_with("tiny_triangle", path=glb, expected=[1, 1, 0])
    with pytest.raises(ValueError, match="Symlink"):
        compose_scene.load_snapshot(snapshot)


def test_stage_auto_build_rejects_dangling_link(workspace, monkeypatch):
    from unittest.mock import Mock
    from stage import swap_stage

    target = workspace / "starter.blend"
    target.symlink_to(workspace / "missing.blend")
    launch = Mock(side_effect=AssertionError("Unexpected Blender process"))
    monkeypatch.setattr(swap_stage.subprocess, "run", launch)
    with pytest.raises(ValueError, match="Symlink"):
        swap_stage.ensure_stage_blend(out=target)
    launch.assert_not_called()


def test_write_only_secret(studio):
    import json

    route = "/api/settings/secrets"
    key, value = "GEMINI_API_KEY", "test-only-key-12345678"
    saved = studio.api(route, {"key": key, "value": value})
    assert set(saved) == {"ok", "key", "status"} and saved["ok"] and saved["key"] == key
    assert set(saved["status"]) == {"configured", "source", "updated_at"}
    assert saved["status"]["configured"] and saved["status"]["source"] == "secrets_file"
    assert value not in json.dumps(saved)
    assert studio.api("/api/settings")["secrets"][key] == saved["status"]
    for path in ("/api/settings", "/api/providers", "/api/capabilities", "/api/jobs"):
        assert value not in json.dumps(studio.api(path))
    for path, payload in (
        (route, {"key": key, "clear": True, "value": value}),
        (route, {"key": "unknown", "value": value}),
        ("/api/providers/test", {"provider": value}),
        ("/api/jobs/execute", {"job_type": value, "mode": "generate"}),
    ):
        assert value not in json.dumps(studio.api(path, payload, status=400))
    cleared = studio.api(route, {"key": key, "clear": True})
    assert not cleared["status"]["configured"] and value not in json.dumps(cleared)
