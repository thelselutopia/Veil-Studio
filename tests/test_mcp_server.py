import io
import json
import signal
import socket
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

import pytest

from veil_studio.mcp_server import DISABLED, Studio, serve, validate_url
from veil_studio.settings import SecretStore

FREE = set("""studio_status list_projects create_project switch_project list_packs toggle_pack
search_catalog list_scenes get_scene save_scene list_poses save_custom_pose render_still list_dailies""".split())


def rpc(method, **params):
    return dict(jsonrpc="2.0", id=1, method=method, params=params)


def call(client, name_, **args):
    reply = client.dispatch(rpc("tools/call", name=name_, arguments=args))
    assert "result" in reply, reply
    return json.loads(reply["result"]["content"][0]["text"])


@pytest.fixture
def client(studio, tmp_path):
    return Studio(studio.url, SecretStore(tmp_path / "config"))


def frame(message):
    data = json.dumps(message).encode()
    return f"Content-Length: {len(data)}\r\n\r\n".encode() + data


@pytest.mark.parametrize("paid", [False, True])
def test_stdio(workspace, tmp_path, paid):
    cmd = [sys.executable, "-m", "veil_studio", "mcp", "--config-dir", str(tmp_path / "other")]
    if paid:
        cmd.append("--allow-paid")
    inputs = (json.dumps(rpc("initialize", protocolVersion="2025-03-26")).encode() + b'\n'
              + b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n'
              + frame(rpc("ping")) + json.dumps(rpc("tools/list")).encode() + b'\n'
              + frame(rpc("tools/call", name="list_projects")))
    out = subprocess.run(cmd, input=inputs, capture_output=True, check=True, timeout=20).stdout
    init, rest = out.split(b"\n", 1)
    assert json.loads(init)["result"]["protocolVersion"] == "2025-03-26"
    ping = frame(dict(jsonrpc="2.0", id=1, result={}))
    assert rest.startswith(ping)
    tools, response = rest[len(ping):].split(b"\n", 1)
    names = [row["name"] for row in json.loads(tools)["result"]["tools"]]
    assert len(names) == 14 + paid and set(names) == FREE | ({"run_pipeline_job"} if paid else set())
    reply = json.loads(response.split(b"\r\n\r\n")[1])
    assert response == frame(reply)
    assert json.loads(reply["result"]["content"][0]["text"])["projects"]


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM])
def test_shutdown(workspace, sig):
    with subprocess.Popen([sys.executable, "-m", "veil_studio", "mcp"],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        try:
            proc.stdin.write(frame(rpc("tools/call", name="studio_status")))
            proc.stdin.flush()
            length = int(proc.stdout.readline().split(b":")[1])
            assert proc.stdout.readline() == b"\r\n"
            reply = json.loads(proc.stdout.read(length))
            port = json.loads(reply["result"]["content"][0]["text"])["health"]["port"]
            proc.send_signal(sig)
            assert proc.wait(8) == 0
            with socket.socket() as sock:
                assert sock.connect_ex(("127.0.0.1", port)) != 0
        finally:
            if proc.poll() is None:
                proc.kill()


@pytest.mark.parametrize("url", [
    "https://example.com", "http://169.254.169.254", "http://user:pass@127.0.0.1:4329",
    "http://127.0.0.1:4329/foo?bar=1", "http://10.0.0.1:4329", "http://localhost#",
    "http://localhost?", "http://localhost:65536", "http://localhost:0", "http://[::1]evil",
    "http://localhost/path", "http://localhost\n", "http://127.1", "http://localhost.evil",
])
def test_bad_origin(url):
    with pytest.raises(ValueError):
        validate_url(url)


def test_redirect(tmp_path, monkeypatch):
    hits = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            hits.append((self.path, self.headers["Origin"], self.headers["Content-Type"]))
            self.send_response(307)
            self.send_header("Location", "/other")
            self.end_headers()

    assert validate_url("http://[::1]:80/") == ("::1", 80)
    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        port = server.server_port
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            monkeypatch.setenv("http_proxy", "http://invalid.invalid")
            client = Studio(f"http://localhost:{port}", SecretStore(tmp_path))
            with pytest.raises(ValueError, match="redirect"):
                client.call("create_project", {"title": "Show"})
            assert hits == [("/api/projects", f"http://127.0.0.1:{port}", "application/json")]
        finally:
            server.shutdown()
            thread.join()


def test_protocol(tmp_path):
    client = Studio("http://localhost", SecretStore(tmp_path))
    sink = io.BytesIO()
    serve(client, io.BytesIO(b'bad\n' + frame(rpc("initialize", protocolVersion="2024-11-05"))), sink)
    bad, good = sink.getvalue().split(b'\n', 1)
    assert json.loads(bad)["error"]["code"] == -32700
    assert json.loads(good.split(b"\r\n\r\n")[1])["result"]["protocolVersion"] == "2024-11-05"
    assert client.dispatch(rpc("missing"))["error"]["code"] == -32601
    for name, args in [("missing", {}), ("search_catalog", {"limit": True}),
                       ("list_dailies", {"limit": 51}), ("render_still", {"timeout_s": 9, "scene_name": "x"}),
                       ("render_still", {"scene_name": "x", "provider": "auto"}),
                       ("get_scene", {"name": "x", "template_id": "y"}), ("toggle_pack", {})]:
        assert client.dispatch(rpc("tools/call", name=name, arguments=args))["error"]["code"] == -32602
    assert client.dispatch(rpc("tools/call", name="run_pipeline_job"))["error"] == dict(
        code=-32602, message=DISABLED)


def test_projects_packs(client):
    first = call(client, "list_projects")["active"]
    pack = call(client, "list_packs")["packs"][0]
    assert pack["source"] == "core" and pack["assets"] and "path" not in pack
    other = call(client, "create_project", title="Second", switch=False)
    assert other["active"] == first
    project = call(client, "create_project", title="Third")["active"]
    assert project != first
    assert not call(client, "toggle_pack", id=pack["id"], enabled=False)["packs"][0]["enabled"]
    assert not call(client, "search_catalog")["results"]
    assert call(client, "switch_project", id=first)["packs_switched"]
    assert call(client, "list_packs")["packs"][0]["enabled"]
    rows = call(client, "list_projects")["projects"]
    assert next(row for row in rows if row["id"] == project)["enabled_packs"] == []


def test_scene_catalog_pose(client, workspace):
    for kind in ("material", "preset", "template", "prop", "cast"):
        row, = call(client, "search_catalog", kind=kind, limit=1)["results"]
        assert row["kind"] == kind and row["pack_id"] and "scene" not in row
        assert call(client, "search_catalog", query=row["slug"], category=row["category"])["results"]
    assert call(client, "list_scenes")["templates"]
    scene = call(client, "get_scene", template_id="diner")["scene"]
    scene.pop("name")
    scene["camera"]["mode"] = "topdown"
    saved = call(client, "save_scene", name="test_room", scene=scene)["scene"]
    assert saved["camera"]["mode"] == "topdown"
    assert call(client, "get_scene", name="test_room")["scene"] == saved
    assert "test_room" in call(client, "list_scenes")["scenes"]
    pose = call(client, "save_custom_pose", title="Wave", bone_rotations={"Head": [0, 3, 0]},
                hand_grips={"left": "open"}, base_pose="standing_idle")["pose"]
    poses = call(client, "list_poses")
    assert len(poses["posable_joints"]) == 15 and len(poses["hand_grips"]) == 5
    assert pose in poses["custom_poses"] and "standing_idle" in poses["poses"]
    for name, args in [("save_scene", dict(name="../escape", scene=scene)),
                       ("save_custom_pose", dict(title="Bad", bone_rotations={"Head": [0, 181, 0]}))]:
        assert client.dispatch(rpc("tools/call", name=name, arguments=args))["error"]["code"] == -32602
    (workspace / "outputs" / "shot.png").write_bytes(b"fixture")
    assert call(client, "list_dailies", kind="image")["dailies"][0]["name"] == "shot.png"


def test_redaction(client, monkeypatch):
    sentinel = "dummy-credential-fixture"
    monkeypatch.setenv("GEMINI_API_KEY", sentinel)
    call(client, "create_project", title=sentinel)
    status = json.dumps(call(client, "studio_status"))
    assert sentinel not in status and "[REDACTED]" in status

    def fail(*args):
        raise ValueError("Failure " + sentinel)

    monkeypatch.setattr(client, "request", fail)
    reply = client.dispatch(rpc("tools/call", name="list_projects"))
    assert reply["error"]["message"] == "Failure [REDACTED]"


def test_jobs(tmp_path, monkeypatch):
    requests = []

    def fake(path, body=None, **kwargs):
        requests.append((path, body))
        if body is None:
            return dict(id="abc", status="done", logs=["private"])
        return {"job": dict(id="abc", status="queued")}

    client = Studio("http://localhost", SecretStore(tmp_path), allow_paid=True)
    monkeypatch.setattr(client, "request", fake)
    assert call(client, "render_still", scene_name="room", wait=True)["job"] == dict(id="abc", status="done")
    assert requests == [("composer/render", {"name": "room"}), ("jobs/abc", None)]
    call(client, "run_pipeline_job", provider="example", job_type="image", mode="generate", params={"x": 1})
    assert requests[-1] == ("jobs/execute", dict(provider="example", job_type="image", mode="generate",
                                                inputs={"x": 1}))


class BoundedInput(io.BytesIO):
    """Require an explicit limit and record even attempts to read past EOF."""

    def __init__(self, data):
        super().__init__(data)
        self.calls = []

    def readline(self, size):
        assert 0 < size <= MESSAGE
        self.calls.append(("line", size))
        return super().readline(size)

    def read(self, size):
        assert 0 < size <= MESSAGE
        self.calls.append(("body", size))
        return super().read(size)


MESSAGE = 4 * 1024 * 1024
HEADER = 8 * 1024
BLOCK = 32 * 1024
PING = json.dumps(rpc("ping")).encode()
LENGTH = f"Content-Length: {len(PING)}\r\n".encode()


def check_reads(tmp_path, data, limits, *, valid=False, framed=True, body=None):
    source = BoundedInput(data)
    sink = io.BytesIO()
    serve(Studio("http://localhost", SecretStore(tmp_path)), source, sink)
    expected = [("line", n) for n in limits]
    if body is not None:
        expected.append(("body", body))
    if valid:
        expected.append(("line", HEADER))  # EOF after a complete request
    assert source.calls == expected
    output = sink.getvalue()
    reply = json.loads(output.split(b"\r\n\r\n", 1)[1] if framed else output)
    assert output == (frame(reply) if framed else json.dumps(reply).encode() + b"\n")
    if valid:
        assert reply["result"] == {}
    else:
        assert reply["error"]["code"] == -32700 and reply["id"] is None


def test_ndjson_limits(tmp_path):
    limits = [HEADER, MESSAGE - HEADER]
    check_reads(tmp_path, PING.ljust(MESSAGE - 1) + b"\n", limits, valid=True, framed=False)
    for tail in (b"\n" + PING + b"\n", b"", b" "):
        check_reads(tmp_path, PING.ljust(MESSAGE) + tail, limits, framed=False)


def test_header_line_limits(tmp_path):
    end = b"\r\n" + PING
    for prefix, field in [(b"", LENGTH.rstrip()), (LENGTH, b"X:")]:
        limits = [HEADER] * (2 if prefix else 1)
        line = field.ljust(HEADER - 2) + b"\r\n"
        check_reads(tmp_path, prefix + line + end, limits + [HEADER], valid=True, body=len(PING))
        check_reads(tmp_path, prefix + field.ljust(HEADER) + b"\n" + end, limits)
        check_reads(tmp_path, prefix + field.ljust(HEADER), limits)


def test_header_block_limits(tmp_path):
    prefix = LENGTH + (b"X:".ljust(HEADER - 2) + b"\r\n") * 3
    remaining = BLOCK - len(prefix)
    limits = [HEADER] * 4 + [remaining]
    field = b"Y:".ljust(remaining - 4) + b"\r\n"
    check_reads(tmp_path, prefix + field + b"\r\n" + PING, limits + [2], valid=True, body=len(PING))
    check_reads(tmp_path, prefix + b"Z" + field + b"\r\n" + PING, limits + [1])
    check_reads(tmp_path, prefix + b"Z:" + field + b"\r\n" + PING, limits)


def test_header_count_limits(tmp_path):
    prefix = LENGTH + b"X: a\r\n" * 63
    check_reads(tmp_path, prefix + b"\r\n" + PING, [HEADER] * 65, valid=True, body=len(PING))
    check_reads(tmp_path, prefix + b"Y: b\r\n\r\n" + PING, [HEADER] * 65)


def test_body_limits(tmp_path):
    header = f"Content-Length: {MESSAGE}\r\n\r\n".encode()
    check_reads(tmp_path, header + PING.ljust(MESSAGE), [HEADER, HEADER], valid=True, body=MESSAGE)
    check_reads(tmp_path, header + PING, [HEADER, HEADER], body=MESSAGE)
    check_reads(tmp_path, LENGTH, [HEADER, HEADER])
    check_reads(tmp_path, LENGTH + LENGTH + b"\r\n" + PING, [HEADER, HEADER])


@pytest.mark.parametrize("length", ["", "0", "-1", "+1", "1_0", "bad", str(MESSAGE + 1)])
def test_invalid_length_stops_before_next_line(tmp_path, length):
    check_reads(tmp_path, f"Content-Length: {length}\r\n\r\n".encode() + PING + b"\n", [HEADER])
