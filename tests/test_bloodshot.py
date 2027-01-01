"""Title cards. A stand-in Bloodshot folder records what it is asked to do, so nothing here uses a GPU."""

import json
import os
import re
import subprocess
import sys
import time

import pytest

from tests.e2e.test_browser_e2e import select_pipeline_tool

from scripts import bloodshot_card as cards
from tests.conftest import ROOT

ROUTE = "/api/pipeline/bloodshot"
NOIR = {"preset": "noir_title_sting", "title": "Rain on Canal Street", "subtitle": "A Mystery"}
DOSSIER = {"preset": "dossier_card", "title": "The Clockmaker Who Never Came Home",
           "subtitle": "Unsolved", "case_id": "Case 47-B"}
LOWER = {"preset": "lower_third", "title": "Ada Vale", "subtitle": "Night Desk Reporter"}

# Called as: bloodshot render <film> <video> [options]
FAKE_ENGINE = """#!/usr/bin/env bash
root="$(cd "$(dirname "$0")/.." && pwd)"
mkdir -p "$root/target"
printf '%s\\n' "$@" > "$root/target/args.txt"
cp "$root/src/examples/veil_studio/$2.blood" "$root/target/seen.blood"
echo "fake engine: $2"
{body}
"""


def program(path, text="#!/bin/sh\n"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)
    return path


@pytest.fixture
def install(tmp_path, workspace):
    """A Bloodshot folder that looks set up, plus ffmpeg in the isolated home folder."""
    root = tmp_path / "engine source"

    def create(body='printf video > "$3"'):
        program(root / "scripts/bloodshot", FAKE_ENGINE.replace("{body}", body))
        program(root / ".toolchain/blood-test/bin/blood")
        program(tmp_path / ".local/bin/ffmpeg")
        for folder in ("pkg", "src/cli", "src/examples/flagship", "tools", "assets"):
            (root / folder).mkdir(parents=True, exist_ok=True)
        (root / "workspace.blood").write_text("Workspace {}")
        (root / "src/cli/main.blood").write_text("bloodshot.shipped.run()")
        (root / "src/examples/flagship/shipped.blood").write_text("shipped")
        (root / "src/examples/flagship/half_written.blood").write_text("broken")
        return root
    return create


def finished(studio, job_id):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        job = studio.api("/api/jobs/" + job_id)
        if job["status"] not in ("queued", "running"):
            return job
        time.sleep(0.05)
    pytest.fail("Title card job did not finish")


def snapshot(root):
    return {p.relative_to(root): (p.stat().st_mtime_ns, p.is_file() and p.read_bytes()) for p in root.rglob("*")}


# ---- Detection ----

def test_detection_needs_a_complete_install(install, tmp_path, monkeypatch):
    def detail():
        state = cards.status()
        assert str(tmp_path) not in state["detail"]
        return "Ready" if state["ready"] else state["detail"]

    monkeypatch.setattr(cards, "search_path", lambda: os.pathsep.join(["/usr/bin", "/bin"]))
    assert "VEIL_STUDIO_BLOODSHOT_DIR" in detail()
    monkeypatch.setenv("VEIL_STUDIO_BLOODSHOT_DIR", str(tmp_path / "missing"))
    assert "does not point to" in detail()

    root = install()
    monkeypatch.setattr(cards, "search_path", lambda: os.pathsep.join([str(tmp_path / ".local/bin"), "/usr/bin", "/bin"]))
    monkeypatch.setenv("VEIL_STUDIO_BLOODSHOT_DIR", str(root))
    assert detail() == "Ready"
    (root / "pkg").rename(root / "pkg.away")
    assert "setup" in detail()


def test_detection_from_path(install, tmp_path):
    root = install()
    link = tmp_path / "bin/bloodshot"
    link.parent.mkdir()
    link.symlink_to(root / "scripts/bloodshot")
    path = os.pathsep.join([str(link.parent), str(tmp_path / ".local/bin"), "/usr/bin", "/bin"])
    assert cards.find_project(path) == root.resolve()
    assert cards.status(path)["ready"] is True


def test_capability_and_engine_room(launch, install):
    missing = launch()
    tool = missing.api("/api/capabilities")["tools"]["bloodshot"]
    assert tool["ready"] is False and "Bloodshot" in tool["detail"]
    engine = next(e for e in missing.api("/api/system/engines")["engines"] if e["id"] == "bloodshot")
    assert engine["status"] == "offline" and engine["detail"] == tool["detail"]

    ready = launch(extra_env={"VEIL_STUDIO_BLOODSHOT_DIR": str(install())})
    assert ready.api("/api/capabilities")["tools"]["bloodshot"] == {"ready": True, "detail": "Ready"}
    engine = next(e for e in ready.api("/api/system/engines")["engines"] if e["id"] == "bloodshot")
    assert engine["status"] == "online" and "$0" in engine["detail"]


# ---- Templates and input checks ----

@pytest.mark.parametrize("body", [NOIR, DOSSIER, LOWER], ids=lambda b: b["preset"])
def test_dry_run_writes_source_and_plan(body, tmp_path):
    argv = [sys.executable, "-B", "scripts/bloodshot_card.py", "--dry-run", f"--work-dir={tmp_path / 'work'}",
            "--duration=3", "--accent-color=#1F7A80"]
    argv += [f"--{key.replace('_', '-')}={value}" for key, value in body.items()]
    # An empty PATH proves that no engine, compiler or GPU tool is needed.
    result = subprocess.run(argv, cwd=ROOT, env={"PATH": "", "HOME": str(tmp_path)}, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert data["ok"] and data["dry_run"]
    assert (data["plan"]["preset"], data["plan"]["duration"]) == (body["preset"], 3)
    assert data["plan"]["accent_color"] == "#1f7a80"
    source = (tmp_path / "work/drafts" / (data["film"] + ".blood")).read_text()
    assert f"namespace bloodshot.{data['film']}\n" in source
    assert "priv const LENGTH_MS: u64 = 3000" in source
    assert "ACCENT: ui.Color = ui.Color.srgb(31u8, 122u8, 128u8, 1.0)" in source
    assert "{{" not in source and "{body}" not in source


@pytest.mark.parametrize("preset", cards.PRESETS)
def test_user_text_only_changes_constants(preset):
    def code(title):
        plan = cards.make_plan({"preset": preset, "title": title,
                                **({"case_id": "7"} if preset == "dossier_card" else {})})
        _, source = cards.film_source(plan)
        return [line for line in source.splitlines() if not line.startswith(("priv const ", "namespace "))]
    assert code("Ada") == code('The "Quiet" Room: Part #2 (50% & more)')


def test_string_literals_are_escaped():
    assert cards.blood_string('a"b\\c$d') == '"a\\"b\\\\c\\$d"'
    with pytest.raises(cards.CardError):
        cards.blood_string("a\nb")
    assert cards.clean_text('The "Quiet" Room', "title", 48) == "The \u201cQuiet\u201d Room"
    assert cards.clean_text("Café Señor", "title", 48) == "Café Señor"


def test_split_and_contrast():
    assert cards.split_line("Rain on Canal Street", always=True) == ("Rain on", "Canal Street")
    assert cards.split_line("Midnight", always=True) == ("Midn", "ight")
    assert cards.split_line("Short headline") == ("Short headline", "")
    for accent in ("#000000", "#ffffff", "#ffff66", "#1d2f5f", "#efbc6f"):
        for ground in (cards.PAPER, (18, 21, 27)):
            assert cards.contrast(cards.readable(cards.rgb(accent), ground), ground) >= 4.5


BAD = [
    {"preset": "unknown"}, {"preset": "../noir_title_sting"}, {"preset": ["noir_title_sting"]}, {"preset": None},
    {"title": ""}, {"title": "..."}, {"title": 7}, {"title": "--out=/tmp/x"}, {"title": " -x"},
    {"title": "bad\x00title"}, {"title": "two\nlines"}, {"title": "\ud800"}, {"title": "x" * 49},
    {"title": 'x\\" + std.sys.Process'}, {"title": "${std.sys.Fs}"}, {"title": "{x}"}, {"title": "../../etc/passwd"},
    {"title": "<b>x</b>"}, {"subtitle": "--set=rain=9"}, {"subtitle": "a\\b"}, {"case_id": "47"},
    {"accent_color": "red"}, {"accent_color": "#fff"}, {"accent_color": "#12345g"}, {"accent_color": "#1234567"},
    {"accent_color": "#123456\n"}, {"accent_color": None},
    {"duration": 1.9}, {"duration": 8.1}, {"duration": "4"}, {"duration": True}, {"duration": 10**400}, {"duration": None},
    {"fps": 25}, {"fps": 30.0}, {"fps": "30"}, {"fps": True},
    {"set": {"rain": 2.1}}, {"set": {"rain": -1}}, {"set": {"rain": "1"}}, {"set": {"--out": 1}}, {"set": {"speed": 1}},
    {"set": ["rain=1"]}, {"source": "pub fn main() {}"},
]


def test_bad_input_is_a_clean_400(studio):
    for change in BAD:
        error = studio.api(ROUTE, {**NOIR, **change}, status=400)
        assert error["ok"] is False and error["error"], change
    for body in ({**LOWER, "duration": 6.5}, {**DOSSIER, "duration": 7}, {**DOSSIER, "case_id": ""},
                 {**DOSSIER, "case_id": "a/../../b"}, {**LOWER, "set": {"rain": 1}}, {}):
        assert studio.api(ROUTE, body, status=400)["error"], body
    assert studio.api("/api/jobs")["jobs"] == []


@pytest.mark.parametrize("value", ["rain=nan", "rain=inf", "rain=1e9", "rain=1;x", "rain", "=1", "--rain=1", "rain=-1"])
def test_command_line_controls(value, capsys):
    assert cards.main(["--preset=noir_title_sting", "--title=A", "--dry-run", f"--set={value}"]) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False


@pytest.mark.parametrize("headers,code", [
    ({"Origin": "https://evil.example"}, 403), ({"Sec-Fetch-Site": "cross-site"}, 403),
    ({"Host": "evil.example"}, 403), ({"Content-Type": "text/plain"}, 415),
])
def test_route_is_guarded(studio, headers, code):
    assert studio.request(ROUTE, NOIR, **headers)[0] == code


def test_missing_engine_is_a_clean_503(studio):
    error = studio.api(ROUTE, NOIR, status=503)
    assert error["ok"] is False and "VEIL_STUDIO_BLOODSHOT_DIR" in error["error"]
    assert studio.api("/api/jobs")["jobs"] == []


# ---- Jobs ----

def test_cards_share_the_blender_lane():
    from veil_studio.jobs import lane_for

    assert lane_for("bloodshot_card") == lane_for("composer_render") == "local_blender"


def test_job_reaches_dailies_and_leaves_the_install_alone(launch, install):
    root = install()
    before = snapshot(root)
    studio = launch(extra_env={"VEIL_STUDIO_BLOODSHOT_DIR": str(root)})
    engine = studio.workspace / "cache/bloodshot/engine"
    for body, ext in ((NOIR, ".mp4"), (DOSSIER, ".mp4"), (LOWER, ".webm")):
        queued = studio.api(ROUTE, {**body, "fps": 24, "duration": 2.5}, status=202)["job"]
        assert queued["lane"] == "local_blender" and queued["kind"] == "bloodshot_card"
        job = finished(studio, queued["id"])
        assert job["status"] == "done", job["logs"]
        output = job["outputs"][0]
        assert re.fullmatch(rf"title_[a-z0-9_]+_{body['preset']}_\d{{8}}_\d{{6}}_[a-f0-9]{{6}}\{ext}", output["name"])
        assert (studio.workspace / "outputs" / output["name"]).read_bytes() == b"video"
        assert output["name"] in {v["name"] for v in studio.api("/api/files")["videos"]}
        args = (engine / "target/args.txt").read_text().split("\n")
        assert args[0] == "render" and args[args.index("--fps") + 1] == "24"
        assert ("--transparent" in args) is (ext == ".webm")
        assert "LENGTH_MS: u64 = 2500" in (engine / "target/seen.blood").read_text()
    films = {p.stem for p in (engine / "src/examples").rglob("*.blood")}
    assert "shipped" in films and "half_written" not in films
    assert len([name for name in films if name.startswith("veil_card_")]) == 1
    assert snapshot(root) == before


@pytest.mark.parametrize("body,reason", [("exit 7", "exited with code 7"), ("true", "exited with code 1")])
def test_failed_render_leaves_no_video(launch, install, body, reason):
    studio = launch(extra_env={"VEIL_STUDIO_BLOODSHOT_DIR": str(install(body))})
    job = finished(studio, studio.api(ROUTE, NOIR, status=202)["job"]["id"])
    assert job["status"] == "failed" and reason in job["error"]
    assert not list((studio.workspace / "outputs").iterdir())


def test_engine_copy_follows_updates(install, tmp_path):
    root, work = install(), tmp_path / "work"
    work.mkdir()
    engine = cards.sync_engine(root, work)
    (engine / "marker").touch()
    assert (cards.sync_engine(root, work) / "marker").exists()
    (root / "src/cli/main.blood").write_text("bloodshot.shipped.run() // updated")
    assert not (cards.sync_engine(root, work) / "marker").exists()
    assert "updated" in (engine / "src/cli/main.blood").read_text()


# ---- Browser ----

def test_titles_tab_without_bloodshot(studio):
    from playwright.sync_api import expect
    from tests.e2e.test_browser_e2e import open_viewer

    with open_viewer(studio) as page:
        failed = []
        page.on("response", lambda r: failed.append(r.url) if r.status >= 400 else None)
        page.locator("#tab-pipeline").click()
        select_pipeline_tool(page, 'titles')
        expect(page.locator("#card-titles")).to_be_visible()
        expect(page.locator("#cap-bloodshot .cap-pill")).to_have_text("Setup Required")
        expect(page.locator("#cap-bloodshot .cap-hint")).to_contain_text("Bloodshot")
        expect(page.locator("#btn-bloodshot")).to_be_disabled()
        # Every tab label must fit on the one row.
        assert page.evaluate("""() => [...document.querySelectorAll('#creative-tabs [role=tab]')]
            .every(t => t.scrollWidth <= t.clientWidth) &&
            document.querySelector('#creative-tabs').scrollWidth <= document.querySelector('#creative-tabs').clientWidth""")
        page.locator("#btn-settings").click()
        page.locator("#btn-engine-room").click()
        expect(page.locator("#engine-status-grid")).to_contain_text("Bloodshot Titles")
        assert not failed


def test_titles_tab_submits_each_template(launch, install):
    from playwright.sync_api import expect
    from tests.e2e.test_browser_e2e import open_viewer

    studio = launch(extra_env={"VEIL_STUDIO_BLOODSHOT_DIR": str(install())})
    sent = []
    with open_viewer(studio) as page:
        def accept(route):
            sent.append(route.request.post_data_json)
            # The real server judges the form, and the reply keeps junk video bytes out of the page.
            assert cards.make_plan(sent[-1])
            route.fulfill(status=202, json={"ok": True, "job": job})

        job = {"id": "0" * 12, "title": "Card", "kind": "bloodshot_card", "lane": "local_blender",
               "status": "running", "outputs": [], "logs": []}
        page.route("**" + ROUTE, accept)
        page.route("**/api/jobs", lambda route: route.fulfill(json={"jobs": [job] if sent else []}))
        page.route("**/api/jobs/" + job["id"], lambda route: route.fulfill(json=job))
        page.locator("#tab-pipeline").click()
        select_pipeline_tool(page, 'titles')
        expect(page.locator("#cap-bloodshot .cap-pill")).to_have_text("Ready ($0)")
        button = page.locator("#btn-bloodshot")
        expect(button).to_have_text("Render Title Card ($0 Local)")
        button.click()
        assert not sent, "An empty title must not be sent"

        page.locator("#title-text").fill("Rain on Canal Street")
        page.locator("#title-accents [data-accent='#b3202c']").click()
        page.locator("#title-duration").fill("8")
        page.locator("#title-rain").fill("1.5")
        button.click()
        expect(page.locator("#bloodshot-status")).to_have_text("Rendering on this computer…")
        assert sent[-1] == {"preset": "noir_title_sting", "title": "Rain on Canal Street", "subtitle": "",
                            "accent_color": "#b3202c", "duration": 8, "set": {"rain": 1.5, "glow": 1}}

        page.locator("#title-preset").select_option("dossier_card")
        expect(page.locator("#title-text-label")).to_have_text("Headline")
        expect(page.locator("#title-rain")).to_be_hidden()
        page.locator("#title-case").fill("Case 47-B")
        button.click()
        expect(button).to_be_enabled()
        assert sent[-1]["case_id"] == "Case 47-B" and sent[-1]["duration"] == 6 and "set" not in sent[-1]

        page.locator("#title-preset").select_option("lower_third")
        expect(page.locator("#title-text-label")).to_have_text("Name")
        expect(page.locator("#title-case")).to_be_hidden()
        button.click()
        expect(button).to_be_enabled()
        assert sent[-1]["preset"] == "lower_third" and "case_id" not in sent[-1]
    assert len(sent) == 3


def test_title_stays_in_selected_project(launch, install):
    studio = launch(extra_env={"VEIL_STUDIO_BLOODSHOT_DIR": str(install())})
    project = studio.api("/api/projects", {"title": "Night Shift"}, status=201)["project"]
    studio.api("/api/projects/select", {"id": project["id"]})
    queued = studio.api(ROUTE, NOIR, status=202)["job"]
    job = finished(studio, queued["id"])
    assert job["status"] == "done", job["logs"]
    name = job["outputs"][0]["name"]
    folder = studio.workspace / "projects" / project["id"] / "outputs"
    assert (folder / name).read_bytes() == b"video"
    assert name in {v["name"] for v in studio.api("/api/files")["videos"]}
    studio.api("/api/projects/select", {"id": "default"})
    assert name not in {v["name"] for v in studio.api("/api/files")["videos"]}
    assert not (studio.workspace / "outputs" / name).exists()


def test_title_rejects_linked_outputs(studio, tmp_path):
    folder = studio.workspace / "outputs"
    folder.rmdir()
    folder.symlink_to(tmp_path, target_is_directory=True)
    assert studio.request(ROUTE, NOIR)[0] == 400
