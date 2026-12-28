#!/usr/bin/env python3
"""Describe an existing private studio folder as a Veil Studio pack, without changing it.

Reads the studio's viewer (labels, starter sets), scripts (voice names) and stage presets, then
writes pack.json, templates/*.json and stage/presets.json into a separate output folder:

    python3 scripts/export_uv_pack_manifest.py ~/my-studio --out ~/my-pack --id my-pack
    ./launch_viewer.sh --pack-dir ~/my-pack --allow-pack-root ~/my-studio

Approve each external root when mounting: its content_root points at the original folder, so no
assets are copied or changed. Use --portable to omit content_root, for generated files that you
will move into the pack folder itself.

The starter sets are JavaScript, so Node.js is needed to evaluate them. The source is code you
own: this script runs its starter() function and reads its swap_stage.py.
"""
from __future__ import annotations

import argparse
import html
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.dont_write_bytecode = True  # reading the source must not leave a cache in it
from veil_studio.packs import CORE_META, SLUG, PackRegistry  # noqa: E402

READ_PRESETS = """
import json, sys
sys.dont_write_bytecode = True
sys.path.insert(0, sys.argv[1])
import swap_stage as s
rooms = ("subway", "rooftop", "alley", "el_underpass")
print(json.dumps({name: {**p, "room": name not in rooms, "solid_rear": name in ("precinct", "bodega")}
                  for name, p in s.PRESETS.items()}))
"""


def run(cmd: list[str], stdin: str | None = None) -> str:
    try:
        done = subprocess.run(cmd, input=stdin, capture_output=True, text=True, timeout=60)
    except FileNotFoundError:
        raise SystemExit(f"{cmd[0]} is required but was not found") from None
    if done.returncode:
        raise SystemExit(f"{cmd[0]} failed:\n{done.stderr[-1500:]}")
    return done.stdout


def between(text: str, start: str, end: str) -> str:
    """Text from `start` up to `end`, both given as regular expressions."""
    first = re.search(start, text)
    last = re.compile(end).search(text, first.end()) if first else None
    if not last:
        raise SystemExit(f"Could not find {start!r} in the source viewer")
    return text[first.start():last.end()]


def read_templates(source: Path, manifest: dict) -> list[dict]:
    """Evaluate every starter set named in the Composer's drop-down."""
    page = (source / "viewer/index.html").read_text(encoding="utf-8")
    code = (source / "viewer/composer.js").read_text(encoding="utf-8")
    starter = between(code, r"export function starter\(", r"\n}\n").removeprefix("export ")
    cases = re.findall(r"case '([\w-]+)':", starter)
    names: dict[str, tuple[str, str]] = {}
    group = ""
    for tag in re.finditer(r'<optgroup label="([^"]+)"|(</optgroup>)|<option value="([\w-]+)"[^>]*>([^<]+)', page):
        if tag[1]:
            group = html.unescape(tag[1])
        elif tag[2]:
            group = ""
        elif tag[3] in cases or tag[3] == "empty":
            names.setdefault(tag[3], (html.unescape(tag[4]).strip(), group))
    keys = [*names, *(c for c in dict.fromkeys(cases) if c not in names)]
    script = (starter + "\nconst input = JSON.parse(require('fs').readFileSync(0, 'utf8'))\n"
              "console.log(JSON.stringify(input.keys.map(k => starter(k, input.manifest))))")
    slim = {k: [{"slug": x["slug"]} for x in manifest[k]] for k in ("assets", "materials", "skyboxes", "backdrops")}
    scenes = json.loads(run(["node", "-e", script], json.dumps({"keys": keys, "manifest": slim})))
    return [{"schema_version": 1, "id": key, "title": names.get(key, (key.replace("_", " ").title(), ""))[0],
             "group": names.get(key, ("", ""))[1], "order": (i + 1) * 10, "scene": scene}
            for i, (key, scene) in enumerate(zip(keys, scenes))]


def read_collections(source: Path) -> dict:
    """Labels from app.js, ordered as in its contact strip. Core's unchanged entries are left out."""
    code = (source / "viewer/app.js").read_text(encoding="utf-8")
    pair = r"(\w+):\s*(?:'((?:[^'\\]|\\.)*)'|\"((?:[^\"\\]|\\.)*)\")"
    labels = {m[1]: (m[2] or m[3] or "").replace("\\'", "'")
              for m in re.finditer(pair, between(code, r"const labels = \{", r"\n}"))}
    order = re.findall(r"'([\w-]+)'", between(code, r"const order = \[", r"\]"))
    core = CORE_META["collections"]
    result, position = {}, 100
    for slug in order:
        if slug in core:
            if labels.get(slug, core[slug]["label"]) != core[slug]["label"]:
                result[slug] = {"label": labels[slug]}
        else:
            result[slug] = {"label": labels.get(slug, slug.replace("_", " ").title()), "order": position}
            position += 10
    return result


def read_voices(source: Path) -> list[dict]:
    """Voice names and labels only. The ElevenLabs ids stay in the environment, out of the pack."""
    code = (source / "scripts/colab_lipsync.py").read_text(encoding="utf-8")
    page = (source / "viewer/index.html").read_text(encoding="utf-8")
    known = {v["id"] for v in CORE_META["voices"]}
    voices = []
    for slug in re.findall(r'"([\w-]+)":', between(code, r"VOICES = \{", r"\n}")):
        if slug not in known:
            label = re.search(rf'<option value="{re.escape(slug)}"[^>]*>([^<]+)', page)
            voices.append({"id": slug, "env": "ELEVENLABS_VOICE_" + slug.upper().replace("-", "_"),
                           "label": html.unescape(label[1]).strip() if label else slug.title()})
    return voices


def read_branding(source: Path) -> dict:
    page = (source / "viewer/index.html").read_text(encoding="utf-8")
    match = re.search(r"<h1>.*?<span>([^<]+)<small>([^<]+)</small>", page, re.S)
    return {"title": html.unescape(match[1]).strip(), "subtitle": html.unescape(match[2]).strip()} if match else {}


def write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("source", type=Path, help="existing studio folder (only read)")
    ap.add_argument("--out", type=Path, required=True, help="new or empty output folder")
    ap.add_argument("--id", help="pack id (default: from the branding)")
    ap.add_argument("--title", help="pack title (default: from the branding)")
    ap.add_argument("--version", default="1.0.0")
    ap.add_argument("--priority", type=int, default=100)
    ap.add_argument("--cast-refs", type=Path, action="append", default=[], help="cast reference folder (repeatable)")
    ap.add_argument("--pc-slugs", help="comma-separated player character slugs from the source cast")
    ap.add_argument("--portable", action="store_true", help="leave out content_root")
    a = ap.parse_args()
    try:
        source, out = a.source.expanduser().resolve(), a.out.expanduser().resolve()
        cast_dirs = [str(p.expanduser().resolve(strict=True)) for p in a.cast_refs]
    except (OSError, RuntimeError, ValueError) as exc:
        ap.error(f"Invalid pack path: {exc}")
    if not (source / "viewer/composer.js").is_file():
        ap.error(f"{source} is not a studio folder")
    if out == source or source in out.parents or out in source.parents:
        ap.error("--out must be outside the source folder")
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        ap.error("--out must be a new or empty folder")
    if a.id and not SLUG.fullmatch(a.id):
        ap.error("--id may use letters, digits, underscores and hyphens")

    # core_only reads this one folder and ignores the user's registry and environment.
    registry = PackRegistry(source, core_only=True)
    manifest = registry.get_manifest()
    branding = read_branding(source)
    title = a.title or f"{branding.get('title') or source.name} Pack"
    ident = re.sub(r"[^a-z0-9]+", "-", re.sub("['\u2019]", "", (branding.get("title") or source.name).lower())).strip("-")
    pack: dict = {
        "schema_version": 1, "id": a.id or ident or "pack", "title": title, "version": a.version,
        "priority": a.priority, "branding": branding, "collections": read_collections(source),
        "cast_refs_dirs": cast_dirs, "voices": read_voices(source),
    }
    if a.pc_slugs is not None:
        pcs = list(dict.fromkeys(slug.strip() for slug in a.pc_slugs.split(",")))
        cast_slugs = {x["slug"] for x in manifest["assets"] if x.get("rigged") or x["category"] == "cast"}
        for slug in pcs:
            if not SLUG.fullmatch(slug) or slug not in cast_slugs:
                ap.error(f"--pc-slugs requires existing cast slugs, got {slug!r}")
        pack["cast_groups"] = {"pcs": pcs}
    if not a.portable:
        pack["content_root"] = str(source)
    presets = {}
    if (source / "stage/swap_stage.py").is_file():
        presets = json.loads(run([sys.executable, "-c", READ_PRESETS, str(source / "stage")]))
        pack["soundstage"] = {"presets_file": "stage/presets.json"}
        if blend := registry.resolve_stage_blend():
            pack["soundstage"]["blend"] = blend.relative_to(source).as_posix()
        if sheet := manifest["stage"]["comparison_png"]:
            pack["soundstage"]["comparison_png"] = sheet

    core_ids = {path.stem for path in (ROOT / "templates").glob("*.json")}
    templates = [t for t in read_templates(source, manifest) if t["id"] not in core_ids]

    out.mkdir(parents=True, exist_ok=True)
    write_json(out / "pack.json", pack)
    if presets:
        write_json(out / "stage/presets.json", {"schema_version": 1, "presets": presets})
    for template in templates:
        template["group"] = template["group"] or title
        write_json(out / "templates" / f"{template['id']}.json", template)

    cast = sum(bool(x.get("rigged")) or x["category"] == "cast" for x in manifest["assets"])
    print(f"Wrote pack '{pack['id']}' to {out}")
    print(f"  {len(manifest['assets'])} assets ({cast} cast), {len(manifest['materials'])} materials, "
          f"{len(templates)} templates, {len(presets)} stage presets, {len(pack['collections'])} collections")
    for root in ([str(source)] if not a.portable else []) + cast_dirs:
        print(f"  Approve this trusted mount with --allow-pack-root {root}")
    if pack["voices"]:
        print("  Set these to use the pack's voices: " + ", ".join(v["env"] for v in pack["voices"]))
    for warning in registry.rescan()["warnings"]:
        print("  Note: " + warning)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
