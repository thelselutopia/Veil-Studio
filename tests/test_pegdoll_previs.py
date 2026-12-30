import json
import shutil
import subprocess

import pytest

from stage.compose_scene import peg_color, validate_scene
from tests.conftest import ROOT


@pytest.fixture
def scene():
    spec = json.loads((ROOT / "templates/empty.json").read_text())["scene"]
    spec["items"] = [dict(id="lead", slug="studio_mannequin", pos=[1, 2, .3], rot_z_deg=35, scale=1.2)]
    return spec


def validate(spec):
    return validate_scene(spec, json.loads((ROOT / "viewer/manifest.json").read_text()))


@pytest.mark.parametrize("mode,legacy,expected", [
    (None, False, "full"), (None, True, "hidden"), ("full", True, "full"),
    ("pegdoll", True, "pegdoll"), ("hidden", False, "hidden"),
])
def test_cast_mode(scene, mode, legacy, expected):
    light = scene["lighting"]
    light["hide_actors"] = legacy
    if mode:
        light["cast_mode"] = mode
    scene["items"][0]["peg_color"] = "#fFAa23"
    saved = validate(scene)["lighting"]
    assert saved["cast_mode"] == expected
    assert saved["hide_actors"] is (expected == "hidden")
    assert saved["previs_flat_light"] is True
    saved["previs_flat_light"] = False
    assert not validate(scene)["lighting"]["previs_flat_light"]


@pytest.mark.parametrize("key,value", [
    ("cast_mode", "ghost"), ("cast_mode", None), ("hide_actors", 1), ("previs_flat_light", "false"),
    ("peg_color", "#fff"), ("peg_color", "#abcdef00"), ("peg_color", "#123456;background:url(x)"),
    ("peg_color", "red"), ("peg_color", None), ("peg_color", 123),
])
def test_invalid_previs(scene, key, value):
    target = scene["items"][0] if key == "peg_color" else scene["lighting"]
    target[key] = value
    with pytest.raises(ValueError):
        validate(scene)


def test_palette():
    assert len({peg_color(i) for i in range(256)}) == 256


def test_blender_peg_build(scene, tmp_path):
    blender = shutil.which("blender")
    if not blender:
        pytest.skip("Blender unavailable")
    scene["lighting"]["cast_mode"] = "pegdoll"
    scene["camera"]["motion"] = "dolly_in"
    scene["items"].append(dict(id="guest", slug="studio_mannequin", pos=[0, 0, 0], scale=1,
                               rot_z_deg=0, pose="sitting_upright", head_yaw_deg=30, head_pitch_deg=10,
                               bone_rotations={"Head": [3, 0, 5]}, peg_color="#0000ff"))
    scene["items"].append(dict(id="prop", slug="chrome_swivel_stool", pos=[-2, 2, .8], scale=1, rot_z_deg=0))
    path = tmp_path / "scene.json"
    path.write_text(json.dumps(scene))
    check = """
import bpy, math
from mathutils import Vector, Euler
scene = bpy.context.scene
lead, guest = scene.objects['lead'], scene.objects['guest']
assert not any(o.type == 'ARMATURE' for o in scene.objects)
assert (lead.location - Vector((1,2,.3))).length < 1e-5
assert abs(math.degrees(lead.rotation_euler.z)-35) < .001
meshes = [o for o in lead.children_recursive if o.type == 'MESH']
assert sorted(o.name.split('.')[0] for o in meshes) == ['Head','Leg','Leg','Neck','Nose','Torso']
zs = [(o.matrix_world @ v.co).z for o in meshes for v in o.data.vertices]
assert abs(min(zs)-.3) < .0001 and abs(max(zs)-min(zs)-1.75*1.2) < .0001
leg = scene.objects['Leg']
assert abs(leg.dimensions.z-1.75*1.2*.48) < .001 and leg.dimensions.z > 6*leg.dimensions.x
assert tuple(scene.objects['Nose'].active_material.diffuse_color) == (1,1,1,1)
assert len([o for o in guest.children_recursive if o.name.startswith('Thigh')]) == 2
assert abs(scene.objects['Thigh'].matrix_world.translation.z-.46-.034*1.75) < .001
gaze = next(o for o in guest.children_recursive if o.name.startswith('Gaze'))
look = Euler(tuple(map(math.radians, (-10,0,30)))).to_quaternion()
delta = Euler(tuple(map(math.radians, (3,0,5)))).to_quaternion()
nose = scene.objects['Nose.001']
direction = nose.matrix_world.to_3x3() @ Vector((0,0,1))
assert (direction.normalized() - (look @ delta @ Vector((0,-1,0)))).length < 1e-5
prop = next(o for o in scene.objects if o.get('item_id') == 'prop')
assert abs(min((prop.matrix_world @ v.co).z for v in prop.data.vertices)-.8) < .0001
assert tuple(scene.objects['Torso.001'].active_material.diffuse_color) == (0,0,1,1)
assert scene.world.node_tree.nodes['Background'].inputs['Strength'].default_value > .8
assert len([o for o in scene.objects if o.type == 'LIGHT' and not o.data.use_shadow]) == 4
assert scene.camera.animation_data and scene.frame_end == 49
"""
    subprocess.run([blender, "-b", "--factory-startup", "--disable-autoexec", "--python-exit-code", "1",
                    "-P", str(ROOT / "stage/compose_scene.py"), "--python-expr", check, "--",
                    "--scene", str(path), "--save-blend", str(tmp_path / "blocking.blend"), "--cpu"],
                   check=True, timeout=120)
