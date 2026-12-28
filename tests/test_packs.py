import json
from inspect import signature

import pytest

from tests.conftest import ROOT


def one(rows, slug):
    (result,) = [row for row in rows if row["slug"] == slug]
    return result


def check_merged(m):
    assert {p["id"] for p in m["packs"]} == {"core", "sample-pack"}
    assert one(m["collections"], "triangles")["label"] == "Triangles"
    assert len(m["assets"]) == 36 and len(m["materials"]) == 13
    assert any(a["pack_id"] == "core" for a in m["assets"])
    prefix = "../packs/sample-pack/"
    for slug in ("tiny_triangle", "el_steel_bent_column"):
        asset = one(m["assets"], slug)
        assert asset["pack_id"] == "sample-pack" and asset["collection"] == "triangles"
        assert asset["urls"]["glb"] == prefix + f"assets/triangles/{slug}/{slug}.glb"
    tile = one(m["materials"], "blue_tile")
    assert tile["pack_id"] == "sample-pack"
    assert (
        tile["urls"]["maps"]["albedo"]
        == prefix + "materials/blue_tile/maps/blue_tile_albedo.png"
    )
    for kind, slug in [("skyboxes", "test_sky"), ("backdrops", "test_wall")]:
        assert one(m[kind], slug)["url"] == prefix + f"assets/{kind}/{slug}.png"
    (template,) = [t for t in m["templates"] if t["id"] == "test_set"]
    assert template["pack_id"] == "sample-pack"
    assert template["scene"]["items"][0]["slug"] == "tiny_triangle"
    return template["scene"]


def test_registry_snapshot(pack, workspace, monkeypatch):
    from veil_studio import packs

    monkeypatch.setenv("VEIL_PACK_DIRS", str(pack))
    options = {
        "core_root": ROOT,
        "root": ROOT,
        "studio_root": ROOT,
        "pack_dirs": [pack],
    }
    registry = packs.PackRegistry(
        **{
            k: options[k]
            for k in signature(packs.PackRegistry).parameters
            if k in options
        }
    )
    manifest = getattr(registry, "manifest", None) or registry.get_manifest
    scene = check_merged(manifest() if callable(manifest) else manifest)
    if hasattr(registry, "build_scene_resolved_paths"):
        paths = registry.build_scene_resolved_paths(scene)
    else:
        paths = packs.build_scene_resolved_paths(scene=scene, registry=registry)

    def leaves(value):
        if isinstance(value, dict):
            for child in value.values():
                yield from leaves(child)
        else:
            yield value

    values = set(leaves(json.loads(json.dumps(paths))))
    for rel in (
        "assets/triangles/tiny_triangle/tiny_triangle.glb",
        "materials/blue_tile/maps",
        "assets/skyboxes/test_sky.png",
        "assets/backdrops/test_wall.png",
    ):
        assert str(pack / rel) in values


def test_pack_api_and_rescan(launch, pack):
    studio = launch(pack)
    check_merged(studio.api("/api/manifest"))
    assert {p["id"] for p in studio.api("/api/packs")["packs"]} == {
        "core",
        "sample-pack",
    }
    new = pack / "assets/skyboxes/fresh.png"
    new.write_bytes(new.with_name("test_sky.png").read_bytes())
    assert studio.api("/api/packs/rescan", {})["ok"] is True
    assert one(studio.api("/api/manifest")["skyboxes"], "fresh")["url"].endswith(
        "/fresh.png"
    )


@pytest.mark.parametrize(
    "rel",
    [
        "assets/triangles/tiny_triangle/tiny_triangle.glb",
        "materials/blue_tile/maps/blue_tile_albedo.png",
        "assets/skyboxes/test_sky.png",
        "assets/backdrops/test_wall.png",
    ],
)
def test_pack_static(launch, pack, rel):
    studio = launch(pack)
    code, _, raw = studio.request("/packs/sample-pack/" + rel)
    assert code == 200 and raw == (pack / rel).read_bytes()


@pytest.mark.parametrize(
    "rel",
    [
        "pack.json",
        "templates/test_set.json",
        "assets/..%2Fpack.json",
        "assets/../pack.json",
    ],
)
def test_pack_private(launch, pack, rel):
    assert launch(pack).request("/packs/sample-pack/" + rel)[0] in (403, 404)


@pytest.mark.parametrize("entry", ["../external", "link", "loop", "~nonexistentuser12345", "absolute"])
def test_descriptor_boundaries(pack, workspace, entry):
    from veil_studio.packs import PackRegistry

    external = pack.parent / "external"
    external.mkdir()
    (pack / "link").symlink_to(external)
    (pack / "loop").symlink_to("loop")
    if entry == "absolute":
        entry = str(external)
    registry = PackRegistry(ROOT, workspace, [pack])
    descriptor = pack / "pack.json"
    meta = {"id": "probe", "allowed_roots": [str(external)], "cast_refs_dirs": [entry]}
    descriptor.write_text(json.dumps(meta))
    assert "cast_refs_dirs" in str(registry.rescan()["warnings"])
    assert registry.resolve_cast_ref_dirs() == []
    descriptor.write_text(json.dumps(dict(meta, content_root=entry)))
    assert "content_root" in str(registry.rescan()["warnings"])
    assert registry.get_pack_root("probe") is None


def test_symlinked_descriptor(pack, workspace):
    from veil_studio.packs import PackRegistry

    descriptor = pack / "pack.json"
    descriptor.symlink_to(descriptor.rename(workspace / "other.json"))
    report = PackRegistry(ROOT, workspace, [pack]).rescan()
    assert "symlinked pack.json" in str(report["warnings"])
    assert len(report["packs"]) == 1


def test_approved_external_mount(pack, launch, workspace):
    descriptor = workspace / "probe"
    descriptor.mkdir()
    (descriptor / "pack.json").write_text(json.dumps({
        "id": "probe", "content_root": str(pack),
        "cast_refs_dirs": [str(pack / "assets/skyboxes")],
    }))
    server = launch(descriptor, allowed_root=pack)
    assert server.request("/packs/probe/assets/skyboxes/test_sky.png")[0] == 200
    assert any(p["name"] == "test_sky.png" for p in server.api("/api/files")["portraits"])


def test_relative_mount_and_material_links(pack, workspace):
    from veil_studio.packs import PackRegistry

    home = pack.parent / "descriptor"
    home.mkdir()
    pack.rename(home / "content")
    (home / "pack.json").write_text(json.dumps({
        "id": "probe", "content_root": "content", "cast_refs_dirs": ["content/assets/skyboxes"],
    }))
    folder = home / "content/materials/blue_tile"
    (folder / "blue_tile.pat").write_text("sample")
    (folder / "maps/export.json").unlink(missing_ok=True)
    registry = PackRegistry(ROOT, workspace, [home])
    assert registry.resolve_cast_ref_dirs() == [home / "content/assets/skyboxes"]
    urls = one(registry.get_manifest()["materials"], "blue_tile")["urls"]
    assert urls["pat_file"] == "../packs/probe/materials/blue_tile/blue_tile.pat"
    assert "export_json" not in urls and "folder" not in urls


@pytest.mark.parametrize("target", ["maps", "maps/blue_tile_albedo.png", "maps/blue_tile_normal.png",
                                    "maps/blue_tile_roughness.png", "maps/blue_tile_metallic.png",
                                    "maps/export.json"])
def test_unsafe_material_excluded_from_catalog_and_snapshot(pack, workspace, target, monkeypatch):
    from veil_studio.packs import PackRegistry

    registry = PackRegistry(ROOT, workspace, [pack])
    scene = check_merged(registry.get_manifest())
    path = pack / "materials/blue_tile" / target
    path.symlink_to(path.rename(workspace / path.name))
    # Force a cache hit so this checks snapshot validation independently of discovery.
    with monkeypatch.context() as cache:
        cache.setattr(registry, "_refresh", lambda: None)
        with pytest.raises(ValueError):
            registry.build_scene_resolved_paths(scene)
    assert all(m["slug"] != "blue_tile" for m in registry.get_manifest()["materials"])


def test_registry_mount_approval_is_scoped_and_revocable(pack, workspace):
    from veil_studio.packs import PackRegistry

    config = workspace / "packs.json"
    entries = []
    for name in ("approved", "unapproved"):
        home = workspace / name
        home.mkdir()
        (home / "pack.json").write_text(json.dumps({
            "id": name, "content_root": str(pack), "allowed_roots": [str(pack)],
            "cast_refs_dirs": [str(pack / "assets/skyboxes")],
        }))
        entries.append({"path": name})
    entries[0]["allowed_roots"] = [str(pack)]
    config.write_text(json.dumps({"packs": entries}))
    registry = PackRegistry(ROOT, workspace)
    assert registry.get_pack_root("approved") == pack
    assert registry.get_pack_root("unapproved") is None
    assert registry.resolve_cast_ref_dirs() == [pack / "assets/skyboxes"]
    del entries[0]["allowed_roots"]
    config.write_text(json.dumps({"packs": entries}))
    assert registry.get_pack_root("approved") is None
    assert registry.resolve_cast_ref_dirs() == []
    assert registry.resolve_material_dir("blue_tile") is None


def test_delete_wording_and_cast_groups(launch, pack):
    import json

    studio = launch(pack)
    assert studio.api("/api/manifest")["ui"] == {"delete_modal": {}}
    path = pack / "pack.json"
    descriptor = json.loads(path.read_text())
    descriptor["ui"] = {"delete_modal": {
        "title": "  Throw it out?  ", "keep_label": "x" * 33, "confirm_label": "two\nlines", "extra": "no"}}
    descriptor["cast_groups"] = {"pcs": ["tiny_triangle", "missing", 5], "generic": "tiny_triangle"}
    path.write_text(json.dumps(descriptor))
    assert studio.api("/api/packs/rescan", {})["ok"] is True
    manifest = studio.api("/api/manifest")
    assert manifest["ui"] == {"delete_modal": {"title": "Throw it out?"}}
    assert one(manifest["assets"], "tiny_triangle")["cast_group"] == "pcs"
    descriptor["ui"] = descriptor["cast_groups"] = ["wrong"]
    path.write_text(json.dumps(descriptor))
    studio.api("/api/packs/rescan", {})
    assert studio.api("/api/manifest")["ui"] == {"delete_modal": {}}


def test_template_tints(launch, pack):
    import json

    path = pack / "templates/test_set.json"
    template = json.loads(path.read_text())
    item = template["scene"]["items"][0]
    bad_tints = ["url(https://example.invalid/tint.png)", "red", "#fff", "#1f7a80\n", "#1f7a80ff", 7, ["#1f7a80"]]
    bad_strengths = ["0.5", True, False, None, 2.5, -0.2, float("nan"), float("inf"), 10**400]
    good = [{"tint": "#1F7a80", "tint_strength": n} for n in (0, 0.35, 1)] + [{"tint": "#1f7a80"}, {}]
    template["scene"]["items"] = [
        *({**item, "tint": tint, "tint_strength": 0.5} for tint in bad_tints),
        *({**item, "tint": "#1f7a80", "tint_strength": value} for value in bad_strengths),
        {**item, "tint": None}, *({**item, **fields} for fields in good), "not an item",
    ]
    path.write_text(json.dumps(template))
    studio = launch(pack)
    templates = studio.api("/api/manifest")["templates"]
    items = next(t for t in templates if t["id"] == "test_set")["scene"]["items"]
    got = [{k: i[k] for k in ("tint", "tint_strength") if k in i} for i in items[:-1]]
    assert got == [{"tint_strength": 0.5}] * len(bad_tints) + [{"tint": "#1f7a80"}] * len(bad_strengths) + [{}] + good
