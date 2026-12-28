"""Veil Studio - Draped Trenchcoat Rack (Blender 5.3, procedural bmesh + Cycles PBR).

Run:  blender -b --factory-startup --python-exit-code 1 -P build_draped_trenchcoat_rack.py

Front faces -Y, Z is up, 1 unit = 1 m, origin on the floor under the pole.
Every solid is closed by construction. The script raises (exit code 1) if a part is not
watertight, not grounded, or outside the face / file size budget.
Colour lives in a vertex colour attribute ("Col") so Cycles and the GLB show the same thing.
"""
import json
import math
import os
import struct
import tempfile
import sys
from pathlib import Path

import bmesh
import bpy
import numpy as np
from mathutils import Matrix, Vector, noise

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
from organic_kit import box_uv, image, spectral

SLUG = "draped_trenchcoat_rack"
TITLE = "Draped Noir Trenchcoat Rack"
SUMMARY = ("Bentwood and brass coat stand with a belted wool detective trenchcoat hanging from "
           "its front hook in deep natural folds, and a pinched-crown fedora resting on top.")
FEATURES = ["procedural_bmesh", "sculpted_cloth", "vertex_color_pbr"]
FIT = (None, None, 1.82)      # None = follow the uniform height scale
RECENTER = False              # keep the pole on the origin
VIEW = dict(iso=(34, 14), quad_el=7, exposure=0.55)

OUT = os.path.dirname(os.path.abspath(__file__))
REL = f"assets/organic/{SLUG}"
FACE_RANGE = (8_000, 90_000)
MAX_GLB = 15 * 1024 * 1024
TAU = math.tau


# ============================================================== mesh kit
def smooth01(a, b, x):
    t = np.clip((x - a) / (b - a), 0.0, 1.0)
    return t * t * (3 - 2 * t)


def curve1d(xs, ys, x):
    """Smooth cubic through (xs, ys); xs ascending; x scalar or array."""
    xs, ys = np.asarray(xs, float), np.asarray(ys, float)
    m = np.gradient(ys, xs)
    i = np.clip(np.searchsorted(xs, x) - 1, 0, len(xs) - 2)
    h = xs[i + 1] - xs[i]
    t = np.clip((x - xs[i]) / h, 0.0, 1.0)
    t2, t3 = t * t, t * t * t
    return ((2 * t3 - 3 * t2 + 1) * ys[i] + (t3 - 2 * t2 + t) * h * m[i]
            + (3 * t2 - 2 * t3) * ys[i + 1] + (t3 - t2) * h * m[i + 1])


def catmull(pts, n):
    p = np.asarray(pts, float)
    t, k = np.linspace(0, len(p) - 1, n), np.arange(len(p))
    return np.stack([curve1d(k, p[:, c], t) for c in range(p.shape[1])], axis=1)


def unit(v):
    return v / np.maximum(np.linalg.norm(v, axis=-1, keepdims=True), 1e-12)


def nz(p, scale, seed=0.0):
    return noise.noise((p[0] * scale + seed, p[1] * scale - seed, p[2] * scale + 1.7 * seed))


def loft(rings, closed=False):
    """Skin equal-length rings; open lofts get n-gon caps, closed ones join up."""
    rings = np.asarray(rings, float)
    m, n = rings.shape[:2]
    faces = []
    for i in range(m if closed else m - 1):
        a, b = i * n, ((i + 1) % m) * n
        for k in range(n):
            k2 = (k + 1) % n
            faces.append((a + k, a + k2, b + k2, b + k))
    if not closed:
        faces.append(tuple(reversed(range(n))))
        faces.append(tuple(range((m - 1) * n, m * n)))
    return rings.reshape(-1, 3), faces


def tube(path, radius, seg=12, closed=False):
    """Round tube along a path using parallel-transported frames."""
    p = np.asarray(path, float)
    m = len(p)
    t = (np.roll(p, -1, 0) - np.roll(p, 1, 0)) if closed else np.gradient(p, axis=0)
    t = unit(t)
    ref = np.array([0.0, 0, 1]) if abs(t[0][2]) < 0.9 else np.array([1.0, 0, 0])
    nrm = [unit(ref - t[0] * ref.dot(t[0]))]
    for i in range(1, m):
        nrm.append(unit(nrm[-1] - t[i] * nrm[-1].dot(t[i])))
    twist = 0.0
    if closed:
        e = unit(nrm[-1] - t[0] * nrm[-1].dot(t[0]))
        twist = math.atan2(np.cross(e, nrm[0]).dot(t[0]), e.dot(nrm[0]))
    nrm = np.array(nrm)
    bin_ = np.cross(t, nrm)
    r = np.broadcast_to(np.asarray(radius, float), (m,))[:, None, None]
    a = np.linspace(0, TAU, seg, endpoint=False)[None] + (twist * np.arange(m) / m)[:, None]
    rings = p[:, None] + r * (np.cos(a)[..., None] * nrm[:, None] + np.sin(a)[..., None] * bin_[:, None])
    return loft(rings, closed)


def lathe(profile, seg=32):
    """Revolve (r, z) about Z. r == 0 makes a pole, otherwise the open end gets a cap."""
    verts, faces, rows = [], [], []
    for r, z in profile:
        r, z = float(r), float(z)
        s = len(verts)
        if r < 1e-6:
            rows.append([s])
            verts.append((0.0, 0.0, z))
        else:
            rows.append(list(range(s, s + seg)))
            verts += [(r * math.cos(TAU * k / seg), r * math.sin(TAU * k / seg), z) for k in range(seg)]
    for a, b in zip(rows, rows[1:]):
        for k in range(seg):
            k2 = (k + 1) % seg
            if len(a) == 1:
                faces.append((a[0], b[k2], b[k]))
            elif len(b) == 1:
                faces.append((a[k], a[k2], b[0]))
            else:
                faces.append((a[k], a[k2], b[k2], b[k]))
    if len(rows[0]) > 1:
        faces.append(tuple(reversed(rows[0])))
    if len(rows[-1]) > 1:
        faces.append(tuple(rows[-1]))
    return np.array(verts), faces


def shell(p, thick, wrap=False, out=None):
    """Closed cloth sheet from an outer grid p[nu, nv, 3]. Returns verts, faces, cavity."""
    nu, nv = p.shape[:2]
    du = (np.roll(p, -1, 0) - np.roll(p, 1, 0)) if wrap else np.gradient(p, axis=0)
    n = unit(np.cross(du, np.gradient(p, axis=1)))
    if out is not None and float((n * out).sum()) < 0:
        n = -n
    # cavity > 0 inside folds: neighbours sit further out than the point itself
    k = 5
    ext = np.concatenate([p[-k:], p, p[:k]]) if wrap else np.pad(p, ((k, k), (0, 0), (0, 0)), mode="edge")
    avg = sum(ext[j:j + nu] for j in range(2 * k + 1)) / (2 * k + 1)
    cav = ((avg - p) * n).sum(-1).reshape(-1)
    verts = np.concatenate([p.reshape(-1, 3), (p - n * thick).reshape(-1, 3)])
    o = nu * nv
    faces = []
    span = nu if wrap else nu - 1
    for i in range(span):
        i0, i1 = i * nv, ((i + 1) % nu) * nv
        for j in range(nv - 1):
            a, b, c, d = i0 + j, i1 + j, i1 + j + 1, i0 + j + 1
            faces += [(a, b, c, d), (o + a, o + d, o + c, o + b)]
        faces.append((i1, i0, o + i0, o + i1))
        a, b = i0 + nv - 1, i1 + nv - 1
        faces.append((a, b, o + b, o + a))
    if not wrap:
        e = (nu - 1) * nv
        for j in range(nv - 1):
            faces.append((j, j + 1, o + j + 1, o + j))
            faces.append((e + j + 1, e + j, o + e + j, o + e + j + 1))
    return verts, faces, np.concatenate([cav, -cav])


def band(center, out, up, height, thick):
    """Closed strap: rounded rectangular section swept round a loop of points."""
    h, t, b = height / 2, thick / 2, min(height, thick) * 0.28
    sec = [(t, -h + b), (t, h - b), (t - b, h), (-t + b, h), (-t, h - b), (-t, -h + b), (-t + b, -h), (t - b, -h)]
    rings = np.stack([center + out * sx + up * sy for sx, sy in sec], axis=1)
    return loft(rings, closed=True)


def place(verts, mat):
    r = np.array([list(row) for row in mat.to_3x3()])
    return np.asarray(verts) @ r.T + np.array(mat.translation)


def aim(normal, at):
    """Matrix moving local +Z onto `normal` at point `at`."""
    return Matrix.Translation(Vector([float(c) for c in at])) @ \
        Vector([float(c) for c in normal]).to_track_quat("Z", "Y").to_matrix().to_4x4()


def tint(base, verts, amp=0.12, scale=9.0, seed=0.0, cav=None, gain=0.0):
    k = np.array([1 + amp * nz(p, scale, seed) for p in verts])
    if cav is not None:
        k = k * np.clip(1 - gain * cav, 0.35, 1.35)
    return np.clip(np.asarray(base, float) * k[:, None], 0, 1)


class Part:
    """One mesh object / one material, assembled from closed solids."""

    def __init__(self, name, mat, sharp_deg=48.0, tile=None):
        self.name, self.mat, self.sharp = name, mat, math.radians(sharp_deg)
        self.tile = tile
        self.bm = bmesh.new()
        self.col = self.bm.verts.layers.float_color.new("Col")

    def solid(self, verts, faces, color):
        verts = np.asarray(verts, float)
        cols = np.broadcast_to(np.asarray(color, float), (len(verts), 3)).tolist()
        bvs = []
        for p, c in zip(verts.tolist(), cols):
            v = self.bm.verts.new(p)
            v[self.col] = (c[0], c[1], c[2], 1.0)
            bvs.append(v)
        bfs = [self.bm.faces.new([bvs[i] for i in f]) for f in faces]
        bmesh.ops.recalc_face_normals(self.bm, faces=bfs)
        vol = 0.0
        for f in bfs:
            co = [l.vert.co for l in f.loops]
            vol += sum(co[0].dot(co[i].cross(co[i + 1])) for i in range(1, len(co) - 1))
        if vol < 0:
            bmesh.ops.reverse_faces(self.bm, faces=bfs)

    def build(self):
        bm = self.bm
        bad = sum(1 for e in bm.edges if not e.is_manifold) + sum(1 for v in bm.verts if not v.link_faces)
        if bad:
            raise RuntimeError(f"{self.name}: {bad} non-manifold/loose elements")
        for f in bm.faces:
            f.smooth = True
        for e in bm.edges:
            e.smooth = e.calc_face_angle(0.0) < self.sharp
        me = bpy.data.meshes.new(self.name)
        bm.to_mesh(me)
        bm.free()
        if self.tile:
            # The wool sheets and bands are entirely quads. Project at real fabric scale.
            pos = np.empty(3 * len(me.vertices), np.float32)
            indices = np.empty(len(me.loops), np.int32)
            me.vertices.foreach_get("co", pos)
            me.loops.foreach_get("vertex_index", indices)
            uv = box_uv(pos.reshape(-1, 3), indices.reshape(-1, 4), self.tile)
            me.uv_layers.new(name="UVMap").data.foreach_set("uv", uv.astype(np.float32).ravel())
        me.color_attributes.active_color_index = 0
        me.color_attributes.render_color_index = 0
        me.materials.append(self.mat)
        ob = bpy.data.objects.new(self.name, me)
        bpy.context.scene.collection.objects.link(ob)
        return ob


# ============================================================== materials
def material(name, rough, metal=0.0, bump=None, rough_variation=0, **sockets):
    """Principled BSDF fed by the "Col" attribute. bump = (scale_xyz, strength, distance)."""
    m = bpy.data.materials.new(name)
    if m.node_tree is None:
        m.use_nodes = True
    nt = m.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    nt.links.new(bsdf.outputs[0], out.inputs["Surface"])
    col = nt.nodes.new("ShaderNodeVertexColor")
    col.layer_name = "Col"
    nt.links.new(col.outputs["Color"], bsdf.inputs["Base Color"])
    bsdf.inputs["Roughness"].default_value = rough
    bsdf.inputs["Metallic"].default_value = metal
    for key, val in sockets.items():
        bsdf.inputs[key.replace("_", " ")].default_value = val
    if bump:
        scale, strength, dist = bump
        tc = nt.nodes.new("ShaderNodeTexCoord")
        mp = nt.nodes.new("ShaderNodeMapping")
        tx = nt.nodes.new("ShaderNodeTexNoise")
        bp = nt.nodes.new("ShaderNodeBump")
        mp.inputs["Scale"].default_value = scale
        tx.inputs["Scale"].default_value = 1.0
        tx.inputs["Detail"].default_value = 4.0
        bp.inputs["Strength"].default_value = strength
        bp.inputs["Distance"].default_value = dist
        nt.links.new(tc.outputs["Object"], mp.inputs["Vector"])
        nt.links.new(mp.outputs["Vector"], tx.inputs["Vector"])
        nt.links.new(tx.outputs[0], bp.inputs["Height"])
        nt.links.new(bp.outputs["Normal"], bsdf.inputs["Normal"])
    if rough_variation:
        # Pack roughness in the glTF green channel so the nap survives export.
        grain = spectral(256, 46, 0.58, (1.5, 0.85)) + 0.45 * spectral(256, 47, 1.1)
        nap = rough + rough_variation * np.tanh(grain)
        tex = nt.nodes.new("ShaderNodeTexImage")
        tex.image = image(name + "_ORM", np.stack([np.ones_like(nap), nap, np.full_like(nap, metal)], 2), True)
        split = nt.nodes.new("ShaderNodeSeparateColor")
        nt.links.new(tex.outputs["Color"], split.inputs["Color"])
        nt.links.new(split.outputs["Green"], bsdf.inputs["Roughness"])
        nt.links.new(split.outputs["Blue"], bsdf.inputs["Metallic"])
    return m


# ============================================================== the asset
WALNUT = (0.115, 0.042, 0.017)
BRASS = (0.78, 0.50, 0.17)
WOOL = (0.150, 0.113, 0.078)
LINING = (0.075, 0.012, 0.016)
FELT = (0.050, 0.049, 0.054)

CY = -0.255                    # coat axis, in front of the pole
NECK, HEM, WAIST, V_DEPTH, V_ANG = 1.475, 0.42, 0.98, 0.23, 0.90
Z_KEYS = [0.40, 0.60, 0.75, 0.90, 0.98, 1.05, 1.22, 1.34, 1.40, 1.45, 1.48]
A_KEYS = [0.288, 0.252, 0.225, 0.188, 0.158, 0.180, 0.212, 0.200, 0.165, 0.110, 0.073]
B_KEYS = [0.146, 0.130, 0.118, 0.102, 0.088, 0.098, 0.108, 0.100, 0.090, 0.075, 0.061]


def wrap_angle(th):
    return (np.asarray(th) + math.pi) % TAU - math.pi


def neck_line(th):
    """Height of the coat's top edge: level round the back, V at the front."""
    return NECK - V_DEPTH * np.clip(1 - np.abs(wrap_angle(th)) / V_ANG, 0, 1)


def coat_normal(th, z):
    a, b = curve1d(Z_KEYS, A_KEYS, z), curve1d(Z_KEYS, B_KEYS, z)
    return unit(np.stack([np.sin(th) / a, -np.cos(th) / b, np.zeros_like(a)], axis=-1))


def coat(th, z, off=0.0, folds=1.0):
    """Coat surface; th = 0 faces -Y. Overlays reuse it with an offset, so they follow the folds."""
    th, z = np.broadcast_arrays(np.asarray(th, float), np.asarray(z, float))
    a, b = curve1d(Z_KEYS, A_KEYS, z), curve1d(Z_KEYS, B_KEYS, z)
    skirt = smooth01(0.97, 0.46, z)
    chest = smooth01(1.02, 1.18, z) * (1 - smooth01(1.33, 1.45, z))
    f = skirt * 0.024 * (0.62 * np.sin(9 * th + 1.1 * np.sin(4 * z) + 0.6)
                         + 0.42 * np.sin(5 * th - 2.1 + 2.2 * z) + 0.20 * np.sin(17 * th + 4 * z))
    f += 0.0055 * np.exp(-((z - WAIST) / 0.075) ** 2) * np.sin(26 * th + 0.8 * np.sin(5 * th))
    f += chest * 0.0060 * (np.sin(7 * th + 16 * z) + 0.6 * np.sin(4 * th - 11 * z))
    n = coat_normal(th, z)
    base = np.stack([a * np.sin(th), CY - b * np.cos(th), z], axis=-1)
    return base + n * (f * folds + off)[..., None]


def add_cloth(part, p, thick, out, wrap=False, base=WOOL, back=LINING, seed=0.0, gain=55.0):
    v, f, cav = shell(p, thick, wrap, out)
    c = tint(base, v, 0.16, 14, seed, cav, gain)
    half = len(v) // 2
    c[half:] = tint(back, v[half:], 0.10, 14, seed)
    part.solid(v, f, c)


def add_patch(part, th, z, off, thick=0.004, seed=0.0, back=WOOL):
    add_cloth(part, coat(th, z, off), thick, coat_normal(th, z), back=back, seed=seed)


def grid(nu, nv):
    return np.meshgrid(np.linspace(0, 1, nu), np.linspace(0, 1, nv), indexing="ij")


def build_stand(wood, brass):
    pole = [(0.0, 0.10), (0.020, 0.102), (0.030, 0.115), (0.030, 0.150), (0.021, 0.165), (0.026, 0.19),
            (0.027, 0.40), (0.025, 0.62), (0.031, 0.655), (0.031, 0.675), (0.023, 0.70), (0.0225, 1.00),
            (0.021, 1.24), (0.029, 1.262), (0.029, 1.285), (0.021, 1.31), (0.020, 1.50), (0.019, 1.66),
            (0.013, 1.69), (0.0, 1.692)]
    dense = [pole[0]]
    for (r0, z0), (r1, z1) in zip(pole, pole[1:]):
        steps = max(1, min(14, int((z1 - z0) / 0.022)))
        dense += [(r0 + (r1 - r0) * s / steps, z0 + (z1 - z0) * s / steps) for s in range(1, steps + 1)]
    v, f = lathe(dense, 24)
    wood.solid(v, f, tint(WALNUT, v * [1, 1, 0.12], 0.45, 60, 1.0))

    leg = catmull([(0.034, 0.655), (0.041, 0.52), (0.066, 0.36), (0.145, 0.215), (0.235, 0.125),
                   (0.283, 0.065), (0.296, 0.022)], 44)
    brace = catmull([(0.030, 0.135), (0.060, 0.165), (0.092, 0.225), (0.080, 0.285), (0.052, 0.275),
                     (0.050, 0.238)], 26)
    arm = catmull([(0.027, 1.300), (0.044, 1.415), (0.095, 1.530), (0.155, 1.562), (0.205, 1.545),
                   (0.236, 1.562), (0.243, 1.612)], 40)
    small = catmull([(0.026, 1.10), (0.045, 1.075), (0.085, 1.085), (0.108, 1.125), (0.104, 1.160)], 22)

    def spoke(rz, ang):
        return np.stack([rz[:, 0] * math.cos(ang), rz[:, 0] * math.sin(ang), rz[:, 1]], axis=1)

    for q in range(4):
        ang = math.pi / 4 + q * math.pi / 2
        v, f = tube(spoke(leg, ang), np.linspace(0.0150, 0.0125, len(leg)), 14)
        wood.solid(v, f, tint(WALNUT, v * [1, 1, 0.3], 0.40, 45, 3.0 + q))
        v, f = tube(spoke(brace, ang), np.linspace(0.0095, 0.0070, len(brace)), 10)
        wood.solid(v, f, tint(WALNUT, v, 0.35, 45, 8.0 + q))
        foot, ff = lathe([(0, 0), (0.017, 0), (0.021, 0.004), (0.022, 0.012), (0.018, 0.022),
                          (0.0165, 0.034), (0.0, 0.036)], 20)
        foot = foot + [0.296 * math.cos(ang), 0.296 * math.sin(ang), 0]
        brass.solid(foot, ff, tint(BRASS, foot, 0.2, 60))

        ang = q * math.pi / 2          # one hook points straight at -Y, where the coat hangs
        v, f = tube(spoke(arm, ang), np.linspace(0.0125, 0.0085, len(arm)), 12)
        wood.solid(v, f, tint(WALNUT, v * [1, 1, 0.3], 0.40, 45, 13.0 + q))
        tip, tf = lathe([(0.0155 * math.sin(a), -0.0155 * math.cos(a)) for a in np.linspace(0, math.pi, 11)], 16)
        tip = tip + [0.243 * math.cos(ang), 0.243 * math.sin(ang), 1.622]
        brass.solid(tip, tf, tint(BRASS, tip, 0.15, 60))
        if q != 3:                     # the coat occupies the front small hook's space
            path = spoke(small, ang)
            v, f = tube(path, np.linspace(0.0065, 0.0050, len(path)), 10)
            brass.solid(v, f, tint(BRASS, v, 0.2, 60))
            bead, bf = lathe([(0.0095 * math.sin(a), -0.0095 * math.cos(a)) for a in np.linspace(0, math.pi, 9)], 14)
            bead = bead + path[-1]
            brass.solid(bead, bf, BRASS)

    def ring(radius, z, r, seg, part, base):
        a = np.linspace(0, TAU, seg, endpoint=False)
        v, f = tube(np.stack([radius * np.cos(a), radius * np.sin(a), np.full(seg, z)], 1), r, 12, closed=True)
        part.solid(v, f, tint(base, v, 0.3, 40, 21))

    ring(0.128, 0.215, 0.0105, 72, wood, WALNUT)
    ring(0.060, 1.445, 0.0070, 48, brass, BRASS)
    for z, r in ((0.60, 0.031), (0.16, 0.034), (1.335, 0.029), (1.64, 0.026)):   # brass ferrules
        v, f = lathe([(0, z - 0.012), (r - 0.003, z - 0.012), (r, z - 0.009), (r + 0.0015, z), (r, z + 0.009),
                      (r - 0.003, z + 0.012), (0, z + 0.012)], 28)
        brass.solid(v, f, tint(BRASS, v, 0.2, 60))
    v, f = lathe([(0, 1.684), (0.015, 1.686), (0.011, 1.698), (0.014, 1.708)]
                 + [(0.024 * math.sin(a), 1.739 - 0.024 * math.cos(a)) for a in np.linspace(0.55, math.pi, 12)], 24)
    brass.solid(v, f, BRASS)


def build_coat(wool, trim, brass):
    # body
    nu, nv = 160, 100
    th = np.linspace(0, TAU, nu, endpoint=False)[:, None] * np.ones((1, nv))
    top = neck_line(th)
    hem = HEM + 0.006 * np.sin(9 * th) + 0.004 * np.sin(4 * th + 1)
    z = top + (hem - top) * np.linspace(0, 1, nv)[None]
    add_cloth(wool, coat(th, z), 0.0045, coat_normal(th, z), wrap=True)

    # double-breasted front: sinks into the body on one side, lifts to a crisp edge on the other
    u, v = grid(30, 72)
    th = -0.95 + 1.40 * u
    top = neck_line(th) - 0.002
    z = top + (HEM - 0.006 - top) * v
    add_patch(wool, th, z, -0.005 + 0.0135 * smooth01(-0.95, -0.55, th), 0.0045, 2.0)

    # lapels, widening upward to a peak
    for s in (-1, 1):
        u, v = grid(26, 14)
        z0 = NECK - V_DEPTH + 0.004 + u * (V_DEPTH - 0.030)
        edge = V_ANG * (1 - (NECK - z0) / V_DEPTH)
        width = 0.010 + 0.082 * u ** 0.85
        th = s * (edge - 0.05 + v * width / curve1d(Z_KEYS, A_KEYS, z0))
        z = z0 + v * (0.018 * u - 0.030 * smooth01(0.86, 1.0, u))
        add_patch(wool, th, z, 0.0125 + 0.009 * np.sin(math.pi * np.clip(v * 0.9 + 0.08, 0, 1)), 0.0042, 5.0 + s)

    # collar: stands up at the neck, rolls, falls on the shoulders; longer points at the front
    u, v = grid(84, 18)
    th = 0.72 + (TAU - 1.44) * u
    key = np.linspace(0, 1, 6)
    r_off = curve1d(key, [0.000, 0.005, 0.017, 0.036, 0.054, 0.066], v)
    dz = curve1d(key, [-0.012, 0.025, 0.046, 0.036, 0.006, -0.022], v)
    front = smooth01(1.5, 0.72, np.abs(wrap_angle(th)))
    fall = smooth01(0.45, 1.0, v)
    r = r_off + fall * front * 0.012 + 0.003 * fall * np.sin(6 * th)
    out = unit(np.stack([np.sin(th), -np.cos(th), np.full_like(th, 0.4)], -1))
    p = np.stack([(0.074 + r) * np.sin(th), CY - (0.062 + r) * np.cos(th),
                  NECK + dz - fall * front * 0.030 - 0.020 * front], axis=-1)
    add_cloth(wool, p, 0.0042, out, back=WOOL, seed=9.0, gain=25)

    # Stitch the top edge into the shell, letting only the free lip kick out.
    def flap_offset(v, lip):
        return 0.0015 + (lip - 0.0015) * smooth01(0.04, 1, v)

    # gun flap, back storm yoke, epaulettes, pocket flaps
    u, v = grid(22, 16)
    th = -1.42 + 0.92 * u
    add_patch(wool, th, 1.392 + (1.215 - 0.035 * np.sin(math.pi * u) - 1.392) * v, flap_offset(v, 0.0125), 0.004, 11.0)
    u, v = grid(44, 18)
    th = math.pi - 1.15 + 2.30 * u
    drop = 1.205 - 0.035 * np.sin(math.pi * u) ** 0.8
    add_patch(wool, th, 1.415 + (drop - 1.415) * v, flap_offset(v, 0.0095), 0.004, 12.0)
    for s in (-1, 1):
        u, v = grid(8, 14)
        taper = 1 - 0.35 * smooth01(0.25, 0.0, v)
        add_patch(wool, s * (math.pi / 2 + (u - 0.5) * 0.44 * taper), 1.448 - 0.080 * v, flap_offset(v, 0.0120), 0.004, 14.0)
        u, v = grid(16, 10)
        th = s * (0.72 + 0.50 * u)
        add_patch(wool, th, 0.835 - 0.060 * u - 0.062 * v, flap_offset(v, 0.0105), 0.0042, 16.0)

    # sleeves hang limp and flattened, creased at the elbow
    for s in (-1, 1):
        n_a, n_l = 36, 56
        c = catmull([(0.128, CY, 1.385), (0.190, CY, 1.345), (0.234, CY - 0.005, 1.250),
                     (0.258, CY - 0.017, 1.10), (0.268, CY - 0.030, 0.94), (0.264, CY - 0.045, 0.795)], n_l)
        c[:, 0] *= s
        # One elbow bends forward. The opposite cuff drops and turns in.
        ease = smooth01(0.12, 1, np.linspace(0, 1, n_l))
        c[:, 0] += 0.013 * ease
        c[:, 1] += s * 0.029 * ease
        c[:, 2] -= s * 0.014 * ease
        t = unit(np.gradient(c, axis=0))
        nx = unit(np.array([1.0, 0, 0]) - t * t[:, :1])
        ny = np.cross(t, nx)
        a = np.linspace(0, TAU, n_a, endpoint=False)[:, None]
        w = np.linspace(0, 1, n_l)[None]
        k = 1 + 0.055 * np.sin(3 * a + 11 * w + s) + 0.030 * np.sin(5 * a - 17 * w)
        k = k + 0.075 * np.exp(-((w - 0.56) / 0.10) ** 2) * np.sin(52 * w + 2 * np.cos(a))
        k = k + 0.050 * smooth01(0.80, 1.0, w) * np.sin(4 * a + 1)
        rx, ry = 0.044 + 0.006 * w, 0.056 + 0.010 * w
        out = np.cos(a)[..., None] * nx[None] + np.sin(a)[..., None] * ny[None]
        p = c[None] + (rx * k * np.cos(a))[..., None] * nx[None] + (ry * k * np.sin(a))[..., None] * ny[None]
        add_cloth(wool, p, 0.004, out, wrap=True, seed=20.0 + s, gain=45)
        j = int(n_l * 0.88)                                  # cuff strap
        v, f = band(p[:, j] + out[:, j] * 0.002, out[:, j], np.broadcast_to(-t[j], (n_a, 3)), 0.026, 0.005)
        wool.solid(v, f, tint(np.array(WOOL) * 0.85, v, 0.12, 20))
        add_button(trim, p[2, j] + out[2, j] * 0.005, out[2, j], 0.008)

    # belt, buckle and the loose tail
    n = 128
    th = np.linspace(0, TAU, n, endpoint=False)
    zb = np.full(n, WAIST) + 0.006 * np.cos(th)
    v, f = band(coat(th, zb, 0.0125, 0.0), coat_normal(th, zb), np.tile([0.0, 0, 1], (n, 1)), 0.044, 0.007)
    wool.solid(v, f, tint(np.array(WOOL) * 0.80, v, 0.15, 25))
    u, v = grid(9, 30)
    add_patch(wool, 0.30 + 0.16 * v + (u - 0.5) * (0.27 - 0.05 * v), 0.998 - 0.285 * v,
              0.0215 + 0.007 * np.sin(math.pi * v * 1.4), 0.0045, 31.0)
    ctr, nn = coat(0.12, WAIST, 0.0205, 0.0), coat_normal(0.12, np.float64(WAIST))
    side = np.array([-nn[1], nn[0], 0.0])
    a = np.linspace(0, TAU, 40, endpoint=False)
    sq = lambda w: np.sign(w) * np.abs(w) ** 0.45
    loop = ctr + 0.034 * sq(np.cos(a))[:, None] * side + 0.031 * sq(np.sin(a))[:, None] * np.array([0, 0, 1.0])
    v, f = tube(loop, 0.0042, 10, closed=True)
    brass.solid(v, f, tint(BRASS, v, 0.2, 80))
    v, f = tube(np.linspace(ctr - side * 0.034 + nn * 0.003, ctr + side * 0.036 + nn * 0.004, 6), 0.0024, 8)
    brass.solid(v, f, BRASS)
    for ang in (-1.75, 1.75, math.pi):                       # belt loops
        u, v = grid(7, 24)
        th = ang + (u - 0.5) * 0.075
        z = WAIST + 0.006 * math.cos(ang) + 0.042 - 0.084 * v
        bridge = smooth01(0.04, 0.235, np.minimum(v, 1 - v))[..., None]
        # Sew both ends to the gathered wool, bridge the full width of the smooth belt.
        seam = coat(th, z, 0.0015)
        strap = coat(th, z, 0.019, folds=0)
        add_cloth(wool, seam + bridge * (strap - seam), 0.004, coat_normal(th, z), back=WOOL, seed=33.0)

    # buttons
    for zb in (1.175, 1.075, 0.875, 0.755):
        for tb in (-0.30, 0.30):
            add_button(trim, coat(tb, zb, 0.0098), coat_normal(tb, np.float64(zb)), 0.0125)
    for s in (-1, 1):
        ang = s * math.pi / 2
        add_button(trim, coat(ang, 1.425, 0.0035), coat_normal(ang, np.float64(1.425)), 0.007)

    # hanger loop over the front hook
    a = np.linspace(0, TAU, 32, endpoint=False)
    z = 1.512 + 0.045 * np.sin(a)
    # Follow the inside of the collar seam up to the crook of the front hook.
    y = -0.192 - 0.013 * smooth01(1.48, 1.54, z)
    v, f = tube(np.stack([0.014 * np.cos(a), y, z], 1), 0.0030, 8, closed=True)
    trim.solid(v, f, (0.03, 0.022, 0.018))


def add_button(part, at, normal, r):
    v, f = lathe([(0, -0.002), (r * 0.9, -0.002), (r, -0.0005), (r, 0.0018), (r * 0.88, 0.0034),
                  (r * 0.68, 0.0026), (r * 0.60, 0.0018), (0, 0.0018)], 20)
    part.solid(place(v, aim(normal, at)), f, (0.050, 0.026, 0.014))


def hat_warp(v):
    """Turn a round hat into a fedora: oval, centre crease, front pinch, snapped brim."""
    x, y, z = v[:, 0].copy(), v[:, 1].copy(), v[:, 2].copy()
    h, r = z / 0.118, np.hypot(x, y)
    crown = r < 0.0985
    crease = np.exp(-(x / 0.021) ** 2) * smooth01(0.60, 0.98, h) * (1 - 0.55 * smooth01(0.035, 0.085, y))
    z2 = z - 0.034 * crease * crown
    pinch = np.exp(-((y + 0.066) / 0.034) ** 2) * smooth01(0.34, 0.95, h) * crown
    x2 = x * (1 - 0.40 * pinch)
    y2 = y - 0.006 * pinch
    b = np.clip((r - 0.098) / 0.068, 0, 1) ** 1.35
    c = y / np.maximum(r, 1e-9)                              # -1 front, +1 back
    z2 += b * (-0.024 * np.clip(-c, 0, 1) ** 1.5 + 0.026 * np.clip(c, 0, 1) ** 1.5 + 0.014 * (1 - c * c))
    return np.stack([x2 * 0.88, y2 * 1.07, z2], axis=1)


def build_hat(felt, trim):
    pose = Matrix.Translation((0.004, -0.004, 1.6828)) @ Matrix.Rotation(math.radians(-5), 4, "Y") \
        @ Matrix.Rotation(math.radians(24), 4, "Z")
    outer = catmull([(0, 0.118), (0.030, 0.1185), (0.056, 0.115), (0.073, 0.103), (0.081, 0.084), (0.087, 0.050),
                     (0.091, 0.018), (0.096, 0.005), (0.112, 0.0005), (0.138, 0.0005), (0.160, 0.004), (0.1655, 0.0065)], 46)
    inner = catmull([(0.1650, 0.0030), (0.159, 0.0000), (0.138, -0.0036), (0.112, -0.0036), (0.094, 0.0005),
                     (0.087, 0.018), (0.083, 0.050), (0.077, 0.082), (0.069, 0.099), (0.053, 0.1105),
                     (0.030, 0.1140), (0, 0.1135)], 32)
    prof = np.concatenate([outer, inner])
    prof[0, 0] = prof[-1, 0] = 0.0
    prof[1:-1, 0] = np.maximum(prof[1:-1, 0], 0.0015)
    v, f = lathe(prof, 80)
    c = tint(FELT, v, 0.30, 55, 4.0)
    v = hat_warp(v)
    felt.solid(place(v, pose), f, c)

    n = 80
    a = np.linspace(0, TAU, n, endpoint=False)
    out = np.stack([np.cos(a), np.sin(a), np.zeros(n)], 1)
    up = np.array([0, 0, 1.0]) - out * 0.10
    v, f = band(out * 0.0915 + [0, 0, 0.0255], out, up, 0.031, 0.0036)     # grosgrain ribbon
    trim.solid(place(hat_warp(v), pose), f, (0.012, 0.011, 0.013))
    for s in (-1, 1):                                                      # flat bow, wearer's left
        t = np.linspace(0, 1, 12)
        rings = []
        for q in t:
            hw = 0.0045 + 0.0095 * math.sin(math.pi * min(1, 0.25 + 0.62 * q))
            th = 0.0016 + 0.0024 * math.sin(math.pi * q)
            ang = np.linspace(0, TAU, 12, endpoint=False)
            rings.append(np.stack([0.0855 + th * np.cos(ang), np.full(12, s * 0.031 * q + 0.004),
                                   0.0255 + hw * np.sin(ang)], 1))
        v, f = loft(rings)
        trim.solid(place(v, pose), f, (0.014, 0.013, 0.015))


def build_asset():
    wood = Part("bentwood_stand", material("UV_Bentwood_Walnut", 0.30, bump=((60, 60, 9), 0.18, 0.002),
                                           Coat_Weight=0.45, Coat_Roughness=0.16))
    brass = Part("brass_fittings", material("UV_Aged_Brass", 0.24, 1.0, bump=((90, 90, 90), 0.06, 0.001)))
    wool = Part("trenchcoat_wool", material("UV_Noir_Wool", 0.88, bump=((520, 520, 520), 0.35, 0.0012),
                                            rough_variation=0.085, Sheen_Weight=0.35, Sheen_Roughness=0.45), 62, tile=0.115)
    felt = Part("fedora_felt", material("UV_Fedora_Felt", 0.92, bump=((700, 700, 700), 0.22, 0.0008),
                                        Sheen_Weight=0.45, Sheen_Roughness=0.40), 80)
    trim = Part("horn_and_ribbon", material("UV_Horn_Ribbon", 0.36))
    build_stand(wood, brass)
    build_coat(wool, trim, brass)
    build_hat(felt, trim)
    return [wood, brass, wool, felt, trim]


# ============================================================== finish, export, render
def fit_and_ground(obs):
    """Bake the final scale into the vertices and put the lowest one at exactly z = 0."""
    cos = []
    for ob in obs:
        c = np.empty(len(ob.data.vertices) * 3, np.float32)
        ob.data.vertices.foreach_get("co", c)
        cos.append(c.reshape(-1, 3))
    size = np.ptp(np.concatenate(cos), axis=0)
    uniform = FIT[2] / size[2]
    scale = np.array([(FIT[i] / size[i]) if FIT[i] else uniform for i in range(3)], np.float32)
    print(f"[{SLUG}] raw size {size.round(3).tolist()}, fit scale {scale.round(3).tolist()}")
    cos = [c * scale for c in cos]
    allv = np.concatenate(cos)
    shift = np.zeros(3, np.float32)
    if RECENTER:
        shift[:2] = (allv.min(0)[:2] + allv.max(0)[:2]) / 2
    shift[2] = allv[:, 2].min()
    for ob, c in zip(obs, cos):
        ob.data.vertices.foreach_set("co", (c - shift).astype(np.float32).ravel())
        ob.data.update()
    allv = allv - shift
    if allv[:, 2].min() != 0.0:
        raise RuntimeError(f"not grounded: min z = {allv[:, 2].min()}")
    return allv.min(0), allv.max(0)


def check_watertight(obs):
    for ob in obs:
        bm = bmesh.new()
        bm.from_mesh(ob.data)
        bad = sum(1 for e in bm.edges if not e.is_manifold)
        vol = bm.calc_volume(signed=True)
        bm.free()
        if bad or vol <= 0:
            raise RuntimeError(f"{ob.name}: {bad} open edges, signed volume {vol:.6f}")


def glb_has_colors(path):
    with open(path, "rb") as fh:
        fh.seek(12)
        length = struct.unpack("<I4s", fh.read(8))[0]
        doc = json.loads(fh.read(length))
    return all("COLOR_0" in p["attributes"] for m in doc["meshes"] for p in m["primitives"])


def export_glb(path):
    bpy.ops.export_scene.gltf(filepath=path, export_format="GLB", export_apply=True)
    if not glb_has_colors(path):
        bpy.ops.export_scene.gltf(filepath=path, export_format="GLB", export_apply=True, export_vertex_color="ACTIVE")
        if not glb_has_colors(path):
            raise RuntimeError("GLB is missing vertex colours")
    size = os.path.getsize(path)
    if size >= MAX_GLB:
        raise RuntimeError(f"GLB too large: {size} bytes")
    return size


def setup_cycles(sc):
    sc.render.engine = "CYCLES"
    sc.cycles.samples = 32
    sc.cycles.use_denoising = True
    sc.cycles.device = "CPU"
    try:
        prefs = bpy.context.preferences.addons["cycles"].preferences
        prefs.compute_device_type = "HIP"
        (getattr(prefs, "refresh_devices", None) or prefs.get_devices)()
        for d in prefs.devices:
            d.use = d.type == "HIP"
        if any(d.type == "HIP" for d in prefs.devices):
            sc.cycles.device = "GPU"
    except Exception as exc:
        print(f"[{SLUG}] HIP unavailable, using CPU: {exc}")
    print(f"[{SLUG}] Cycles device: {sc.cycles.device}")


def build_studio(sc, lo, hi):
    """Charcoal sweep + key/fill/rim on one rig that turns with the camera."""
    size = float((hi - lo).max())
    mid = Vector([float(v) for v in (lo + hi) / 2])
    world = bpy.data.worlds.new("Studio_World")
    if world.node_tree is None:
        world.use_nodes = True
    nt = world.node_tree
    nt.nodes.clear()
    bg = nt.nodes.new("ShaderNodeBackground")
    bg.inputs["Color"].default_value = (0.020, 0.022, 0.027, 1)
    nt.links.new(bg.outputs[0], nt.nodes.new("ShaderNodeOutputWorld").inputs["Surface"])
    sc.world = world

    rig = bpy.data.objects.new("Studio_Rig", None)
    rig.location = (mid.x, mid.y, 0)
    sc.collection.objects.link(rig)

    prof = [(-14 * size, 0), (3.5 * size, 0)]
    prof += [(3.5 * size + 1.5 * size * math.sin(a), 1.5 * size * (1 - math.cos(a)))
             for a in np.linspace(0.1, math.pi / 2, 14)]
    prof.append((5 * size, 12 * size))
    verts = [(x, y, z - 0.001) for y, z in prof for x in (-14 * size, 14 * size)]
    me = bpy.data.meshes.new("Studio_Sweep")
    me.from_pydata(verts, [], [(2 * i, 2 * i + 1, 2 * i + 3, 2 * i + 2) for i in range(len(prof) - 1)])
    me.polygons.foreach_set("use_smooth", [True] * len(me.polygons))
    mat = bpy.data.materials.new("Studio_Charcoal")
    if mat.node_tree is None:
        mat.use_nodes = True
    bsdf = next((n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
    if bsdf is None:
        bsdf = mat.node_tree.nodes.new("ShaderNodeBsdfPrincipled")
        mo = mat.node_tree.nodes.new("ShaderNodeOutputMaterial")
        mat.node_tree.links.new(bsdf.outputs[0], mo.inputs["Surface"])
    bsdf.inputs["Base Color"].default_value = (0.030, 0.032, 0.037, 1)
    bsdf.inputs["Roughness"].default_value = 0.62
    me.materials.append(mat)
    sweep = bpy.data.objects.new("Studio_Sweep", me)
    sweep.parent = rig
    sc.collection.objects.link(sweep)

    for name, pos, watts, soft, color in (
            ("Key", (-1.5, -1.9, 1.7), 125, 0.95, (1.0, 0.90, 0.78)),
            ("Fill", (2.1, -1.5, 0.8), 42, 1.60, (0.72, 0.83, 1.0)),
            ("Rim", (1.0, 1.9, 1.75), 165, 0.80, (0.82, 0.90, 1.0))):
        li = bpy.data.lights.new(name, "AREA")
        li.energy = watts * size * size
        li.size = soft * size
        li.color = color
        ob = bpy.data.objects.new(name, li)
        ob.location = Vector(pos) * size
        ob.rotation_euler = (Vector((0, 0, mid.z)) - ob.location).to_track_quat("-Z", "Y").to_euler()
        ob.visible_camera = False
        ob.parent = rig
        sc.collection.objects.link(ob)

    cam = bpy.data.objects.new("Studio_Cam", bpy.data.cameras.new("Studio_Cam"))
    cam.data.lens = 70
    cam.data.clip_end = 500
    sc.collection.objects.link(cam)
    sc.camera = cam
    corners = [Vector((float(x), float(y), float(z))) - mid
               for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])]

    def look(az, el):
        az, el = math.radians(az), math.radians(el)
        back = Vector((math.sin(az) * math.cos(el), -math.cos(az) * math.cos(el), math.sin(el)))
        q = back.to_track_quat("Z", "Y")
        right, up = q @ Vector((1, 0, 0)), q @ Vector((0, 1, 0))
        k = 1.14 * cam.data.lens / (cam.data.sensor_width / 2)
        dist = max(max(abs(c.dot(right)), abs(c.dot(up))) * k + c.dot(back) for c in corners)
        cam.location = mid + back * dist
        cam.rotation_euler = q.to_euler()
        rig.rotation_euler = (0, 0, az)

    return look


def render_to(sc, path, res):
    sc.render.resolution_x = sc.render.resolution_y = res
    sc.render.resolution_percentage = 100
    sc.render.image_settings.file_format = "PNG"
    sc.render.image_settings.color_mode = "RGB"
    sc.render.filepath = path
    while True:
        before = os.stat(path).st_mtime_ns if os.path.exists(path) else None
        try:
            bpy.ops.render.render(write_still=True)
        except RuntimeError as exc:
            print(f"[{SLUG}] render error on {sc.cycles.device}: {exc}")
        if os.path.exists(path) and os.stat(path).st_mtime_ns != before:
            return
        if sc.cycles.device == "CPU":
            raise RuntimeError(f"render failed: {path}")
        print(f"[{SLUG}] falling back to CPU")
        sc.cycles.device = "CPU"


def stitch(paths, out, half):
    """front | side over back | iso (Blender pixel rows run bottom-up)."""
    canvas = np.ones((half * 2, half * 2, 4), np.float32)
    for path, (row, col) in zip(paths, ((1, 0), (1, 1), (0, 0), (0, 1))):
        img = bpy.data.images.load(path)
        buf = np.empty(len(img.pixels), np.float32)
        img.pixels.foreach_get(buf)
        canvas[row * half:(row + 1) * half, col * half:(col + 1) * half, :3] = buf.reshape(half, half, -1)[..., :3]
        bpy.data.images.remove(img)
    canvas[half - 1:half + 1, :, :3] = 0.10
    canvas[:, half - 1:half + 1, :3] = 0.10
    img = bpy.data.images.new("quad", half * 2, half * 2)
    img.pixels.foreach_set(canvas.ravel())
    img.filepath_raw = out
    img.file_format = "PNG"
    img.save()


def main():
    for coll in (bpy.data.objects, bpy.data.meshes, bpy.data.materials, bpy.data.lights, bpy.data.cameras):
        for item in list(coll):
            coll.remove(item)
    bpy.context.preferences.filepaths.save_version = 0
    sc = bpy.context.scene
    sc.unit_settings.system = "METRIC"

    obs = [p.build() for p in build_asset()]
    lo, hi = fit_and_ground(obs)
    check_watertight(obs)
    n_verts = sum(len(o.data.vertices) for o in obs)
    n_faces = sum(len(o.data.polygons) for o in obs)
    for o in obs:
        print(f"[{SLUG}]   {o.name}: {len(o.data.polygons)} faces")
    if not FACE_RANGE[0] <= n_faces <= FACE_RANGE[1]:
        raise RuntimeError(f"face count {n_faces} outside {FACE_RANGE}")

    path = {k: os.path.join(OUT, SLUG + s) for k, s in
            (("glb", ".glb"), ("blend", ".blend"), ("iso_png", "_iso.png"), ("quad_png", "_quad.png"))}
    glb_bytes = export_glb(path["glb"])                      # studio is not in the scene yet
    bpy.ops.wm.save_as_mainfile(filepath=path["blend"])

    setup_cycles(sc)
    sc.view_settings.view_transform = "AgX"
    try:
        sc.view_settings.look = "AgX - Medium High Contrast"
    except TypeError:
        pass
    sc.view_settings.exposure = VIEW["exposure"]
    look = build_studio(sc, lo, hi)
    look(*VIEW["iso"])
    render_to(sc, path["iso_png"], 1024)
    with tempfile.TemporaryDirectory() as tmp:
        shots = []
        for name, az, el in (("front", 0, VIEW["quad_el"]), ("side", 90, VIEW["quad_el"]),
                             ("back", 180, VIEW["quad_el"]), ("iso", *VIEW["iso"])):
            look(az, el)
            shots.append(os.path.join(tmp, name + ".png"))
            render_to(sc, shots[-1], 512)
        stitch(shots, path["quad_png"], 512)

    meta = {
        "slug": SLUG, "group": "organic", "title": TITLE, "category": "organic", "summary": SUMMARY,
        "source": "blender", "features": FEATURES, "watertight": True, "part_count": len(obs),
        "vertex_count": n_verts, "face_count": n_faces,
        "dimensions_m": [round(float(v), 3) for v in hi - lo], "glb_bytes": glb_bytes,
        "files": {k: f"{REL}/{os.path.basename(path[k])}" for k in ("glb", "blend", "iso_png", "quad_png")},
    }
    with open(os.path.join(OUT, SLUG + "_meta.json"), "w", encoding="utf-8") as fh:
        json.dump(meta, fh, indent=2)
        fh.write("\n")
    print(f"[{SLUG}] OK {n_faces} faces, {n_verts} verts, {glb_bytes / 1048576:.2f} MiB, dims {meta['dimensions_m']}")


main()
