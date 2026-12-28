"""Real child processes, with no external tool or cloud dependencies."""

import json
import os
import sys
import time
from contextlib import ExitStack
from inspect import signature

import pytest


def until(predicate, seconds=5):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.025)
    pytest.fail(f"condition not satisfied within {seconds}s")


@pytest.fixture
def manager_factory(workspace):
    from veil_studio.files import FileRegistry
    from veil_studio.jobs import JobManager

    # Storage wiring is private to the package. Always pass an isolated root.
    with ExitStack() as stack:

        def create(root):
            cache = root / "cache"
            cache.mkdir(parents=True, exist_ok=True)
            history = cache / "jobs.json"
            options = {
                "workspace": root,
                "workspace_dir": root,
                "cache_dir": cache,
                "history_path": history,
                "history_file": history,
                "jobs_path": history,
            }
            params = signature(JobManager).parameters
            if "registry" in params:
                options["registry"] = FileRegistry(
                    **{
                        k: options[k]
                        for k in signature(FileRegistry).parameters
                        if k in options
                    }
                )
            manager = JobManager(**{k: options[k] for k in params if k in options})
            stack.callback(manager.shutdown)
            return manager

        yield create


def submit(manager, root, lane, code="print('ok')"):
    kind = {
        "cloud_colab": "pipeline_generate",
        "local_fast": "probe",
        "local_blender": "stage_render",
    }[lane]
    kwargs = {"lane": lane} if "lane" in signature(manager.submit).parameters else {}
    job = manager.submit(kind, kind, [sys.executable, "-c", code], root, [], **kwargs)
    snapshot = manager.snapshot(job["id"], include_logs=True)
    assert {
        "id",
        "kind",
        "title",
        "lane",
        "status",
        "outputs",
        "logs",
        "error",
        "meta",
    } <= snapshot.keys()
    assert snapshot["lane"] == lane
    return job["id"]


def sleeper(manager, root):
    marker = root / "pid"
    code = (
        "import os,time,pathlib; "
        f"pathlib.Path({str(marker)!r}).write_text(str(os.getpid())); time.sleep(30)"
    )
    jid = submit(manager, root, "cloud_colab", code)
    until(lambda: marker.exists() and marker.read_text().isdigit())
    assert manager.snapshot(jid)["status"] == "running"
    return jid, int(marker.read_text())


def test_independent_lanes(manager_factory, workspace):
    manager = manager_factory(workspace)
    slow, _ = sleeper(manager, workspace)
    try:
        for lane in ("local_fast", "local_blender"):
            jid = submit(manager, workspace, lane)
            until(lambda jid=jid: manager.snapshot(jid)["status"] == "done")
            assert manager.snapshot(slow)["status"] == "running"
    finally:
        manager.cancel(slow)


def test_cancel_reaps_child(manager_factory, workspace):
    manager = manager_factory(workspace)
    jid, pid = sleeper(manager, workspace)

    def gone():
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        return False

    start = time.monotonic()
    manager.cancel(jid)
    until(lambda: gone() and manager.snapshot(jid)["status"] == "cancelled")
    assert time.monotonic() - start < 5


def test_history_recovery(manager_factory, workspace):
    manager = manager_factory(workspace)
    done = submit(manager, workspace, "local_fast")
    until(lambda: manager.snapshot(done)["status"] == "done")
    running, _ = sleeper(manager, workspace)
    history = workspace / "cache/jobs.json"

    # Capture an actual live checkpoint before graceful shutdown rewrites it.
    def checkpointed():
        if not history.exists():
            return False
        data = history.read_text()
        return running in data and '"running"' in data and done in data

    until(checkpointed)
    checkpoint = history.read_bytes()
    json.loads(checkpoint)
    manager.cancel(running)
    until(lambda: manager.snapshot(running)["status"] == "cancelled")
    restored = workspace.parent / "restored"
    (restored / "cache").mkdir(parents=True)
    (restored / "cache/jobs.json").write_bytes(checkpoint)
    other = manager_factory(restored)
    assert other.snapshot(done)["status"] == "done"
    assert other.snapshot(running)["status"] == "interrupted"
    assert other.snapshot(running)["lane"] == "cloud_colab"


@pytest.mark.parametrize("action", ["stage_render", "previs_export"])
def test_swapped_stage_fails_before_launch(manager_factory, workspace, pack, monkeypatch, action):
    from threading import Event
    from unittest.mock import Mock
    from tests.conftest import ROOT
    from veil_studio import jobs, server

    blend = pack / "stage/soundstage.blend"
    blend.parent.mkdir(exist_ok=True)
    blend.write_bytes(b"fixture")
    manager = manager_factory(workspace)
    handler = Mock()
    handler.server.jobs = manager
    handler.server.packs = server.PackRegistry(ROOT, workspace, [pack])
    monkeypatch.setattr(server, "require", Mock())
    monkeypatch.setattr(server, "CACHE_DIR", workspace)
    monkeypatch.setattr(server, "PREVIS_DIR", workspace)
    launch = Mock(side_effect=AssertionError("Unexpected process launch"))
    monkeypatch.setattr(jobs.subprocess, "Popen", launch)
    execute = manager._execute
    release = Event()

    def delayed(jid):
        assert release.wait(5)
        execute(jid)

    monkeypatch.setattr(manager, "_execute", delayed)
    try:
        getattr(server.StudioHandler, "_handle_" + action)(handler, {})
        job = handler._send_json.call_args.args[1]["job"]
        assert job["status"] == "queued"
        blend.symlink_to(blend.rename(workspace / "outside.blend"))
    finally:
        release.set()
    until(lambda: manager.snapshot(job["id"])["status"] == "failed")
    assert "approved root" in manager.snapshot(job["id"])["error"]
    launch.assert_not_called()


def test_api_runner_cancel_and_fifo(manager_factory, workspace):
    import threading
    manager = manager_factory(workspace)
    ready = threading.Event()
    hooks = []

    def run(ctx):
        assert ctx.output_dir == workspace
        ctx.update_meta({"interaction_id": "abc"})
        ctx.register_cancel_hook(lambda: hooks.append(ctx.is_cancelled()))
        ready.set()
        assert ctx.cancel_event.wait(5)
        ctx.register_cancel_hook(lambda: hooks.append(True))
        raise RuntimeError("remote stopped")

    jid = manager.submit("api", "slow", runner=run, lane="cloud_api", output_dir=workspace)["id"]
    assert ready.wait(5)
    queued = manager.submit("api", "next", runner=lambda ctx: [], lane="cloud_api", output_dir=workspace)["id"]
    for lane in ("local_fast", "local_blender", "cloud_colab"):
        fast = submit(manager, workspace, lane)
        until(lambda: manager.snapshot(fast)["status"] == "done")
    assert manager.snapshot(queued)["status"] == "queued"
    assert manager.snapshot(jid)["meta"]["interaction_id"] == "abc"
    manager.cancel(jid)
    manager.cancel(jid)
    until(lambda: manager.snapshot(jid)["status"] == "cancelled")
    until(lambda: manager.snapshot(queued)["status"] == "done")
    assert hooks == [True, True]


def test_runner_redacts_and_persists(manager_factory, workspace):
    from veil_studio.settings import SecretStore
    manager = manager_factory(workspace)
    manager.secret_store = SecretStore(workspace / "config", studio_root=workspace)
    secret = "fixture-only-credential"
    manager.secret_store.set("custom:demo", secret)
    manager.secret_store.set("custom:small", "Q7z")
    header = "X-API-Key: first&punctuation-suffix=xyz;+/._-=="
    assert manager._message(header) == "[REDACTED]"
    assert manager._message("a" * 275 + " " + header) == "a" * 275 + " [REDACTED]"

    def run(ctx):
        assert ctx.get_secret("custom:demo") == secret
        ctx.log("Bearer short " + secret)
        ctx.log("a" * 285 + secret)
        ctx.log(header)
        ctx.log("Q7z Basic YWJjOmRlZg== X-API-Key: header-canary")
        ctx.update_meta({"nested": [secret]})
        assert ctx.run_subprocess([sys.executable, "-c", "import os;print(os.environ['TEST_VALUE'])"],
                                  cwd=workspace, extra_env={"TEST_VALUE": secret}) == 0
        raise RuntimeError("failed " + secret + " https://example.test/path")

    jid = manager.submit("api", "runner", runner=run, lane="cloud_api", output_dir=workspace)["id"]
    until(lambda: manager.snapshot(jid)["status"] == "failed")
    snapshot = manager.snapshot(jid, True)
    assert "[REDACTED]" in snapshot["error"]
    for data in (json.dumps(snapshot), (workspace / "cache/jobs.json").read_text()):
        assert secret not in data and "short" not in data and "example.test" not in data
        assert all(token not in data for token in ("fixture-only", "Q7z", "YWJj", "header-canary", "punctuation-suffix"))
    assert "TEST_VALUE" not in os.environ
    with pytest.raises(ValueError):
        manager.submit("api", "both", ["probe"], runner=run)


def test_runner_files(manager_factory, workspace, monkeypatch):
    manager = manager_factory(workspace)
    monkeypatch.setattr(manager.registry, "_roots", lambda: [("workspace", workspace)])
    source = workspace / "uploads/daily.png"
    fid = manager.registry.register(source)["id"]

    def run(ctx):
        with pytest.raises(ValueError):
            ctx.resolve_file("../bad")
        path = ctx.output_dir / "result.png"
        path.write_bytes(ctx.resolve_file(fid).read_bytes())
        return [("still", path)]

    jid = manager.submit("api", "files", runner=run, lane="cloud_api", output_dir=workspace / "outputs")["id"]
    until(lambda: manager.snapshot(jid)["status"] == "done")
    entry, = manager.snapshot(jid)["outputs"]
    assert entry["role"] == "still" and entry["name"] == "result.png"


def test_raw_header_suffixes_never_reach_job_logs(manager_factory, workspace):
    from veil_studio.settings import SecretStore

    manager = manager_factory(workspace)
    manager.secret_store = SecretStore(workspace / "config", studio_root=workspace)
    headers = [f"{name}: start&=+;/{delimiter}private-marker-{i}"
               for name in ("X-API-Key", "x-goog-api-key", "xi-api-key", "Authorization")
               for i, delimiter in enumerate("'\"]}")]
    headers.append('Authorization: Digest username="demo", realm="test", response="private-marker-digest"')
    lines = [padding + header for padding in ("", "p" * 240 + " ") for header in headers]
    for line in lines:
        clean = manager._message(line)
        assert "private-marker" not in clean and clean.endswith("[REDACTED]")

    def run(ctx):
        for line in lines:
            ctx.log(line)
        return []

    jid = manager.submit("api", "headers", runner=run, lane="cloud_api", output_dir=workspace)["id"]
    until(lambda: manager.snapshot(jid)["status"] == "done")
    live = manager.snapshot(jid, True)
    history = json.loads((workspace / "cache/jobs.json").read_text())
    saved = next(job for job in history if job["id"] == jid)
    for job in (live, saved):
        assert sum("[REDACTED]" in line for line in job["logs"]) == len(lines)
        assert "private-marker" not in json.dumps(job)
