"""Offline catalog checks also run before the v1 package is merged."""

import json

from stage.compose_scene import list_backdrops, list_skyboxes, validate_scene
from tests.conftest import ROOT, SAMPLE


def test_offline_catalog():
    manifest = json.loads((ROOT / "viewer/manifest.json").read_text())
    assert len(manifest["assets"]) >= 30
    assert len(manifest["materials"]) >= 12
    assert len(manifest["stage"]["presets"]) == 7
    for asset in manifest["assets"]:
        assert "blend" not in asset["files"]
        assert (ROOT / asset["files"]["glb"]).is_file()


def test_outdoor_scene():
    manifest = json.loads((ROOT / "viewer/manifest.json").read_text())
    skies, walls = list_skyboxes(), list_backdrops()
    assert len(skies) >= 6 and len(walls) >= 6
    scene = json.loads((SAMPLE / "templates/test_set.json").read_text())["scene"]
    scene["items"] = []
    scene["shell"].update(skybox=skies[0]["slug"], backdrop=walls[0]["slug"])
    scene["shell"]["materials"]["floor_main"] = "rain_wet_asphalt"
    shell = validate_scene(scene, manifest)["shell"]
    assert shell["extended_floor"] and not shell["has_ceiling"]


def test_engine_room_and_sound_catalog(studio):
    report = studio.api("/api/system/engines")
    assert report["ok"] and "hardware" in report
    assert len(report["engines"]) >= 8 and len(report["recommendations"]) >= 8
    assert all(
        r["hf_url"].startswith("https://huggingface.co/")
        for r in report["recommendations"]
    )
    catalog = studio.api("/api/sound/catalog")
    assert catalog["ok"] and "earshot_sfx" in catalog and "acestep" in catalog


def test_tint_validation():
    import pytest

    manifest = json.loads((ROOT / "viewer/manifest.json").read_text())
    template = json.loads((ROOT / "templates/office.json").read_text())

    def check(**tint):
        scene = {**template["scene"], "name": "tint", "camera": {
            "pos": [2, -2, 1], "target": [0, 0, 1], "lens_mm": 28, "motion": "static"}}
        scene["items"] = [{"id": "a", "slug": "nyc_yellow_cab", "pos": [0, 0, 0],
                           "rot_z_deg": 0, "scale": 1, **tint}]
        return validate_scene(scene, manifest)["items"][0]

    assert "tint" not in check() and "tint" not in check(tint=None)
    assert check(tint="#1F7a80", tint_strength=0.5)["tint"] == "#1F7a80"
    assert check(tint="#1f7a80", tint_strength=0)
    for bad in ("red", "#fff", "#1f7a8g", "#1f7a80\n", "#1f7a80ff", 7, ["#1f7a80"], ""):
        with pytest.raises(ValueError):
            check(tint=bad)
    for bad in (-0.1, 1.1, "0.5", True, None, float("nan")):
        with pytest.raises(ValueError):
            check(tint="#1f7a80", tint_strength=bad)
    with pytest.raises(ValueError):
        check(tints="#1f7a80")


def test_tint_keeps_dark_parts_dark():
    from stage.compose_scene import linear_rgb, tinted_rgb

    teal = linear_rgb("#1f7a80")
    assert tinted_rgb((0.2, 0.3, 0.4), teal, 0) == (0.2, 0.3, 0.4)
    assert max(tinted_rgb((0.005, 0.005, 0.005), teal, 1)) < 0.02
    red, green, blue = tinted_rgb((1, 0.41, 0.002), teal, 0.75)
    assert green > 0.2 and blue > 0.15 and red < 0.3


def test_tint_is_per_object():
    """Two copies of a prop share one mesh, so a tint must not reach the other copy."""
    from types import SimpleNamespace as Fake
    from stage import compose_scene

    def material(name):
        base = Fake(is_linked=False, default_value=(1, 1, 1, 1))
        tree = Fake(nodes=[Fake(type="BSDF_PRINCIPLED", inputs={"Base Color": base})])
        return Fake(name=name, node_tree=tree, copy=lambda: material(name + ".001"), base=base)

    shared = material("paint")
    slot = Fake(link="DATA", material=shared)
    prop = Fake(type="MESH", material_slots=[slot], children_recursive=[])
    compose_scene.tint_object(prop, (1, 0, 0), 1)
    assert slot.link == "OBJECT" and slot.material is not shared
    assert slot.material.base.default_value == (1, 0, 0, 1)
    assert shared.base.default_value == (1, 1, 1, 1)
