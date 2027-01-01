import json
import struct
import subprocess
import zlib

from tests.conftest import ROOT, SAMPLE


def tracked():
    names = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT)
    return [ROOT / name.decode() for name in names.split(b"\0") if name]


def png_chunks(path):
    with path.open("rb") as f:
        assert f.read(8) == b"\x89PNG\r\n\x1a\n", path
        while True:
            size, name = struct.unpack(">I4s", f.read(8))
            data = f.read(size)
            assert len(data) == size and f.read(4) == struct.pack(
                ">I", zlib.crc32(name + data)
            ), path
            yield name, data
            if name == b"IEND":
                assert not f.read(1), path
                return


def gltf(path):
    with path.open("rb") as f:
        magic, version, size = struct.unpack("<4sII", f.read(12))
        assert (magic, version, size) == (b"glTF", 2, path.stat().st_size), path
        length, kind = struct.unpack("<I4s", f.read(8))
        assert kind == b"JSON" and length % 4 == 0, path
        return json.loads(f.read(length))


def test_synthetic_binaries():
    models = list(SAMPLE.rglob("*.glb"))
    assert len(models) == 2
    for model in models:
        data = gltf(model)
        assert data["accessors"][0]["count"] == 3
        assert model.read_bytes()[-44:] == struct.pack(
            "<I4s9f", 36, b"BIN\0", 0, 0, 0, 1, 0, 0, 0, 1, 0
        )
    images = list(SAMPLE.rglob("*.png"))
    assert images
    for image in images:
        chunks = dict(png_chunks(image))
        assert struct.unpack(">II", chunks[b"IHDR"][:8]) == (1, 1)
        assert len(zlib.decompress(chunks[b"IDAT"])) == 4


def test_png_metadata():
    failures = []
    for folder in ("assets", "materials", "stage/renders", "docs"):
        for path in (ROOT / folder).rglob("*"):
            if path.suffix.lower() == ".png":
                for kind in sorted({key for key, _ in png_chunks(path)}):
                    if kind in (b"tEXt", b"iTXt", b"zTXt", b"eXIf"):
                        failures.append(f"{path.relative_to(ROOT)} {kind.decode()}")
    assert not failures, "\n".join(failures)


def test_glb_privacy():
    paths = {p for p in tracked() if p.suffix.lower() == ".glb"}
    for directory in ("assets", "materials", "stage", "docs", "tests/fixtures"):
        paths.update((ROOT / directory).rglob("*.glb"))
    assert paths
    failures = []
    for path in paths:
        content = json.dumps(gltf(path))
        for term in ("/home/", "/Users/", "-".join(("uv", "modular", "studio"))):
            if term in content:
                failures.append(f"{path.relative_to(ROOT)} {term}")
    assert not failures, "\n".join(failures)


def test_public_text():
    terms = (
        "/home/",
        "MOTHERFUCKER",
        "NUKE IT",
        "_".join(("blender", "claude")),
        "-".join(("uv", "modular", "studio")),
        "Open" + "Montage",
        "_".join(("tarnished", "noir", "brass")),
        "innerHTML",
        "outerHTML",
        "eval(",
    )
    failures = []
    for path in tracked():
        if path.is_relative_to(ROOT / "tests") or path.is_symlink():
            continue
        with path.open("rb") as f:
            if b"\0" in f.read(8192):
                continue
        content = path.read_text(errors="replace")
        for term in terms:
            if term in content:
                failures.append(f"{path.relative_to(ROOT)} {term}")
    assert not failures, "\n".join(failures)


def check_refs(name, scene):
    from stage.compose_scene import SPECIAL_BACKDROPS, SPECIAL_SKYBOXES

    shell = scene.get("shell", scene)
    for key, special in [("skybox", SPECIAL_SKYBOXES), ("backdrop", SPECIAL_BACKDROPS)]:
        slug = shell.get(key)
        if slug and slug not in special:
            assert any(
                (
                    ROOT / "assets" / ("backdrops" if key == "backdrop" else "skyboxes")
                ).glob(f"{slug}.*")
            ), (name, slug)
    materials = shell.get("materials", {})
    for slug in materials.values():
        if slug not in (None, "native", ""):
            assert (
                ROOT / "materials" / slug / "maps" / f"{slug}_albedo.png"
            ).is_file(), (name, slug)
    for item in scene.get("items", []):
        slug = item["slug"]
        assert any((ROOT / "assets").rglob(f"{slug}.glb")), (name, slug)


def test_core_templates():
    files = list((ROOT / "templates").glob("*.json"))
    assert files, "Missing Core templates"
    for path in files:
        data = json.loads(path.read_text())
        check_refs(path.name, data.get("scene", data))


def test_core_presets():
    from stage.swap_stage import PRESETS

    assert len(PRESETS) == 7
    for name, preset in PRESETS.items():
        check_refs(name, preset)


def test_material_sheets_have_no_build_footer():
    """Patina prints the source path and GPU under its preview tiles. Starter sheets stop above that."""
    sheets = list((ROOT / "materials").glob("*/*_sheet.png"))
    assert len(sheets) == 12
    for sheet in sheets:
        size = struct.unpack(">II", dict(png_chunks(sheet))[b"IHDR"][:8])
        assert size == (1536, 1213), sheet.name
    for export in (ROOT / "materials").glob("*/maps/export.json"):
        assert "adapter" not in json.loads(export.read_text()).get("settings", {}), export
