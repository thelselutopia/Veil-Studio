#!/usr/bin/env python3
"""Build, strictly lint, export (.glb, .blend, _blueprint.svg, _iso.png, _quad.png),
and write metadata JSON for any Sculta v0.5.0 asset in this studio.

Usage:
  python3 scripts/build_asset.py assets/<group>/<slug> --title "..." --category <...> --summary "..."
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import subprocess

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent

BLENDER_CONVERT_EXPR = r"""
import bpy, sys
argv = sys.argv[sys.argv.index("--") + 1:]
glb_in, blend_out = argv[0], argv[1]
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath=glb_in)
for obj in bpy.data.objects:
    if obj.type == 'MESH':
        obj.select_set(True)
try:
    bpy.ops.file.pack_all()
except Exception:
    pass
bpy.ops.wm.save_as_mainfile(filepath=blend_out)
"""


def run(cmd: list[str], cwd: pathlib.Path | None = None) -> subprocess.CompletedProcess[str]:
    p = subprocess.run(cmd, cwd=str(cwd) if cwd else None, capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(
            f"Command failed (rc={p.returncode}): {' '.join(cmd)}\n"
            f"STDOUT:\n{p.stdout[-2000:]}\nSTDERR:\n{p.stderr[-2000:]}"
        )
    return p


def parse_eval_summary(eval_stdout: str) -> dict:
    data = json.loads(eval_stdout)
    text = data.get("summary") or data.get("output") or eval_stdout
    wt_matches = re.findall(r"WT=(\w+)\s+NM=(\d+)\s+B=(\d+)", text)
    if not wt_matches:
        raise RuntimeError(f"Could not parse WT/NM/B metrics from sculta eval output:\n{text[-1000:]}")
    bad = [m for m in wt_matches if m != ("ok", "0", "0")]
    if bad:
        raise RuntimeError(f"Strict manifold check failed on parts: {bad}")

    bbox_matches = re.findall(r"bbox=\[([^\]]+)\]\.\.\[([^\]]+)\]", text)
    mins = [float("inf")] * 3
    maxs = [float("-inf")] * 3
    for lo_s, hi_s in bbox_matches:
        lo = [float(x.strip()) for x in lo_s.split(",")]
        hi = [float(x.strip()) for x in hi_s.split(",")]
        for k in range(3):
            mins[k] = min(mins[k], lo[k])
            maxs[k] = max(maxs[k], hi[k])
    dims = [round(maxs[k] - mins[k], 4) for k in range(3)] if bbox_matches else [0.0, 0.0, 0.0]

    vf_matches = re.findall(r"V=(\d+)\s+F=(\d+)", text)
    total_verts = sum(int(v) for v, _ in vf_matches)
    total_faces = sum(int(f) for _, f in vf_matches)
    return {
        "watertight": True,
        "non_manifold_edges": 0,
        "boundary_edges": 0,
        "part_count": len(wt_matches),
        "vertex_count": total_verts,
        "face_count": total_faces,
        "bbox_min": [round(x, 4) for x in mins] if bbox_matches else [0, 0, 0],
        "bbox_max": [round(x, 4) for x in maxs] if bbox_matches else [0, 0, 0],
        "dimensions_m": dims,
    }


def detect_features(sculta_text: str) -> list[str]:
    feats = []
    for kw in (
        "revolve", "sweep", "tube", "bevel", "smooth_add", "smooth_cut",
        "text3d", "radial", "extrude2d", "shell", "cut", "grounded", "swing_clear",
    ):
        if re.search(rf"\b{kw}\s*\(", sculta_text):
            feats.append(kw)
    return feats


def build_asset(asset_dir: pathlib.Path, title: str | None, category: str | None, summary: str | None) -> dict:
    asset_dir = asset_dir.resolve()
    slug = asset_dir.name
    sculta_file = asset_dir / f"{slug}.sculta"
    if not sculta_file.exists():
        raise FileNotFoundError(f"Missing {sculta_file}")

    rel_dir = asset_dir.relative_to(REPO_ROOT).as_posix()
    # Derive group from assets/<group>/...
    parts = rel_dir.split("/")
    group = "/".join(parts[1:-1]) if len(parts) >= 3 and parts[0] == "assets" else "props"

    glb = asset_dir / f"{slug}.glb"
    blend = asset_dir / f"{slug}.blend"
    svg = asset_dir / f"{slug}_blueprint.svg"
    quad = asset_dir / f"{slug}_quad.png"
    iso = asset_dir / f"{slug}_iso.png"
    meta_path = asset_dir / f"{slug}_meta.json"

    run(["sculta", "lint", "--scene", "--strict", str(sculta_file)])
    ev = run([
        "sculta", "eval", "--scene", "--strict", "--json",
        "--out", str(glb),
        "--render", str(quad), "--view", "quad", "--size", "1024", "--aa",
        "--draw", str(svg),
        str(sculta_file),
    ])
    metrics = parse_eval_summary(ev.stdout)
    run([
        "sculta", "render", "--scene", "--strict",
        "--out", str(iso), "--view", "iso", "--size", "1024", "--aa",
        str(sculta_file),
    ])
    run([
        "blender", "-b", "--factory-startup", "--python-exit-code", "1",
        "--python-expr", BLENDER_CONVERT_EXPR, "--",
        str(glb), str(blend),
    ])

    for f in (glb, blend, svg, quad, iso):
        if not f.exists() or f.stat().st_size == 0:
            raise RuntimeError(f"Output missing or empty: {f}")

    existing = json.loads(meta_path.read_text()) if meta_path.exists() else {}
    sculta_src = sculta_file.read_text()
    first_comment = ""
    for line in sculta_src.splitlines():
        s = line.strip()
        if s.startswith("#"):
            first_comment = s.lstrip("#").strip()
            break

    meta = {
        "slug": slug,
        "group": group,
        "title": title or existing.get("title") or slug.replace("_", " ").title(),
        "category": category or existing.get("category") or group.split("/")[0],
        "summary": summary or existing.get("summary") or first_comment or f"Sculta v0.5.0 asset: {slug}",
        "source": "sculta",
        "features": detect_features(sculta_src),
        **metrics,
        "files": {
            "sculta": f"{rel_dir}/{slug}.sculta",
            "glb": f"{rel_dir}/{slug}.glb",
            "blend": f"{rel_dir}/{slug}.blend",
            "blueprint_svg": f"{rel_dir}/{slug}_blueprint.svg",
            "iso_png": f"{rel_dir}/{slug}_iso.png",
            "quad_png": f"{rel_dir}/{slug}_quad.png",
        },
        "glb_bytes": glb.stat().st_size,
    }
    meta_path.write_text(json.dumps(meta, indent=2) + "\n")
    print(
        f"[OK] {rel_dir}: WT=ok NM=0 B=0 | parts={meta['part_count']} faces={meta['face_count']} "
        f"dims={meta['dimensions_m']}m | glb={meta['glb_bytes']//1024}KB"
    )
    return meta


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("asset_dirs", nargs="+", help="One or more asset directories (e.g. assets/architecture/wall_4m_solid)")
    ap.add_argument("--title")
    ap.add_argument("--category")
    ap.add_argument("--summary")
    args = ap.parse_args()
    for ad in args.asset_dirs:
        build_asset(pathlib.Path(ad), args.title, args.category, args.summary)


if __name__ == "__main__":
    main()
