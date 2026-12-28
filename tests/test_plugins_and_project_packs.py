"""Offline bridge, project and pose contracts."""
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from veil_studio import net_guard
from veil_studio.plugins import PluginManager, compute_plugin_hash
from veil_studio.poses_store import (FINGER_CURLS, HAND_GRIPS, POSABLE_JOINTS, PoseStore,
                                     validate_bone_rotations, validate_hand_grips)
from veil_studio.projects import ProjectError, ProjectStore
from veil_studio.settings import SecretStore


def install(root, source=None, permissions=None, key="demo"):
    folder = root / "plugins" / key
    folder.mkdir(parents=True)
    manifest = dict(id=key, title="Demo", version="1", backend="plugin.py",
                    permissions=["routes", "tab"] if permissions is None else permissions,
                    requires_secrets=["token"])
    if "tab" in manifest["permissions"]:
        manifest["frontend"] = "ui.js"
    (folder / "manifest.json").write_text(json.dumps(manifest))
    (folder / "ui.js").write_text("// reviewed")
    (folder / "plugin.py").write_text("def register(ctx):\n    " + (source or
        'ctx.add_route("post", "run", lambda q,b: (200, dict(query=q, body=b)))'))
    return folder


def test_approval_reload_and_tamper(tmp_path):
    folder = install(tmp_path)
    manager = PluginManager(tmp_path)
    row, = manager.list_plugins()
    assert not row["enabled"] and row["status"] == "disabled"
    assert manager.enabled_frontends() == []
    assert not manager.resolve_static("demo", "ui.js")
    with pytest.raises(ValueError):
        manager.set_enabled("demo", True, approve_hash="0" * 64)
    digest = compute_plugin_hash(folder)
    assert digest == row["sha256"]
    manager.set_enabled("demo", True, approve_hash=digest)
    path = tmp_path / "plugins.json"
    assert path.stat().st_mode & 0o777 == 0o600
    manager = PluginManager(tmp_path)
    assert manager.enabled_frontends() == [
        dict(id="demo", title="Demo", permissions=["routes", "tab"], frontend_url="../api/plugins/demo/static/ui.js")]
    assert manager.resolve_static("demo", "ui.js") == (b"// reviewed", "text/javascript")
    args = ("run", {"a": 1}, {"b": 2})
    assert manager.dispatch_route("POST", "demo", *args) == (200, dict(query=args[1], body=args[2]))
    assert manager.dispatch_route("GET", "demo", *args) is None
    assert manager.dispatch_route("POST", "other", *args) is None
    (folder / "notes").write_text("different")
    assert manager.dispatch_route("POST", "demo", *args) is None
    row, = manager.list_plugins()
    assert row["status"] == "hash_mismatch" and not row["enabled"]
    assert not json.loads(path.read_text())["plugins"]["demo"]["enabled"]
    assert manager.reapprove("demo", approve_hash=row["sha256"])["enabled"]
    manager.set_enabled("demo", False)
    assert not manager.dispatch_route("POST", "demo", *args)
    assert manager.set_enabled("demo", True)["enabled"]
    (folder / "manifest.json").write_text("broken")
    assert PluginManager(tmp_path).list_plugins()[0]["status"] == "hash_mismatch"


@pytest.mark.parametrize("path", ["../ui.js", "/ui.js", "plugin.py", "x/../ui.js", "a\\ui.js",
                                  "%2e%2e/ui.js", "ui.js\x00", "index.html"])
def test_static(tmp_path, path):
    install(tmp_path)
    manager = PluginManager(tmp_path)
    manager.set_enabled("demo", True)
    assert manager.resolve_static("demo", path) is None


@pytest.mark.parametrize("source", [
    'ctx.add_route("GET", "../bad", print)', 'ctx.add_route("POST", "/bad", print)',
    'ctx.add_route("GET", "static/ui.js", print)', 'ctx.submit_job()', 'ctx.files',
    'ctx.register_provider(None)', 'ctx.secrets.get("GEMINI_API_KEY")',
    'ctx.settings["key"] = "value"', 'ctx.files.register("x")',
])
def test_permission_denied(tmp_path, source):
    install(tmp_path, source)
    manager = PluginManager(tmp_path)
    assert manager.set_enabled("demo", True)["status"] == "error"
    assert not manager.enabled_frontends()


def test_invalid_permissions_and_ids(tmp_path):
    install(tmp_path, permissions=["shell"])
    manager = PluginManager(tmp_path)
    for key in ("demo", "/demo", "DEMO", "..", "a" * 49):
        with pytest.raises(ValueError):
            manager.set_enabled(key, True)


def test_provider_cleanup(tmp_path):
    registry = SimpleNamespace(_providers={})
    registry.register = lambda provider: registry._providers.update({provider.info.id: provider})
    folder = install(tmp_path, """from types import SimpleNamespace
    ctx.register_provider(SimpleNamespace(info=SimpleNamespace(id='plugin:demo')))""", ["provider"])
    manager = PluginManager(tmp_path, registry=registry)
    for _ in range(2):
        assert manager.set_enabled("demo", True)["enabled"]
        assert "plugin:demo" in registry._providers
        manager.set_enabled("demo", False)
        assert not registry._providers
    manager.set_enabled("demo", True)
    (folder / "ui.js").unlink()
    manager.list_plugins()
    assert not registry._providers


def test_symlinks(tmp_path):
    folder = install(tmp_path)
    manager = PluginManager(tmp_path)
    manager.set_enabled("demo", True)
    (folder / "link").symlink_to(tmp_path)
    with pytest.raises(ValueError):
        compute_plugin_hash(folder)
    assert not manager.resolve_static("demo", "ui.js")
    (folder / "link").unlink()
    path = tmp_path / "plugins.json"
    path.unlink()
    path.symlink_to(tmp_path / "missing")
    with pytest.raises(ValueError):
        manager.set_enabled("demo", True)
    assert not path.exists()
    (folder.parent / "other").symlink_to(folder)
    assert [p["id"] for p in manager.list_plugins()] == ["demo"]


def test_private_responses(tmp_path):
    install(tmp_path, """value = ctx.secrets.get("token")
    ctx.add_route("GET", "leak", lambda q,b: (200, {"data": [value]}))
    def fail(q,b):
        raise RuntimeError(value)
    ctx.add_route("GET", "error", fail)""")
    secret = "private-test-value"
    manager = PluginManager(tmp_path, secrets={"plugin:demo:token": secret})
    assert manager.set_enabled("demo", True)["enabled"]
    assert secret not in str(manager.list_plugins())
    for route in ("leak", "error"):
        code, result = manager.dispatch_route("GET", "demo", route, {}, {})
        assert code == 500 and secret not in str(result)


@pytest.mark.parametrize("key,field,value", [
    ("flow-bridge", "prompt", "Night"), ("veil-bridge", "kind", "battlemap")])
def test_examples(tmp_path, monkeypatch, key, field, value):
    folder = shutil.copytree(Path(__file__).parents[1] / "examples/plugins" / key, tmp_path / "plugins" / key)
    name, = json.loads((folder / "manifest.json").read_text())["requires_secrets"]
    store = SecretStore(tmp_path)
    store.set(f"plugin:{key}:{name}", "example-token")
    image = tmp_path / "frame.png"
    image.write_bytes(b"frame")
    calls = []

    def post(url, **kwargs):
        calls.append((url, kwargs))
        return 200, {}, b""

    monkeypatch.setattr(net_guard, "safe_http_request", post)
    endpoint = "https://example.invalid/export"
    manager = PluginManager(tmp_path, settings={"plugins": {key: {"endpoint": endpoint}}},
                            secrets=store, files=SimpleNamespace(resolve_id=lambda fid: image))
    assert not calls and manager.set_enabled(key, True)["enabled"]
    assert manager.dispatch_route("POST", key, "export", {}, {"file_id": "abc", field: value}) == (200, {"ok": True})
    (url, options), = calls
    assert url == endpoint and options["unredirected_headers"]["Authorization"] == "Bearer example-token"
    assert json.loads(options["body"]) == {"name": "frame.png", "data": "ZnJhbWU=", field: value}


def test_poses(tmp_path):
    store = PoseStore(tmp_path)
    assert len(POSABLE_JOINTS) == 15 and tuple(FINGER_CURLS) == HAND_GRIPS
    for angle in (-181, 900):
        with pytest.raises(ValueError):
            store.save_pose("Wave", bone_rotations={"Head": [angle, 0, 0]})
    pose = store.save_pose("Wave", bone_rotations={"mixamorig:Head": [-180, 0, 180]},
                           hand_grips={"right": "open"})
    assert pose["bone_rotations"] == {"Head": [-180, 0, 180]}
    assert PoseStore(tmp_path).list_poses() == [pose]
    path = tmp_path / "custom_poses.json"
    assert path.stat().st_mode & 0o777 == 0o600
    store.save_pose("Nod", pose_id=pose["id"])
    assert len(store.list_poses()) == 1
    assert store.delete_pose(pose["id"]) and not store.delete_pose(pose["id"])
    for title in ("", " ", "a" * 81):
        with pytest.raises(ValueError):
            store.save_pose(title)
    path.write_text(json.dumps({"poses": [dict(pose, id=str(i)) for i in range(200)]}))
    with pytest.raises(ValueError):
        store.save_pose("Extra")
    path.unlink()
    path.symlink_to(tmp_path / "other")
    with pytest.raises(ValueError):
        store.save_pose("Unsafe")
    assert not path.exists()


@pytest.mark.parametrize("value", [[], {"Unknown": [0]*3}, {"Head": [0]}, {"Head": [True]*3},
                                   {"Head": [float("inf")]*3}, {"Head": [float("nan")]*3}])
def test_bad_pose(value):
    with pytest.raises(ValueError):
        validate_bone_rotations(value)
    with pytest.raises(ValueError):
        validate_hand_grips({"left": "other"})


def test_project_packs(tmp_path):
    store = ProjectStore(tmp_path)
    store.load()
    assert store.get_enabled_packs() is None
    assert store.set_enabled_packs(["core", "Pack", "core"]) == ["core", "Pack"]
    store.create("Second", duplicate_from="default")
    store.select("second")
    assert store.get_enabled_packs() == ["core", "Pack"]
    store.set_enabled_packs([])
    store.rename("second", "Renamed")
    store = ProjectStore(tmp_path)
    store.load()
    assert store.get_enabled_packs() == []
    assert store.get_enabled_packs("default") == ["core", "Pack"]
    assert all(type(row["updated_at"]) is int for row in store.summary_list())
    with pytest.raises(ProjectError):
        store.set_enabled_packs(["../escape"])
    folder = store.battlemaps_dir()
    folder.rmdir()
    folder.symlink_to(tmp_path)
    with pytest.raises(ProjectError):
        store.battlemaps_dir()


def test_denials_before_service_access(tmp_path):
    install(tmp_path, """for operation in (lambda: ctx.files, lambda: ctx.submit_job(),
                      lambda: ctx.register_provider(None), lambda: ctx.add_route("GET", "x", print)):
        try:
            operation()
        except PermissionError:
            continue
        raise RuntimeError("Missing guard")""", [])
    assert PluginManager(tmp_path).set_enabled("demo", True)["enabled"]


def test_frontend_requires_permission(tmp_path):
    folder = install(tmp_path)
    path = folder / "manifest.json"
    path.write_text(json.dumps(dict(json.loads(path.read_text()), permissions=["routes"])))
    with pytest.raises(ValueError):
        PluginManager(tmp_path).set_enabled("demo", True)


def test_no_execution_before_approval(tmp_path):
    folder = install(tmp_path)
    marker = tmp_path / "marker"
    source = folder / "plugin.py"
    code = f"from pathlib import Path\nPath({str(marker)!r}).touch()\n"
    source.write_text(code + source.read_text())
    manager = PluginManager(tmp_path)
    assert not marker.exists()
    manager.set_enabled("demo", True)
    assert marker.exists()
    marker.unlink()
    source.write_text(source.read_text() + "\n")
    assert PluginManager(tmp_path).list_plugins()[0]["status"] == "hash_mismatch"
    assert not marker.exists()


def test_static_replacement(tmp_path):
    folder = install(tmp_path)
    manager = PluginManager(tmp_path)
    manager.set_enabled("demo", True)
    asset = manager.resolve_static("demo", "ui.js")
    replacement = tmp_path / "replacement"
    replacement.write_bytes(b"unapproved")
    replacement.replace(folder / "ui.js")
    assert asset == (b"// reviewed", "text/javascript")
    assert manager.resolve_static("demo", "ui.js") is None
    assert manager.list_plugins()[0]["status"] == "hash_mismatch"


def test_restart_pack_selection(launch, workspace, pack):
    store = ProjectStore(workspace)
    store.load()
    store.create("Second")
    store.create("Fresh")
    index = workspace / "projects.json"
    saved = json.loads(index.read_text())
    saved["projects"]["second"]["enabled_packs"] = ["core", "invalid!!id", None]
    index.write_text(json.dumps(saved))
    server = launch(pack)
    for key, expected in (("second", ["core"]), ("default", ["core", "sample-pack"]),
                          ("second", ["core"]), ("fresh", ["core", "sample-pack"])):
        response = server.api("/api/projects/switch", {"id": key})
        assert response["packs_switched"] and response["enabled_packs"] == expected
        rows = {row["id"]: row["enabled_packs"] for row in response["projects"]}
        assert rows[key] == expected and rows["second"] == ["core"]
