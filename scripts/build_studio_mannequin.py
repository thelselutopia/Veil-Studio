#!/usr/bin/env python3
"""Build the Core actor: an articulated beechwood artist mannequin on the Mixamo bone hierarchy.

    blender -b --factory-startup --python-exit-code 1 -P scripts/build_studio_mannequin.py
    blender -b --factory-startup --python-exit-code 1 -P scripts/build_studio_mannequin.py -- --verify

Everything is generated here, wood grain included, so the model carries no third-party work.
Character axes in metres: left +X, forward -Y, up +Z, feet on Z = 0, arms out in a T-pose.
Each turned piece is its own closed surface and follows exactly one bone, like the wooden original,
so poses open the joints around the brass balls instead of stretching the wood.
"""
import argparse
import json
import math
import subprocess
import sys
import tempfile
from pathlib import Path

import bpy
import numpy as np
from mathutils import Vector

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from stage import pose_lib  # noqa: E402

SLUG = "studio_mannequin"
OUT = ROOT / "assets/cast" / SLUG
PREFIX = "mixamorig:"
HEIGHT = 1.75
WOOD, BRASS, INK = range(3)
X, Y, Z = Vector((1, 0, 0)), Vector((0, 1, 0)), Vector((0, 0, 1))


# ---------------------------------------------------------------- skeleton

def skeleton():
    """{bone: (parent, joint position)} for the 65 bones of a standard Mixamo character."""
    bones = {
        "Hips": (None, (0, 0, 0.955)),
        "Spine": ("Hips", (0, 0, 1.050)),
        "Spine1": ("Spine", (0, 0, 1.165)),
        "Spine2": ("Spine1", (0, 0, 1.270)),
        "Neck": ("Spine2", (0, 0, 1.462)),
        "Head": ("Neck", (0, 0, 1.532)),
        "HeadTop_End": ("Head", (0, 0, HEIGHT)),
    }
    for side, s in (("Left", 1), ("Right", -1)):
        def add(name, parent, x, y, z, side=side, s=s):
            bones[side + name] = (parent if parent in bones else side + parent, (s * x, y, z))

        add("Shoulder", "Spine2", 0.050, 0, 1.405)
        add("Arm", "Shoulder", 0.185, 0, 1.405)
        add("ForeArm", "Arm", 0.450, 0, 1.405)
        add("Hand", "ForeArm", 0.695, 0, 1.405)
        for finger, joints in fingers().items():
            parent = "Hand"
            for number, joint in enumerate(joints, 1):
                add(f"Hand{finger}{number}", parent, *joint)
                parent = f"Hand{finger}{number}"
        add("UpLeg", "Hips", 0.092, 0, 0.900)
        add("Leg", "UpLeg", 0.092, -0.004, 0.495)
        add("Foot", "Leg", 0.092, 0.012, 0.088)
        add("ToeBase", "Foot", 0.092, -0.112, 0.026)
        add("Toe_End", "ToeBase", 0.092, -0.180, 0.026)
    return bones


def fingers():
    """Joint positions of the left hand, palm down with the thumb forward. The fourth is the tip."""
    rows = {"Thumb": [(0.720 + 0.0235 * i, -0.031 - 0.0125 * i, 1.396 - 0.003 * i) for i in range(4)]}
    for name, y, length in (("Index", -0.027, 0.076), ("Middle", -0.009, 0.084),
                            ("Ring", 0.009, 0.077), ("Pinky", 0.026, 0.060)):
        rows[name] = [(0.788 + length * t, y, 1.405) for t in (0, 0.42, 0.72, 1)]
    return rows


# ---------------------------------------------------------------- turned pieces

class Builder:
    """Collects closed lofts, one bone and one material per piece."""

    def __init__(self):
        self.points, self.faces, self.uvs, self.slots, self.owners = [], [], [], [], []
        self.pieces = 0

    def loft(self, bone, slot, rings, segments=24, floor=None):
        """Close a surface over rings of (centre, half axis u, half axis v). The end rings are poles."""
        first = len(self.points)
        rows, travelled = [], 0.0
        for index, (centre, u, v) in enumerate(rings):
            centre = Vector(centre)
            pole = index in (0, len(rings) - 1)
            row = []
            for k in range(1 if pole else segments):
                angle = math.tau * k / segments
                point = centre if pole else centre + u * math.cos(angle) + v * math.sin(angle)
                if floor is not None:
                    point = Vector((point.x, point.y, max(point.z, floor)))
                row.append(len(self.points))
                self.points.append(tuple(point))
            if index:
                travelled += (centre - Vector(rings[index - 1][0])).length
            rows.append((row, travelled))
        # Every piece starts elsewhere on the plank, so neighbours never share a grain pattern.
        shift = (self.pieces * 0.37) % 1
        for (a, va), (b, vb) in zip(rows, rows[1:]):
            for k in range(segments):
                n, u0, u1 = (k + 1) % segments, k / segments + shift, (k + 1) / segments + shift
                va_, vb_ = va * 1.6 + shift, vb * 1.6 + shift
                if len(a) == 1:
                    face, uv = (a[0], b[n], b[k]), ((u0, va_), (u1, vb_), (u0, vb_))
                elif len(b) == 1:
                    face, uv = (a[k], a[n], b[0]), ((u0, va_), (u1, va_), (u0, vb_))
                else:
                    face = (a[k], a[n], b[n], b[k])
                    uv = ((u0, va_), (u1, va_), (u1, vb_), (u0, vb_))
                self.faces.append(face)
                self.uvs.extend(uv)
                self.slots.append(slot)
        self.owners.append((bone, first, len(self.points)))
        self.pieces += 1

    def turned(self, bone, start, end, profile, slot=WOOD, side=None, flat=1.0, segments=24):
        """A lathe piece from start to end. The profile lists (fraction, radius), flat squeezes the depth."""
        start, end = Vector(start), Vector(end)
        axis = (end - start).normalized()
        u = side or (X if abs(axis.dot(X)) < 0.7 else Y)
        u = (u - axis * u.dot(axis)).normalized()
        v = axis.cross(u)
        rings = [(start, u, v)]
        rings += [(start.lerp(end, t), u * r, v * r * flat) for t, r in smooth(profile)]
        self.loft(bone, slot, rings + [(end, u, v)], segments)

    def ball(self, bone, centre, radius, slot=BRASS, segments=20):
        centre = Vector(centre)
        rings = [(centre + Z * radius * -math.cos(math.pi * i / 12),
                  X * radius * math.sin(math.pi * i / 12), Y * radius * math.sin(math.pi * i / 12))
                 for i in range(13)]
        self.loft(bone, slot, rings, segments)


def smooth(profile, steps=4):
    """Catmull-Rom through the profile, with the ends rounded over like sanded wood."""
    knots = [profile[0], *profile, profile[-1]]
    out = []
    for a, b, c, d in zip(knots, knots[1:], knots[2:], knots[3:]):
        for i in range(steps):
            t = i / steps
            radius = 0.5 * (2 * b[1] + (c[1] - a[1]) * t + (2 * a[1] - 5 * b[1] + 4 * c[1] - d[1]) * t * t
                            + (3 * b[1] - a[1] - 3 * c[1] + d[1]) * t ** 3)
            out.append((b[0] + (c[0] - b[0]) * t, max(radius, 0.001)))
    out.append(profile[-1])
    span, (t0, r0), (t1, r1) = 0.018, out[0], out[-1]
    inner = [(t, r) for t, r in out if t0 + span < t < t1 - span]
    ease = [(1 - math.cos(math.pi / 2 * k / 3), math.sin(math.pi / 2 * k / 3)) for k in (1, 2)]
    return ([(t0, r0 * 0.72)] + [(t0 + span * a, r0 * (0.72 + 0.28 * b)) for a, b in ease] + inner
            + [(t1 - span * a, r1 * (0.72 + 0.28 * b)) for a, b in reversed(ease)] + [(t1, r1 * 0.72)])


def head_point(angle, height, lift=0.0):
    """A point on the head. Angle 0 faces forward, height runs from 0 (chin) to 1 (crown)."""
    base, top = 1.548, HEIGHT
    polar = math.pi * (1 - height)
    wide = math.sin(polar) ** 0.86
    # Narrow towards the jaw, and push the chin forward.
    jaw = 0.70 + 0.30 * min(1.0, height / 0.55) ** 0.8
    z = base + (top - base) * (1 + math.cos(polar)) / 2
    centre_y = -0.016 * (1 - height)
    rx, ry = (0.074 * wide * jaw + lift), (0.092 * wide * (0.82 + 0.18 * jaw) + lift)
    return Vector((rx * math.sin(angle), centre_y - ry * math.cos(angle), z))


def build_head(b):
    rings = []
    for i in range(25):
        h = i / 24
        front, left = head_point(0, h), head_point(math.pi / 2, h)
        back = head_point(math.pi, h)
        centre = (front + back) / 2
        rings.append((centre, X * left.x, Y * (back.y - front.y) / 2))
    b.loft("Head", WOOD, rings, 32)
    # Two inlaid guide lines, as drawn on a construction head. They show where the actor is looking.
    paths = ([head_point(0, 0.12 + 0.76 * i / 24) for i in range(25)],
             [head_point(math.radians(-68 + 136 * i / 24), 0.56) for i in range(25)])
    for path, across in zip(paths, (X, Z)):
        rings = []
        for i, point in enumerate(path):
            along = (path[min(i + 1, 24)] - path[max(i - 1, 0)]).normalized()
            out = along.cross(across).normalized()
            taper = max(0.0, math.sin(math.pi * i / 24)) ** 0.35
            rings.append((point, across * 0.0019 * taper, out * 0.0013 * taper))
        b.loft("Head", INK, rings, 8)


def build_parts(joints):
    b = Builder()
    at = {name: Vector(position) for name, (_, position) in joints.items()}

    # Torso, bottom to top. Radii are half widths, flat gives the depth.
    b.turned("Hips", (0, 0, 0.868), (0, 0, 1.040),
             [(0, 0.050), (0.20, 0.092), (0.50, 0.126), (0.80, 0.118), (1, 0.084)], flat=0.72, segments=32)
    b.ball("Spine", at["Spine"], 0.064)
    b.turned("Spine", (0, 0, 1.066), (0, 0, 1.178),
             [(0, 0.082), (0.35, 0.103), (0.70, 0.106), (1, 0.088)], flat=0.70, segments=32)
    b.ball("Spine1", (0, 0, 1.186), 0.066)
    b.turned("Spine2", (0, 0, 1.196), (0, 0, 1.452),
             [(0, 0.092), (0.20, 0.122), (0.50, 0.148), (0.76, 0.150), (0.90, 0.112), (1, 0.052)],
             flat=0.66, segments=32)
    b.ball("Neck", at["Neck"], 0.036)
    b.turned("Neck", (0, 0, 1.474), (0, 0, 1.532), [(0, 0.037), (0.5, 0.034), (1, 0.036)])
    b.ball("Head", (0, 0, 1.544), 0.034)
    build_head(b)

    for side, s in (("Left", 1), ("Right", -1)):
        def joint(name, side=side):
            return at[side + name]

        def between(first, second, a, c):
            return joint(first).lerp(joint(second), a), joint(first).lerp(joint(second), c)

        b.ball(side + "Arm", joint("Arm"), 0.045)
        b.turned(side + "Arm", *between("Arm", "ForeArm", 0.11, 0.91),
                 [(0, 0.038), (0.10, 0.045), (0.14, 0.042), (0.18, 0.046), (0.45, 0.046), (0.80, 0.035),
                  (0.90, 0.036), (0.93, 0.033), (1, 0.032)])
        b.ball(side + "ForeArm", joint("ForeArm"), 0.034)
        b.turned(side + "ForeArm", *between("ForeArm", "Hand", 0.09, 0.92),
                 [(0, 0.031), (0.10, 0.036), (0.30, 0.040), (0.60, 0.034), (0.86, 0.025), (0.90, 0.028), (1, 0.025)])
        b.ball(side + "Hand", joint("Hand"), 0.024)
        # Palm: broad along Y, thin in height, with the finger roots inside its far edge.
        b.turned(side + "Hand", joint("Hand") + X * s * 0.014, joint("Hand") + X * s * 0.095,
                 [(0, 0.023), (0.30, 0.036), (0.75, 0.041), (1, 0.037)], side=Y, flat=0.36)
        for finger in fingers():
            radius = {"Thumb": 0.0108, "Pinky": 0.0078}.get(finger, 0.0088)
            for n in (1, 2, 3):
                name = f"Hand{finger}{n}"
                start, end = joint(name), joint(f"Hand{finger}{n + 1}")
                back = (end - start).normalized() * radius * 0.45
                r = radius * (1 - 0.07 * (n - 1))
                b.turned(side + name, start - back, end + back * (0.3 if n < 3 else 0),
                         [(0, r * 0.80), (0.25, r), (0.75, r * 0.96), (1, r * 0.72)], segments=12)

        b.ball(side + "UpLeg", joint("UpLeg"), 0.058)
        b.turned(side + "UpLeg", *between("UpLeg", "Leg", 0.10, 0.915),
                 [(0, 0.054), (0.08, 0.063), (0.115, 0.060), (0.15, 0.066), (0.35, 0.068), (0.75, 0.050),
                  (0.90, 0.047), (0.93, 0.043), (1, 0.042)])
        b.ball(side + "Leg", joint("Leg"), 0.044)
        b.turned(side + "Leg", *between("Leg", "Foot", 0.075, 0.915),
                 [(0, 0.040), (0.08, 0.044), (0.28, 0.053), (0.60, 0.040), (0.88, 0.029), (0.92, 0.033), (1, 0.030)])
        b.ball(side + "Foot", joint("Foot"), 0.030)

        # The foot is a flat-soled wedge. The toe cap is separate and turns about the ball of the foot.
        x = s * 0.092
        sole = [(0.066, 0.004, 0.022), (0.062, 0.020, 0.028), (0.044, 0.032, 0.034), (0.010, 0.036, 0.036),
                (-0.040, 0.040, 0.031), (-0.085, 0.044, 0.024), (-0.106, 0.042, 0.021), (-0.110, 0.030, 0.019)]
        toe = [(-0.108, 0.028, 0.019), (-0.112, 0.041, 0.021), (-0.140, 0.040, 0.019), (-0.165, 0.032, 0.016),
               (-0.180, 0.018, 0.013), (-0.184, 0.005, 0.012)]
        for bone, rows in (("Foot", sole), ("ToeBase", toe)):
            rings = [((x, y, h), X * w, Z * h * 1.12) for y, w, h in rows]
            b.loft(side + bone, WOOD, [((x, rows[0][0] + 0.001, rows[0][2]), X, Z), *rings,
                                       ((x, rows[-1][0] - 0.001, rows[-1][2]), X, Z)], 24, floor=0.0)
    return b


# ---------------------------------------------------------------- materials

def noise(rng, size, across, along):
    """Tileable noise with separate frequency limits across and along the grain."""
    fy, fx = np.meshgrid(np.fft.fftfreq(size) * size, np.fft.fftfreq(size) * size, indexing="ij")
    keep = np.exp(-(fx / across) ** 2 - (fy / along) ** 2)
    field = np.fft.ifft2(np.fft.fft2(rng.standard_normal((size, size))) * keep).real
    return field / field.std()


def wood_image(size=512):
    rng = np.random.default_rng(1750)
    broad, fine, fleck = noise(rng, size, 5, 1.6), noise(rng, size, 90, 3), noise(rng, size, 130, 26)
    rings = np.sin(math.tau * 7 * np.linspace(0, 1, size, endpoint=False)[None, :] + 1.5 * broad)
    tone = 0.10 * rings + 0.055 * broad + 0.045 * fine - 0.13 * np.clip(fleck - 1.7, 0, 1.5)
    base, dark = np.array([0.80, 0.585, 0.375]), np.array([0.50, 0.30, 0.155])
    mix = np.clip(0.30 - tone, 0, 1)[..., None]
    pixels = np.ones((size, size, 4), dtype=np.float32)
    pixels[..., :3] = base * (1 - mix) + dark * mix
    image = bpy.data.images.new("beechwood", size, size)
    image.pixels.foreach_set(pixels.ravel())
    image.pack()
    return image


def materials():
    made = []
    for name, color, metal, rough in (("Beechwood", None, 0.0, 0.46), ("Brass", (0.72, 0.45, 0.16), 1.0, 0.28),
                                      ("Guide Line", (0.045, 0.028, 0.018), 0.0, 0.6)):
        mat = bpy.data.materials.new(name)
        mat.use_nodes = True
        shader = next(n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
        shader.inputs["Metallic"].default_value = metal
        shader.inputs["Roughness"].default_value = rough
        if color:
            shader.inputs["Base Color"].default_value = (*color, 1)
        else:
            texture = mat.node_tree.nodes.new("ShaderNodeTexImage")
            texture.image = wood_image()
            mat.node_tree.links.new(texture.outputs["Color"], shader.inputs["Base Color"])
        made.append(mat)
    return made


# ---------------------------------------------------------------- scene and export

def build():
    joints = skeleton()
    parts = build_parts(joints)
    mesh = bpy.data.meshes.new("StudioMannequin")
    mesh.from_pydata(parts.points, [], parts.faces)
    layer = mesh.uv_layers.new(name="UVMap")
    layer.data.foreach_set("uv", [value for uv in parts.uvs for value in uv])
    mesh.polygons.foreach_set("material_index", parts.slots)
    mesh.polygons.foreach_set("use_smooth", [True] * len(parts.faces))
    for mat in materials():
        mesh.materials.append(mat)
    if mesh.validate(verbose=True):
        raise RuntimeError("The mannequin mesh needed repairs")
    outward(mesh)
    body = bpy.data.objects.new("StudioMannequin", mesh)

    armature = bpy.data.objects.new("Armature", bpy.data.armatures.new("Armature"))
    for ob in (armature, body):
        bpy.context.scene.collection.objects.link(ob)
    bpy.context.view_layer.objects.active = armature
    bpy.ops.object.mode_set(mode="EDIT")
    children = {}
    for name, (parent, position) in joints.items():
        children.setdefault(parent, []).append(position)
    for name, (parent, position) in joints.items():
        bone = armature.data.edit_bones.new(PREFIX + name)
        bone.head = position
        if parent:
            bone.parent = armature.data.edit_bones[PREFIX + parent]
        # Tails aim at the only child. Branches and tips continue away from their parent.
        ahead = children.get(name, [])
        back = Vector(position) - Vector(joints[parent][1]) if parent else Z * 0.1
        bone.tail = ahead[0] if len(ahead) == 1 else Vector(position) + back.normalized() * max(back.length / 2, 0.01)
    bpy.ops.object.mode_set(mode="OBJECT")

    for bone, first, last in parts.owners:
        group = body.vertex_groups.get(PREFIX + bone) or body.vertex_groups.new(name=PREFIX + bone)
        group.add(range(first, last), 1.0, "REPLACE")
    body.parent = armature
    body.modifiers.new("Armature", "ARMATURE").object = armature
    bpy.context.view_layer.update()
    return armature, body, parts


def outward(mesh):
    """Turn every closed piece the right way out."""
    import bmesh
    bm = bmesh.new()
    bm.from_mesh(mesh)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    if any(not edge.is_manifold for edge in bm.edges):
        raise RuntimeError("The mannequin has open or non-manifold edges")
    if any(face.calc_area() < 1e-12 for face in bm.faces):
        raise RuntimeError("The mannequin has collapsed faces")
    bm.to_mesh(mesh)
    bm.free()


def export(armature, body):
    bpy.ops.object.select_all(action="DESELECT")
    armature.select_set(True)
    body.select_set(True)
    bpy.ops.export_scene.gltf(
        filepath=str(OUT / f"{SLUG}.glb"), export_format="GLB", use_selection=True, export_yup=True,
        export_skins=True, export_def_bones=False, export_animations=False, export_image_format="JPEG",
        export_image_quality=88, export_extras=False, export_cameras=False, export_lights=False)


def import_actor():
    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=str(OUT / f"{SLUG}.glb"), disable_bone_shape=True)
    added = set(bpy.data.objects) - before
    return next(o for o in added if o.type == "ARMATURE"), [o for o in added if o.type == "MESH"]


def posed_points(meshes):
    bpy.context.view_layer.update()
    deps = bpy.context.evaluated_depsgraph_get()
    return [ob.matrix_world @ v.co for ob in (m.evaluated_get(deps) for m in meshes) for v in ob.data.vertices]


# ---------------------------------------------------------------- checks

def verify():
    """Reload the exported GLB and drive it with the same pose code as the Scene Composer."""
    bpy.ops.wm.read_factory_settings(use_empty=True)
    armature, meshes = import_actor()
    names = {bone.name for bone in armature.data.bones}
    assert names == {PREFIX + name for name in skeleton()}, "bone names changed on export"
    for mesh in meshes:
        assert all(abs(sum(g.weight for g in v.groups) - 1) < 1e-4 for v in mesh.data.vertices), "bad weights"
    rest = posed_points(meshes)
    top, floor = max(p.z for p in rest), min(p.z for p in rest)
    assert abs(top - HEIGHT) < 0.005 and abs(floor) < 0.005, (floor, top)

    def joint(name):
        return armature.matrix_world @ armature.pose.bones[PREFIX + name].head

    for pose in pose_lib.POSES:
        pose_lib.apply_pose(armature, pose, 20, 10)
        points = posed_points(meshes)
        assert all(math.isfinite(c) for p in points for c in p), pose
        assert max((a - b).length for a, b in zip(points, rest)) > 0.05, f"{pose} did not move the mesh"
        # Poses only rotate joints, so every limb must keep its length.
        for a, b in (("LeftArm", "LeftForeArm"), ("RightForeArm", "RightHand"), ("LeftUpLeg", "LeftLeg")):
            now, bind = (joint(a) - joint(b)).length, (Vector(skeleton()[a][1]) - Vector(skeleton()[b][1])).length
            assert abs(now - bind) < 1e-3, (pose, a, b)
        size = [max(p[i] for p in points) - min(p[i] for p in points) for i in range(3)]
        if pose == "standing_idle":
            assert joint("LeftHand").z < joint("LeftForeArm").z < joint("LeftArm").z
            assert size[0] < 0.75 and size[2] > 1.70
        elif pose == "pointing":
            assert joint("RightHand").y < joint("RightArm").y - 0.4
            assert abs(joint("RightHand").z - joint("RightArm").z) < 0.1
        elif pose == "sitting_upright":
            assert joint("LeftLeg").y < joint("LeftUpLeg").y - 0.3 and size[2] < 1.45
        elif pose == "lying_down":
            assert size[2] < 0.5
        print(f"POSE OK {pose:18s} size {' x '.join(f'{n:.2f}' for n in size)} m")
    pose_lib.apply_pose(armature, "standing_idle")


# ---------------------------------------------------------------- thumbnails

def look_at(ob, target):
    ob.rotation_euler = (Vector(target) - ob.location).to_track_quat("-Z", "Y").to_euler()


def studio(size):
    scene = bpy.context.scene
    scene.render.engine = "BLENDER_EEVEE"
    scene.render.resolution_x = scene.render.resolution_y = size
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    scene.eevee.taa_render_samples = 48
    scene.view_settings.view_transform = "AgX"
    world = bpy.data.worlds.new("Studio")
    scene.world = world
    world.use_nodes = True
    background = next(n for n in world.node_tree.nodes if n.type == "BACKGROUND")
    background.inputs["Color"].default_value = (0.055, 0.062, 0.075, 1)
    # A swept backdrop: the floor curves up into the wall behind the actor and all around it.
    profile = [(0, 0), (3.2, 0)] + [(3.2 + 1.6 * math.sin(a), 1.6 - 1.6 * math.cos(a))
                                    for a in (math.pi / 2 * i / 10 for i in range(1, 11))] + [(4.8, 6)]
    points, faces, count = [], [], 64
    for radius, z in profile[1:]:
        points += [(radius * math.cos(math.tau * k / count), radius * math.sin(math.tau * k / count), z)
                   for k in range(count)]
    faces.append(tuple(range(count)))
    for r in range(len(profile) - 2):
        faces += [(r * count + k, r * count + (k + 1) % count, (r + 1) * count + (k + 1) % count, (r + 1) * count + k)
                  for k in range(count)]
    mesh = bpy.data.meshes.new("Backdrop")
    mesh.from_pydata(points, [], faces)
    mesh.polygons.foreach_set("use_smooth", [len(f) == 4 for f in faces])
    paint = bpy.data.materials.new("Backdrop")
    paint.use_nodes = True
    shader = next(n for n in paint.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
    shader.inputs["Base Color"].default_value = (0.085, 0.095, 0.115, 1)
    shader.inputs["Roughness"].default_value = 0.85
    mesh.materials.append(paint)
    scene.collection.objects.link(bpy.data.objects.new("Backdrop", mesh))
    camera = bpy.data.objects.new("Camera", bpy.data.cameras.new("Camera"))
    camera.data.lens = 70
    scene.collection.objects.link(camera)
    scene.camera = camera
    lights = []
    for angle, distance, height, power, width, color in (
            (-38, 2.6, 2.7, 120, 1.3, (1.0, 0.93, 0.84)), (62, 2.8, 1.6, 34, 1.8, (0.80, 0.88, 1.0)),
            (165, 2.4, 2.5, 130, 0.9, (1.0, 0.97, 0.92))):
        light = bpy.data.objects.new("Light", bpy.data.lights.new("Light", "AREA"))
        light.data.energy, light.data.size, light.data.color = power, width, color
        scene.collection.objects.link(light)
        lights.append((light, angle, distance, height))
    return camera, lights


def shoot(camera, lights, path, azimuth, target=(0, 0, 0.88), distance=3.95, height=1.35):
    """Azimuth 0 looks at the face, 90 at the actor's left side. The lights travel with the camera."""
    def around(angle, radius, z):
        a = math.radians(angle)
        return Vector((radius * math.sin(a), -radius * math.cos(a), z))

    camera.location = around(azimuth, distance, height)
    look_at(camera, target)
    for light, angle, radius, z in lights:
        light.location = around(azimuth + angle, radius, z)
        look_at(light, (0, 0, 1.0))
    bpy.context.scene.render.filepath = str(path)
    bpy.ops.render.render(write_still=True)


def thumbnails():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    armature, meshes = import_actor()
    root = bpy.data.objects.new("Root", None)
    bpy.context.scene.collection.objects.link(root)
    armature.parent = root

    def pose(name, yaw=0, pitch=0):
        root.location.z = 0
        pose_lib.apply_pose(armature, name, yaw, pitch)
        root.location.z = -min(p.z for p in posed_points(meshes))

    camera, lights = studio(1024)
    pose("standing_idle", 12, 0)
    shoot(camera, lights, OUT / f"{SLUG}_iso.png", 28)
    # Front, side, back, and a pose that shows the joints at work.
    bpy.context.scene.render.resolution_x = bpy.context.scene.render.resolution_y = 512
    with tempfile.TemporaryDirectory() as folder:
        tiles = []
        for index, (name, azimuth) in enumerate((("standing_idle", 0), ("standing_idle", 90),
                                                 ("standing_idle", 180), ("pointing", -42))):
            pose(name)
            path = Path(folder) / f"{index}.png"
            shoot(camera, lights, path, azimuth)
            image = bpy.data.images.load(str(path))
            tiles.append(np.array(image.pixels[:], dtype=np.float32).reshape(512, 512, 4))
    # Image rows run bottom to top.
    sheet = np.vstack((np.hstack(tiles[2:]), np.hstack(tiles[:2])))
    image = bpy.data.images.new("quad", 1024, 1024, alpha=False)
    image.pixels.foreach_set(sheet.ravel())
    image.filepath_raw = str(OUT / f"{SLUG}_quad.png")
    image.file_format = "PNG"
    image.save()
    subprocess.run([sys.executable if "python" in Path(sys.executable).name else "python3",
                    str(ROOT / "scripts/strip_png_metadata.py"), "--in-place", str(OUT)], check=True)


def write_meta(body, parts):
    points = [v.co for v in body.data.vertices]
    low, high = ([round(f(p[i] for p in points), 4) for i in range(3)] for f in (min, max))
    here = f"assets/cast/{SLUG}/{SLUG}"
    meta = {
        "slug": SLUG, "group": "cast", "title": "Studio Artist Mannequin",
        "category": "cast", "collection": "cast", "cast_group": "generic_npcs",
        "summary": "Articulated artist's mannequin in turned beechwood with brass ball joints. "
                   "A neutral stand-in for any actor, in any genre.",
        "source": "blender", "rigged": True, "rig": "mixamo", "height_m": HEIGHT,
        "features": ["procedural_mesh", "turned_segments", "mixamo_rig", "rigid_skin"],
        "watertight": True, "non_manifold_edges": 0, "boundary_edges": 0,
        "part_count": parts.pieces, "bone_count": len(skeleton()),
        "vertex_count": len(points), "face_count": len(body.data.polygons),
        "bbox_min": low, "bbox_max": high,
        "dimensions_m": [round(b - a, 3) for a, b in zip(low, high)],
        "files": {"glb": f"{here}.glb", "iso_png": f"{here}_iso.png", "quad_png": f"{here}_quad.png"},
        "glb_bytes": (OUT / f"{SLUG}.glb").stat().st_size,
    }
    (OUT / f"{SLUG}_meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: meta[k] for k in ("glb_bytes", "vertex_count", "face_count", "part_count", "bone_count",
                                           "dimensions_m")}))


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--verify", action="store_true", help="only check the GLB that is already there")
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else [])
    if not args.verify:
        bpy.ops.wm.read_factory_settings(use_empty=True)
        OUT.mkdir(parents=True, exist_ok=True)
        armature, body, parts = build()
        export(armature, body)
        write_meta(body, parts)
        thumbnails()
    verify()


main()
