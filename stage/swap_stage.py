"""Swap the locked Veil Studio soundstage between its seven starter presets.

From the command line:
    blender -b --python-exit-code 1 -P stage/swap_stage.py -- --preset diner --render out.png
    (optional: --samples 48  --cpu  --save  --scene job.json  --presets-file presets.json)

Core's stage is opened for you, and built first if it does not exist yet. You can also open
another pack's .blend yourself. Only runs without --scene discover sibling presets.json and ../materials.

--scene reads a snapshot written by the server (every field is optional):
    {"preset": "diner", "overrides": {"floor_main": "my_tile"},
     "_resolved_paths": {"materials": {"my_tile": "/pack/materials/my_tile/maps"},
                         "roots": {"/pack/materials/my_tile/maps": "/pack", "/pack/stage/presets.json": "/pack"},
                         "presets_files": ["/pack/stage/presets.json"]}}

presets.json holds {"presets": {name: {...}}} with the same fields as PRESETS below. Three more are
optional: "set" borrows another preset's props, "room" (default true) shows the shell and street,
and "solid_rear" swaps the rear windows for a plain wall.

From Python inside Blender:
    import swap_stage; swap_stage.apply_preset("diner")

A swap changes three things without moving the camera or any architectural module:
  1. the Patina PBR maps on wall_interior, wall_exterior, floor_main, ceiling_main, trim_wood
  2. the light rig, world colour and exposure
  3. which Preset_<name> collection and locked set walls are visible
"""
import argparse
import json
import math
import os
import re
import subprocess
import sys
from pathlib import Path

try:
    import bpy
    from mathutils import Vector
except ModuleNotFoundError as exc:
    # The offline manifest builder also reads PRESETS from ordinary Python.
    if exc.name != "bpy" or __name__ == "__main__":
        raise

ROOT = Path(__file__).resolve().parent.parent
if __package__:
    from .content_paths import checked_path, material_files
else:
    sys.path.insert(0, str(ROOT / "stage"))
    from content_paths import checked_path, material_files

MATERIALS = ROOT / "materials"
STAGE_BLEND = ROOT / "stage" / "starter_soundstage.blend"
LEGACY_BLEND = ROOT / "stage" / "uv_soundstage.blend"
MATERIAL_ROOTS = [MATERIALS]    # searched in order
RESOLVED_MATERIALS = {}         # {slug: (maps directory, pack root)} from a job snapshot, always tried first

WORLD_UV = "WorldUV"      # box-projected UV map in metres, written by build_soundstage.py
SLOT_TINT = "SlotTint"    # the asset's own colour, used only when a slot keeps its native look
LIGHT_COLLECTION = "LightRig_Active"
SWAP_SLOTS = ("wall_interior", "wall_exterior", "floor_main", "ceiling_main", "trim_wood")
NATIVE_LOOK = {           # slot: (roughness, metallic) when no Patina material is assigned
    "wall_interior": (0.76, 0.0),
    "wall_exterior": (0.79, 0.0),
    "floor_main": (0.42, 0.0),
    "ceiling_main": (0.36, 0.38),
    "trim_wood": (0.40, 0.0),
}

COOL = (0.58, 0.74, 1.0)
MOON = (0.45, 0.60, 1.0)
SODIUM = (1.0, 0.56, 0.22)
TUNGSTEN = (1.0, 0.62, 0.30)
CANDLE = (1.0, 0.50, 0.18)
CRIMSON = (1.0, 0.05, 0.09)
AMBER = (1.0, 0.45, 0.10)
CYAN = (0.10, 0.80, 1.0)


# ------------------------------------------------------------------ light rigs

def area(name, at, aim, watts, color, size, glossy=True):
    return dict(kind="AREA", name=name, at=at, aim=aim, watts=watts, color=color, size=size, glossy=glossy)


def spot(name, at, aim, watts, color, angle=45.0, blend=0.5, radius=0.08):
    return dict(kind="SPOT", name=name, at=at, aim=aim, watts=watts, color=color, angle=angle,
                blend=blend, radius=radius, glossy=True)


def point(name, at, watts, color, radius=0.05):
    return dict(kind="POINT", name=name, at=at, aim=None, watts=watts, color=color, radius=radius, glossy=True)


def fill(watts, color):
    """Broad, soft light from the open fourth wall, kept out of window reflections."""
    return area("fill", (1.4, -3.7, 2.8), (-0.9, 2.2, 0.8), watts, color, (4.0, 2.2), glossy=False)


EXTERIOR = [
    area("ext_moon", (-9.0, 9.0, 9.0), (-8.0, 5.0, 0.0), 450, MOON, (6.0, 6.0)),
    spot("ext_sodium", (-10.6, 7.0, 6.5), (-8.4, 4.4, 0.0), 1700, SODIUM, 80, 0.7, 0.15),
]

# The El runs down a long backlot at an angle to the fixed 28 mm camera.
# Both the set and its lights use X across the street and Y down the tracks.
EL_YAW = 27.0
EL_BENTS = (5.8, 11.8, 17.8, 23.8)


def el_at(x, y, z=0.0):
    a = math.radians(EL_YAW)
    return (2.8 + x * math.cos(a) - y * math.sin(a),
            -2.9 + x * math.sin(a) + y * math.cos(a), z)


PRESETS = {
    "office": {
        "title": "Detective Office",
        "materials": {
            "wall_interior": "office_aged_plaster",
            "wall_exterior": "brooklyn_noir_brick",
            "floor_main": "restaurant_wainscot_oak",
            "ceiling_main": "office_aged_plaster",
            "trim_wood": None,
        },
        "world": ((0.040, 0.058, 0.095), 0.55),
        "exposure": 0.35,
        "lights": [
            fill(60, (0.70, 0.82, 1.0)),
            spot("key_blinds", (-5.2, 10.2, 5.4), (-0.4, 1.4, 0.3), 9000, COOL, 38, 0.3, 0.10),
            area("overcast_sash", (-1.9, 4.6, 1.8), (-1.9, 0.0, 0.9), 420, COOL, (3.0, 2.0)),
            area("overcast_bay", (-4.7, 2.0, 1.8), (0.0, 1.4, 0.7), 300, COOL, (3.0, 2.0)),
            spot("desk_pool", (0.55, 1.15, 3.05), (0.55, 1.20, 0.8), 130, TUNGSTEN, 62, 0.8, 0.10),
        ],
    },
    "apartment": {
        "title": "Brooklyn Apartment",
        "materials": {
            "wall_interior": "apartment_peeling_paint",
            "wall_exterior": "aged_brownstone",
            "floor_main": "restaurant_wainscot_oak",
            "ceiling_main": "apartment_peeling_paint",
            "trim_wood": None,
        },
        "world": ((0.030, 0.040, 0.075), 0.45),
        "exposure": 0.35,
        "lights": [
            fill(38, (1.0, 0.80, 0.62)),
            # The floor lamp stands at (-1.72, 2.205); its bulb tops out at z = 1.50.
            point("lamp_up", (-1.72, 2.205, 1.55), 70, TUNGSTEN, 0.025),
            spot("lamp_down", (-1.72, 2.075, 1.29), (-1.72, 1.95, 0.0), 110, TUNGSTEN, 125, 0.7, 0.05),
            spot("bedside_warm", (1.25, 1.0, 2.9), (0.25, 2.7, 0.6), 80, TUNGSTEN, 70, 0.9, 0.18),
            area("night_sash", (-1.9, 4.6, 1.8), (-1.9, 0.0, 0.7), 130, MOON, (3.0, 2.0)),
            area("night_bay", (-4.7, 2.0, 1.8), (0.0, 1.0, 0.6), 110, MOON, (3.0, 2.0)),
        ],
    },
    "diner": {
        "title": "Late-Night Diner",
        "materials": {
            "wall_interior": "office_aged_plaster",
            "wall_exterior": "brooklyn_noir_brick",
            "floor_main": "diner_checker_tile",
            "ceiling_main": "office_aged_plaster",
            "trim_wood": "oxidized_cast_iron",
        },
        "world": ((0.030, 0.025, 0.055), 0.45),
        "exposure": 0.30,
        "lights": [
            fill(45, (1.0, 0.72, 0.62)),
            area("neon_crimson", (-4.6, 2.7, 2.0), (0.0, 1.6, 0.6), 460, CRIMSON, (2.0, 1.4)),
            area("neon_amber", (-4.6, 1.0, 1.7), (0.5, 0.8, 0.5), 190, AMBER, (1.4, 1.2)),
            area("counter_glow", (-0.25, 2.35, 3.05), (-0.25, 2.5, 0.9), 120, (1.0, 0.70, 0.40), (2.4, 0.35)),
            spot("booth_pendant", (-3.0, 1.7, 3.05), (-3.05, 1.75, 0.7), 85, TUNGSTEN, 85, 0.8, 0.12),
            area("crimson_rim", (2.9, 3.2, 2.7), (-0.4, 2.0, 0.8), 70, CRIMSON, (0.8, 1.6), glossy=False),
        ],
    },
    "restaurant": {
        "title": "Speakeasy Restaurant",
        "materials": {
            "wall_interior": "restaurant_wainscot_oak",
            "wall_exterior": "aged_brownstone",
            "floor_main": "restaurant_wainscot_oak",
            "ceiling_main": "office_aged_plaster",
            "trim_wood": "oxidized_cast_iron",
        },
        "world": ((0.040, 0.028, 0.026), 0.45),
        "exposure": 0.45,
        "lights": [
            fill(60, (1.0, 0.74, 0.50)),
            # The chandelier hangs from z = 3.20 down to z = 2.32 at the room centre.
            point("chandelier_down", (0.0, 0.0, 2.20), 210, CANDLE, 0.16),
            point("chandelier_ring_a", (0.62, 0.0, 2.72), 45, CANDLE, 0.06),
            point("chandelier_ring_b", (-0.62, 0.0, 2.72), 45, CANDLE, 0.06),
            point("candle_left", (-1.70, 1.00, 1.08), 14, CANDLE, 0.03),
            point("candle_right", (0.95, 0.90, 1.08), 12, CANDLE, 0.03),
            area("bar_backlight", (-0.3, 3.55, 2.5), (-0.3, 2.85, 0.9), 85, AMBER, (2.4, 0.25)),
            spot("bar_front", (-0.4, 1.4, 3.05), (-0.3, 2.6, 0.7), 130, TUNGSTEN, 75, 0.9, 0.15),
            area("night_bay", (-4.7, 2.0, 1.8), (0.0, 1.0, 0.6), 60, MOON, (3.0, 2.0)),
        ],
    },
    "precinct": {
        "title": "NYPD Precinct Bullpen",
        "solid_rear": True,     # the evidence board needs a wall behind it
        "materials": {
            "wall_interior": "precinct_wainscot_green",
            "wall_exterior": "brooklyn_noir_brick",
            "floor_main": "precinct_concrete_grime",
            "ceiling_main": "office_aged_plaster",
            "trim_wood": "oxidized_cast_iron",
        },
        "world": ((0.028, 0.047, 0.085), 0.45),
        "exposure": 0.30,
        "lights": [
            fill(48, COOL),
            area("bullpen_strip", (-0.5, 0.3, 3.08), (-0.5, 0.3, 0.0), 75, (0.66, 0.88, 1.0), (2.2, 0.23)),
            area("case_wall", (-1.0, 2.9, 3.08), (-1.0, 3.8, 1.3), 49, COOL, (1.8, 0.22)),
            area("cell_rim", (-4.6, 1.6, 2.1), (-1.0, 1.4, 0.9), 230, MOON, (2.6, 1.3)),
            spot("dispatch_pool", (0.45, 0.45, 3.06), (0.08, 0.70, 0.78), 270, AMBER, 48, 0.70, 0.12),
            point("meter_bounce", (0.10, 0.78, 1.08), 6, AMBER, 0.15),
        ],
    },
    "alley": {
        "title": "Noir Back Alley",
        "room": False,
        "materials": {
            "wall_interior": "brooklyn_noir_brick",
            "wall_exterior": "brooklyn_noir_brick",
            "floor_main": "alley_cobblestone_wet",
            "ceiling_main": "precinct_concrete_grime",
            "trim_wood": "oxidized_cast_iron",
        },
        "world": ((0.014, 0.038, 0.068), 0.42),
        "exposure": 0.35,
        "lights": [
            fill(57, COOL),
            area("rain_light", (-1.8, 0.4, 6.3), (-0.4, 0.0, 0.0), 295, MOON, (3.2, 2.5)),
            # The crook projects 0.92 m along X. Keep the source below the finial.
            point("sodium_lantern", (-0.25, 2.38, 2.22), 135, SODIUM, 0.10),
            area("fog_rim", (-3.24, 3.53, 1.75), (0.1, 0.0, 0.55), 145, CYAN, (0.54, 1.2)),
        ],
    },
    "el_underpass": {
        "title": "Brooklyn El Underpass",
        "room": False,
        "materials": {
            "wall_interior": "precinct_concrete_grime",
            "wall_exterior": "brooklyn_noir_brick",
            "floor_main": "rain_wet_asphalt",
            "ceiling_main": "elevated_steel_rust",
            "trim_wood": "elevated_steel_rust",
        },
        "world": ((0.028, 0.063, 0.119), 0.35),
        "exposure": 0.15,
        "lights": [
            fill(70, COOL),
            # Put the source just below each cage so the shade cuts off upward spill.
            *[point(f"sodium_{i}", el_at(-2.05, y - 0.885, 2.32), 125, AMBER, 0.13)
              for i, y in enumerate(EL_BENTS)],
            area("rain_backlight", el_at(-4.1, 13.5, 4.0), el_at(-3.1, 5.2, 0.4),
                 820, CYAN, (3.2, 1.1)),
            area("cab_rim", el_at(-6.9, 6.1, 4.8), el_at(-4.3, 7.1, 1.0),
                 390, MOON, (2.0, 4.0)),
            area("header", el_at(1.4, 7.53, 2.85), el_at(1.4, 8.76, 2.64),
                 9, SODIUM, (1.32, 0.18), glossy=False),
            area("stair_spill", el_at(1.4, 10.0, 2.8), el_at(1.4, 7.0, 0.1),
                 103, TUNGSTEN, (1.3, 0.35)),
            *[area(f"marquee_{i}", el_at(x, 7.82, 3.61), el_at(x, 8.07, 3.2),
                   12, SODIUM, (0.23, 0.12)) for i, x in enumerate((0.608, 2.192))],
            point("crook", el_at(-7.93, 12.1, 2.38), 112, SODIUM, 0.12),
            area("station_rim", el_at(3.8, 15.6, 5.8), el_at(0.0, 8.6, 2.7),
                 510, CYAN, (2.0, 2.0)),
        ],
    },
}


# ------------------------------------------------------------- external packs

def checked_preset(name, preset):
    """Validate one preset from JSON and fill in the optional light settings."""
    def number(value, low, high):
        if type(value) not in (int, float) or not low <= value <= high:
            raise ValueError(f"expected a number from {low} to {high}, got {value!r}")
        return value

    def numbers(value, count, low, high):
        if not isinstance(value, (list, tuple)) or len(value) != count:
            raise ValueError(f"expected {count} numbers, got {value!r}")
        return tuple(number(n, low, high) for n in value)

    try:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", name):
            raise ValueError("invalid preset name")
        materials = {slot: preset["materials"].get(slot) or None for slot in SWAP_SLOTS}
        for slug in filter(None, materials.values()):
            if not isinstance(slug, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", slug):
                raise ValueError(f"invalid material {slug!r}")
        color, strength = preset.get("world", ((0.03, 0.04, 0.08), 0.45))
        lights = []
        for lamp in preset.get("lights", []):
            if lamp["kind"] not in ("AREA", "SPOT", "POINT"):
                raise ValueError(f"unknown light kind {lamp['kind']!r}")
            aim = lamp.get("aim")
            if aim is None and lamp["kind"] != "POINT":
                raise ValueError(f"light {lamp['name']!r} needs an aim")
            lights.append(dict(
                kind=lamp["kind"], name=str(lamp["name"])[:48], at=numbers(lamp["at"], 3, -500, 500),
                aim=None if aim is None else numbers(aim, 3, -500, 500),
                watts=number(lamp["watts"], 0, 1e6), color=numbers(lamp["color"], 3, 0, 100),
                size=numbers(lamp.get("size", (1.0, 1.0)), 2, 0.001, 500),
                radius=number(lamp.get("radius", 0.05), 0, 50), angle=number(lamp.get("angle", 45.0), 1, 180),
                blend=number(lamp.get("blend", 0.5), 0, 1), glossy=bool(lamp.get("glossy", True))))
        return {
            "title": str(preset.get("title") or name.replace("_", " ").title()), "materials": materials,
            "world": (numbers(color, 3, 0, 100), number(strength, 0, 1000)),
            "exposure": number(preset.get("exposure", 0.0), -10, 10), "lights": lights,
            "set": str(preset.get("set") or name), "room": bool(preset.get("room", True)),
            "solid_rear": bool(preset.get("solid_rear", False)),
        }
    except (AttributeError, KeyError, TypeError, ValueError) as err:
        raise ValueError(f"Stage preset '{name}': {err}") from err


def load_presets_file(path, root):
    """Add a pack's presets.json to PRESETS. Presets with the same name are replaced."""
    data = json.loads(checked_path(path, root).read_text(encoding="utf-8-sig"))
    entries = data.get("presets", data) if isinstance(data, dict) else None
    if not isinstance(entries, dict):
        raise ValueError(f"{path} must contain a 'presets' object")
    PRESETS.update({name: checked_preset(name, preset) for name, preset in entries.items()
                    if isinstance(preset, dict)})


def use_resolved_paths(resolved):
    """Validate a server snapshot before installing its per-material approvals."""
    resolved = resolved or {}
    approved = {}
    for slug, folder in resolved.get("materials", {}).items():
        root = resolved.get("roots", {}).get(folder)
        material_files(slug, folder, root)
        approved[slug] = (Path(folder), Path(root))
    RESOLVED_MATERIALS.clear()
    RESOLVED_MATERIALS.update(approved)


# -------------------------------------------------------------------- materials

def node_tree(block):
    """The node tree of a material or world, created if this Blender has not made one yet."""
    if block.node_tree is None:
        block.use_nodes = True
    return block.node_tree


def material_location(slug):
    if slug in RESOLVED_MATERIALS:
        return RESOLVED_MATERIALS[slug]
    base = next((r for r in MATERIAL_ROOTS if (r / slug).is_dir()), MATERIAL_ROOTS[0])
    return base / slug / "maps", base.parent


def patina_maps(slug):
    """Recheck the snapshot immediately before reading any material metadata."""
    folder, root = material_location(slug)
    maps, export = material_files(slug, folder, root)
    metadata = json.loads(export.read_text(encoding="utf-8")) if export else {}
    tile = metadata.get("material", {}).get("tile_size", 1.0)
    return maps, float(tile)


def build_patina_nodes(mat, slug):
    """Rebuild `mat` from the real Patina maps, tiled at true scale. No vertex colour is used."""
    maps, tile = patina_maps(slug)
    tree = node_tree(mat)
    nodes, links = tree.nodes, tree.links
    nodes.clear()

    out = nodes.new("ShaderNodeOutputMaterial")
    out.location = (700, 0)
    bsdf = nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (350, 0)
    links.new(bsdf.outputs[0], out.inputs["Surface"])

    uv = nodes.new("ShaderNodeUVMap")
    uv.uv_map = WORLD_UV
    uv.location = (-800, 0)
    scale = nodes.new("ShaderNodeMapping")
    scale.location = (-600, 0)
    scale.inputs["Scale"].default_value = (1.0 / tile, 1.0 / tile, 1.0)
    links.new(uv.outputs["UV"], scale.inputs["Vector"])

    def texture(channel, y):
        node = nodes.new("ShaderNodeTexImage")
        _, root = material_location(slug)
        node.image = bpy.data.images.load(str(checked_path(maps[channel], root)), check_existing=True)
        node.image.colorspace_settings.name = "sRGB" if channel == "albedo" else "Non-Color"
        node.extension = "REPEAT"
        node.label = channel
        node.location = (-350, y)
        links.new(scale.outputs["Vector"], node.inputs["Vector"])
        return node.outputs["Color"]

    links.new(texture("albedo", 450), bsdf.inputs["Base Color"])
    links.new(texture("metallic", 150), bsdf.inputs["Metallic"])
    links.new(texture("roughness", -150), bsdf.inputs["Roughness"])
    bump = nodes.new("ShaderNodeNormalMap")   # Patina exported these as OpenGL (+Y), like Blender
    bump.uv_map = WORLD_UV
    bump.location = (0, -450)
    links.new(texture("normal", -450), bump.inputs["Color"])
    links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])
    mat["patina_slug"] = slug


def build_native_nodes(mat, slot):
    """The asset's own two-tone finish, for slots a preset does not override."""
    rough, metal = NATIVE_LOOK[slot]
    tree = node_tree(mat)
    nodes, links = tree.nodes, tree.links
    nodes.clear()
    out = nodes.new("ShaderNodeOutputMaterial")
    out.location = (500, 0)
    bsdf = nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (150, 0)
    bsdf.inputs["Roughness"].default_value = rough
    bsdf.inputs["Metallic"].default_value = metal
    tint = nodes.new("ShaderNodeAttribute")
    tint.attribute_name = SLOT_TINT
    tint.location = (-150, 0)
    links.new(tint.outputs["Color"], bsdf.inputs["Base Color"])
    links.new(bsdf.outputs[0], out.inputs["Surface"])
    mat["patina_slug"] = ""


def set_slot(slot, slug):
    mat = bpy.data.materials.get(slot)
    if mat is None:
        raise RuntimeError(f"Material '{slot}' is not in this file; run build_soundstage.py first")
    if slug:
        build_patina_nodes(mat, slug)
    else:
        build_native_nodes(mat, slot)


# ----------------------------------------------------------------- light and world

def clear_lights():
    coll = bpy.data.collections.get(LIGHT_COLLECTION)
    if coll is None:
        coll = bpy.data.collections.new(LIGHT_COLLECTION)
        bpy.context.scene.collection.children.link(coll)
    for ob in list(coll.objects):
        data = ob.data
        bpy.data.objects.remove(ob, do_unlink=True)
        if data is not None and data.users == 0:
            bpy.data.lights.remove(data)
    return coll


def add_light(coll, spec):
    data = bpy.data.lights.new("L_" + spec["name"], spec["kind"])
    data.energy, data.color = spec["watts"], spec["color"]
    if spec["kind"] == "AREA":
        data.shape = "RECTANGLE"
        data.size, data.size_y = spec["size"]
    else:
        data.shadow_soft_size = spec["radius"]
    if spec["kind"] == "SPOT":
        data.spot_size = spec["angle"] * 3.141592653589793 / 180.0
        data.spot_blend = spec["blend"]
    ob = bpy.data.objects.new("L_" + spec["name"], data)
    ob.location = spec["at"]
    if spec["aim"] is not None:
        ob.rotation_euler = (Vector(spec["aim"]) - Vector(spec["at"])).to_track_quat("-Z", "Y").to_euler()
    ob.visible_camera = False
    ob.visible_glossy = spec["glossy"]
    coll.objects.link(ob)


def set_world(color, strength):
    scene = bpy.context.scene
    world = scene.world or bpy.data.worlds.new("SoundstageWorld")
    scene.world = world
    tree = node_tree(world)
    tree.nodes.clear()
    background = tree.nodes.new("ShaderNodeBackground")
    background.inputs["Color"].default_value = (*color, 1.0)
    background.inputs["Strength"].default_value = strength
    out = tree.nodes.new("ShaderNodeOutputWorld")
    out.location = (250, 0)
    tree.links.new(background.outputs[0], out.inputs["Surface"])


# --------------------------------------------------------------------- the swap

def apply_preset(name, overrides=None):
    if name not in PRESETS:
        raise ValueError(f"Unknown preset '{name}'. Choose from: {', '.join(PRESETS)}")
    preset = PRESETS[name]
    props = preset.get("set", name)
    if bpy.data.collections.get(f"Preset_{props}") is None:
        raise RuntimeError(f"Missing Preset_{props}. Rebuild this file with build_soundstage.py")

    materials = dict(preset["materials"])
    if overrides:
        for slot, slug in overrides.items():
            if slot not in SWAP_SLOTS:
                raise ValueError(f"Unknown material slot '{slot}'. Choose from: {', '.join(SWAP_SLOTS)}")
            materials[slot] = None if (slug is None or slug in ("", "native")) else slug

    for slot in SWAP_SLOTS:
        set_slot(slot, materials[slot])

    rig = clear_lights()
    room = preset.get("room", True)
    for spec in (EXTERIOR if room else []) + preset["lights"]:
        add_light(rig, spec)
    set_world(*preset["world"])
    bpy.context.scene.view_settings.exposure = preset["exposure"]

    # Locked flats share the camera and 8 m footprint. Sets without the room bring their own walls.
    solid = room and preset.get("solid_rear", False)
    visibility = {
        "Architecture": room, "Exterior_Street": room, "Rear_Window": room and not solid,
        "Rear_Wall": solid, "Stage_Deck": not room and props != "el_underpass",
    }
    visibility.update({c.name: c.name == f"Preset_{props}" for c in bpy.data.collections
                       if c.name.startswith("Preset_")})
    for key, visible in visibility.items():
        coll = bpy.data.collections.get(key)
        if coll is not None:  # another pack's stage may have no alternate flats
            coll.hide_render = coll.hide_viewport = not visible
    bpy.context.scene["active_preset"] = name
    bpy.context.view_layer.update()
    print(f"[swap] {name}: " + ", ".join(f"{s}={m or 'native'}" for s, m in materials.items()))


# -------------------------------------------------------------------- rendering

def setup_render(samples=48, force_cpu=False, size=(1280, 720)):
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    if not force_cpu:
        prefs = bpy.context.preferences.addons["cycles"].preferences
        for kind in ("HIP", "OPTIX", "CUDA", "ONEAPI", "METAL"):
            try:
                prefs.compute_device_type = kind
                prefs.get_devices()
            except (TypeError, RuntimeError):
                continue
            if any(d.type == kind for d in prefs.devices):
                for d in prefs.devices:
                    d.use = d.type == kind
                scene.cycles.device = "GPU"
                print(f"[render] GPU via {kind}")
                break
    if scene.cycles.device == "CPU":
        print("[render] CPU")

    cycles = scene.cycles
    cycles.samples = samples
    cycles.use_adaptive_sampling = True
    cycles.adaptive_threshold = 0.02
    cycles.use_denoising = True
    try:
        cycles.denoiser = "OPENIMAGEDENOISE"
    except TypeError:
        print("[render] OpenImageDenoise is unavailable; keeping the default denoiser")
    cycles.max_bounces = 8
    cycles.transparent_max_bounces = 24
    cycles.sample_clamp_indirect = 4.0
    cycles.caustics_reflective = cycles.caustics_refractive = False

    scene.render.resolution_x, scene.render.resolution_y = size
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    scene.view_settings.view_transform = "AgX"
    try:
        scene.view_settings.look = "AgX - Medium High Contrast"
    except TypeError:
        print("[render] Contrast look not found; using the plain AgX view")


def render_still(path):
    """Render to `path`. A GPU failure falls back to the CPU once."""
    path = Path(path).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    scene = bpy.context.scene
    scene.render.filepath = str(path)
    try:
        bpy.ops.render.render(write_still=True)
    except RuntimeError as err:
        if scene.cycles.device != "GPU":
            raise
        print(f"[render] GPU render failed ({err}); retrying on the CPU")
        scene.cycles.device = "CPU"
        bpy.ops.render.render(write_still=True)
    if not path.is_file() or path.stat().st_size == 0:
        raise RuntimeError(f"Render produced no file: {path}")
    print(f"[render] {path}")
    return path


def parse_overrides(items):
    overrides = {}
    for item in items or ():
        if "=" not in item:
            raise ValueError(f"Invalid --override '{item}' (expected slot=material)")
        slot, slug = item.split("=", 1)
        slot, slug = slot.strip(), slug.strip()
        if slot not in SWAP_SLOTS:
            raise ValueError(f"Unknown slot '{slot}'. Choose from: {', '.join(SWAP_SLOTS)}")
        overrides[slot] = None if slug in ("", "native") else slug
    return overrides


def ensure_stage_blend(blender="blender", out=None, timeout=900):
    """Return a usable Core stage, building it with Blender if needed. Nothing is rendered.

    Runs from ordinary Python, so a server can call it before opening the .blend itself.
    """
    existing = (Path(out).expanduser().absolute(),) if out else (STAGE_BLEND, LEGACY_BLEND)
    for path in existing:
        if checked_path(path, path.parent, optional=True):
            return path
    target = existing[0]
    done = subprocess.run([str(blender), "-b", "--factory-startup", "--python-exit-code", "1", "-P",
                           str(ROOT / "stage" / "build_soundstage.py"), "--", "--no-render", "--out", str(target)],
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
    if done.returncode or not target.is_file():
        raise RuntimeError("Could not build the soundstage:\n" + (done.stdout + done.stderr)[-2000:])
    return checked_path(target, target.parent)


def is_stage():
    return any(c.name.startswith("Preset_") for c in bpy.data.collections)


def open_stage():
    """Keep an already open stage. Otherwise open Core's, building it when absent."""
    if is_stage():
        return
    path = next((p for p in (STAGE_BLEND, LEGACY_BLEND) if checked_path(p, ROOT, optional=True)), None)
    if path is None:
        print("[stage] No soundstage yet. Building the starter stage once", flush=True)
        sys.path.insert(0, str(ROOT / "stage"))
        import build_soundstage
        path = build_soundstage.build(STAGE_BLEND)
    bpy.ops.wm.open_mainfile(filepath=str(checked_path(path, ROOT)), load_ui=False)
    if not is_stage():
        raise RuntimeError(f"{path} is not a soundstage: it has no Preset_ collections")


def use_open_pack():
    """Pick up presets.json and materials beside another pack's open stage/<name>.blend."""
    folder = Path(bpy.data.filepath).parent if bpy.data.filepath else None
    if folder is None or folder == ROOT / "stage":
        return
    checked_path(folder, folder.parent, directory=True)
    if (folder.parent / "materials").is_dir():
        MATERIAL_ROOTS.insert(0, folder.parent / "materials")
    if path := checked_path(folder / "presets.json", folder.parent, optional=True):
        load_presets_file(path, folder.parent)


def main():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    ap = argparse.ArgumentParser(prog="swap_stage.py", description="Swap the soundstage preset")
    ap.add_argument("--preset", help="preset name (required unless --scene names one)")
    ap.add_argument("--override", action="append", default=[], metavar="SLOT=MATERIAL",
                    help="override a material slot with a Patina slug or 'native' (repeatable)")
    ap.add_argument("--scene", type=Path, metavar="JSON", help="job snapshot with _resolved_paths")
    ap.add_argument("--presets-file", type=Path, action="append", default=[], metavar="JSON",
                    help="add a pack's stage/presets.json (repeatable, later files win)")
    ap.add_argument("--render", metavar="PNG", help="render a still to this .png path")
    ap.add_argument("--samples", type=int, default=48)
    ap.add_argument("--cpu", action="store_true", help="skip the GPU")
    ap.add_argument("--save", action="store_true", help="save the open .blend with this preset active")
    args = ap.parse_args(argv)
    if args.render and not args.render.lower().endswith(".png"):
        ap.error("--render needs a path ending in .png")
    job = json.loads(args.scene.read_text(encoding="utf-8")) if args.scene else {}
    resolved = job.get("_resolved_paths") or {}
    name = args.preset or job.get("preset")
    if not name:
        ap.error("--preset is required")
    try:
        overrides = parse_overrides([f"{slot}={slug or 'native'}"
                                     for slot, slug in (job.get("overrides") or {}).items()] + args.override)
    except ValueError as err:
        ap.error(str(err))
    open_stage()
    if not args.scene:
        use_open_pack()
    use_resolved_paths(resolved)
    for path in resolved.get("presets_files", ()):
        load_presets_file(path, resolved.get("roots", {}).get(path))
    for path in args.presets_file:
        path = path.expanduser().absolute()
        load_presets_file(path, path.parent)
    if name not in PRESETS:
        ap.error(f"unknown preset '{name}'. Choose from: {', '.join(PRESETS)}")
    apply_preset(name, overrides=overrides)
    if args.save:
        bpy.ops.wm.save_mainfile()
    if args.render:
        setup_render(args.samples, args.cpu)
        render_still(args.render)


if __name__ == "__main__":
    main()
