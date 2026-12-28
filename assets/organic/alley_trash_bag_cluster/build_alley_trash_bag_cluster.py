"""Five slumped black NYC garbage bags and a crushed, rain-damp cardboard box.

    blender -b --factory-startup --python-exit-code 1 -P build_alley_trash_bag_cluster.py
    (optional, after "--":  --samples <n>)

Each bag is one closed skin: bulging body, pleats gathered into a pinched neck, and a
hollow ruffled top. Bags settle in order, so later ones flatten against the ground and
against the bags already there. The box flaps have real fluted corrugation inside.
Overall about 1.25 m wide and 0.78 m tall.
"""
import math
import sys
from pathlib import Path

import numpy as np
from mathutils.bvhtree import BVHTree

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
from organic_kit import (TAU, Part, catmull, fbm, fit, mottled, pbr, produce, ridged, rotation,  # noqa: E402
                         rounded_rect, skin, slab, smoothstep, spectral, tube, unit)

SLUG = "alley_trash_bag_cluster"

# Unit bag: (radius, height), from the middle of the base, over the neck and into the ruffle.
PROFILE = [(.18, 0), (.55, .005), (.86, .07), (1.0, .30), (1.0, .60), (.87, .90), (.60, 1.13), (.32, 1.27),
           (.125, 1.36), (.080, 1.42), (.120, 1.50), (.215, 1.60), (.285, 1.71), (.262, 1.725),
           (.180, 1.62), (.085, 1.52), (.035, 1.46)]
NECK = 1.42

# centre x, y, base height, radius, lean forward, lean right, turn, squash
BAGS = [(-.32, .09, 0, .265, 6, -7, 20, .98),
        (.035, .18, 0, .280, -4, 5, 130, 1.0),
        (-.22, -.215, 0, .215, 24, -9, 250, .92),
        (.10, -.235, 0, .180, 27, 17, 75, .90),
        (-.13, .045, .163, .252, 5, 7, 310, 1.04)]


# ----------------------------------------------------------------- materials

def bag_plastic():
    """Glossy black polythene with stretched crinkles and a dull film of dust."""
    res = 1024
    broad = spectral(res, 31, 1.7)
    long, cross = spectral(res, 32, 1.25, (2.2, .5)), spectral(res, 33, 1.2, (.7, 1.7))
    crinkle = np.exp(-(long / .20) ** 2) + .7 * np.exp(-(cross / .16) ** 2)
    dust = smoothstep(.6, 2.4, broad + .5 * spectral(res, 34, .8))
    colour = np.array([.050, .051, .056]) + dust[..., None] * np.array([.075, .070, .062])
    return pbr("BlackPolythene", colour, .23 + .035 * broad + .22 * dust, 0.0,
               .16 * crinkle + .10 * broad, 2.6, coat=.25, coat_rough=.12, tinted=True)


def cardboard():
    """Kraft board: long fibres, faint flute shadowing and scuffs."""
    res = 1024
    broad, fibre, fine = spectral(res, 41, 1.6), spectral(res, 42, .9, (.25, 2.0)), spectral(res, 43, .5)
    flute = np.sin(TAU * 36 * np.arange(res) / res)[None, :]
    mix = np.clip(.5 + .16 * broad + .12 * fibre, 0, 1)[..., None]
    colour = np.array([.545, .405, .265]) * (1 - mix) + np.array([.70, .545, .375]) * mix
    colour = colour * (1 + .02 * flute + .025 * fine)[..., None]
    return pbr("DampCardboard", colour, .80 + .06 * broad, 0.0,
               .06 * flute + .06 * fibre + .05 * broad, 2.0, tinted=True)


# ---------------------------------------------------------------------- bags

def settle(points, obstacles, base):
    """Push points out of earlier bags, then flatten them against the ground."""
    p = points
    for centre, radii in obstacles:
        q = (p - centre) / radii
        reach = np.linalg.norm(q, axis=-1, keepdims=True)
        p = np.where(reach < 1, centre + radii * q / np.maximum(reach, .05), p)
    if base == 0:
        p = np.concatenate([p[..., :2], np.maximum(p[..., 2:], 0)], -1)
    return p


def seat_on_bodies(pts, plastic):
    """Drape the underside over the four actual lower skins, sagging into the valleys."""
    lower = BVHTree.FromPolygons(plastic.points().tolist(),
                                  [f for block, _ in plastic.faces for f in block.tolist()])
    # Keep the compression continuous through the lower flank, not just at the base.
    lift = np.zeros(pts.shape[:2])
    for i, ring in enumerate(pts):
        if ring[:, 2].min() > .36:
            break
        for j, (x, y, z) in enumerate(ring):
            hit = lower.ray_cast((x, y, 1), (0, 0, -1))[0]
            if hit is not None:
                lift[i, j] = max(0, hit.z - z - .006)
    for _ in range(4):
        rows = np.pad(lift, ((1, 1), (0, 0)), mode='edge')
        lift = (4 * lift + rows[:-2] + rows[2:] + np.roll(lift, 1, 1) + np.roll(lift, -1, 1)) / 8
    pts[..., 2] += lift
    return pts


def build_bag(plastic, cord, seed, spec, obstacles):
    x, y, base, size, forward, right, turn, squash = spec
    curve = catmull(PROFILE, 5)
    r, z = np.maximum(curve[:, 0], .02), np.maximum(curve[:, 1], 0)
    around = TAU * np.arange(104) / 104
    a, zz = np.meshgrid(around, z)
    ring = np.stack([np.cos(a), np.sin(a), 0 * a], -1)
    unit_pts = r[:, None, None] * ring + np.stack([0 * a, 0 * a, zz], -1)

    inner = np.arange(len(r)) > 12.5 * 5        # the hollow inside of the ruffle
    body = smoothstep(0, .30, zz) * smoothstep(1.34, 1.02, zz) * ~inner[:, None]
    gather = np.where(zz < NECK, np.exp(-(NECK - zz) / .30), 1.0)
    contents = fbm(unit_pts, 1.55, seed, 2)                 # what is inside pushes out
    sway = fbm(unit_pts, 1.1, seed + 3, 1)
    drag = unit_pts * [1.0, 1.0, .50] + .30 * sway[..., None]
    folds = ridged(drag, 3.3, seed + 5, 4) - .35            # taut ridges
    nicks = ridged(drag, 7.5, seed + 8, 5) - .25            # small sharp creases
    pleats = (.55 * np.cos(11 * a + 2.6 * sway) + .30 * np.cos(19 * a + seed + 3.5 * contents)
              + .15 * np.cos(31 * a + 2 * seed))
    grow = 1 + body * (.21 * contents + .075 * folds + .032 * nicks) + .24 * gather * pleats
    pts = unit_pts.copy()
    pts[..., :2] *= grow[..., None]
    ruffle = smoothstep(NECK + .05, 1.72, zz)
    pts[..., 2] += body * (.045 * folds + .05 * sway) + ruffle * (.07 * np.cos(3 * a + seed) + .05 * pleats)

    tilt = rotation(x=forward, y=right) @ rotation(z=turn)
    scale = np.array([size, size, size * squash])

    def place(q):
        return (np.asarray(q, float) * scale) @ tilt.T

    pts = place(pts)
    # Sink before flattening, more when leaning, so the weight spreads into a contact patch.
    sink = size * (.18 + .45 * math.sin(math.radians(math.hypot(forward, right)))) if base == 0 else 0
    offset = np.array([x, y, base - pts[..., 2].min() - sink])
    if base:
        pts = seat_on_bodies(pts + offset, plastic)
        neck_shift = np.zeros(3)
    else:
        # Fold the gathered shoulders away from the load. Move each entire knot with its neck.
        direction = unit(np.array([x, y]) - BAGS[-1][:2])
        pressure = 1.0 if y > 0 else .35
        neck_shift = pressure * np.array([*.085 * direction, -.042])
        pts += smoothstep(.73, 1.28, zz)[..., None] * neck_shift
        pts = settle(pts + offset, obstacles, base)
    run = np.concatenate([[0], np.cumsum(np.linalg.norm(np.diff(curve, axis=0), axis=1))]) * size / .34
    skin(plastic, pts, run, max(1, round(TAU * size / .34)))
    tie_knot(cord, lambda q: place(q) + offset + neck_shift, seed)
    return offset + place([0, 0, .60]), np.array([.94, .94, .60 * squash]) * size


def tie_knot(part, place, seed):
    """Drawstring wound twice round the neck, with a knot, two bows and two tails."""
    rng = np.random.default_rng(int(seed * 10) + 5)
    a = TAU * np.arange(28) / 28

    def strip(q, f):        # flattened, slightly twisted plastic ribbon
        return 1 - .38 * np.cos(2 * q + TAU * f)

    axis = unit(place([0, 0, 1]) - place([0, 0, 0]))
    for lift, wide in ((-.020, .103), (.022, .101)):
        loop = np.column_stack([wide * np.cos(a), wide * np.sin(a), NECK + lift + .012 * np.sin(2 * a + lift * 90)])
        tube(part, place(loop), .0058, 7, .1, closed=True, up=axis)
    out = rng.random() * TAU
    f, s = np.array([math.cos(out), math.sin(out), 0]), np.array([-math.sin(out), math.cos(out), 0])
    heart = f * .135 + [0, 0, NECK]
    t = np.linspace(-1, 1, 9)
    tube(part, place(heart + s * (.045 * t)[:, None] + [0, 0, .008]), .0115 * np.sqrt(1.06 - t ** 2), 9, .1)
    for sign in (-1, 1):
        reach, wide = rng.uniform(.27, .36), rng.uniform(.060, .085)
        way = unit(s * sign + f * rng.uniform(.25, .6))
        turn = np.cross([0, 0, 1], way)
        bow = heart + way * (reach * (.5 - .5 * np.cos(a)))[:, None] + turn * (wide * np.sin(a))[:, None]
        bow[:, 2] += .07 * np.sin(a / 2) - .20 * (.5 - .5 * np.cos(a)) ** 2
        tube(part, place(bow), .0050, 7, .1, strip, closed=True, up=axis)
        drop = rng.uniform(.18, .30)
        tail = catmull([heart, heart + f * .07 + s * sign * .05 + [0, 0, .02],
                        heart + f * .15 + s * sign * .11 + [0, 0, -.45 * drop],
                        heart + f * .20 + s * sign * .13 + [0, 0, -drop]], 5)
        tube(part, place(tail), .0050, 7, .1, strip)


def paint_plastic(v, normal, cavity):
    """Slight dust on upper faces, street grime near the ground."""
    dust = .22 * smoothstep(.5, 1, normal[:, 2]) * smoothstep(-.1, .5, fbm(v, 9, 4))
    low = smoothstep(.10, 0, v[:, 2])
    return (np.clip(.68 - .7 * np.clip(cavity, 0, .4) + dust, .2, 1)[:, None]
            * (1 - low[:, None] * np.array([.05, .14, .25])))


# ----------------------------------------------------------------------- box

BOX_AT, BOX_TURN = np.array([.505, -.075, 0]), rotation(z=-16)
W, D, H = .30, .28, .30


def crush(q):
    """Sagging, buckled box: one front corner has collapsed under rain and a kick."""
    q = np.array(q, float)
    x, y, z = q[..., 0], q[..., 1], q[..., 2]
    t = np.clip(z / H, 0, 1.5)
    corner = smoothstep(-.5, 1.7, x / (W / 2) - y / (D / 2))
    belly = np.sin(math.pi * np.clip(t, 0, 1))
    buckle = fbm(q, [7, 7, 11], 6, 1)
    crease = ridged(q + .02 * buckle[..., None], [9, 9, 15], 7, 5)
    push = belly * (.055 * buckle + .030 * corner) - .016 * crease * smoothstep(0, .15, t)
    out = np.stack([x, y], -1) / np.maximum(np.hypot(x, y), .03)[..., None]
    lean = np.stack([.035 * t ** 1.4, -.028 * t ** 1.4], -1)
    flat = np.stack([x, y], -1) + out * push[..., None] + lean
    height = z * (1 - .36 * corner * smoothstep(0, .5, t) - .05) + .010 * buckle * smoothstep(.1, .6, t)
    return np.concatenate([flat, np.maximum(height, 0)[..., None]], -1) @ BOX_TURN.T + BOX_AT


def build_box(board, paper):
    wall = .0055
    outer = [(0, 0)] + [(0, z) for z in np.linspace(.004, H, 15)]
    inner = [(2 * wall, z) for z in np.linspace(H, wall, 11)]
    rings = np.stack([rounded_rect(W - s, D - s, .004, z, 3, 15) for s, z in outer + inner])
    run = np.concatenate([[0], np.cumsum(np.abs(np.diff([z for _, z in outer + inner])) + .002)])
    skin(board, crush(rings), run / .3, 4)

    # (hinge centre, direction along the hinge, outward direction, hinge length, flap length, fold, curl)
    flaps = [((0, -D / 2), (1, 0), (0, -1), W, D * .50, 118, 38),
             ((0, D / 2), (-1, 0), (0, 1), W, D * .50, 14, -30),
             ((W / 2, 0), (0, 1), (1, 0), D, W * .44, 96, 46),
             ((-W / 2, 0), (0, -1), (-1, 0), D, W * .46, -52, -26)]
    for index, (hinge, along, away, length, reach, fold, curl) in enumerate(flaps):
        hinge, along, away = (np.array([*q, 0.0]) for q in (hinge, along, away))

        def bend(u, v, w, hinge=hinge, along=along, away=away, reach=reach, fold=fold, curl=curl, index=index):
            """u along the hinge, v out along the flap, w through the board."""
            sag = curl * (v / reach) ** 2 + 11 * np.sin(5.5 * u / reach + index) * v / reach
            a = np.radians(fold + sag)[..., None]
            up = np.array([0, 0, 1.0])
            base = hinge - away * wall / 2 + up * (H - .003)
            return crush(base + along * u[..., None]
                         + (away * np.sin(a) + up * np.cos(a)) * v[..., None]
                         + (away * np.cos(a) - up * np.sin(a)) * w[..., None])

        half = length / 2 - .005
        u, v = np.meshgrid(np.linspace(-half, half, 17), np.linspace(0, reach, 9), indexing="ij")
        ragged = v * (1 + .035 * fbm(np.stack([u, 0 * u, 0 * u + index], -1), 21, 2))
        for w in (-.0023, .0023):               # inner and outer liner sheets
            slab(board, bend(u, ragged, np.full(u.shape, w)), .0011)
        waves = int(2 * half / .0085)           # the fluted core, visible along the open edge
        u, v = np.meshgrid(np.linspace(-half, half, waves * 6 + 1), np.linspace(.001, reach * .992, 6), indexing="ij")
        slab(board, bend(u, v, .0016 * np.sin(TAU * waves * (u + half) / (2 * half))), .0006)

    # Torn packing tape down the front, and a shipping label on the right side.
    def patch(origin, across, wide, low, high, lift, nx, nz):
        s, z = np.meshgrid(np.linspace(-wide / 2, wide / 2, nx), np.linspace(low, high, nz), indexing="ij")
        across, origin = np.array([*across, 0.0]), np.array([*origin, 0.0])
        out = np.cross(across, [0, 0, 1.0])
        z = z + .004 * np.sin(47 * s / wide) * np.linspace(-1, 1, nz)[None]
        slab(paper, crush(origin + out * lift + across * s[..., None] + np.array([0, 0, 1.0]) * z[..., None]), .0007)

    patch((.012, -D / 2), (1, 0), .050, .030, H - .012, .0030, 7, 18)
    patch((W / 2, -.015), (0, 1), .110, .105, .215, .0030, 12, 12)

    def damp(v, normal, cavity):
        """Rain wicks up from the pavement and soaks in from the collapsed corner."""
        edge = v[:, 2] + .06 * fbm(v, 8, 12)
        wet = np.clip(smoothstep(.17, .05, edge) + .75 * smoothstep(.12, .5, fbm(v, 6, 14)), 0, 1)
        ring = .22 * np.exp(-((edge - .165) / .012) ** 2)       # tide mark
        shade = (.98 - ring - .9 * np.clip(cavity, 0, .4))[:, None]
        return shade * (1 - wet[:, None] * np.array([.50, .57, .63]))

    board.paint(damp)
    paper.paint(lambda v, normal, cavity: np.where(
        (((v - BOX_AT) @ BOX_TURN)[:, 0] > W * .42)[:, None], [.93, .91, .84], [.62, .43, .24])
        * (1 - .30 * smoothstep(.15, .5, fbm(v, 14, 9)))[:, None])


def build():
    plastic = Part("garbage_bags", bag_plastic())
    cord = Part("drawstring_ties", mottled("DrawstringRed", (.33, .035, .035), (.47, .065, .055), .36, seed=51,
                                           res=256, bump=1.0))
    obstacles = []
    for number, spec in enumerate(BAGS):
        obstacles.append(build_bag(plastic, cord, 2.7 * number + 1.3, spec, obstacles))
    plastic.paint(paint_plastic)

    board = Part("crushed_cardboard_box", cardboard(), 48)
    paper = Part("tape_and_label", mottled("TapeAndLabel", (.86, .84, .78), (.95, .93, .88), .48, seed=61,
                                           res=256, bump=.8, tinted=True), 48)
    build_box(board, paper)
    parts = [plastic, cord, board, paper]
    fit(parts, width=1.25, height=.78)
    return parts


produce(
    SLUG, "Alley Trash Bag Cluster",
    "Five glossy black garbage bags slumped together with pinched red drawstring knots, beside a crushed "
    "corrugated cardboard box soaked by the rain.",
    build, ["procedural_bmesh", "sculpted_folds", "contact_deformation", "corrugated_board", "pbr_nodes"],
    exposure=0.45, iso=(24, 17))
