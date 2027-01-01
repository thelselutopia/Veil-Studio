"""Shot documents and north-up Foundry framing, independent of Blender."""
import copy
import json

import pytest

from stage.compose_scene import map_frame, validate_scene
from tests.conftest import ROOT


@pytest.fixture
def scene():
    scene = json.loads((ROOT / "templates/empty.json").read_text())["scene"]
    camera = scene["camera"]
    camera.update(mode="topdown", ortho_scale=10.25, center_x=2.5, center_y=-3)
    scene["shots"] = [dict(name="Wide", mood=scene["lighting"]["mood"],
                           cast_mode="clean", camera=copy.deepcopy(camera))]
    return scene


def validate(scene):
    return validate_scene(scene, json.loads((ROOT / "viewer/manifest.json").read_text()))


def test_shot_roundtrip(scene, studio):
    scene["name"] = "wide"
    studio.api("/api/composer/save", {"scene": scene})
    saved = studio.api("/api/composer/load?name=wide")["scene"]
    assert saved["shots"] == validate(scene)["shots"]
    del scene["shots"]
    assert "shots" not in validate(scene)


@pytest.mark.parametrize("patch", [
    {"name": ""}, {"name": "a" * 65}, {"name": "Bad\nname"}, {"name": 9},
    {"cast_mode": "hidden"}, {"mood": "unknown"}, {"camera": {}}, {"camera": None},
    {"path": "unexpected"},
])
def test_invalid_shot(scene, patch):
    scene["shots"][0].update(patch)
    with pytest.raises(ValueError):
        validate(scene)


@pytest.mark.parametrize("shots", [None, {}, "Wide", [None], [{}] * 65])
def test_invalid_shots(scene, shots):
    scene["shots"] = shots
    with pytest.raises(ValueError):
        validate(scene)


@pytest.mark.parametrize("patch", [
    {"center_x": True}, {"center_y": float("nan")}, {"lens_mm": 0},
    {"target": [1, 2]}, {"extra": True}, {"grid_overlay": 1},
])
def test_invalid_shot_camera(scene, patch):
    scene["shots"][0]["camera"].update(patch)
    with pytest.raises(ValueError):
        validate(scene)


def test_map_framing(scene):
    x, y, w, d, *_ = map_frame(validate(scene))
    assert (x, y, w, d) == (0, 0, scene["shell"]["width_m"], scene["shell"]["depth_m"])
    scene["map_export"] = {"frame": "crop", "snap": False}
    x, y, w, d, ppm, width, height = map_frame(validate(scene))
    assert (x, y, w, d) == (2.5, -3, 10.25, 10.25 / 1.5)
    assert width / ppm == pytest.approx(w)
    assert height / ppm == pytest.approx(d)
    scene["map_export"]["snap"] = True
    assert map_frame(validate(scene))[:4] == (2.5, -3, 10.5, 7.5)
    scene["camera"]["mode"] = "perspective"
    with pytest.raises(ValueError):
        validate(scene)
