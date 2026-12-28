import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "tests/fixtures/sample_pack"


class Studio:
    def __init__(self, port, workspace):
        self.port = port
        self.url = f"http://127.0.0.1:{port}"
        self.workspace = workspace

    def request(self, path, body=None, **headers):
        # HTTPConnection preserves raw traversal paths and explicit Host headers.
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            if body is not None:
                headers.setdefault("Content-Type", "application/json")
            conn.request(
                "GET" if body is None else "POST",
                path,
                None if body is None else json.dumps(body),
                headers,
            )
            response = conn.getresponse()
            return response.status, response.headers, response.read()
        finally:
            conn.close()

    def api(self, path, body=None, status=200, **headers):
        code, fields, raw = self.request(path, body, **headers)
        assert code == status, (path, code, raw[:300])
        assert fields.get_content_type() == "application/json"
        return json.loads(raw)


@pytest.fixture
def pack(tmp_path):
    return shutil.copytree(SAMPLE, tmp_path / "sample_pack")


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    ws = tmp_path / "workspace"
    (ws / "uploads").mkdir(parents=True)
    shutil.copy(ROOT / "stage/renders/preset_diner.png", ws / "uploads/daily.png")
    for key in list(os.environ):
        if key != "VEIL_E2E_SCREENSHOT_DIR" and key.startswith(
            ("VEIL_", "ELEVENLABS_")
        ):
            monkeypatch.delenv(key)
    if "PLAYWRIGHT_BROWSERS_PATH" not in os.environ:
        monkeypatch.setenv(
            "PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache/ms-playwright")
        )
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("VEIL_STUDIO_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("VEIL_STUDIO_WORKSPACE", str(ws))
    return ws


def stop(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


@pytest.fixture
def launch(workspace):
    with ExitStack() as cleanup:

        def start(pack_dir=None, *, allowed_root=None, extra_env=None):
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            client = Studio(port, workspace)
            args = [
                sys.executable,
                "studio_server.py",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--workspace",
                str(workspace),
            ]
            if pack_dir:
                args += ["--pack-dir", str(pack_dir)]
            if allowed_root:
                args += ["--allow-pack-root", str(allowed_root)]
            # Keep external tools, credentials and user configuration out of tests.
            env = {k: os.environ[k] for k in ("HOME", "VEIL_STUDIO_CONFIG_DIR")}
            env.update(
                PATH=str(workspace / "empty"),
                BLENDER_BIN=str(workspace / "missing-blender"),
                PYTHONDONTWRITEBYTECODE="1",
            )
            env.update(extra_env or {})
            proc = subprocess.Popen(args, cwd=ROOT, env=env)
            cleanup.callback(stop, proc)
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                assert proc.poll() is None, "Studio exited during startup"
                try:
                    client.request("/api/health")
                    return client
                except OSError:
                    time.sleep(0.05)
            pytest.fail("Studio startup timed out")

        yield start


@pytest.fixture
def studio(launch):
    return launch()
