#!/usr/bin/env python3
"""Validate, export 1024px PBR PNG maps, render lit preview sheet, and write metadata
for a Patina v1.0.2 material directory under materials/<slug>/.

Usage:
  python3 scripts/build_material.py materials/<slug> --title "..." --category exterior|interior --summary "..."
"""
from __future__ import annotations

import argparse
import json
import pathlib
import subprocess

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


def run_patina(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0 and "--device" not in cmd:
        # Automatic CPU fallback if GPU adapter hits a driver issue under parallel load
        p2 = subprocess.run(cmd + ["--device", "cpu"], capture_output=True, text=True)
        if p2.returncode == 0:
            return p2
        raise RuntimeError(
            f"Patina command failed (gpu rc={p.returncode}, cpu rc={p2.returncode}): {' '.join(cmd)}\n"
            f"GPU ERR:\n{(p.stdout + p.stderr)[-1200:]}\nCPU ERR:\n{(p2.stdout + p2.stderr)[-1200:]}"
        )
    if p.returncode != 0:
        raise RuntimeError(f"Patina command failed (rc={p.returncode}): {' '.join(cmd)}\n{(p.stdout + p.stderr)[-1500:]}")
    return p


def build_material(mat_dir: pathlib.Path, title: str | None, category: str | None, summary: str | None, size: int) -> dict:
    mat_dir = mat_dir.resolve()
    slug = mat_dir.name
    pat_file = mat_dir / f"{slug}.pat"
    if not pat_file.exists():
        raise FileNotFoundError(f"Missing {pat_file}")

    maps_dir = mat_dir / "maps"
    maps_dir.mkdir(parents=True, exist_ok=True)
    sheet_png = mat_dir / f"{slug}_sheet.png"
    meta_path = mat_dir / f"{slug}_meta.json"

    # 1. Check recipe
    p_chk = subprocess.run(["patina", "check", str(pat_file)], capture_output=True, text=True)
    if p_chk.returncode != 0:
        raise RuntimeError(f"patina check failed for {pat_file}:\n{p_chk.stdout}\n{p_chk.stderr}")

    # 2. Export PBR PNG maps (OpenGL normal convention for Blender & Three.js)
    run_patina([
        "patina", "export",
        "-o", str(maps_dir),
        "--size", str(size),
        "--supersample", "1",
        "--profile", "png",
        "--normal", "gl",
        str(pat_file),
    ])

    # 3. Render lit preview sheet
    run_patina([
        "patina", "sheet",
        "--size", "512",
        "-o", str(sheet_png),
        str(pat_file),
    ])

    pngs = sorted(p for p in maps_dir.glob("*.png") if p.stat().st_size > 0)
    if not pngs:
        raise RuntimeError(f"No exported PBR PNG maps found in {maps_dir}")
    if not sheet_png.exists() or sheet_png.stat().st_size == 0:
        raise RuntimeError(f"Missing or empty sheet: {sheet_png}")

    rel_dir = mat_dir.relative_to(REPO_ROOT).as_posix()
    maps = {}
    for p in pngs:
        stem = p.stem.lower()
        key = stem
        for cand in ("albedo", "color", "colour", "basecolor", "roughness", "metallic", "normal", "height", "ao", "emissive"):
            if cand in stem:
                key = "albedo" if cand in ("color", "colour", "basecolor") else cand
                break
        maps[key] = f"{rel_dir}/maps/{p.name}"

    existing = json.loads(meta_path.read_text()) if meta_path.exists() else {}
    meta = {
        "slug": slug,
        "title": title or existing.get("title") or slug.replace("_", " ").title(),
        "category": category or existing.get("category") or "exterior",
        "summary": summary or existing.get("summary") or f"Patina v1.0.2 procedural PBR material: {slug}",
        "resolution": size,
        "pat_file": f"{rel_dir}/{slug}.pat",
        "sheet_png": f"{rel_dir}/{slug}_sheet.png",
        "maps": maps,
    }
    meta_path.write_text(json.dumps(meta, indent=2) + "\n")
    print(f"[OK] {rel_dir}: {len(maps)} PBR maps ({', '.join(sorted(maps))}) + sheet ({sheet_png.stat().st_size//1024}KB)")
    return meta


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("mat_dirs", nargs="+", help="One or more material directories (e.g. materials/brooklyn_noir_brick)")
    ap.add_argument("--title")
    ap.add_argument("--category", choices=("exterior", "interior"))
    ap.add_argument("--summary")
    ap.add_argument("--size", type=int, default=1024)
    args = ap.parse_args()
    for md in args.mat_dirs:
        build_material(pathlib.Path(md), args.title, args.category, args.summary, args.size)


if __name__ == "__main__":
    main()
