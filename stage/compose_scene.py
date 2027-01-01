"""Build an editable scene with the studio's own GLBs, lights and Patina materials.

blender -b --factory-startup --disable-autoexec --python-exit-code 1 -P stage/compose_scene.py -- \
    --scene scene.json --save-blend shot.blend --render shot.png --battlemap map.png

Metres, Z up, floor at zero, open front towards -Y. Validation is shared with
studio_server and deliberately has no Blender dependencies.

A job snapshot may carry exact files for content from external packs:
    "_resolved_paths": {"assets": {slug: glb}, "materials": {slug: maps_dir},
                        "backlot_set": source, "skybox": image or null, "backdrop": image or null,
                        "roots": {absolute_path: approved_pack_root}}
Anything not listed there is looked up in this studio's own folders. Only the server writes this
key. validate_scene rejects it, so a saved or submitted scene can never name files on disk.
"""
import argparse
import json
import math
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if __package__:
    from . import pose_lib, swap_stage as swap
    from .content_paths import checked_path
else:  # Blender runs this as a standalone script
    sys.path.insert(0, str(ROOT / "stage"))
    import pose_lib
    from content_paths import checked_path
    import swap_stage as swap

DIRECTOR = dict(key_angle_deg=240, key_elevation_deg=38, key_color=None,
                key_strength=1.0, fill_softness=0.45, haze=0.0, hide_actors=False)
TINT_STRENGTH = 0.9  # Same default as viewer/tint.js.
ACTOR = dict(pose="standing_idle", head_yaw_deg=0, head_pitch_deg=0)
SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
BACKDROPS_DIR = ROOT / "assets" / "backdrops"
SKYBOXES_DIR = ROOT / "assets" / "skyboxes"
BACKDROP_EXTS = (".png", ".jpg", ".jpeg", ".webp")
SPECIAL_BACKDROPS = ("none", "black_void", "green_screen")
SPECIAL_SKYBOXES = ("mood_auto", "black_void", "green_screen")
SKYBOX_STRENGTHS = {
    "overcast_day": 1.85,
    "sunny_day": 2.0,
    "golden_dusk": 1.15,
    "noir_night": 0.75,
    "arcane_aurora": 0.95,
    "blood_eclipse": 0.90,
}


RESOLVED_IMAGES = {}    # {"skybox" or "backdrop": path} from the snapshot being built


def _image_in_dir(directory, slug):
    if not directory.is_dir():
        return None
    for ext in BACKDROP_EXTS:
        p = directory / f"{slug}{ext}"
        if p.is_file() and not p.is_symlink():
            return p
    return None


def backdrop_path(slug):
    return _image_in_dir(BACKDROPS_DIR, slug)


def skybox_path(slug):
    return _image_in_dir(SKYBOXES_DIR, slug)


def list_backdrops():
    if not BACKDROPS_DIR.is_dir():
        return []
    items = []
    seen = set()
    for p in sorted(BACKDROPS_DIR.iterdir()):
        if not p.is_file() or p.is_symlink() or p.suffix.lower() not in BACKDROP_EXTS:
            continue
        slug = p.stem
        if not SLUG.fullmatch(slug) or slug in SPECIAL_BACKDROPS or slug in seen:
            continue
        seen.add(slug)
        items.append({
            "slug": slug,
            "title": slug.replace("_", " ").replace("-", " ").title(),
            "url": f"../assets/backdrops/{p.name}",
        })
    return items


def list_skyboxes():
    if not SKYBOXES_DIR.is_dir():
        return []
    items = []
    seen = set()
    for p in sorted(SKYBOXES_DIR.iterdir()):
        if not p.is_file() or p.is_symlink() or p.suffix.lower() not in BACKDROP_EXTS:
            continue
        slug = p.stem
        if not SLUG.fullmatch(slug) or slug in SPECIAL_SKYBOXES or slug in seen:
            continue
        seen.add(slug)
        items.append({
            "slug": slug,
            "title": slug.replace("_", " ").replace("-", " ").title(),
            "url": f"../assets/skyboxes/{p.name}",
            "strength": SKYBOX_STRENGTHS.get(slug, 0.9),
        })
    return items


SLOTS = {
    "wall_interior": (0.48, 0.42, 0.33),
    "wall_exterior": (0.16, 0.08, 0.05),
    "floor_main": (0.19, 0.12, 0.08),
    "ceiling_main": (0.55, 0.52, 0.46),
    "trim_wood": (0.11, 0.045, 0.018),
}
# Side key, warm/cool pool, ambient sky in linear RGB
MOODS = {
    "noir_night": ((0.40, 0.61, 1.00), (1.00, 0.52, 0.20), (0.05, 0.07, 0.13)),
    "rain_dusk": ((0.22, 0.68, 1.00), (0.97, 0.33, 0.17), (0.12, 0.16, 0.28)),
    "tungsten_interior": ((1.00, 0.58, 0.27), (1.00, 0.23, 0.09), (0.16, 0.11, 0.09)),
    "sodium_street": ((1.00, 0.38, 0.06), (0.22, 0.56, 1.00), (0.10, 0.07, 0.12)),
    "arcane_cyan": ((0.06, 0.94, 1.00), (0.59, 0.17, 1.00), (0.02, 0.08, 0.12)),
}


def check_slug(value, field="name"):
    if not isinstance(value, str) or not SLUG.fullmatch(value):
        raise ValueError(f"Invalid {field}. Use 1–64 letters, digits, underscores or hyphens.")
    return value


def tinted_rgb(base, tint, strength):
    """Blend a linear RGB color toward a linear tint. Mirrors tintedColor in viewer/tint.js.

    The target keeps the brightness of the original, so rubber stays dark and chrome stays bright.
    """
    shade = max(*base[:3], 0.0) ** 0.6
    return tuple(c + (t * shade - c) * strength for c, t in zip(base[:3], tint))


JOINTS = set("Hips Spine Spine2 Neck Head".split()) | {
    side + joint for side in ("Left", "Right") for joint in ("Arm", "ForeArm", "Hand", "UpLeg", "Leg")
}
HAND_GRIPS = {
    "relaxed": ((18, 22, 15), (12, 10, 8)),
    "fist": ((78, 88, 72), (35, 45, 35)),
    "pointing": ((78, 88, 72), (30, 35, 25)),
    "open": ((-4, -2, 0), (-8, -4, 0)),
    "holding": ((52, 58, 42), (28, 32, 22)),
}


def pose_deltas(item):
    rotations = item.get("bone_rotations")
    if isinstance(rotations, dict):
        for joint, angles in rotations.items():
            if (joint in JOINTS and isinstance(angles, (list, tuple)) and len(angles) == 3
                    and all(type(a) is int or type(a) is float and math.isfinite(a) for a in angles)):
                yield joint, tuple(max(-180, min(180, a)) for a in angles)
    grips = item.get("hand_grips")
    for side in ("left", "right"):
        grip = grips.get(side) if isinstance(grips, dict) else None
        if not isinstance(grip, str) or grip not in HAND_GRIPS:
            continue
        fingers, thumb = HAND_GRIPS[grip]
        for finger in ("Thumb", "Index", "Middle", "Ring", "Pinky"):
            bends = thumb if finger == "Thumb" else fingers
            if grip == "pointing" and finger == "Index":
                bends = (4, 4, 2)
            for i, angle in enumerate(bends, 1):
                yield f"{side.title()}Hand{finger}{i}", (angle, 0, 0)


def _mixamo(bones, name):
    for prefix in ("mixamorig:", "mixamorig", ""):
        bone = bones.get(prefix + name)
        if bone is not None:
            return bone


def _finger_axis(bones, name, bone):
    """Find the knuckle hinge in bone-local space, independent of bone roll."""
    hand = name.split("Hand")[0] + "Hand"
    refs = [_mixamo(bones, hand + part) for part in ("", "Middle1", "Index1", "Pinky1")]
    if all(refs):
        wrist, middle, index, pinky = (b.bone.head_local for b in refs)
        palm = (middle - wrist).cross(index - pinky)
        if hand == "RightHand":
            palm.negate()
        axis = (bone.bone.tail_local - bone.bone.head_local).cross(palm)
        if axis.length_squared > 1e-18:
            return bone.bone.matrix_local.to_quaternion().inverted() @ axis.normalized()
    return (1, 0, 0)


def apply_pose_deltas(armature, item):
    from mathutils import Euler, Quaternion
    bones = armature.pose.bones
    for joint, angles in pose_deltas(item):
        bone = _mixamo(bones, joint)
        if bone is None:
            continue
        bone.rotation_mode = "QUATERNION"
        if joint in JOINTS:
            delta = Euler(tuple(map(math.radians, angles))).to_quaternion()
            bone.rotation_quaternion = bone.rotation_quaternion @ delta
        else:
            # A chosen grip replaces any finger curl from the base pose.
            bone.rotation_quaternion = Quaternion(_finger_axis(bones, joint, bone), math.radians(angles[0]))


def render_battlemap(options):
    if options is None:
        return False
    if not isinstance(options, dict) or not isinstance(options.get("show_in_render", True), bool):
        raise ValueError("Expected a boolean show_in_render")
    return options.get("show_in_render", True)


def battlemap_path(path, root):
    image = checked_path(path, root)
    if image.suffix.lower() not in BACKDROP_EXTS:
        raise ValueError("Expected battlemap image")
    return image


def build_battlemap(options):
    path, root = RESOLVED_IMAGES["battlemap"]
    image = bpy.data.images.load(str(battlemap_path(path, root)))
    location = (options.get("offset_x", 0), options.get("offset_y", 0), 0.005)
    if "FINISHED" not in bpy.ops.mesh.primitive_plane_add(size=1, location=location):
        raise RuntimeError("Cannot create battlemap")
    plane = bpy.context.object
    plane.name = "Battlemap"
    plane.scale = (options.get("width_m", 12), options.get("depth_m", 12), 1)
    mat = bpy.data.materials.new("Battlemap")
    mat.use_nodes = True
    tree = mat.node_tree
    shader = next(n for n in tree.nodes if n.type == "BSDF_PRINCIPLED")
    tex = tree.nodes.new("ShaderNodeTexImage")
    tex.image = image
    tree.links.new(tex.outputs["Color"], shader.inputs["Base Color"])
    alpha = tree.nodes.new("ShaderNodeMath")
    alpha.operation = "MULTIPLY"
    alpha.inputs[1].default_value = options.get("opacity", 1)
    tree.links.new(tex.outputs["Alpha"], alpha.inputs[0])
    tree.links.new(alpha.outputs[0], shader.inputs["Alpha"])
    plane.data.materials.append(mat)


def normalize_camera(camera, shell):
    if not isinstance(camera, dict) or camera.get("mode", "perspective") not in ("perspective", "topdown"):
        raise ValueError("Invalid camera mode")
    for key in ("hide_ceiling", "grid_overlay"):
        if key in camera and type(camera[key]) is not bool:
            raise ValueError(f"camera.{key} must be boolean")
    if "grid_squares" in camera and (type(camera["grid_squares"]) is not int or camera["grid_squares"] < 1):
        raise ValueError("Invalid grid size")
    overhead = camera.get("mode") == "topdown"
    # Match roomSpan in the viewer. The shot is 3:2, rounded out to half metres.
    span = max(shell["width_m"], 1.5 * shell["depth_m"])
    for key, default, low, high in (
        ("ortho_scale", max(2, math.ceil(2 * span) / 2), 1.0, 100.0),
        ("topdown_height", 14.0, 4.0, 80.0),
    ):
        if overhead or key in camera:
            value = camera.get(key, default)
            if type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError(f"Invalid camera.{key}")
            camera[key] = float(min(high, max(low, value)))
    if overhead:
        camera.setdefault("hide_ceiling", True)
    return camera


BACKLOT_FIELDS = ("mode", "backlot_set", "backlot_scale", "backlot_rot_deg", "backlot_use_set_lights")


def normalize_backlot(shell, manifest):
    mode = shell.setdefault("mode", "modular")
    slug = shell.setdefault("backlot_set", None)
    if mode not in ("modular", "backlot"):
        raise ValueError("Invalid shell mode")
    if slug is not None and (not isinstance(slug, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", slug)):
        raise ValueError("Invalid backlot set")
    if mode == "backlot" and (not slug or not any(s["slug"] == slug for s in manifest.get("sets", []))):
        raise ValueError("Unknown backlot set")
    if type(shell.setdefault("backlot_use_set_lights", True)) is not bool:
        raise ValueError("backlot_use_set_lights must be boolean")
    for field, default in (("backlot_scale", 1.0), ("backlot_rot_deg", 0.0)):
        value = shell.setdefault(field, default)
        if type(value) not in (int, float) or not -sys.float_info.max <= value <= sys.float_info.max:
            raise ValueError(f"Invalid {field}")
    angle = math.fmod(shell["backlot_rot_deg"], 360)
    shell["backlot_rot_deg"] = angle + 360 if angle <= -180 else angle - 360 if angle > 180 else angle
    shell["backlot_scale"] = float(min(10, max(0.1, shell["backlot_scale"])))


def validate_scene(spec, manifest):
    """Validate the whole document before saving, queuing or touching Blender."""
    def fields(obj, keys, label):
        if not isinstance(obj, dict) or obj.keys() != set(keys):
            raise ValueError(f"{label} must contain exactly {', '.join(keys)}")

    def number(value, low, high, field):
        if type(value) not in (float, int) or not low <= value <= high:
            raise ValueError(f"{field} must be a number between {low} and {high}")

    def vector(value, field):
        if not isinstance(value, list) or len(value) != 3:
            raise ValueError(f"{field} must be [x, y, z]")
        for n in value:
            number(n, -500, 500, field)

    def color(value):
        if not isinstance(value, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
            raise ValueError("Expected a color in #rrggbb format")

    if isinstance(spec, dict):
        spec.setdefault("lights", [])
    optional = [k for k in ("battlemap", "shots", "map_export") if isinstance(spec, dict) and k in spec]
    fields(spec, ("name", "shell", "lighting", "camera", "items", "lights", *optional), "Scene")
    if spec.get("battlemap") is not None:
        bm = spec["battlemap"]
        allowed = {"file_id", "url", "path", "width_m", "depth_m", "opacity", "show_in_render", "offset_x", "offset_y"}
        if not isinstance(bm, dict) or bm.keys() - allowed:
            raise ValueError("Invalid battlemap")
        render_battlemap(bm)
        if "path" in bm:
            if not isinstance(bm["path"], str) or not Path(bm["path"]).is_absolute() or ".." in Path(bm["path"]).parts:
                raise ValueError("Invalid battlemap path")
        if "file_id" in bm and (not isinstance(bm["file_id"], str) or not re.fullmatch("[0-9a-f]{16}", bm["file_id"])):
            raise ValueError("Invalid battlemap ID")
        if "url" in bm and bm["url"] != "../api/media?id=" + str(bm.get("file_id", "")):
            raise ValueError("Invalid battlemap URL")
        for key in ("width_m", "depth_m"):
            number(bm.get(key, 12), 0.001, 10000, key)
        for key in ("offset_x", "offset_y"):
            number(bm.get(key, 0), -10000, 10000, key)
        number(bm.get("opacity", 1), 0, 1, "opacity")
    check_slug(spec["name"])
    shell = spec["shell"]
    if isinstance(shell, dict):
        shell.setdefault("open_front", True)
        shell.setdefault("outdoor", False)
        shell.setdefault("backdrop", "none")
        shell.setdefault("has_ceiling", not bool(shell["outdoor"]))
        shell.setdefault("extended_floor", bool(shell["outdoor"]))
        shell.setdefault("walls", (
            {"back": False, "left": False, "right": False, "front": False}
            if shell["outdoor"]
            else {"back": True, "left": True, "right": True, "front": not bool(shell["open_front"])}
        ))
        shell.setdefault("skybox", "mood_auto")
        shell.setdefault("backdrop_rot_deg", 0)
        shell.setdefault("backdrop_height_m", 0)
        shell.setdefault("backdrop_scale", 1.0)
    extra_shell = ()
    if isinstance(shell, dict) and any(k in shell for k in BACKLOT_FIELDS):
        normalize_backlot(shell, manifest)
        extra_shell = BACKLOT_FIELDS
    fields(shell, (
        *extra_shell,
        "width_m", "depth_m", "height_m", "open_front", "outdoor", "has_ceiling",
        "extended_floor", "walls", "skybox", "backdrop", "backdrop_rot_deg",
        "backdrop_height_m", "backdrop_scale", "materials",
    ), "Shell")
    for key in ("width_m", "depth_m", "height_m"):
        number(shell[key], 1, 20 if key == "height_m" else 50, key)
    for bkey in ("open_front", "outdoor", "has_ceiling", "extended_floor"):
        if type(shell[bkey]) is not bool:
            raise ValueError(f"{bkey} must be a boolean")
    fields(shell["walls"], ("back", "left", "right", "front"), "Shell walls")
    for wkey, wval in shell["walls"].items():
        if type(wval) is not bool:
            raise ValueError(f"walls.{wkey} must be a boolean")
    skybox = check_slug(shell["skybox"], "skybox")
    manifest_skyboxes = {
        s["slug"] for s in manifest.get("skyboxes", []) if isinstance(s, dict) and "slug" in s
    }
    if skybox not in SPECIAL_SKYBOXES and skybox not in manifest_skyboxes and skybox_path(skybox) is None:
        raise ValueError(f"Unknown skybox '{skybox}'")
    backdrop = check_slug(shell["backdrop"], "backdrop")
    manifest_backdrops = {
        b["slug"] for b in manifest.get("backdrops", []) if isinstance(b, dict) and "slug" in b
    }
    if backdrop not in SPECIAL_BACKDROPS and backdrop not in manifest_backdrops and backdrop_path(backdrop) is None:
        raise ValueError(f"Unknown outdoor backdrop '{backdrop}'")
    number(shell["backdrop_rot_deg"], -180, 180, "backdrop_rot_deg")
    number(shell["backdrop_height_m"], -15, 20, "backdrop_height_m")
    number(shell["backdrop_scale"], 0.4, 3.0, "backdrop_scale")
    fields(shell["materials"], SLOTS, "Shell materials")
    packs = {m["slug"] for m in manifest["materials"]} | {"native"}
    for slot, slug in shell["materials"].items():
        if check_slug(slug, slot) not in packs:
            raise ValueError(f"Unknown Patina material for {slot}")
    light = spec["lighting"]
    if isinstance(light, dict):
        for key, value in DIRECTOR.items():
            light.setdefault(key, value)
        light.setdefault("cast_mode", "hidden" if light["hide_actors"] else "full")
        light.setdefault("previs_flat_light", True)
    fields(light, ("mood", "exposure", "cast_mode", "previs_flat_light", *DIRECTOR), "Lighting")
    if check_slug(light["mood"], "mood") not in MOODS:
        raise ValueError("Unknown lighting mood")
    number(light["exposure"], -5, 5, "exposure")
    number(light["key_angle_deg"], 0, 360, "key_angle_deg")
    number(light["key_elevation_deg"], 5, 89, "key_elevation_deg")
    number(light["key_strength"], 0, 3, "key_strength")
    number(light["fill_softness"], 0, 1, "fill_softness")
    number(light["haze"], 0, 1, "haze")
    if light["key_color"] is not None:
        color(light["key_color"])
    if type(light["hide_actors"]) is not bool:
        raise ValueError("hide_actors must be a boolean")
    if light["cast_mode"] not in ("full", "hidden", "pegdoll"):
        raise ValueError("Invalid cast_mode")
    if type(light["previs_flat_light"]) is not bool:
        raise ValueError("previs_flat_light must be a boolean")
    light["hide_actors"] = light["cast_mode"] == "hidden"

    def validate_camera(camera):
        camera = normalize_camera(camera, shell)
        extra = ("mode", "ortho_scale", "grid_squares", "hide_ceiling", "grid_overlay", "topdown_height", "center_x", "center_y")
        fields(camera, ("pos", "target", "lens_mm", "motion", *(k for k in extra if k in camera)), "Camera")
        for key in ("pos", "target"):
            vector(camera[key], f"camera.{key}")
        if math.dist(camera["pos"], camera["target"]) < 0.2:
            raise ValueError("Camera and target must be at least 20 cm apart")
        if camera["motion"] not in ("static", "dolly_in", "pan_right"):
            raise ValueError("Unknown camera motion")
        number(camera["lens_mm"], 12, 200, "lens_mm")
        for key in ("center_x", "center_y"):
            number(camera.get(key, 0), -500, 500, key)

    validate_camera(spec["camera"])
    shots = spec.get("shots", [])
    if not isinstance(shots, list) or len(shots) > 64:
        raise ValueError("Expected up to 64 shots")
    for shot in shots:
        fields(shot, ("name", "camera", "mood", "cast_mode"), "Shot")
        name = shot["name"]
        if not isinstance(name, str) or not name.strip() or len(name) > 64 or not name.isprintable():
            raise ValueError("Invalid shot name")
        if check_slug(shot["mood"], "mood") not in MOODS or shot["cast_mode"] not in ("full", "pegdoll", "clean"):
            raise ValueError("Invalid shot lighting")
        validate_camera(shot["camera"])
    if "map_export" in spec:
        options = spec["map_export"]
        fields(options, ("frame", "snap"), "Map export")
        if options["frame"] not in ("room", "crop") or type(options["snap"]) is not bool:
            raise ValueError("Invalid map framing")
        if options["frame"] == "crop" and spec["camera"].get("mode") != "topdown":
            raise ValueError("Select Battlemap Cam to match its crop")
    items = spec["items"]
    if not isinstance(items, list) or len(items) > 256:
        raise ValueError("items must be a list of up to 256 props")
    assets = {a["slug"] for a in manifest["assets"]}
    ids = set()
    for item in items:
        if isinstance(item, dict):
            for key, value in ACTOR.items():
                item.setdefault(key, value)
            # A color tint is optional. Scenes without one keep their original shape.
            if item.get("tint", "") is None:
                del item["tint"]
            tint = {key: item[key] for key in ("tint", "tint_strength") if key in item}
            if "tint" in tint:
                color(tint["tint"])
            if "tint_strength" in tint:
                number(tint["tint_strength"], 0, 1, "tint_strength")
        else:
            tint = {}
        custom = [k for k in ("bone_rotations", "hand_grips") if isinstance(item, dict) and k in item]
        if isinstance(item, dict) and "peg_color" in item:
            color(item["peg_color"])
            custom.append("peg_color")
        fields(item, ("id", "slug", "pos", "rot_z_deg", "scale", *ACTOR, *tint, *custom), "Item")
        if check_slug(item["id"], "item id") in ids:
            raise ValueError("Item IDs must be unique")
        ids.add(item["id"])
        if check_slug(item["slug"], "asset slug") not in assets:
            raise ValueError(f"Unknown asset {item['slug']}")
        vector(item["pos"], "item.pos")
        number(item["rot_z_deg"], -36000, 36000, "rot_z_deg")
        number(item["scale"], 0.01, 20, "scale")
        if item["pose"] not in pose_lib.POSES:
            raise ValueError("Unknown cast pose")
        number(item["head_yaw_deg"], -65, 65, "head_yaw_deg")
        number(item["head_pitch_deg"], -30, 30, "head_pitch_deg")
    lights = spec["lights"]
    if not isinstance(lights, list) or len(lights) > 24:
        raise ValueError("lights must be a list of up to 24 lights")
    for lamp in lights:
        fields(lamp, ("id", "kind", "label", "pos", "target", "color", "watts", "radius",
                      "spot_angle_deg"), "Light")
        if check_slug(lamp["id"], "light id") in ids:
            raise ValueError("Light and item IDs must be unique")
        ids.add(lamp["id"])
        if lamp["kind"] not in ("spot", "point", "area"):
            raise ValueError("Unknown light kind")
        label = lamp["label"]
        if not isinstance(label, str) or not label.strip() or len(label) > 64 or not label.isprintable():
            raise ValueError("Use 1–64 printable characters for light label")
        vector(lamp["pos"], "light.pos")
        vector(lamp["target"], "light.target")
        color(lamp["color"])
        number(lamp["watts"], 0, 100000, "watts")
        number(lamp["radius"], 0, 50, "radius")
        number(lamp["spot_angle_deg"], 1, 179, "spot_angle_deg")
    return spec


def backlot_path(source, root, slug):
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", slug):
        raise ValueError("Invalid backlot slug")
    path = checked_path(source, root)
    if path.parent != Path(root) / "sets" / slug or path.name not in ("set.blend", "preview.glb"):
        raise ValueError("Invalid backlot source")
    return path


def build_backlot(shell, source, root):
    set_path = backlot_path(source, root, shell["backlot_set"])
    scene = bpy.context.scene
    before = set(bpy.data.objects)
    if set_path.suffix == ".blend":
        # The server also starts Blender with --disable-autoexec. Never open the
        # project or request its scripts, scenes, workspaces or world.
        bpy.context.preferences.filepaths.use_scripts_auto_execute = False
        existing = set(bpy.data.user_map())
        text_names = set(bpy.data.texts.keys())
        with bpy.data.libraries.load(str(set_path), link=False) as (library, appended):
            appended.objects = list(library.objects)
        # Appending objects also brings in dependencies, including registered
        # scripts held by ID properties. Never forward those in the saved file.
        for txt in list(bpy.data.texts):
            if txt.name in text_names:
                continue
            txt.use_module = False
            for owner in bpy.data.user_map(subset={txt})[txt]:
                for key, value in list(owner.items()):
                    if value == txt:
                        del owner[key]
            bpy.data.texts.remove(txt, do_unlink=True)
        for block in set(bpy.data.user_map()) - existing:
            for owner in (block, getattr(block, "node_tree", None)):
                animation = getattr(owner, "animation_data", None)
                if animation:
                    for curve in list(animation.drivers):
                        animation.drivers.remove(curve)
    elif "FINISHED" not in bpy.ops.import_scene.gltf(filepath=str(set_path)):
        raise ValueError("Backlot import failed")

    objects = set(bpy.data.objects) - before
    excluded = {"CAMERA"}
    if not shell["backlot_use_set_lights"]:
        excluded.add("LIGHT")
    keep = {obj for obj in objects if obj.type not in excluded}
    parent = bpy.data.objects.new("Backlot", None)
    scene.collection.objects.link(parent)
    for obj in keep:
        if obj.name not in scene.objects:
            scene.collection.objects.link(obj)
        if obj.parent not in keep:
            world = obj.matrix_world.copy() if obj.parent else None
            obj.parent = parent
            if world is not None:
                obj.matrix_world = world
    for obj in objects - keep:
        bpy.data.objects.remove(obj, do_unlink=True)
    parent.scale = (shell["backlot_scale"],) * 3
    parent.rotation_euler.z = math.radians(shell["backlot_rot_deg"] % 360)
    return parent


def build_shell(shell):
    coll = stage.new_collection("Room")
    mats = {}
    for slot, slug in shell["materials"].items():
        mat = mats[slot] = bpy.data.materials.new(slot)
        if slug == "native":
            swap.build_native_nodes(mat, slot)
        else:
            swap.build_patina_nodes(mat, slug)

    def box(name, slot, x, y, w, d, bottom, top, outside=None):
        mesh = stage.box_mesh(name, [(w, d, bottom, top, 0.004, mats[slot])])
        mesh.transform(Matrix.Translation((x, y, 0)))
        mesh.update()
        stage.write_world_uv(mesh)
        if outside:
            mesh.materials.append(mats["wall_exterior"])
            for face in mesh.polygons:
                if face.normal.dot(outside) > 0.5:
                    face.material_index = 1
        colors = mesh.color_attributes.new(name=swap.SLOT_TINT, type="FLOAT_COLOR", domain="CORNER")
        for face in mesh.polygons:
            tint = (*SLOTS[mesh.materials[face.material_index].name], 1)
            for i in face.loop_indices:
                colors.data[i].color = tint
        obj = bpy.data.objects.new(name, mesh)
        coll.objects.link(obj)
        return obj

    w, d, h = shell["width_m"], shell["depth_m"], shell["height_m"]
    fw, fd = (max(w, 60), max(d, 60)) if shell["extended_floor"] else (w, d)
    box("Floor", "floor_main", 0, 0, fw, fd, -0.12, 0)
    ceiling = box("Ceiling", "ceiling_main", 0, 0, w, d, h, h + 0.12) if shell["has_ceiling"] else None
    wall_defs = (
        ("West", -1, 0, "left"),
        ("East", 1, 0, "right"),
        ("Back", 0, 1, "back"),
        ("Front", 0, -1, "front"),
    )
    for side, x, y, key in wall_defs:
        if not shell["walls"].get(key):
            continue
        box(side, "wall_interior", x*(w/2 + 0.06), y*(d/2 + 0.06),
            0.12 if x else w + 0.24, d if x else 0.12, 0, h, (x, y, 0))
        for label, base, height in (("Base", 0, 0.14), ("Crown", h - 0.085, 0.085)):
            box(f"{label} {side}", "trim_wood", x*(w/2 - 0.016), y*(d/2 - 0.016),
                0.032 if x else w - 0.064, d if x else 0.032, base, base + height)
    return ceiling


def build_backdrop(shell):
    backdrop = shell["backdrop"]
    if backdrop in ("none", "black_void"):
        return None
    w, d, h = shell["width_m"], shell["depth_m"], shell["height_m"]
    if shell.get("mode") == "backlot":
        # Only the imported set is on stage at this point. World-space bounds
        # include its scale, rotation, off-centre geometry and instanced meshes.
        for instance in bpy.context.evaluated_depsgraph_get().object_instances:
            if instance.object.type not in {"MESH", "CURVE", "SURFACE", "FONT", "META", "VOLUME"}:
                continue
            for corner in instance.object.bound_box:
                x, y, z = instance.matrix_world @ Vector(corner)
                w, d, h = max(w, 2 * abs(x)), max(d, 2 * abs(y)), max(h, z)
    is_green = backdrop == "green_screen"
    segs = 64
    verts = []
    faces = []

    if is_green:
        radius = max(w, d, 22) * 1.5
        height = max(h * 3.5, 28.0)
        z0 = -0.5
        for i in range(segs + 1):
            ang = math.pi - (2.0 * math.pi * i / segs)
            x, y = radius * math.cos(ang), radius * math.sin(ang)
            verts.append((x, y, z0))
            verts.append((x, y, z0 + height))
        for i in range(segs):
            a, b, c, e = 2 * i, 2 * i + 1, 2 * (i + 1) + 1, 2 * (i + 1)
            faces.append((a, e, c, b))
        mesh = bpy.data.meshes.new("BackdropCyclorama")
        mesh.from_pydata(verts, [], faces)
        mesh.update()
        mat = bpy.data.materials.new("BackdropMat")
        tree = swap.node_tree(mat)
        tree.nodes.clear()
        out = tree.nodes.new("ShaderNodeOutputMaterial")
        emit = tree.nodes.new("ShaderNodeEmission")
        emit.inputs["Color"].default_value = (0.0, 0.44, 0.05, 1.0)
        emit.inputs["Strength"].default_value = 1.0
        tree.links.new(emit.outputs["Emission"], out.inputs["Surface"])
        mesh.materials.append(mat)
        ob = bpy.data.objects.new("BackdropCyclorama", mesh)
        ob.visible_shadow = False
        ob.visible_diffuse = False
        ob.visible_glossy = False
        bpy.context.scene.collection.objects.link(ob)
        return ob

    img_path = image_path("backdrop", backdrop)
    if img_path is None:
        raise ValueError(f"Backdrop image missing for '{backdrop}'")
    img = bpy.data.images.load(str(img_path), check_existing=True)
    aspect = (img.size[0] / img.size[1]) if (img.size[0] and img.size[1]) else (1664.0 / 768.0)

    # Undistorted curved cyclorama centered on +Y (rotated by backdrop_rot_deg),
    # with the photo's horizon (v = 0.45) anchored at eye/ground level (z = 0.6 + height_offset)
    # and the top 18% smoothly alpha-feathered into the 360-degree Skybox.
    radius = max(w, d, 26.0) * 1.65
    scale = float(shell["backdrop_scale"])
    arc_rad = math.radians(min(300.0, 140.0 * scale))
    height = (radius * arc_rad) / aspect
    z_horizon = 0.6 + float(shell["backdrop_height_m"])
    z0 = z_horizon - 0.45 * height
    rot_rad = math.radians(float(shell["backdrop_rot_deg"]))

    for i in range(segs + 1):
        u = i / segs
        # u=0 at left (+X/+Y West-facing side from -Y camera), u=1 at right (East)
        ang = (math.pi / 2.0) + (0.5 - u) * arc_rad + rot_rad
        x = radius * math.cos(ang)
        y = radius * math.sin(ang)
        verts.append((x, y, z0))
        verts.append((x, y, z0 + height))
    for i in range(segs):
        a, b, c, e = 2 * i, 2 * i + 1, 2 * (i + 1) + 1, 2 * (i + 1)
        faces.append((a, e, c, b))

    mesh = bpy.data.meshes.new("BackdropCyclorama")
    mesh.from_pydata(verts, [], faces)
    uv_layer = mesh.uv_layers.new(name="UVMap")
    for i, poly in enumerate(mesh.polygons):
        u0 = i / segs
        u1 = (i + 1) / segs
        uvs = [(u0, 0.0), (u1, 0.0), (u1, 1.0), (u0, 1.0)]
        for loop_idx, uv in zip(poly.loop_indices, uvs):
            uv_layer.data[loop_idx].uv = uv
    mesh.update()

    mat = bpy.data.materials.new("BackdropMat")
    tree = swap.node_tree(mat)
    tree.nodes.clear()
    out = tree.nodes.new("ShaderNodeOutputMaterial")
    tex_coord = tree.nodes.new("ShaderNodeTexCoord")
    sep = tree.nodes.new("ShaderNodeSeparateXYZ")
    fade = tree.nodes.new("ShaderNodeMapRange")
    fade.clamp = True
    fade.inputs["From Min"].default_value = 0.80
    fade.inputs["From Max"].default_value = 0.99
    fade.inputs["To Min"].default_value = 0.0
    fade.inputs["To Max"].default_value = 1.0

    tex = tree.nodes.new("ShaderNodeTexImage")
    tex.image = img
    tex.extension = "EXTEND"
    emit = tree.nodes.new("ShaderNodeEmission")
    emit.inputs["Strength"].default_value = 1.12
    transp = tree.nodes.new("ShaderNodeBsdfTransparent")
    mix = tree.nodes.new("ShaderNodeMixShader")

    tree.links.new(tex_coord.outputs["UV"], tex.inputs["Vector"])
    tree.links.new(tex_coord.outputs["UV"], sep.inputs["Vector"])
    tree.links.new(sep.outputs["Y"], fade.inputs["Value"])
    tree.links.new(tex.outputs["Color"], emit.inputs["Color"])
    tree.links.new(fade.outputs["Result"], mix.inputs["Fac"])
    tree.links.new(emit.outputs["Emission"], mix.inputs[1])
    tree.links.new(transp.outputs["BSDF"], mix.inputs[2])
    tree.links.new(mix.outputs["Shader"], out.inputs["Surface"])
    mesh.materials.append(mat)

    ob = bpy.data.objects.new("BackdropCyclorama", mesh)
    ob.visible_shadow = False
    bpy.context.scene.collection.objects.link(ob)
    return ob


def add_actor(coll, path, item):
    # Retain armature, parent transforms, skin modifiers and any attached gear.
    before = set(bpy.data.objects)
    if "FINISHED" not in bpy.ops.import_scene.gltf(filepath=str(path), disable_bone_shape=True):
        raise RuntimeError(f"Could not import {path}")
    objects = set(bpy.data.objects) - before
    armature = next(ob for ob in objects if ob.type == "ARMATURE")
    pose_lib.apply_pose(armature, item["pose"], item["head_yaw_deg"], item["head_pitch_deg"])
    apply_pose_deltas(armature, item)
    root = bpy.data.objects.new(f"{item['id']} · {item['slug']}", None)
    coll.objects.link(root)
    for ob in objects:
        for collection in list(ob.users_collection):
            collection.objects.unlink(ob)
        coll.objects.link(ob)
        if not ob.parent:
            ob.parent = root
    root.rotation_euler.z = math.radians(item["rot_z_deg"])
    root.scale = (item["scale"],) * 3
    bpy.context.view_layer.update()
    deps = bpy.context.evaluated_depsgraph_get()
    meshes = [ob.evaluated_get(deps) for ob in objects if ob.type == "MESH"]
    # The rest AABB doesn't account for bent knees or clothing. Evaluate the
    # deformed vertices after posing, before adding translation to the parent.
    floor = min((ob.matrix_world @ v.co).z for ob in meshes for v in ob.data.vertices)
    root.location = item["pos"]
    root.location.z -= floor
    if item["pose"].startswith("sitting_") and (hip := armature.pose.bones.get("mixamorig:Hips")):
        # A short actor's feet can dangle rather than sinking into a chair.
        joint = armature.matrix_world @ hip.head
        root.location.z = max(root.location.z, item["pos"][2] + 0.46 + 0.09*item["scale"] - joint.z)
    root["pose"] = item["pose"]
    return root


def studio_glb(asset):
    path = checked_path(ROOT / asset["files"]["glb"], ROOT / "assets")
    folder = path.parent.relative_to(ROOT / "assets")
    if path.name != folder.name + ".glb":
        raise ValueError(f"Invalid studio GLB path for {asset['slug']}")
    return path


def load_snapshot(path):
    """Read a scene or job snapshot. Return the validated scene and the manifest that covers it."""
    source = ROOT / "viewer/manifest.json"
    manifest = json.loads(source.read_text(encoding="utf-8")) if source.is_file() else {}
    for key in ("assets", "materials", "skyboxes", "backdrops"):
        manifest.setdefault(key, [])
    document = json.loads(path.read_text(encoding="utf-8"))
    resolved = (document.pop("_resolved_paths", None) if isinstance(document, dict) else None) or {}

    roots = resolved.get("roots", {})
    RESOLVED_IMAGES.clear()
    assets = {a["slug"]: a for a in manifest["assets"]}
    for slug, glb in (resolved.get("assets") or {}).items():
        root = roots.get(glb)
        glb = checked_path(glb, root)
        meta = checked_path(glb.parent / f"{slug}_meta.json", root, optional=True)
        if meta is None:
            meta = checked_path(glb.with_name(glb.stem + "_meta.json"), root, optional=True)
        info = json.loads(meta.read_text(encoding="utf-8-sig")) if meta else {}
        assets[slug] = {"slug": slug, "dimensions_m": info.get("dimensions_m"),
                        "category": str(info.get("category", "")).lower(),
                        "rigged": bool(info.get("rigged")), "resolved_glb": str(glb), "approved_root": root}
    manifest["assets"] = list(assets.values())
    manifest["materials"] += [{"slug": slug} for slug in resolved.get("materials") or {}]
    shell = document.get("shell") if isinstance(document, dict) else None
    if isinstance(shell, dict) and shell.get("mode") == "backlot":
        source = resolved.get("backlot_set")
        slug = shell.get("backlot_set")
        if not isinstance(source, str) or not isinstance(slug, str):
            raise ValueError("Unresolved backlot")
        root = roots.get(source)
        manifest["_backlot"] = (backlot_path(source, root, slug), root)
        manifest["sets"] = [{"slug": slug}]
    for key, group in (("skybox", "skyboxes"), ("backdrop", "backdrops")):
        if resolved.get(key) and isinstance(shell, dict):
            root = roots.get(resolved[key])
            RESOLVED_IMAGES[key] = (checked_path(resolved[key], root), root)
            manifest[group].append({"slug": shell.get(key)})
    options = document.get("battlemap") if isinstance(document, dict) else None
    if render_battlemap(options):
        image = resolved.get("battlemap") or options.get("path")
        if not image:
            raise ValueError("Unresolved battlemap")
        root = roots.get(image)
        RESOLVED_IMAGES["battlemap"] = (battlemap_path(image, root), root)
    swap.use_resolved_paths(resolved)
    return validate_scene(document, manifest), manifest


def asset_path(asset):
    if "resolved_glb" in asset:
        return checked_path(asset["resolved_glb"], asset.get("approved_root"))
    return studio_glb(asset)


def image_path(kind, slug):
    if kind in RESOLVED_IMAGES:
        return checked_path(*RESOLVED_IMAGES[kind])
    path = skybox_path(slug) if kind == "skybox" else backdrop_path(slug)
    return checked_path(path, ROOT / "assets") if path else None


# Keep these normalized dimensions and colors in sync with viewer/composer.js.
PEG_COLORS = ("#ef4058", "#168bff", "#ffac18", "#06c58d", "#a560ff", "#f54db6", "#07cddd", "#98cd24")


def peg_color(index):
    if index < len(PEG_COLORS):
        return PEG_COLORS[index]
    import colorsys
    rgb = colorsys.hsv_to_rgb(index * 0.61803398875 % 1, .84, .96)
    return "#" + "".join(f"{round(c*255):02x}" for c in rgb)


def peg_material(name, color, glow=False):
    mat = bpy.data.materials.new(name)
    mat.diffuse_color = (*linear_rgb(color), 1)
    shader = swap.node_tree(mat).nodes.get("Principled BSDF")
    shader.inputs["Base Color"].default_value = mat.diffuse_color
    shader.inputs["Roughness"].default_value = .9
    shader.inputs["Specular IOR Level"].default_value = 0
    if glow:
        shader.inputs["Emission Color"].default_value = (1, 1, 1, 1)
        shader.inputs["Emission Strength"].default_value = 1
    return mat


def add_peg(coll, item, asset, index):
    from mathutils import Euler

    dims = asset.get("dimensions_m")
    height = dims[2] if isinstance(dims, (list, tuple)) and len(dims) >= 3 else None
    if type(height) not in (int, float) or not math.isfinite(height) or height <= 0:
        height = 1.75
    root = bpy.data.objects.new(item["id"], None)
    coll.objects.link(root)
    root.location = item["pos"]
    root.rotation_euler.z = math.radians(item["rot_z_deg"])
    root.scale = (item["scale"],) * 3
    body = bpy.data.objects.new("Peg", None)
    coll.objects.link(body)
    body.parent = root
    body.scale = (height,) * 3
    coat = peg_material("Wardrobe", item.get("peg_color") or peg_color(index))

    def part(name, pos, size, top=1, parent=body, material=coat):
        if name == "Head":
            bpy.ops.mesh.primitive_uv_sphere_add(radius=1)
        else:
            bpy.ops.mesh.primitive_cone_add(vertices=32, radius1=1, radius2=top, depth=1)
        ob = bpy.context.object
        for old in list(ob.users_collection):
            old.objects.unlink(ob)
        coll.objects.link(ob)
        ob.name, ob.parent, ob.location, ob.scale = name, parent, pos, size
        ob.data.materials.append(material)
        for face in ob.data.polygons:
            face.use_smooth = len(face.vertices) <= 4
        return ob

    seated = item["pose"].startswith("sitting")
    hip = max(.24, .46 / (height * item["scale"])) if seated else .48
    for x in (-.055, .055):
        if seated:
            part("Thigh", (x, -.12, hip+.034), (.036, .036, .24)).rotation_euler.x = math.pi/2
        length = .274 if seated else hip
        part("Leg", (x, -.24 if seated else 0, hip + (.034 if seated else 0) - length/2),
             (.034, .034, length))
    part("Torso", (0, 0, hip+.15), (.092, .065, .30), 1.25)
    part("Neck", (0, 0, hip+.322), (.039, .039, .05))
    gaze = bpy.data.objects.new("Gaze", None)
    coll.objects.link(gaze)
    gaze.parent = body
    gaze.location.z = hip + .43
    x, y, z = dict(pose_deltas(item)).get("Head", (0, 0, 0))
    look = Euler(tuple(map(math.radians, (-item["head_pitch_deg"], 0, item["head_yaw_deg"]))))
    gaze.rotation_mode = "QUATERNION"
    gaze.rotation_quaternion = look.to_quaternion() @ Euler(tuple(map(math.radians, (x, y, z)))).to_quaternion()
    part("Head", (0, 0, 0), (.075, .078, .09), parent=gaze)
    nose = part("Nose", (0, -.114, 0), (.027, .027, .09), 0, gaze, peg_material("White", "#ffffff", True))
    nose.rotation_euler.x = math.pi/2
    return root


def add_props(items, manifest, lighting):
    coll = stage.new_collection("Placed props")
    assets = {a["slug"]: a for a in manifest["assets"]}
    index = 0
    for item in items:
        asset = assets[item["slug"]]
        cast = asset.get("rigged") or asset.get("category") == "cast"
        if cast and lighting["hide_actors"]:
            continue
        peg = cast and lighting.get("cast_mode") == "pegdoll"
        if peg:
            ob = add_peg(coll, item, asset, index)
            index += 1
        elif cast:
            ob = add_actor(coll, asset_path(asset), item)
        else:
            mesh = stage.load_asset(item["slug"], path=asset_path(asset), expected=asset.get("dimensions_m"))
            ob = stage.place(coll, mesh, *item["pos"], yaw=item["rot_z_deg"], scale=item["scale"],
                             name=f"{item['id']} · {item['slug']}")
        if not peg and item.get("tint"):
            tint_object(ob, linear_rgb(item["tint"]), item.get("tint_strength", TINT_STRENGTH))
        ob["item_id"] = item["id"]
        ob["slug"] = item["slug"]


def linear_rgb(hex_color):
    def channel(value):
        c = int(value, 16) / 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    return tuple(channel(hex_color[i:i+2]) for i in (1, 3, 5))


def tint_material(mat, tint, strength):
    """Recolor the Base Color of a material, whether it is a plain value or a texture."""
    tree = swap.node_tree(mat)
    for shader in [n for n in tree.nodes if n.type == "BSDF_PRINCIPLED"]:
        base = shader.inputs["Base Color"]
        if not base.is_linked:
            base.default_value = (*tinted_rgb(base.default_value, tint, strength), 1)
            continue
        # The glTF importer multiplies a texture by the material color. Tint that color when it
        # exists, otherwise multiply the texture by a tinted white, as the live preview does.
        source = base.links[0].from_node
        factor = None
        if source.type == "MIX" and source.data_type == "RGBA" and source.blend_type == "MULTIPLY":
            factor = next((s for s in source.inputs if s.enabled and s.type == "RGBA" and not s.is_linked), None)
        if factor is None:
            mix = tree.nodes.new("ShaderNodeMix")
            mix.data_type, mix.blend_type = "RGBA", "MULTIPLY"
            mix.inputs[0].default_value = 1
            first, factor = [s for s in mix.inputs if s.enabled and s.type == "RGBA"]
            factor.default_value = (1, 1, 1, 1)
            result = next(s for s in mix.outputs if s.enabled and s.type == "RGBA")
            tree.links.new(base.links[0].from_socket, first)
            tree.links.new(result, base)
        factor.default_value = (*tinted_rgb(factor.default_value, tint, strength), 1)


def tint_object(ob, tint, strength):
    """Tint one placed prop or actor. Copies of a prop share a mesh, so override materials per object."""
    copies = {}
    for part in (ob, *ob.children_recursive):
        if part.type != "MESH":
            continue
        for slot in part.material_slots:
            original = slot.material
            if original is None:
                continue
            if original.name not in copies:
                copies[original.name] = original.copy()
                tint_material(copies[original.name], tint, strength)
            slot.link = "OBJECT"
            slot.material = copies[original.name]


def haze_volume(w, d, h, strength):
    mat = bpy.data.materials.new("Haze")
    tree = swap.node_tree(mat)
    tree.nodes.clear()
    volume = tree.nodes.new("ShaderNodeVolumePrincipled")
    volume.inputs["Density"].default_value = strength * 0.035
    volume.inputs["Anisotropy"].default_value = 0.55
    out = tree.nodes.new("ShaderNodeOutputMaterial")
    tree.links.new(volume.outputs["Volume"], out.inputs["Volume"])
    mesh = stage.box_mesh("HazeVolume", [(w, d, 0, h, 0, mat)])
    ob = bpy.data.objects.new("HazeVolume", mesh)
    ob.display_type = "WIRE"
    scene = bpy.context.scene
    scene.collection.objects.link(ob)
    scene.cycles.volume_bounces = 0
    scene.cycles.volume_step_rate = 2.0


def set_skybox_world(shell, sky_rgb, is_open):
    skybox = shell["skybox"]
    if skybox == "black_void" or shell["backdrop"] == "black_void":
        swap.set_world((0.0, 0.0, 0.0), 0.0)
        return
    if skybox == "green_screen":
        world = bpy.context.scene.world or bpy.data.worlds.new("World")
        bpy.context.scene.world = world
        world.use_nodes = True
        tree = world.node_tree
        tree.nodes.clear()
        out = tree.nodes.new("ShaderNodeOutputWorld")
        lp = tree.nodes.new("ShaderNodeLightPath")
        bg_lit = tree.nodes.new("ShaderNodeBackground")
        bg_lit.inputs["Color"].default_value = (*sky_rgb, 1.0)
        bg_lit.inputs["Strength"].default_value = 0.4
        bg_cam = tree.nodes.new("ShaderNodeBackground")
        bg_cam.inputs["Color"].default_value = (0.0, 0.44, 0.05, 1.0)
        bg_cam.inputs["Strength"].default_value = 1.0
        mix = tree.nodes.new("ShaderNodeMixShader")
        tree.links.new(lp.outputs["Is Camera Ray"], mix.inputs["Fac"])
        tree.links.new(bg_lit.outputs["Background"], mix.inputs[1])
        tree.links.new(bg_cam.outputs["Background"], mix.inputs[2])
        tree.links.new(mix.outputs["Shader"], out.inputs["Surface"])
        return
    sb_path = None
    if skybox != "mood_auto":
        sb_path = image_path("skybox", skybox)
    if sb_path is not None:
        world = bpy.context.scene.world or bpy.data.worlds.new("World")
        bpy.context.scene.world = world
        world.use_nodes = True
        tree = world.node_tree
        tree.nodes.clear()
        out = tree.nodes.new("ShaderNodeOutputWorld")
        tc = tree.nodes.new("ShaderNodeTexCoord")
        mp = tree.nodes.new("ShaderNodeMapping")
        mp.inputs["Rotation"].default_value = (0.0, 0.0, math.radians(float(shell["backdrop_rot_deg"])))
        env = tree.nodes.new("ShaderNodeTexEnvironment")
        env.image = bpy.data.images.load(str(image_path("skybox", skybox)), check_existing=True)
        bg = tree.nodes.new("ShaderNodeBackground")
        bg.inputs["Strength"].default_value = SKYBOX_STRENGTHS.get(skybox, 0.9)
        tree.links.new(tc.outputs["Generated"], mp.inputs["Vector"])
        tree.links.new(mp.outputs["Vector"], env.inputs["Vector"])
        tree.links.new(env.outputs["Color"], bg.inputs["Color"])
        tree.links.new(bg.outputs["Background"], out.inputs["Surface"])
        return
    swap.set_world(sky_rgb, 0.35 if is_open else 0.55)


def light_room(shell, lighting, lights):
    w, d, h = shell["width_m"], shell["depth_m"], shell["height_m"]
    is_open = (not shell["has_ceiling"]) or shell["extended_floor"] or shell["outdoor"]
    key, pool, sky = MOODS[lighting["mood"]]
    rig = swap.clear_lights()
    if lighting.get("cast_mode") == "pegdoll" and lighting.get("previs_flat_light", True):
        swap.set_world((1, 1, 1), .85)
        bpy.context.scene.view_settings.exposure = 0
        # Shadowless fill reaches enclosed rooms and multi-level sets.
        for obj in bpy.context.scene.objects:
            if obj.type == "LIGHT":
                obj.hide_render = True
        for x, y, z in ((1, -1, 2), (-1, 1, 1), (-1, -1, 1), (1, 1, 1)):
            data = bpy.data.lights.new("Previs fill", "SUN")
            data.energy, data.use_shadow = 1.25, False
            sun = bpy.data.objects.new("Previs fill", data)
            rig.objects.link(sun)
            sun.rotation_euler = Vector((x, y, z)).to_track_quat("Z", "Y").to_euler()
        return rig
    set_skybox_world(shell, sky, is_open)
    bpy.context.scene.view_settings.exposure = lighting["exposure"]
    factor = (w*d / 64) ** 0.75
    angle = math.radians(lighting["key_angle_deg"])
    elevation = math.radians(lighting["key_elevation_deg"])
    softness = lighting["fill_softness"]
    if lighting["key_color"]:
        key = linear_rgb(lighting["key_color"])
    # Intersect a ray from chest height with the inside of the room so even
    # steep angles stay below the ceiling. Compensate distance falloff.
    aim = Vector((0, 0, min(1.1, h*0.34)))
    ray = Vector((math.cos(angle)*math.cos(elevation), math.sin(angle)*math.cos(elevation),
                  math.sin(elevation)))
    if is_open:
        length = max(w, d, 14.0) * 0.75
    else:
        length = min(0.44*w/max(abs(ray.x), 1e-6), 0.44*d/max(abs(ray.y), 1e-6), (0.92*h-aim.z)/ray.z)
    size = (0.04 + softness*0.92) * min(length, w, d)
    swap.add_light(rig, swap.area("side", aim + length*ray, aim,
                                   36*length**2*lighting["key_strength"], key, (size, size)))
    swap.add_light(rig, swap.spot("pool", (0.15*w, 0.10*d, h*0.96), (0, d*0.14, 0),
                                    340*(h/3.2)**2, pool, 78, 0.75, 0.13))
    swap.add_light(rig, swap.area("front", (w*0.18, -d*0.44, h*0.82), (0, d*0.18, 0.7),
                                    (5 + 310*softness)*factor, (0.82, 0.88, 1), (w*0.55, h*0.6), glossy=False))
    for lamp in lights:
        args = (lamp["label"], lamp["pos"])
        target, watts = lamp["target"], lamp["watts"]
        color, radius = linear_rgb(lamp["color"]), lamp["radius"]
        if lamp["kind"] == "point":
            config = swap.point(*args, watts, color, radius)
        elif lamp["kind"] == "spot":
            config = swap.spot(*args, target, watts, color, lamp["spot_angle_deg"], 0.45, radius)
        else:
            config = swap.area(*args, target, watts, color, (max(0.001, radius*2),)*2)
        swap.add_light(rig, config)
    if lighting["haze"]:
        if is_open:
            haze_volume(max(w, 36), max(d, 36), max(h, 14), lighting["haze"])
        else:
            haze_volume(w, d, h, lighting["haze"])
    return rig


def new_camera(scene, name):
    cam = bpy.data.objects.new(name, bpy.data.cameras.new(name))
    cam.data.clip_start, cam.data.clip_end = 0.01, 2000
    scene.collection.objects.link(cam)
    scene.camera = cam
    return cam


def shot_camera(scene, shot, ceiling=None):
    scene.frame_start, scene.frame_end, scene.render.fps = 1, 49, 24
    cam = new_camera(scene, "Shot")
    if shot.get("mode") == "topdown":
        if ceiling is not None:
            ceiling.hide_render = shot["hide_ceiling"]
        cam.data.type = "ORTHO"
        cam.data.ortho_scale = shot["ortho_scale"]
        # Center offsets are in scene metres, with north along +Y.
        cam.location = (shot.get("center_x", 0), shot.get("center_y", 0), shot["topdown_height"])
        cam.rotation_euler = (0.0, 0.0, 0.0)
        scene.frame_set(1)
        return
    cam.data.lens = shot["lens_mm"]
    start = Vector(shot["pos"])
    direction = Vector(shot["target"]) - start
    cam.location = start
    cam.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
    motion = shot["motion"]
    if motion != "static":
        # Two auto-clamped Bezier keys ease in and out. Rotate around world Z
        # to keep the horizon level through the entire pan.
        prop = "location" if motion == "dolly_in" else "rotation_euler"
        cam.keyframe_insert(data_path=prop, frame=1)
        if motion == "dolly_in":
            cam.location = start + direction * 0.22
        else:
            cam.rotation_euler.z -= math.radians(22)
        cam.keyframe_insert(data_path=prop, frame=49)
    scene.frame_set(1)


def map_frame(spec):
    options = spec.get("map_export", {})
    shell, camera = spec["shell"], spec["camera"]
    w, d = shell["width_m"], shell["depth_m"]
    x = y = 0
    if options.get("frame") == "crop":
        w = camera["ortho_scale"]
        d = w / 1.5
        x, y = camera.get("center_x", 0), camera.get("center_y", 0)
    if options.get("snap"):
        w, d = (math.ceil(n / 1.5) * 1.5 for n in (w, d))
    ppm = 2 * min(math.floor(1024 / max(w, d)), max(64, math.ceil(512 / min(w, d))))
    width, height = math.ceil(w * ppm), math.ceil(d * ppm)
    if options.get("frame") == "crop" and not options["snap"]:
        width = 3 * math.floor(w * ppm / 3)
        height = width * 2 // 3
        ppm = width / w
    return x, y, w, d, ppm, width, height


def render_map(scene, spec, ceiling, rig, path):
    shell = spec["shell"]
    h = shell["height_m"]
    if ceiling:
        ceiling.hide_render = True
    cam = new_camera(scene, "Foundry · north up")
    cam.data.type = "ORTHO"
    x, y, w, d, ppm, width, height = map_frame(spec)
    cam.location = (x, y, 1000)
    scene.render.resolution_x, scene.render.resolution_y = width, height
    cam.data.ortho_scale = max(width, height) / ppm
    swap.add_light(rig, swap.area("map_softbox", (0, 0, h*1.5), (0, 0, 0),
                                    10*w*d, (1, 0.96, 0.88), (w, d), glossy=False))
    png = swap.render_still(path)
    data = dict(width_m=w, depth_m=d, grid_size_m=1.5, pixels_per_meter=ppm,
                resolution_px=[width, height], center_m=[x, y], items=spec["items"], shell=shell)
    sidecar = png.with_name(png.stem + "_foundry.json")
    sidecar.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(f"[composer] {sidecar}")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--scene", required=True, type=Path)
    ap.add_argument("--save-blend", type=Path)
    ap.add_argument("--render", type=Path)
    ap.add_argument("--battlemap", type=Path)
    ap.add_argument("--samples", type=int, default=24)
    ap.add_argument("--cpu", action="store_true")
    args = ap.parse_args(sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else [])
    for path, suffix in ((args.save_blend, ".blend"), (args.render, ".png"), (args.battlemap, ".png")):
        if path and path.suffix.lower() != suffix:
            ap.error(f"{path} must end in {suffix}")
    if args.samples < 1:
        ap.error("samples must be positive")
    spec, manifest = load_snapshot(args.scene)
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.name = spec["name"]
    scene.unit_settings.system = "METRIC"
    if spec["shell"].get("mode") == "backlot":
        build_backlot(spec["shell"], *manifest["_backlot"])
        ceiling = None
    else:
        ceiling = build_shell(spec["shell"])
    build_backdrop(spec["shell"])
    if "battlemap" in RESOLVED_IMAGES:
        build_battlemap(spec["battlemap"])
    add_props(spec["items"], manifest, spec["lighting"])
    rig = light_room(spec["shell"], spec["lighting"], spec["lights"])
    actors = sum(ob.type == "ARMATURE" for ob in scene.objects)
    print(f"[composer] {actors} actors, {len(rig.objects)} lights")
    shot_camera(scene, spec["camera"], ceiling)
    # Allow a high perspective view captured in the editor to see the room.
    if ceiling and spec["camera"].get("mode") != "topdown":
        ceiling.visible_camera = spec["camera"]["pos"][2] < spec["shell"]["height_m"]
    swap.setup_render(args.samples, args.cpu, size=(1200, 800))
    bpy.context.view_layer.update()
    if args.save_blend:
        dest = args.save_blend.expanduser().resolve()
        dest.parent.mkdir(parents=True, exist_ok=True)
        bpy.ops.file.pack_all()
        if "FINISHED" not in bpy.ops.wm.save_as_mainfile(filepath=str(dest)):
            raise RuntimeError(f"Could not save {dest}")
    if args.render:
        swap.render_still(args.render)
    if args.battlemap:
        render_map(scene, spec, ceiling, rig, args.battlemap)


if __name__ == "__main__":
    import bpy
    from mathutils import Matrix, Vector

    import build_soundstage as stage

    main()
