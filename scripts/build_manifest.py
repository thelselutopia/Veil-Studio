#!/usr/bin/env python3
"""Rebuild the offline catalog from this repository alone.

External packs, VEIL_PACK_DIRS and the user's packs.json are deliberately ignored. The running
server merges those into /api/manifest instead.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from veil_studio.packs import PackRegistry  # noqa: E402


def build_manifest(root: Path = ROOT) -> dict:
    return PackRegistry(root, core_only=True).get_manifest()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, default=ROOT / "viewer/manifest.json")
    args = ap.parse_args()
    registry = PackRegistry(ROOT, core_only=True)
    data = registry.get_manifest()
    args.out.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    for warning in registry.rescan()["warnings"]:
        print(f"Warning: {warning}", file=sys.stderr)
    print(f"Indexed {len(data['assets'])} assets, {len(data['materials'])} Patina materials, "
          f"{len(data['templates'])} templates and {len(data['stage']['renders'])} soundstage renders.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
