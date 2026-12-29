import json
import shutil
import subprocess
from pathlib import Path

import pytest

from stage import compose_scene as compose
from tests.test_projects_imports import GLB, glb
from veil_studio.mcp_server import Studio
from veil_studio.packs import PackRegistry
from veil_studio.settings import SecretStore

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def plaza(pack):
    folder = pack / "sets/plaza"
    folder.mkdir(parents=True)
    data = dict(slug="plaza", title="Market Plaza", category="Urban", description="At dusk",
                bounds_m=[40, 20, 12], spawn_pos=[2, 1, 0], default_camera="wide",
                cameras=[dict(id="wide", label="Wide", pos=[0, -10, 2], target=[0, 0, 2], lens_mm=28,
                              private="discard")])
    (folder / "set.json").write_text(json.dumps(data))
    (folder / "preview.glb").write_bytes(GLB)
    return folder


@pytest.fixture
def registry(pack, plaza, tmp_path):
    return PackRegistry(ROOT, tmp_path / "config", [pack])


@pytest.fixture
def scene():
    spec = json.loads((ROOT / "templates/empty.json").read_text())["scene"]
    spec["shell"].update(mode="backlot", backlot_set="plaza")
    spec["camera"]["mode"] = "topdown"
    return spec


def test_catalog_http_and_mcp(pack, plaza, launch, tmp_path):
    (plaza / "set.blend").write_bytes(b"private")
    (plaza / "thumb.png").write_bytes(b"thumb")
    api = launch(pack)
    response = api.api("/api/sets")
    assert response == {"ok": True, "sets": api.api("/api/manifest")["sets"]}
    row, = response["sets"]
    assert str(pack) not in json.dumps(row) and "private" not in json.dumps(row)
    assert row["has_blend"] and row["pack_title"] == "Sample Pack"
    base = "/packs/sample-pack/sets/plaza/"
    for key, name, expected in (("preview_url", "preview.glb", GLB), ("thumb_url", "thumb.png", b"thumb")):
        assert row[key] == ".." + base + name
        assert api.request(base + name)[::2] == (200, expected)
    for name in ("set.blend", "set%2eblend", "set.json", "../plaza/preview.glb", "%2e%2e/preview.glb"):
        assert api.request(base + name)[0] in (403, 404)
    client = Studio(api.url, SecretStore(tmp_path / "config"))
    result, = client.call("search_catalog", {"kind": "set", "query": "market"})["results"]
    assert result == dict(kind="set", **{k: row[k] for k in (
        "slug", "title", "category", "pack_id", "bounds_m", "spawn_pos", "cameras", "has_blend")})
    (plaza / "preview.glb").unlink()
    (plaza / "preview.glb").symlink_to(plaza / "set.blend")
    assert api.request(base + "preview.glb")[0] == 404


@pytest.mark.parametrize("field,value", [
    ("slug", "../plaza"), ("slug", "Plaza"), ("bounds_m", [1, 2, 0]), ("spawn_pos", [1, 2]),
    ("spawn_pos", [0, True, 1]), ("default_camera", "missing"), ("cameras", [{}] * 65),
    ("id", "bad/id"), ("label", "bad\nlabel"), ("label", "x" * 121), ("lens_mm", float("inf")),
    ("target", [float("nan"), 1, 2]), ("target", [0, -10, 2.1]),
    ("title", "Studio /opt/private"), ("category", r"Lot C:\private"),
    ("description", "Source file:///private"), ("label", r"Camera \\server\private"),
])
def test_invalid_metadata(registry, plaza, field, value):
    path = plaza / "set.json"
    data = json.loads(path.read_text())
    (data if field in data else data["cameras"][0])[field] = value
    path.write_text(json.dumps(data))
    assert registry.get_manifest()["sets"] == []


@pytest.mark.parametrize("name", ["set.json", "preview.glb", "set.blend", "thumb.png", "plaza", "sets"])
def test_link_rejected(name, plaza, registry, tmp_path):
    path = {"sets": plaza.parent, "plaza": plaza}.get(name, plaza / name)
    target = tmp_path / "outside"
    if path.exists():
        path.rename(target)
    else:
        target.touch()
    path.symlink_to(target)
    assert registry.get_manifest()["sets"] == []
    with pytest.raises(ValueError):
        registry.resolve_set_render_source("plaza")


@pytest.mark.parametrize("filename", ["set.blend", "preview.glb"])
def test_snapshot(registry, pack, plaza, scene, filename, tmp_path):
    source = plaza / filename
    source.touch()
    row, = registry.get_manifest()["sets"]
    assert row["has_blend"] == (filename == "set.blend") and row["thumb_url"] is None
    assert registry.resolve_set_render_source("plaza") == (source, pack)
    resolved = scene["_resolved_paths"] = registry.build_scene_resolved_paths(scene)
    snapshot = tmp_path / "job.json"
    snapshot.write_text(json.dumps(scene))
    spec, manifest = compose.load_snapshot(snapshot)
    assert manifest["_backlot"] == (source, str(pack))
    assert spec["camera"]["mode"] == "topdown"
    assert spec["shell"]["backlot_use_set_lights"] is True
    other = pack / filename
    other.touch()
    for bad in (other, plaza / ".." / "plaza" / filename, tmp_path / filename):
        resolved["backlot_set"] = str(bad)
        resolved["roots"][str(bad)] = str(pack)
        snapshot.write_text(json.dumps(scene))
        with pytest.raises(ValueError):
            compose.load_snapshot(snapshot)
    source.unlink()
    source.symlink_to(other)
    with pytest.raises(ValueError):
        compose.backlot_path(source, pack, "plaza")


@pytest.mark.parametrize("key,value", [("backlot_set", "../plaza"), ("backlot_set", "missing"),
                                       ("mode", "other"), ("backlot_scale", float("nan")),
                                       ("backlot_rot_deg", float("inf")), ("backlot_use_set_lights", 1),
                                       ("backlot_use_set_lights", "false")])
def test_invalid_shell(scene, registry, key, value):
    scene["shell"][key] = value
    with pytest.raises(ValueError):
        compose.validate_scene(scene, registry.get_manifest())


@pytest.mark.parametrize("raw,expected", [(-1, 0.1), (40, 10.0), (1.5, 1.5)])
def test_scale(scene, registry, raw, expected):
    scene["shell"].update(backlot_scale=raw, backlot_use_set_lights=False)
    assert compose.validate_scene(scene, registry.get_manifest())["shell"]["backlot_scale"] == expected


@pytest.mark.parametrize("filename", ["preview.glb", "set.blend"])
@pytest.mark.parametrize("lights", [True, False])
def test_backlot_loader(monkeypatch, plaza, pack, filename, lights):
    from contextlib import contextmanager
    from types import SimpleNamespace as NS

    class Object:
        def __init__(self, name, kind):
            self.name, self.type, self.parent = name, kind, None
            self.rotation_euler = NS(z=0)

    class Objects(list):
        def new(self, name, data):
            parent = Object(name, "EMPTY")
            self.append(parent)
            return parent

        def remove(self, obj, *, do_unlink):
            assert do_unlink
            super().remove(obj)

    source = plaza / filename
    source.touch()
    studio = Object("Shot", "CAMERA")
    objects = Objects([studio])
    group, child = Object("Root", "EMPTY"), Object("Stone", "MESH")
    child.parent = group
    imported = [group, child, Object("Lamp", "LIGHT"), Object("Camera", "CAMERA")]
    prefs = NS(use_scripts_auto_execute=True)

    @contextmanager
    def load(path, *, link):
        assert filename == "set.blend" and path == str(source)
        assert link is False and prefs.use_scripts_auto_execute is False
        appended = NS()
        names = [obj.name for obj in imported]
        yield NS(objects=names, texts=["unsafe"]), appended
        assert vars(appended) == {"objects": names}
        objects.extend(imported)

    def gltf(*, filepath):
        assert filename == "preview.glb" and filepath == str(source)
        objects.extend(imported)
        return {"FINISHED"}

    scene = NS(objects={}, collection=NS(objects=NS(link=lambda obj: scene.objects.update({obj.name: obj}))))
    bpy = NS(context=NS(scene=scene, preferences=NS(filepaths=prefs)),
             data=NS(objects=objects, texts={}, libraries=NS(load=load), user_map=dict),
             ops=NS(import_scene=NS(gltf=gltf)))
    monkeypatch.setattr(compose, "bpy", bpy, raising=False)
    shell = dict(backlot_set="plaza", backlot_use_set_lights=lights, backlot_scale=2, backlot_rot_deg=90)
    parent = compose.build_backlot(shell, source, pack)
    assert parent.scale == (2, 2, 2) and parent.rotation_euler.z == pytest.approx(1.5707963)
    assert group.parent is parent and child.parent is group
    assert (imported[2] in objects) is lights
    assert imported[3] not in objects and studio in objects and studio.parent is None


def test_blender_text_round_trip(plaza, tmp_path):
    blender = shutil.which("blender")
    if not blender:
        pytest.skip("Requires headless Blender")
    script = tmp_path / "round_trip.py"
    script.write_text("""
import bpy
import sys
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))
from stage import compose_scene as compose

compose.bpy = bpy
source, dest = map(Path, sys.argv[-2:])
cube = bpy.data.objects["Cube"]
text = bpy.data.texts.new("audit.py")
text.use_module = True
text.write("# inert regression fixture")
material = bpy.data.materials.new("Surface")
cube.data.materials.append(material)
for block in (cube, cube.data, material):
    block["script"] = text
bpy.data.libraries.write(str(source), {cube})
bpy.ops.wm.read_factory_settings(use_empty=True)
with bpy.data.libraries.load(str(source)) as (library, _):
    assert library.texts == ["audit.py"]
shell = dict(backlot_set="plaza", backlot_use_set_lights=False, backlot_scale=1, backlot_rot_deg=0)
compose.build_backlot(shell, source, source.parents[2])
cube = bpy.data.objects["Cube"]
assert all("script" not in block for block in (cube, cube.data, cube.data.materials[-1]))
bpy.ops.wm.save_as_mainfile(filepath=str(dest))
bpy.ops.wm.read_factory_settings(use_empty=True)
with bpy.data.libraries.load(str(dest)) as (library, _):
    assert "Cube" in library.objects and not library.texts
""")
    subprocess.run([blender, "-b", "--factory-startup", "--disable-autoexec", "--python-exit-code", "1",
                    "-P", str(script), "--", str(plaza / "set.blend"), str(tmp_path / "saved.blend")],
                   check=True, cwd=ROOT, timeout=90)


@pytest.mark.parametrize("uri", ["https://example.invalid/a.png", "http://example.invalid", "//example.invalid",
                                 "file:///asset.png", "../asset.png", "javascript:void(0)", "data:image/svg+xml,x"])
def test_external_preview(registry, plaza, uri):
    (plaza / "preview.glb").write_bytes(glb(images=[dict(uri=uri)]))
    assert registry.get_manifest()["sets"] == []


def test_external_buffer(registry, plaza):
    (plaza / "preview.glb").write_bytes(glb(buffers=[dict(uri="mesh.bin")]))
    assert registry.get_manifest()["sets"] == []


def test_private_pack_title(pack, plaza, launch):
    path = pack / "pack.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "title": f"From {pack}"}))
    server = launch(pack)
    for endpoint in ("/api/sets", "/api/manifest"):
        response = server.api(endpoint)
        assert response["sets"] and str(pack) not in json.dumps(response)


@pytest.mark.parametrize("angle,expected", [(270, -90), (-270, 90), (-180, 180), (180, 180)])
def test_angle(scene, registry, angle, expected):
    scene["shell"]["backlot_rot_deg"] = angle
    assert compose.validate_scene(scene, registry.get_manifest())["shell"]["backlot_rot_deg"] == expected


def test_sight_line(scene, registry):
    scene["camera"].update(pos=[0, 0, 0], target=[0, 0.1, 0])
    with pytest.raises(ValueError, match="20 cm"):
        compose.validate_scene(scene, registry.get_manifest())
    scene["camera"]["target"][1] = 0.2
    compose.validate_scene(scene, registry.get_manifest())
