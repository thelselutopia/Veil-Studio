"""Offline Finish tests. The test server only sees local stub executables."""
import json
import os
import sys
import time
from pathlib import Path

import pytest
from PIL import Image

from tests.test_projects_imports import new_project, select
from veil_studio import finish

CAM = "/api/cam-finish"
RULER = "/api/photo-ruler"
STUB = r'''
import json, os, subprocess, sys, time
from pathlib import Path
home = Path(__file__).parent
mode = (home / "mode").read_text()
tool = Path(__file__).name
(home / (tool + ".args")).write_text(json.dumps(sys.argv[1:]))
print("Traceback " + str(home) + " /tmp/private", file=sys.stderr)
if tool == "ffmpeg":
    Path(sys.argv[-1]).write_bytes((home / "frame.png").read_bytes())
    sys.exit()
if mode == "stderr":
    sys.stderr.write("x"*200000)
    sys.exit()
if mode == "flood":
    sys.stdout.write("x"*200000)
    sys.exit()
if tool == "photo-ruler":
    if mode == "error":
        sys.exit(7)
    if mode == "bad":
        print("[{}]")
    else:
        if mode == "pause":
            while not (home / "go").exists():
                time.sleep(.02)
        print(json.dumps([dict(file=str(home), name=str(home), status="PASS", flags=["/tmp/private"],
            metrics={k: 21 for k in ("d40","p50","over","S50","C95","hf50","flat")})]))
elif tool == "ffprobe":
    print(0)
else:
    print(str(home))
    output = Path(sys.argv[3])
    if mode != "missing":
        output.write_bytes(b"partial")
    if mode == "error":
        sys.exit(7)
    if mode == "hang":
        child = subprocess.Popen([sys.executable,"-c","import time; time.sleep(30)"])
        (home / "pid").write_text(str(child.pid))
        time.sleep(30)
    if mode == "ok":
        output.write_bytes((home / ("image.jpg" if sys.argv[1]=="still" else "clip.mp4")).read_bytes())
'''


@pytest.fixture
def tools(tmp_path, workspace):
    folder = tmp_path / "bin"
    folder.mkdir()
    for name in ("cam-finish", "photo-ruler", "ffprobe", "ffmpeg"):
        path = folder / name
        path.write_text(f"#!{sys.executable}\n" + STUB)
        path.chmod(0o755)
    (folder / "mode").write_text("ok")
    (folder / "frame.png").write_bytes((workspace / "uploads/daily.png").read_bytes())
    Image.open(workspace / "uploads/daily.png").convert("RGB").save(folder / "image.jpg")
    clip = b"".join(b"\0\0\0\x0c" + tag + b"test" for tag in (b"ftyp", b"moov", b"mdat"))
    (folder / "clip.mp4").write_bytes(clip)
    (workspace / "uploads/clip.mp4").write_bytes(clip)
    return folder


@pytest.fixture
def server(launch, tools):
    return launch(extra_env={"PATH": str(tools) + os.pathsep + "/usr/local/bin:/usr/bin:/bin", "TMPDIR": str(tools.parent)})


def payload(server, name="daily.png"):
    items = server.api("/api/files")["all"]
    return {"source_id": next(item["id"] for item in items if item["name"] == name)}


def submit(server, **opts):
    return server.api(CAM, {**payload(server), **opts}, status=202)["job"]["id"]


def wait_for(check):
    end = time.monotonic() + 8
    while time.monotonic() < end:
        value = check()
        if value:
            return value
        time.sleep(.04)
    pytest.fail("Timed out waiting for local Finish")


def done(server, jid):
    def poll():
        job = server.api("/api/jobs/" + jid)
        return job if job["status"] not in ("queued", "running") else None
    return wait_for(poll)


def private(data, tools):
    text = json.dumps(data)
    assert all(s not in text for s in (str(tools.parent), "Traceback", "/tmp/private", ".finish-"))


def test_isolation(server, tools):
    original = payload(server)
    other = new_project(server, "Other")["id"]
    select(server, other)
    (server.workspace / "projects" / other / "outputs/other.png").write_bytes(b"local")
    foreign = payload(server, "other.png")
    for endpoint in (CAM, RULER):
        server.api(endpoint, original, status=400)
    select(server, "default")
    for endpoint in (CAM, RULER):
        server.api(endpoint, foreign, status=400)
    assert not list(tools.glob("*.args"))
    jid = submit(server)
    assert done(server, jid)["status"] == "done"
    select(server, other)
    assert not server.api("/api/jobs")["jobs"]
    server.api("/api/jobs/" + jid, status=404)
    server.api("/api/jobs/" + jid + "/cancel", {}, status=404)


def test_validation(server, tools):
    source = payload(server)
    for key, invalid in dict(stamp=[" --help", "-o", "a\nb", "abc\t", "x"*81, 7, "－bad"],
                             iso=[49, 6401, False, "800", float("nan"), float("inf")],
                             ev=[-3.01, 3.01, True, "0", float("-inf"), float("nan")],
                             ae=[0, "yes"], calm=[1, None], preset=["bad"]).items():
        for value in invalid:
            server.api(CAM, {**source, key: value}, status=400)
    server.api(RULER, payload(server, "clip.mp4"), status=400)
    server.api(RULER, {**source, "profile": "/tmp/private"}, status=400)
    assert not list(tools.glob("*.args"))


def test_missing_tools(studio):
    for endpoint in (CAM, RULER):
        response = studio.api(endpoint, payload(studio), status=400)
        assert "Install" in response["error"] and "/" not in response["error"]


def test_non_executable(launch, tools):
    for tool in ("cam-finish", "photo-ruler"):
        (tools / tool).chmod(0o644)
    client = launch(extra_env={"VEIL_STUDIO_CAM_FINISH": str(tools / "cam-finish"),
                               "VEIL_STUDIO_PHOTO_RULER": str(tools / "photo-ruler")})
    for endpoint in (CAM, RULER):
        private(client.api(endpoint, payload(client), status=400), tools)


def test_success(server, tools):
    data = server.api(RULER, payload(server))
    private(data, tools)
    assert set(data["result"]) == {"status", "flags", "metrics", "name"}
    assert data["result"]["name"] == "daily.png" and data["result"]["flags"] == []
    for name, iso, ev in (("daily.png", 50, -3), ("clip.mp4", 6400, 3)):
        job = done(server, submit(server, **payload(server, name), iso=iso, ev=ev, stamp="  UNIT 5 ", calm=True, ae=True))
        private(job, tools)
        assert job["status"] == "done" and len(job["outputs"]) == 1
        args = json.loads((tools / "cam-finish.args").read_text())
        assert "--stamp=UNIT 5" in args and "--stamp" not in args
        if name.endswith("mp4"):
            assert {"--ae", "--calm", "--audio"} <= set(args)
    assert not list((server.workspace / "outputs").glob(".finish-*"))
    private((server.workspace / "cache/jobs.json").read_text(), tools)


@pytest.mark.parametrize("mode", ["missing", "bad", "error", "flood", "stderr"])
def test_failure(server, tools, mode):
    (tools / "mode").write_text(mode)
    job = done(server, submit(server))
    assert job["status"] == "failed" and not job["outputs"]
    assert not list((server.workspace / "outputs").iterdir())
    private(job, tools)
    if mode != "missing":
        private(server.api(RULER, payload(server), status=500), tools)


def stopped(pid):
    stat = Path(f"/proc/{pid}/stat")
    return not stat.exists() or stat.read_text().split()[2] == "Z"


@pytest.mark.skipif(os.name != "posix", reason="POSIX process groups")
def test_cancel_and_queued_symlink(server, tools):
    (tools / "mode").write_text("hang")
    first = submit(server)
    wait_for((tools / "pid").exists)
    child = int((tools / "pid").read_text())
    second = submit(server)
    source = server.workspace / "uploads/daily.png"
    source.unlink()
    source.symlink_to(tools / "image.jpg")
    server.api("/api/jobs/" + first + "/cancel", {})
    assert done(server, first)["status"] == "cancelled"
    assert done(server, second)["status"] == "failed"
    wait_for(lambda: stopped(child))
    assert not list((server.workspace / "outputs").iterdir())


@pytest.mark.skipif(os.name != "posix", reason="POSIX process groups")
def test_timeout(tools, monkeypatch, workspace):
    (tools / "mode").write_text("hang")
    from unittest.mock import Mock
    monkeypatch.setattr(finish, "CAM_TIMEOUT", .6)
    monkeypatch.setattr(finish.projects, "root", lambda slug: workspace)
    ctx = Mock(output_dir=workspace / "outputs")
    ctx.output_dir.mkdir(exist_ok=True)
    ctx.is_cancelled.return_value = False
    with pytest.raises(TimeoutError):
        finish.run_cam(ctx, str(tools / "cam-finish"), workspace / "uploads/daily.png",
                       "default", finish.options({}), ctx.output_dir / "finished.jpg")
    ctx.publish_finish.assert_not_called()
    assert not list(ctx.output_dir.iterdir())
    wait_for(lambda: stopped(int((tools / "pid").read_text())))


def test_ruler_limit(server, tools):
    from concurrent.futures import ThreadPoolExecutor
    source = payload(server)
    (tools / "mode").write_text("pause")
    with ThreadPoolExecutor(2) as pool:
        try:
            futures = []
            for _ in range(2):
                marker = tools / "photo-ruler.args"
                marker.unlink(missing_ok=True)
                futures.append(pool.submit(server.api, RULER, source))
                wait_for(marker.exists)
            server.api(RULER, source, status=429)
        finally:
            (tools / "go").touch()
        assert all(f.result()["ok"] for f in futures)


def test_finish_browser(server, tools):
    from playwright.sync_api import expect
    from tests.e2e.test_v12_packs_importer_e2e import studio_page

    new_project(server, "Other")
    with studio_page(server) as page:
        page.locator("#tab-pipeline").click()
        page.locator("#tool-tab-finish").click()
        select_media = page.locator("#cam-source")
        ruler = page.locator("#btn-photo-ruler")
        audit = page.locator("#ruler-output")
        select_media.select_option(label="clip.mp4")
        expect(ruler).to_be_disabled()
        select_media.select_option(label="daily.png")
        expect(ruler).to_be_enabled()
        expect(page.locator("#cam-upload")).to_have_role("button")
        accept = page.locator("#upload-cam-finish").get_attribute("accept")
        from veil_studio.config import IMAGE_EXTS, VIDEO_EXTS
        assert set(accept.split(",")) == IMAGE_EXTS | VIDEO_EXTS
        ruler.click()
        expect(audit).to_contain_text("[PASS] daily.png")
        rows = page.locator(".daily-actions:visible")
        assert rows.count() >= 1
        assert rows.evaluate_all("""rows => rows.every(row => {
            const box = row.getBoundingClientRect()
            const buttons = [...row.querySelectorAll('button')]
            return buttons.length === 3 && buttons.every((b, i) => {
                const r = b.getBoundingClientRect()
                return b.scrollWidth <= b.clientWidth && r.left >= box.left && r.right <= box.right &&
                  buttons.slice(0,i).every(a => {
                    const prev = a.getBoundingClientRect()
                    return prev.right <= r.left || prev.bottom <= r.top
                  })
            })
        })""")
        if folder := os.getenv("VEIL_E2E_SCREENSHOT_DIR"):
            page.mouse.move(1, 1)
            expect(page.locator("#toast")).to_be_hidden()
            page.wait_for_load_state("networkidle")
            page.screenshot(path=Path(folder) / "camfinish-qa-tab.png", animations="disabled")
        page.locator("#btn-cam-finish").click()
        page.wait_for_function("() => document.querySelector('#cam-image').naturalWidth > 0")
        expect(page.locator("#cam-output")).to_be_visible()
        (tools / "mode").write_text("pause")
        with page.expect_request("**/api/photo-ruler"):
            ruler.click()
        select_media.select_option(label="clip.mp4")
        with page.expect_response("**/api/photo-ruler"):
            (tools / "go").touch()
        expect(audit).to_be_hidden()
        select_media.select_option(label="daily.png")
        ruler.click()
        expect(audit).to_contain_text("[PASS]")
        (tools / "go").unlink()
        with page.expect_request("**/api/photo-ruler"):
            ruler.click()
        page.locator("#project-pill").click()
        page.get_by_role("button", name="Open Other", exact=True).click()
        expect(page.locator("#project-name")).to_have_text("Other")
        with page.expect_response("**/api/photo-ruler"):
            (tools / "go").touch()
        page.wait_for_load_state("networkidle")
        expect(page.locator("#cam-output")).to_be_hidden()
        expect(audit).to_be_empty()
        assert page.locator("#cam-image").get_attribute("src") is None
        expect(page.locator("#jobs-list")).not_to_contain_text("Cam-Finish")
