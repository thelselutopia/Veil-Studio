"""Build the locked Veil Studio soundstage and backlot from the starter assets and materials.

    blender -b --factory-startup --python-exit-code 1 -P stage/build_soundstage.py
    (optional, after "--":  --out stage.blend  --render  --samples 48  --cpu)

Writes stage/starter_soundstage.blend with the office preset active. Building is CPU work and
renders nothing. Add --render to also write:
    stage/renders/preset_<name>.png      1280 x 720 stills from the same camera
    stage/soundstage_7way_swap.png       labelled contact sheet

The room shell, street and a few simple furnishings are modelled here from plain blocks. All
other props are GLBs from assets/.

Axes: metres, Z up, finished floor at z = 0. The room spans x and y from -4 to +4. The front
(y = -4) is the open fourth wall. Every imported GLB is merged into one mesh per asset, and
repeats share that mesh.
"""
import argparse
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path

STAGE = Path(__file__).resolve().parent
ROOT = STAGE.parent
ASSETS = ROOT / "assets"
RENDERS = STAGE / "renders"
sys.path.insert(0, str(STAGE))
import swap_stage  # noqa: E402
from content_paths import checked_path  # noqa: E402

ORDER = tuple(swap_stage.PRESETS)
SHEET = STAGE / f"soundstage_{len(ORDER)}way_swap.png"
FONTS = ("/usr/share/fonts/noto/NotoSans-Bold.ttf", "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf")

CAMERA_AT = (2.8, -2.9, 1.58)
CAMERA_AIM = (-0.6, 1.6, 1.25)
CAMERA_LENS = 28.0


# ---------------------------------------------------------------- contact sheet

def stitch(titles):
    """Two columns with full-frame stills, numbered captions and a common header."""
    from PIL import Image, ImageDraw, ImageFont

    def font(size):
        for path in FONTS:
            if Path(path).is_file():
                return ImageFont.truetype(path, size)
        return ImageFont.load_default()

    w, h, gap, header, caption = 960, 540, 24, 130, 60
    width = 2 * w + 3 * gap
    rows = (len(ORDER) + 1) // 2
    sheet = Image.new("RGB", (width, header + rows * (h + caption + gap)), (10, 13, 18))
    draw = ImageDraw.Draw(sheet)
    paper, gold = (241, 231, 211), (218, 175, 102)
    label = font(28)
    draw.text((gap, 80), "VEIL STUDIO", font=font(58), fill=paper, anchor="ls")
    draw.text((width - gap, 80), f"SOUNDSTAGE    /    {len(ORDER)} SETS    /    {CAMERA_LENS:g} MM",
              font=label, fill=gold, anchor="rs")
    draw.line((gap, 104, width - gap, 104), fill=gold, width=2)

    for i, name in enumerate(ORDER):
        left, top = gap + (i % 2) * (w + gap), header + (i // 2) * (h + caption + gap)
        if len(ORDER) % 2 and i == len(ORDER) - 1:
            left = (width - w) // 2
        with Image.open(RENDERS / f"preset_{name}.png") as img:
            sheet.paste(img.convert("RGB").resize((w, h), Image.Resampling.LANCZOS), (left, top))
        draw.rectangle((left, top + h, left + w - 1, top + h + caption - 1), fill=(23, 28, 35))
        draw.text((left + 18, top + h + 40), f"{i + 1:02}", font=label, fill=gold, anchor="ls")
        draw.text((left + 80, top + h + 40), titles[name], font=label, fill=paper, anchor="ls")
    sheet.save(SHEET)
    print(f"[sheet] {SHEET}")


def make_sheet(titles):
    """Use Blender's Python if it has Pillow, otherwise the system Python."""
    try:
        import PIL  # noqa: F401
    except ImportError:
        print("[sheet] Pillow is not in Blender's Python; using the system python3")
        subprocess.run([shutil.which("python3") or "python", str(Path(__file__).resolve()), "--stitch-only", json.dumps(titles)], check=True)
    else:
        stitch(titles)


if __name__ == "__main__" and "--stitch-only" in sys.argv:
    stitch(json.loads(sys.argv[sys.argv.index("--stitch-only") + 1]))
    sys.exit(0)


import bmesh  # noqa: E402
import bpy  # noqa: E402
import numpy as np  # noqa: E402
from mathutils import Matrix, Vector  # noqa: E402

# Exterior slots that always wear the same Patina material.
STATIC_SLOTS = {"sidewalk_stone": "precinct_concrete_grime", "road_asphalt": "rain_wet_asphalt"}
# Finish of the modelled flats wherever a preset leaves the slot native.
TINTS = {
    "wall_interior": (0.48, 0.42, 0.33), "wall_exterior": (0.16, 0.08, 0.05), "floor_main": (0.19, 0.12, 0.08),
    "ceiling_main": (0.55, 0.52, 0.46), "trim_wood": (0.11, 0.045, 0.018),
}
SHARED_SLOTS = set(swap_stage.SWAP_SLOTS) | set(STATIC_SLOTS)


# ----------------------------------------------------------------- mesh helpers

def base_name(name):
    return re.sub(r"\.\d{3,}$", "", name)


def loop_arrays(mesh):
    """Vertex index per loop, and loop count per polygon."""
    verts = np.empty(len(mesh.loops), np.int32)
    mesh.loops.foreach_get("vertex_index", verts)
    counts = np.empty(len(mesh.polygons), np.int32)
    mesh.polygons.foreach_get("loop_total", counts)
    return verts, counts


def vertex_coords(mesh):
    co = np.empty(len(mesh.vertices) * 3, np.float32)
    mesh.vertices.foreach_get("co", co)
    return co.reshape(-1, 3)


def write_world_uv(mesh):
    """Box projection in metres. Each face keeps a right-handed frame, so normal maps stay correct."""
    loop_vert, counts = loop_arrays(mesh)
    co = vertex_coords(mesh)[loop_vert]
    normal = np.empty(len(mesh.polygons) * 3, np.float32)
    mesh.polygons.foreach_get("normal", normal)
    normal = np.repeat(normal.reshape(-1, 3), counts, axis=0)
    axis = np.abs(normal).argmax(axis=1)
    sign = np.where(normal[np.arange(len(normal)), axis] >= 0, 1.0, -1.0)
    x, y, z = co.T
    u = np.where(axis == 0, sign * y, np.where(axis == 1, -sign * x, x))
    v = np.where(axis == 2, sign * y, z)
    layer = mesh.uv_layers.get(swap_stage.WORLD_UV) or mesh.uv_layers.new(name=swap_stage.WORLD_UV)
    layer.data.foreach_set("uv", np.stack([u, v], 1).astype(np.float32).ravel())


def glb_base_colors(path):
    """Read {material name: linear RGB factor} straight from the GLB header."""
    raw = path.read_bytes()
    if raw[:4] != b"glTF":
        raise RuntimeError(f"Not a GLB file: {path}")
    doc = json.loads(raw[20:20 + struct.unpack_from("<I", raw, 12)[0]])
    return {m.get("name", ""): m.get("pbrMetallicRoughness", {}).get("baseColorFactor", [1, 1, 1, 1])[:3]
            for m in doc.get("materials", [])}


def write_slot_tint(mesh, factors):
    """Bake base colour x vertex colour into one attribute, for slots left in their native finish."""
    loop_vert, counts = loop_arrays(mesh)
    rgba = np.ones((len(loop_vert), 4), np.float32)
    source = next(iter(mesh.color_attributes), None)
    if source is not None:
        data = np.empty(len(source.data) * 4, np.float32)
        source.data.foreach_get("color", data)
        data = data.reshape(-1, 4)
        rgba = data[loop_vert].copy() if source.domain == "POINT" else data
    if len(mesh.materials):
        table = np.array([factors.get(base_name(m.name), (1, 1, 1)) if m else (1, 1, 1)
                          for m in mesh.materials], np.float32)
        slot = np.empty(len(mesh.polygons), np.int32)
        mesh.polygons.foreach_get("material_index", slot)
        rgba[:, :3] *= np.repeat(table[slot], counts, axis=0)
    rgba[:, 3] = 1.0
    tint = mesh.color_attributes.new(name=swap_stage.SLOT_TINT, type="FLOAT_COLOR", domain="CORNER")
    tint.data.foreach_set("color", rgba.ravel())


# ----------------------------------------------------------------- asset library

LIBRARY = {}


def glow_strength(name):
    """GLB emission is capped at 1.0, so practical lights need lifting to read as lit."""
    n = name.lower()
    for words, strength in (
        (("curtain", "water", "beam"), 1.0),
        (("neon", "tubing"), 9.0),
        (("tungsten", "hot_mantle", "arc_white"), 14.0),
        (("muslin", "pongee"), 9.0),
        (("diffuser", "riser", "acrylic", "opal"), 4.0),
        (("ember", "sunfire"), 7.0),
        (("crystal", "corona", "seal_light", "cyan", "veil"), 4.0),
    ):
        if any(word in n for word in words):
            return strength
    return 2.0


def lift_emission(mat):
    for node in swap_stage.node_tree(mat).nodes:
        if node.bl_idname == "ShaderNodeBsdfPrincipled":
            glow = node.inputs["Emission Color"]
            if glow.is_linked or max(glow.default_value[:3]) > 0.005:
                strength = node.inputs["Emission Strength"]
                if not strength.is_linked and strength.default_value > 0:
                    strength.default_value = glow_strength(mat.name)


def load_asset(rel, arch=False, path=None, expected=None):
    """Import assets/<rel>/<slug>.glb once and return it as a single merged mesh.

    path points at the GLB itself when it lives in another pack. arch=True also adds the world-scale UVs and points shared slots at the swappable materials.
    """
    if rel in LIBRARY:
        return LIBRARY[rel]
    slug = rel.rsplit("/", 1)[-1]
    # Composer supplies dimensions from its checked metadata. Never reopen a pack sidecar.
    if path is None:
        path = checked_path(ASSETS / rel / f"{slug}.glb", ROOT)
        meta = checked_path(path.parent / f"{slug}_meta.json", ROOT, optional=True)
        if meta:
            expected = json.loads(meta.read_text(encoding="utf-8-sig")).get("dimensions_m")

    objects_before, materials_before = set(bpy.data.objects), set(bpy.data.materials)
    bpy.ops.import_scene.gltf(filepath=str(path))
    imported = [ob for ob in bpy.data.objects if ob not in objects_before]
    parts = [ob for ob in imported if ob.type == "MESH"]
    if not parts:
        raise RuntimeError(f"No meshes in {path}")
    for mat in [m for m in bpy.data.materials if m not in materials_before]:
        lift_emission(mat)

    source_meshes = {ob.data for ob in parts}
    if arch:
        factors = glb_base_colors(path)
        for mesh in source_meshes:
            write_slot_tint(mesh, factors)
            for i, mat in enumerate(mesh.materials):
                if mat and base_name(mat.name) in SHARED_SLOTS:
                    mesh.materials[i] = bpy.data.materials[base_name(mat.name)]

    # Merge into a fresh object at the origin, so the mesh keeps the asset's own coordinates.
    merged = bpy.data.objects.new(slug, bpy.data.meshes.new(slug))
    bpy.context.scene.collection.objects.link(merged)
    bpy.context.view_layer.update()
    leftovers = [ob.name for ob in imported if ob.type != "MESH"]
    selection = [merged, *parts]
    with bpy.context.temp_override(object=merged, active_object=merged, selected_objects=selection,
                                   selected_editable_objects=selection):
        if bpy.ops.object.join() != {"FINISHED"}:
            raise RuntimeError(f"Could not merge {slug}")
    # Joining keeps the imported mesh datablocks behind. Free just these
    # orphans now, before subsequent joins have to traverse thousands of them.
    bpy.data.batch_remove([m for m in source_meshes if m.users == 0])
    mesh = merged.data
    if not len(mesh.polygons):
        raise RuntimeError(f"Merging {slug} produced an empty mesh")
    for name in leftovers:
        if name in bpy.data.objects:
            bpy.data.objects.remove(bpy.data.objects[name], do_unlink=True)
    if arch:
        write_world_uv(mesh)
    mesh.use_fake_user = True
    bpy.data.objects.remove(merged, do_unlink=True)

    co = vertex_coords(mesh)
    size = co.max(0) - co.min(0)
    if expected and np.abs(size - np.array(expected)).max() > 0.03:
        print(f"[WARN] {slug}: imported size {np.round(size, 3)} differs from metadata {expected}")
    print(f"[load] {rel}: {len(parts)} parts, {len(mesh.polygons)} faces")
    LIBRARY[rel] = mesh
    return mesh


# -------------------------------------------------------------------- placement

PLACED = []     # one record per prop, used by the layout check


def place(coll, mesh, x, y, z=0.0, yaw=0.0, tilt=0.0, scale=1.0, snap=True, on=None, mounted=False, name=None):
    """Stand a mesh at (x, y) with its lowest point at z. Angles are degrees.

    tilt leans about the asset's own X axis before yaw. snap=False puts the asset origin at z.
    on=<object> marks what it stands on. mounted=True marks props fixed or leaning on the shell.
    """
    turn = (Matrix.Rotation(math.radians(yaw), 4, "Z") @ Matrix.Rotation(math.radians(tilt), 4, "X")
            @ Matrix.Scale(scale, 4))
    co = vertex_coords(mesh)
    spun = co @ np.array(turn.to_3x3()).T
    lift = z - float(spun[:, 2].min()) if snap else z
    ob = bpy.data.objects.new(name or mesh.name, mesh)
    ob.matrix_world = Matrix.Translation((x, y, lift)) @ turn
    coll.objects.link(ob)

    if tilt:    # a leaning prop is checked by its upright bounding box
        lo, hi, angle = spun.min(0), spun.max(0), 0.0
    else:
        lo, hi, angle = co.min(0) * scale, co.max(0) * scale, math.radians(yaw)
    c, s = math.cos(angle), math.sin(angle)
    corners = np.array([(x + c * a - s * b, y + s * a + c * b)
                        for a, b in ((lo[0], lo[1]), (hi[0], lo[1]), (hi[0], hi[1]), (lo[0], hi[1]))])
    PLACED.append(dict(ob=ob, coll=coll.name, corners=corners, z=(lift + lo[2], lift + hi[2]),
                       axes=((c, s), (-s, c)), on=on, mounted=mounted))
    return ob


def overlaps(a, b, slack=0.004):
    if min(a["z"][1], b["z"][1]) - max(a["z"][0], b["z"][0]) <= slack:
        return False
    for axis in (*a["axes"], *b["axes"]):
        pa, pb = a["corners"] @ np.array(axis), b["corners"] @ np.array(axis)
        if min(pa.max(), pb.max()) - max(pa.min(), pb.min()) <= slack:
            return False
    return True


def check_layout():
    """Compare turned bounding boxes inside each preset, and keep props off the walls."""
    problems = []
    for name in ORDER:
        items = [p for p in PLACED if p["coll"] == f"Preset_{name}"]
        for i, a in enumerate(items):
            for b in items[i + 1:]:
                if a["on"] is b["ob"] or b["on"] is a["ob"]:
                    continue
                if overlaps(a, b):
                    problems.append(f"{name}: {a['ob'].name} overlaps {b['ob'].name}")
            if not a["mounted"]:
                if name == "el_underpass":
                    # Project back onto the street axis between the two storefronts.
                    angle = math.radians(swap_stage.EL_YAW)
                    x = (a["corners"] - CAMERA_AT[:2]) @ np.array([math.cos(angle), math.sin(angle)])
                    if x.min() < -11 or x.max() > 2.6:
                        problems.append(f"{name}: {a['ob'].name} crosses a storefront")
                elif np.abs(a["corners"][:, 0]).max() > 3.88 or a["corners"][:, 1].max() > 3.88:
                    problems.append(f"{name}: {a['ob'].name} reaches into a wall")
                open_air = name in ("alley", "el_underpass")
                if a["z"][0] < -0.001 or (not open_air and a["z"][1] > 3.201):
                    problems.append(f"{name}: {a['ob'].name} leaves the floor-to-ceiling range")
    for line in problems:
        print(f"[LAYOUT WARN] {line}")
    print(f"[layout] {len(PLACED)} placements checked, {len(problems)} warnings")


# ------------------------------------------------------------------ simple set pieces

def static_patina(name, slug):
    mat = bpy.data.materials.get(name) or bpy.data.materials.new(name)
    swap_stage.build_patina_nodes(mat, slug)
    return mat


def plain_material(name, color, rough, metal=0.0, emission=0.0):
    mat = bpy.data.materials.new(name)
    tree = swap_stage.node_tree(mat)
    tree.nodes.clear()
    out = tree.nodes.new("ShaderNodeOutputMaterial")
    bsdf = tree.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.inputs["Base Color"].default_value = (*color, 1.0)
    bsdf.inputs["Roughness"].default_value = rough
    bsdf.inputs["Metallic"].default_value = metal
    if emission:
        bsdf.inputs["Emission Color"].default_value = (*color, 1.0)
        bsdf.inputs["Emission Strength"].default_value = emission
    tree.links.new(bsdf.outputs[0], out.inputs["Surface"])
    return mat


def solid_mesh(name, parts):
    """Join (bmesh, material) parts into one mesh with world-scale UVs. Frees the parts."""
    bm, mats = bmesh.new(), []
    for one, mat in parts:
        if mat not in mats:
            mats.append(mat)
        for face in one.faces:
            face.material_index = mats.index(mat)
        part = bpy.data.meshes.new("part")
        one.to_mesh(part)
        one.free()
        bm.from_mesh(part)
        bpy.data.meshes.remove(part)
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    for mat in mats:
        mesh.materials.append(mat)
    write_world_uv(mesh)
    return mesh


def block(x0, x1, y0, y1, z0, z1, mat, bevel=0.0):
    one = bmesh.new()
    bmesh.ops.create_cube(one, size=1.0, matrix=Matrix.Translation(((x0 + x1) / 2, (y0 + y1) / 2, (z0 + z1) / 2))
                          @ Matrix.Diagonal((x1 - x0, y1 - y0, z1 - z0, 1.0)))
    if bevel:
        bmesh.ops.bevel(one, geom=list(one.edges), offset=bevel, segments=2, profile=0.5, affect="EDGES")
    return one, mat


def turned(radius0, radius1, z0, z1, mat, x=0.0, y=0.0):
    """A round part whose radius runs from radius0 at z0 to radius1 at z1."""
    one = bmesh.new()
    bmesh.ops.create_cone(one, cap_ends=True, segments=40, radius1=radius0, radius2=radius1, depth=z1 - z0,
                          matrix=Matrix.Translation((x, y, (z0 + z1) / 2)))
    return one, mat


def box_mesh(name, boxes):
    """boxes: list of (width, depth, z bottom, z top, bevel, material), all centred on x = y = 0."""
    return solid_mesh(name, [block(-w / 2, w / 2, -d / 2, d / 2, z0, z1, mat, bevel)
                             for w, d, z0, z1, bevel, mat in boxes])


def flats_mesh(name, blocks):
    """Scenery from (x0, x1, y0, y1, z0, z1, slot or material), ready for any swappable finish."""
    mesh = solid_mesh(name, [block(*b[:6], bpy.data.materials[b[6]] if isinstance(b[6], str) else b[6])
                             for b in blocks])
    write_slot_tint(mesh, TINTS)
    return mesh


# --------------------------------------------------------------- shell and street

def new_collection(name):
    coll = bpy.data.collections.new(name)
    bpy.context.scene.collection.children.link(coll)
    return coll


def flat(coll, mesh, x, y, z=0.0, yaw=0.0):
    """A fixed piece of scenery, separate from the props checked against the shell."""
    ob = bpy.data.objects.new(mesh.name, mesh)
    ob.location = (x, y, z)
    ob.rotation_euler.z = math.radians(yaw)
    ob.hide_select = True
    ob.lock_location = ob.lock_rotation = ob.lock_scale = (True, True, True)
    coll.objects.link(ob)


def surface(name, slot, width, depth, height):
    """Seamless Patina flat with a neutral tint for native overrides."""
    mesh = box_mesh(name, [(width, depth, 0, height, 0, bpy.data.materials[slot])])
    write_slot_tint(mesh, TINTS)
    return mesh


WALL_IN, WALL_OUT, WALL_H = 0.082, -0.096, 3.2
SASHES = tuple((c - 0.60, c + 0.60, 0.74, 2.66) for c in (-0.8, 0.8))
STOREFRONT = ((-1.75, 1.75, 0.50, 2.75),)
DOOR = ((-0.52, 0.52, 0.0, 2.16),)
# Narrow strips follow the curve of a round arch.
ARCH = tuple((x / 10, (x + 1) / 10, 0.0, 1.5 + math.sqrt(0.9 ** 2 - ((x + 0.5) / 10) ** 2)) for x in range(-9, 9))


def wall_mesh(name, openings=(), frames=True, bars=(), pane=None):
    """A 4 m wall. Its plaster side is local +Y and its street side is local -Y.

    openings are (x0, x1, z0, z1). bars split each one into (columns, rows) with glazing bars.
    pane closes the openings with a material, for facades with nothing behind them.
    """
    trim = "trim_wood"
    blocks = []
    cuts = sorted({-2.0, 2.0, *(x for o in openings for x in o[:2])})
    for x0, x1 in zip(cuts, cuts[1:]):
        z = 0.0
        holes = sorted(o[2:] for o in openings if o[0] <= (x0 + x1) / 2 <= o[1])
        for low, high in [*holes, (WALL_H, WALL_H)]:
            if low > z:
                blocks.append((x0, x1, 0.0, WALL_IN, z, low, "wall_interior"))
                blocks.append((x0, x1, WALL_OUT, 0.0, z, low, "wall_exterior"))
            z = high
        if not any(low == 0 for low, _ in holes):
            blocks.append((x0, x1, WALL_IN, WALL_IN + 0.018, 0.0, 0.14, trim))
    blocks.append((-2.0, 2.0, WALL_IN, WALL_IN + 0.03, WALL_H - 0.085, WALL_H, trim))
    for x0, x1, z0, z1 in openings if frames else ():
        y0, y1, t = WALL_OUT - 0.012, WALL_IN + 0.008, 0.055
        blocks += [(x0, x0 + t, y0, y1, z0, z1, trim), (x1 - t, x1, y0, y1, z0, z1, trim),
                   (x0 + t, x1 - t, y0, y1, z1 - t, z1, trim)]
        if z0:
            blocks.append((x0 + t, x1 - t, y0 - 0.03, y1, z0, z0 + t, trim))
        columns, rows = bars or (1, 1)
        for i in range(1, columns):
            x = x0 + (x1 - x0) * i / columns
            blocks.append((x - 0.016, x + 0.016, -0.04, 0.02, z0, z1, trim))
        for i in range(1, rows):
            z = z0 + (z1 - z0) * i / rows
            blocks.append((x0, x1, -0.03, 0.01, z - 0.018, z + 0.018, trim))
        if pane:
            blocks.append((x0, x1, 0.02, 0.03, z0, z1, pane))
    return flats_mesh(name, blocks)


def facade_meshes(prefix, glow):
    """Sash walls with dark and with lit windows, for buildings that are only seen from outside."""
    dark = plain_material(f"{prefix}_dark_glass", (0.012, 0.016, 0.024), 0.12)
    lit = plain_material(f"{prefix}_lit_glass", (1.0, 0.50, 0.19), 0.9, emission=glow)
    return (wall_mesh(f"{prefix}_sash_dark", SASHES, bars=(2, 2), pane=dark),
            wall_mesh(f"{prefix}_sash_lit", SASHES, bars=(2, 2), pane=lit))


def build_architecture():
    coll = new_collection("Architecture")
    # Beams hang between the 3.20 m wall tops and the slab, and close the gap around the edge.
    ceiling = [(-4.1, 4.1, -4.1, 4.1, 3.28, 3.38, "ceiling_main")]
    for at in (-4.0, -2.0, 0.0, 2.0, 4.0):
        ceiling.append((at - 0.09, at + 0.09, -4.1, 4.1, 3.20, 3.28, "trim_wood"))
        ceiling.append((-4.1, 4.1, at - 0.09, at + 0.09, 3.205, 3.28, "trim_wood"))
    flat(coll, flats_mesh("ceiling_beams", ceiling), 0, 0)
    deck = surface("paving", "floor_main", 8.0, 8.0, 0.14)
    flat(coll, deck, 0, 0, -0.14)

    solid = wall_mesh("wall_solid")
    # The precinct board hangs on plaster instead of glass.
    flat(new_collection("Rear_Window"), wall_mesh("wall_sash", SASHES, bars=(2, 2)), -2.0, 4.0, yaw=180)
    flat(new_collection("Rear_Wall"), solid, -2.0, 4.0, yaw=180)
    # The exterior sets keep the paving but not the room.
    flat(new_collection("Stage_Deck"), deck, 0, 0, -0.14)
    flat(coll, wall_mesh("wall_door", DOOR), 2.0, 4.0, yaw=180)
    flat(coll, flats_mesh("door_leaf", [
        (-0.465, 0.465, -0.030, 0.012, 0.01, 2.105, "trim_wood"),
        *((x0, x1, 0.012, 0.026, z0, z1, "trim_wood") for x0, x1 in ((-0.38, -0.05), (0.05, 0.38))
          for z0, z1 in ((0.20, 0.92), (1.10, 1.98)))]), 2.0, 4.0, yaw=180)
    flat(coll, wall_mesh("wall_storefront", STOREFRONT, bars=(3, 1)), -4.0, 2.0, yaw=-90)
    flat(coll, solid, -4.0, -2.0, yaw=-90)
    flat(coll, wall_mesh("wall_arch", ARCH, frames=False), 4.0, 2.0, yaw=90)
    flat(coll, solid, 4.0, -2.0, yaw=90)
    pilaster = flats_mesh("pilaster", [(-0.13, 0.13, -0.14, 0.14, 0, 3.2, "trim_wood"),
                                       (-0.16, 0.16, -0.17, 0.17, 0, 0.22, "trim_wood")])
    for x in (-4.0, 0.0, 4.0):
        flat(coll, pilaster, x, 4.0)
    return coll


def build_street():
    """Night street outside the storefront bay (x < -4.1) and the sash windows (y > 4.1)."""
    coll = new_collection("Exterior_Street")
    # The walk meets the finished floor. The road lies 114 mm lower.
    flat(coll, flats_mesh("street", [
        (-6.84, -4.10, -4.0, 6.84, -0.27, 0.0, "sidewalk_stone"),
        (-4.10, 6.0, 4.10, 6.84, -0.27, 0.0, "sidewalk_stone"),
        (-17.35, -14.60, -4.0, 14.60, -0.27, 0.0, "sidewalk_stone"),
        (-17.35, 6.0, 14.60, 17.35, -0.27, 0.0, "sidewalk_stone"),
        (-14.60, -6.84, -4.0, 14.60, -0.27, -0.114, "road_asphalt"),
        (-6.84, 6.0, 6.84, 14.60, -0.27, -0.114, "road_asphalt"),
    ]), 0, 0)
    # Two storeys of facade across both streets, with a few lit windows.
    facades = facade_meshes("street", 2.2)
    for i in range(6):
        for storey in (0, 1):
            lit = facades[(2 * i + 3 * storey) % 5 == 0]
            flat(coll, lit, -17.44, -2.0 + 4 * i, 3.2 * storey, yaw=90)
            flat(coll, lit, -15.4 + 4 * i, 17.44, 3.2 * storey)
    flat(coll, box_mesh("ground", [(60.0, 60.0, -0.05, 0.0, 0.0, bpy.data.materials["road_asphalt"])]),
         -10.0, 8.0, -0.35)
    place(coll, load_asset("street/nyc_cast_iron_streetlamp"), -6.3, 4.9)
    place(coll, load_asset("vehicles/nyc_yellow_cab"), -8.02, 4.0, -0.114, yaw=90)
    return coll


# ---------------------------------------------------------------------- presets

def offset(x, y, yaw, dx, dy):
    """World position of a point given in the frame of something at (x, y) turned by yaw."""
    a = math.radians(yaw)
    return x + dx * math.cos(a) - dy * math.sin(a), y + dx * math.sin(a) + dy * math.cos(a)


def build_office():
    coll = new_collection("Preset_office")
    dx, dy, dyaw = 0.60, 1.20, 200     # the clerk's side is local -Y, toward the back wall
    desk = place(coll, load_asset("interiors/office/executive_oak_desk"), dx, dy, yaw=dyaw)
    x, y = offset(dx, dy, dyaw, 0.0, -0.90)
    place(coll, load_asset("interiors/office/swivel_banker_chair"), x, y, yaw=dyaw + 180)
    x, y = offset(dx, dy, dyaw, -0.40, 0.10)
    place(coll, load_asset("wave1_props/noir_tape_recorder"), x, y, 0.78, yaw=dyaw + 180, on=desk)
    # Mounting point given in the blind's own source: wall-local (+/-0.800, 0.147, 0.785).
    blind = load_asset("interiors/office/venetian_blind_window")
    for x in (-2.8, -1.2):
        place(coll, blind, x, 3.853, 0.785, mounted=True)
    place(coll, load_asset("interiors/office/rolling_casefile_cart"), -2.90, 1.40, yaw=45)
    place(coll, load_asset("organic/interior_parlor_palm"), -3.30, 3.30)
    place(coll, load_asset("organic/draped_trenchcoat_rack"), 0.62, 3.30)


def bed_mesh():
    iron = plain_material("bed_iron", (0.025, 0.025, 0.028), 0.42, metal=0.8)
    linen = plain_material("bed_linen", (0.62, 0.57, 0.48), 0.92)
    wool = plain_material("bed_blanket", (0.075, 0.10, 0.12), 0.96)
    parts = [block(-0.70, 0.70, -0.98, 0.98, 0.26, 0.32, iron, 0.01),
             block(-0.68, 0.68, -0.96, 0.95, 0.32, 0.52, linen, 0.05),
             block(-0.715, 0.715, -0.985, 0.38, 0.34, 0.555, wool, 0.05),
             block(-0.58, -0.04, 0.50, 0.88, 0.50, 0.63, linen, 0.055),
             block(0.04, 0.58, 0.50, 0.88, 0.50, 0.63, linen, 0.055)]
    for y, top in ((1.0, 1.12), (-1.0, 0.78)):
        parts += [turned(0.024, 0.024, 0.0, top, iron, x, y) for x in (-0.70, 0.70)]
        parts += [turned(0.011, 0.011, 0.30, top - 0.05, iron, x / 5, y) for x in range(-3, 4)]
        parts.append(block(-0.70, 0.70, y - 0.016, y + 0.016, top - 0.07, top - 0.035, iron, 0.008))
    return solid_mesh("iron_bed", parts)


def build_apartment():
    coll = new_collection("Preset_apartment")
    place(coll, bed_mesh(), 0.25, 2.74)
    sx, sy, syaw = -2.30, 0.90, 60
    place(coll, load_asset("interiors/apartment/chesterfield_noir_sofa"), sx, sy, yaw=syaw)
    # swap_stage.py puts the lamp's lights at this same spot.
    place(coll, load_asset("interiors/apartment/brass_floor_lamp"), -1.72, 2.205)
    place(coll, load_asset("interiors/restaurant/bentwood_bistro_chair"), 1.42, 2.55, yaw=-25)
    place(coll, load_asset("organic/interior_parlor_palm"), -3.35, 3.00)


def build_diner():
    coll = new_collection("Preset_diner")
    booth = load_asset("interiors/diner/diner_tufted_booth")
    for y in (0.70, 2.75):
        place(coll, booth, -3.18, y, yaw=90)
    steel = plain_material("counter_steel", (0.72, 0.78, 0.82), 0.22, metal=0.95)
    front = static_patina("counter_front", "restaurant_wainscot_oak")
    kick = static_patina("counter_kick", "oxidized_cast_iron")
    counter = place(coll, box_mesh("diner_counter", [
        (2.50, 0.48, 0.00, 0.10, 0.004, kick),
        (2.60, 0.56, 0.10, 0.87, 0.012, front),
        (2.70, 0.66, 0.87, 0.92, 0.010, steel),
    ]), -0.25, 2.60)
    pie = load_asset("interiors/diner/diner_pie_display")
    for x in (-0.95, 0.45):
        place(coll, pie, x, 2.55, 0.92, on=counter)
    stool = load_asset("interiors/diner/chrome_swivel_stool")
    for x in (-1.05, -0.25, 0.55):
        place(coll, stool, x, 1.87)
    # The flange bolts to the storefront's cast-iron pier and the sign projects over the walk.
    place(coll, load_asset("street/diner_neon_marquee"), -4.12, 3.80, 1.20, yaw=-90, mounted=True)


def bistro_table_mesh():
    iron = static_patina("table_iron", "oxidized_cast_iron")
    top = static_patina("table_top", "restaurant_wainscot_oak")
    wax = plain_material("candle_wax", (0.85, 0.72, 0.50), 0.6)
    flame = plain_material("candle_flame", (1.0, 0.50, 0.16), 0.9, emission=16.0)
    return solid_mesh("bistro_table", [
        turned(0.22, 0.19, 0.0, 0.035, iron), turned(0.06, 0.03, 0.035, 0.16, iron),
        turned(0.03, 0.03, 0.16, 0.66, iron), turned(0.03, 0.15, 0.66, 0.715, iron),
        turned(0.355, 0.36, 0.715, 0.75, top), turned(0.055, 0.045, 0.75, 0.762, iron),
        turned(0.022, 0.020, 0.762, 0.86, wax), turned(0.008, 0.001, 0.86, 0.895, flame)])


def chandelier_mesh():
    """Hangs from 3.20 m down to 2.32 m, matching the light rig in swap_stage.py."""
    brass = plain_material("chandelier_brass", (0.52, 0.32, 0.11), 0.28, metal=1.0)
    opal = plain_material("chandelier_opal", (1.0, 0.62, 0.30), 0.5, emission=5.0)
    parts = [turned(0.09, 0.05, 0.84, 0.88, brass), turned(0.012, 0.012, 0.30, 0.84, brass),
             turned(0.54, 0.54, 0.24, 0.262, brass), turned(0.30, 0.32, 0.40, 0.418, brass),
             turned(0.02, 0.24, 0.0, 0.22, opal)]
    for i in range(10):
        a = math.tau * i / 10
        x, y = 0.48 * math.cos(a), 0.48 * math.sin(a)
        parts += [turned(0.018, 0.018, 0.262, 0.32, brass, x, y), turned(0.026, 0.012, 0.32, 0.385, opal, x, y)]
    return solid_mesh("chandelier", parts)


def build_restaurant():
    coll = new_collection("Preset_restaurant")
    table = bistro_table_mesh()
    chair = load_asset("interiors/restaurant/bentwood_bistro_chair")
    for tx, ty, tyaw in ((-1.70, 1.00, -50), (0.95, 0.90, -65)):
        place(coll, table, tx, ty, yaw=tyaw)
        for side in (-1, 1):
            x, y = offset(tx, ty, tyaw, 0.0, side * 0.72)
            place(coll, chair, x, y, yaw=tyaw if side > 0 else tyaw + 180)
    place(coll, load_asset("interiors/restaurant/speakeasy_bar_back"), -0.30, 2.85)
    place(coll, chandelier_mesh(), 0.0, 0.0, 2.32)
    place(coll, load_asset("organic/interior_parlor_palm"), -3.30, 3.30)


def build_precinct():
    coll = new_collection("Preset_precinct")
    bars = load_asset("interiors/precinct/precinct_holding_cell_bars")
    place(coll, bars, -2.64, 1.84, yaw=90)
    place(coll, load_asset("interiors/precinct/precinct_evidence_locker"), 0.72, 3.58)
    # Cleats project 60 mm behind the board. The plaster is at y = 4 - .082.
    place(coll, load_asset("interiors/precinct/precinct_cork_evidence_board"), -1.27, 3.858, 1.20, mounted=True)
    tx, ty, yaw = 0.10, 0.74, -14
    desk = place(coll, load_asset("interiors/precinct/interrogation_steel_table"), tx, ty, yaw=yaw)
    # The restraint ring reaches .833. The recorder sits on the .760 steel deck to its left.
    x, y = offset(tx, ty, yaw, -0.43, 0)
    place(coll, load_asset("wave1_props/noir_tape_recorder"), x, y, 0.760, yaw=yaw + 8, on=desk)
    place(coll, load_asset("interiors/office/swivel_banker_chair"), 0.54, 1.63, yaw=-18)
    place(coll, load_asset("interiors/office/rolling_casefile_cart"), -1.68, 0.84, yaw=35)


def build_alley():
    coll = new_collection("Preset_alley")
    # Turn the brick side of the walls towards the lane, with windows on the second storey.
    solid = bpy.data.meshes["wall_solid"]
    dark, lit = facade_meshes("alley", 1.4)
    for centre in (-2.0, 2.0):
        for x, y, yaw in ((centre, 4.0, 0), (-4.0, centre, 90), (4.0, centre, -90)):
            flat(coll, solid, x, y, yaw=yaw)
            flat(coll, lit if (x, y) == (2.0, 4.0) else dark, x, y, 3.2, yaw=yaw)
    # The bracket meets the brick face at -3.904 m.
    place(coll, load_asset("interiors/alley/alley_wall_steam_vent"), -3.784, 3.24, 1.31, yaw=90, mounted=True)
    place(coll, load_asset("street/alley_steam_conduit"), 0.75, 3.66, mounted=True)
    place(coll, load_asset("interiors/alley/alley_steel_dumpster"), -2.56, 0.51, yaw=80)
    place(coll, load_asset("organic/alley_trash_bag_cluster"), -0.73, -0.10)
    place(coll, load_asset("interiors/alley/alley_wooden_pallet_stack"), 1.21, 1.64, yaw=13)
    place(coll, load_asset("street/nyc_cast_iron_streetlamp"), -1.17, 2.38)

    # Keep the illuminated haze local to the alley, including on repeated swaps.
    mist = mist_material("alley_mist", 0.013)
    flat(coll, box_mesh("alley_mist", [(8, 8, 0, 6.4, 0, mist)]), 0, 0)


def mist_material(name, density):
    mist = bpy.data.materials.new(name)
    tree = swap_stage.node_tree(mist)
    tree.nodes.clear()
    scatter = tree.nodes.new("ShaderNodeVolumeScatter")
    scatter.inputs["Density"].default_value = density
    out = tree.nodes.new("ShaderNodeOutputMaterial")
    tree.links.new(scatter.outputs["Volume"], out.inputs["Volume"])
    return mist


def build_el_underpass():
    """A long street set around the locked camera. The road is the Z datum."""
    coll = new_collection("Preset_el_underpass")
    at, yaw = swap_stage.el_at, swap_stage.EL_YAW

    def fixed(mesh, x, y, z=0.0, turn=0.0):
        flat(coll, mesh, *at(x, y, z), yaw=yaw + turn)

    def prop(rel, x, y, z=0.0, turn=0.0):
        place(coll, load_asset(rel), *at(x, y, z), yaw=yaw + turn)

    # Continuous paving avoids a seam where the 8 m studio deck would end.
    fixed(surface("el_road", "floor_main", 22, 32, 0.14), -3.5, 14, -0.14)
    curb = flats_mesh("el_curb", [(-2.0, 2.0, -1.42, 1.42, 0.0, 0.18, "sidewalk_stone")])
    dark, lit = facade_meshes("el", 1.15)
    storefront = wall_mesh("el_storefront", STOREFRONT, bars=(3, 1), pane=bpy.data.materials["el_dark_glass"])
    for i, y in enumerate(range(0, 29, 4)):
        fixed(curb, 1.30, y, -0.04, -90)
        fixed(curb, -9.70, y, -0.04, 90)
        for x, turn in ((-11.12, 90), (2.72, -90)):
            fixed(storefront, x, y, 0.14, turn)
            for level in (1, 2):
                fixed(dark if (i + level) % 3 else lit, x, y, 0.14 + 3.2 * level, turn)
    for x in (-9, -5, -1, 3):
        for level in range(3):
            fixed(dark, x, 30.1, 3.2 * level)

    # The twin track girders bear at +/-1.10 m across each 4.4 m bent.
    span = load_asset("architecture/el_viaduct_span_4m", arch=True)
    bent = load_asset("architecture/el_steel_bent_column", arch=True)
    for mesh, slot in ((span, "ceiling_main"), (bent, "trim_wood")):
        for i, mat in enumerate(mesh.materials):
            if mat and base_name(mat.name) == "El green":
                mesh.materials[i] = bpy.data.materials[slot]
    fixture = load_asset("street/el_underpass_light_fixture")
    for y in range(2, 27, 4):
        fixed(span, -2.05, y, 4.4, 90)
    for y in swap_stage.EL_BENTS:
        fixed(bent, -2.05, y)
        fixed(fixture, -2.05, y - 0.267, 2.39)

    # Extend both jambs above the eave to take the projecting enamel sign.
    fixed(load_asset("street/el_mezzanine_staircase"), 1.4, 8.85, 0.14)
    jamb = surface("el_marquee_stile", "trim_wood", 0.145, 0.16, 1.24)
    for x in (0.4, 2.4):
        fixed(jamb, x, 8.68, 2.225)
    fixed(load_asset("street/el_station_sign_marquee"), 1.4, 8.6, 2.65)
    # The upper landing meets the last tread exactly (3.24 + 0.14 m).
    fixed(load_asset("street/el_platform_canopy_4m"), 1.13, 16.25, 3.12, -90)
    landing = surface("el_landing", "ceiling_main", 2.60, 4.0, 0.235)
    fixed(landing, 1.3, 16.25, 2.885)
    leg = surface("el_support", "trim_wood", 0.2, 0.2, 2.745)
    for x in (0.19, 2.41):
        for y in (14.45, 18.05):
            fixed(leg, x, y, 0.14)

    cab_x, cab_y = -5.33, 9.08
    prop("vehicles/nyc_yellow_cab", cab_x, cab_y, turn=-75)
    prop("street/nyc_cast_iron_streetlamp", -8.85, 12.1, 0.14)
    prop("organic/alley_trash_bag_cluster", 1.22, 4.76, 0.14, -12)

    # Streaks from a short shutter exposure, outside the track's rain shadow.
    # One seeded batch keeps the same frame on every swap and render host.
    rng = np.random.default_rng(112)
    drops = rng.uniform((-9.8, 3.8, 0.36), (2.55, 19.0, 5.8), (4600, 3))
    x, y, z = drops.T
    exposed = (x < -4) | ((x > -0.58) & (y < 8.4))
    in_cab = (z <= 1.7) & (np.abs(x - cab_x) < 1.8) & (np.abs(y - cab_y) <= 2.6)
    tips = drops[exposed & ~in_cab]
    n = len(tips)
    lengths = rng.uniform(0.04, 0.145, (n, 1))
    tails = tips + lengths * (0.14, 0.015, -1)
    radii = rng.uniform(0.001, 0.003, (n, 1)) * (1, 0, 0)
    rain = bpy.data.meshes.new("el_rain")
    rain.from_pydata(np.stack([tips, tails - radii, tails + radii], axis=1).reshape(-1, 3).tolist(),
                     [], np.arange(3 * n).reshape(-1, 3).tolist())
    rain.materials.append(plain_material("rain_glints", (0.37, 0.67, 0.85), 0.27, emission=0.45))
    fixed(rain, 0, 0)

    # A little volume catches the backlight. Like the rain, it disappears on swap.
    mist = mist_material("el_mist", 0.009)
    fixed(box_mesh("el_mist", [(14.0, 28.0, -0.1, 8, 0, mist)]), -4.2, 14.4)


def build_camera():
    data = bpy.data.cameras.new("StageCam_28mm")
    data.lens, data.sensor_width = CAMERA_LENS, 36.0
    data.clip_start, data.clip_end = 0.05, 200.0
    cam = bpy.data.objects.new("StageCam_28mm", data)
    cam.location = CAMERA_AT
    cam.rotation_euler = (Vector(CAMERA_AIM) - Vector(CAMERA_AT)).to_track_quat("-Z", "Y").to_euler()
    cam.lock_location = cam.lock_rotation = cam.lock_scale = (True, True, True)
    bpy.context.scene.collection.objects.link(cam)
    bpy.context.scene.camera = cam


# --------------------------------------------------------------------- pipeline

def build(out, samples=48, cpu=True):
    """Build every set and save the stage to `out`. Nothing is rendered."""
    out = Path(out).expanduser().resolve()
    bpy.ops.wm.read_factory_settings(use_empty=True)
    preferences = bpy.context.preferences.filepaths
    preferences.save_version = 0
    preferences.file_preview_type = "NONE"      # a camera thumbnail would need the GPU
    LIBRARY.clear()
    PLACED.clear()

    # These must exist before any import, so they own the plain slot names.
    for slot in swap_stage.SWAP_SLOTS:
        bpy.data.materials.new(slot).use_fake_user = True
        swap_stage.set_slot(slot, None)
    for slot, slug in STATIC_SLOTS.items():
        static_patina(slot, slug)

    shell = [build_architecture(), build_street()]
    for build_set in (build_office, build_apartment, build_diner, build_restaurant,
                      build_precinct, build_alley, build_el_underpass):
        build_set()
    build_camera()
    check_layout()

    for coll in shell:      # locked: not selectable, not movable
        for ob in coll.objects:
            ob.hide_select = True
            ob.lock_location = ob.lock_rotation = ob.lock_scale = (True, True, True)
    for mesh in LIBRARY.values():
        mesh.use_fake_user = False
    bpy.data.orphans_purge(do_local_ids=True, do_linked_ids=True, do_recursive=True)

    swap_stage.setup_render(samples, cpu)
    swap_stage.apply_preset("office")
    # Save under a temporary name first, so nobody ever opens a half-written stage.
    out.parent.mkdir(parents=True, exist_ok=True)
    partial = out.with_name(f".{out.stem}.{os.getpid()}.blend")
    try:
        bpy.ops.wm.save_as_mainfile(filepath=str(partial))
        bpy.ops.file.make_paths_relative()      # keeps the Patina maps linked if the repo moves
        bpy.ops.wm.save_as_mainfile(filepath=str(partial), compress=True)
        os.replace(partial, out)
    finally:
        partial.unlink(missing_ok=True)
    print(f"[save] {out}")
    return out


def main():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    ap = argparse.ArgumentParser(prog="build_soundstage.py")
    ap.add_argument("--out", type=Path, default=swap_stage.STAGE_BLEND, help="where to save the .blend")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--render", action="store_true", help="also render every preset and the contact sheet")
    mode.add_argument("--no-render", "--skip-render", action="store_true", help="only build (the default)")
    ap.add_argument("--samples", type=int, default=48)
    ap.add_argument("--cpu", action="store_true", help="skip the GPU when rendering")
    args = ap.parse_args(argv)
    if args.out.suffix != ".blend":
        ap.error("--out must end in .blend")

    # Looking for a GPU wakes its driver, so a build without renders never does.
    build(args.out, args.samples, args.cpu or not args.render)
    if not args.render:
        return
    RENDERS.mkdir(parents=True, exist_ok=True)
    for name in ORDER:
        swap_stage.apply_preset(name)
        swap_stage.render_still(RENDERS / f"preset_{name}.png")
    make_sheet({name: swap_stage.PRESETS[name]["title"] for name in ORDER})
    print(f"[done] soundstage built and all {len(ORDER)} presets rendered")


if __name__ == "__main__":
    main()
